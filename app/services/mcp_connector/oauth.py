"""DossierMD as the OAuth 2.1 authorization server for its patient MCP endpoint.

The flow:

1. ``authorize`` checks the client and its exact redirect URI first, then PKCE (S256 only),
   the RFC 8707 ``resource`` (the MCP URL) and the scope. Every refusal is a plain JSON error
   and nothing is ever redirected to the client from here. A valid request is
   parked in Redis as ``mcp:authz:<handle>`` for 600 s and the browser goes to the web consent
   page.
2. ``decide`` (the signed-in patient, under the ``sharing`` proof on approve) consumes the
   handle, creates or refreshes the grant and parks a single-use code (60 s, stored by digest).
3. ``exchange_code`` checks the code, the client, the redirect URI, the resource and the PKCE
   verifier, and starts a chain: an access token (60 min) and a refresh token (30 days).
4. ``refresh`` rotates within that chain: the presented refresh token is spent and the chain's
   earlier access token ends; presenting a spent one again revokes the whole grant and is
   audited as ``mcp_refresh_reuse``.

Redis holds the handles and codes; without it these answer 503 ``security_store_unavailable``.
Nothing here writes a client-supplied name or URI into the audit trail.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlencode, urlsplit

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.mcp_connector import McpClient, McpGrant, McpToken
from app.security.principal import Principal
from app.services.api_key import hash_token
from app.services.mcp_connector import clients, tokens

AUTHZ_TTL_S = 600
CODE_TTL_S = 60
STORE_DEADLINE_S = 1.0
_AUTHZ = "mcp:authz:"
_CODE = "mcp:code:"
HANDLE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_VERIFIER_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
_MAX_STATE = 512
_SCOPES = {
    frozenset({"mcp:read"}): "read",
    frozenset({"mcp:read", "mcp:write"}): "write",
}


class OAuthError(Exception):
    """An RFC 6749 error, always answered as a JSON body: never a redirect to the client
    (the only redirect to a client is the consent page's own Allow or deny).

    ``failed_lookup`` marks a presented credential that matched NOTHING (an unknown client or
    client metadata document, an unknown or malformed code or refresh token): only those spend
    the global budget, and only those may be answered 429 when it is spent.
    A credential that matched a row but is expired, revoked, reused, of another client or on a
    dead grant keeps its real answer, so a legitimate client still learns to re-authorize."""

    def __init__(
        self,
        error: str,
        description: str,
        *,
        status: int = 400,
        failed_lookup: bool = False,
    ) -> None:
        super().__init__(description)
        self.error, self.description, self.status = error, description, status
        self.failed_lookup = failed_lookup

    def body(self) -> dict[str, str]:
        return {"error": self.error, "error_description": self.description}


def store_unavailable() -> HTTPException:
    return HTTPException(
        503,
        {
            "code": "security_store_unavailable",
            "message": "AI assistant connections are temporarily unavailable. Try again.",
        },
        headers={"Retry-After": "5"},
    )


async def _store[T](call: Callable[[], Awaitable[T]]) -> T:
    try:
        async with asyncio.timeout(STORE_DEADLINE_S):
            return await call()
    except Exception:
        raise store_unavailable() from None


def _require_store(redis: Any) -> Any:
    if redis is None:
        raise store_unavailable()
    return redis


def with_query(uri: str, params: Mapping[str, str]) -> str:
    """``uri`` with ``params`` appended to any query it already has (a registered redirect URI
    may carry one); never touches the fragment, which registration forbids."""
    separator = "&" if urlsplit(uri).query else "?"
    return uri + separator + urlencode(params)


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _pkce_matches(verifier: str, challenge: str) -> bool:
    computed = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    return hmac.compare_digest(computed.decode(), challenge)


def _resource_matches(value: str | None) -> bool:
    return value is not None and value.rstrip("/") == tokens.mcp_resource_url()


def _single(params: Mapping[str, list[str]], name: str) -> str | None:
    values = params.get(name) or []
    if len(values) > 1:
        raise ValueError(name)
    return values[0] if values else None


@dataclass(frozen=True)
class Pending:
    client_pk: uuid.UUID
    redirect_uri: str
    scope: str
    state: str | None
    challenge: str

    def dump(self) -> str:
        return json.dumps(
            {
                "client_pk": str(self.client_pk),
                "redirect_uri": self.redirect_uri,
                "scope": self.scope,
                "state": self.state,
                "challenge": self.challenge,
            }
        )

    @classmethod
    def load(cls, raw: object) -> Pending | None:
        try:
            text = raw.decode() if isinstance(raw, bytes) else raw
            doc = json.loads(text) if isinstance(text, str) else None
            if not isinstance(doc, dict):
                return None
            return cls(
                uuid.UUID(doc["client_pk"]),
                str(doc["redirect_uri"]),
                str(doc["scope"]),
                doc["state"] if isinstance(doc.get("state"), str) else None,
                str(doc["challenge"]),
            )
        except (KeyError, TypeError, ValueError):
            return None


async def authorize(
    session: AsyncSession, redis: Any, params: Mapping[str, list[str]], *, now: datetime
) -> str:
    """Validate an authorization request and park it; returns the handle for the consent page.
    Raises ``OAuthError``, which the route answers as a JSON body, never a redirect."""
    try:
        client_id = _single(params, "client_id")
        redirect_uri = _single(params, "redirect_uri")
    except ValueError:
        raise OAuthError("invalid_request", "a parameter was repeated") from None
    if not client_id:
        raise OAuthError("invalid_request", "client_id is required")
    try:
        client = await clients.resolve_for_authorize(session, client_id, now=now)
    except clients.ClientMetadataError as exc:
        # No usable client document: nothing matched.
        raise OAuthError("invalid_client", exc.description, failed_lookup=True) from None
    except clients.MetadataFetchBusy:
        raise OAuthError(
            "temporarily_unavailable", "too many client lookups at once; try again", status=503
        ) from None
    if client is None:
        raise OAuthError("invalid_client", "unknown client", failed_lookup=True)
    registered = list(client.redirect_uris)
    if redirect_uri is None and len(registered) == 1:
        redirect_uri = registered[0]
    if redirect_uri is None or redirect_uri not in registered:
        # The client matched; its answer stays the plain 400.
        raise OAuthError("invalid_request", "redirect_uri does not match a registered one")

    # Even with the client and its redirect URI verified, an error is answered here and never
    # sent to that URI: anyone can register a client, so an error redirect would
    # make this endpoint an open redirector to any host. The patient's own Allow or deny on
    # the consent page is the only way back to the client.
    try:
        state = _single(params, "state")
    except ValueError:
        state = None
    if state is not None and len(state) > _MAX_STATE:
        state = None

    try:
        response_type = _single(params, "response_type")
        challenge = _single(params, "code_challenge")
        method = _single(params, "code_challenge_method")
        resource = _single(params, "resource")
        scope = _single(params, "scope")
    except ValueError:
        raise OAuthError("invalid_request", "a parameter was repeated") from None
    if response_type != "code":
        raise OAuthError("unsupported_response_type", "response_type must be code")
    if method != "S256" or challenge is None or not _CHALLENGE_RE.fullmatch(challenge):
        raise OAuthError("invalid_request", "PKCE with code_challenge_method S256 is required")
    if not _resource_matches(resource):
        raise OAuthError("invalid_target", "resource must be this server's MCP endpoint")
    requested = _SCOPES.get(frozenset((scope or "mcp:read").split()))
    if requested is None:
        raise OAuthError("invalid_scope", "scope must be mcp:read or mcp:read mcp:write")
    store = _require_store(redis)
    handle = secrets.token_urlsafe(32)
    pending = Pending(client.id, redirect_uri, requested, state, challenge)
    await _store(lambda: store.set(_AUTHZ + handle, pending.dump(), ex=AUTHZ_TTL_S))
    return handle


async def pending_request(
    session: AsyncSession, redis: Any, handle: str
) -> tuple[Pending, McpClient]:
    """The parked request behind a consent handle; 404 once it is gone or never existed."""
    if not HANDLE_RE.fullmatch(handle):
        raise HTTPException(404, "authorization request not found")
    store = _require_store(redis)
    pending = Pending.load(await _store(lambda: store.get(_AUTHZ + handle)))
    client = None if pending is None else await session.get(McpClient, pending.client_pk)
    if pending is None or client is None:
        raise HTTPException(404, "authorization request not found")
    return pending, client


async def consume_request(redis: Any, handle: str) -> Pending:
    store = _require_store(redis)
    pending = Pending.load(await _store(lambda: store.getdel(_AUTHZ + handle)))
    if pending is None:
        raise HTTPException(404, "authorization request not found")
    return pending


def denied_redirect(pending: Pending) -> str:
    query = {"error": "access_denied"}
    if pending.state is not None:
        query["state"] = pending.state
    return with_query(pending.redirect_uri, query)


async def check_approval(
    session: AsyncSession, pending: Pending, *, user_id: uuid.UUID, family_id: uuid.UUID
) -> None:
    """``approve``'s own refusals, run under the caller's locks BEFORE the request is spent, so
    a 404 (the client row is gone) or a 409 ``mcp_grant_limit`` leaves it usable: the person can
    free a slot and approve again within the TTL. ``approve`` re-runs both under the same locks."""
    client = await session.get(McpClient, pending.client_pk)
    if client is None:
        raise HTTPException(404, "authorization request not found")
    reusable = (
        await session.execute(
            select(McpGrant).where(
                McpGrant.user_id == user_id,
                McpGrant.family_id == family_id,
                McpGrant.client_id == client.id,
                McpGrant.revoked_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if reusable is None or await tokens.grant_outlived_membership(session, reusable):
        await tokens.require_grant_capacity(session, user_id)


async def approve(
    session: AsyncSession,
    redis: Any,
    pending: Pending,
    *,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    scope: str,
    principal: Principal,
    now: datetime,
) -> str:
    """Create (or refresh) the grant, park the single-use code, then commit. The caller has
    checked membership, policy, the role ceiling and the sharing proof, holds the credential
    lock, and has consumed the handle. Returns the client redirect carrying the code.

    The code is written BEFORE the commit: if the store fails, the request rolls back and no
    grant is left without tokens (counting against ``MAX_LIVE_GRANTS``). If the commit fails
    after the write, the dangling code names a grant that does not exist and is refused."""
    client = await session.get(McpClient, pending.client_pk)
    if client is None:
        raise HTTPException(404, "authorization request not found")
    from app.config import get_settings
    from app.models.family_key import FamilyKey
    from app.security.boundary import CUSTODY_TNO_V3
    from app.security.capability_wrap import wrap_dk_for_mcp_code
    from app.security.grant_context import peek_vault_bundle_for_family, vault_locked_exception
    from app.security.opaque import b64u_encode

    fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == family_id))
    if fk is not None and fk.strict_tno:
        raise HTTPException(
            403,
            {
                "code": "strict_tno_oauth_disabled",
                "message": (
                    "Hosted OAuth AI connectors are disabled while Strict TNO mode is enabled; "
                    "use a local static connector token instead."
                ),
            },
        )
    tno_bundle = None
    if fk is not None and fk.custody_mode == CUSTODY_TNO_V3:
        tno_bundle = peek_vault_bundle_for_family(family_id)
        if tno_bundle is None and get_settings().tno_mode == "enforce":
            raise vault_locked_exception()

    grant = (
        await session.execute(
            select(McpGrant)
            .where(
                McpGrant.user_id == user_id,
                McpGrant.family_id == family_id,
                McpGrant.client_id == client.id,
                McpGrant.revoked_at.is_(None),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if grant is not None and await tokens.grant_outlived_membership(session, grant):
        # Made before the login left and rejoined: it stays dead, a new one replaces it.
        await tokens.revoke_grant(session, grant, principal=principal, now=now)
        grant = None
    # What the consent page showed: the client's name beside the host this request redirects
    # to. Frozen here, so a client that later renames itself can't relabel new entries.
    host = clients.redirect_host(pending.redirect_uri)
    label = tokens.consent_label(client.client_name, host)
    if grant is None:
        await tokens.require_grant_capacity(session, user_id)
        grant = McpGrant(
            id=uuid.uuid4(),
            user_id=user_id,
            family_id=family_id,
            client_id=client.id,
            name=label,
            scope=scope,
            redirect_host=host,
        )
        session.add(grant)
    else:
        grant.scope, grant.name, grant.redirect_host = scope, label, host
    await session.flush()
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.mcp_grant_create,
        family_id=family_id,
        resource=str(grant.id),
        reason="oauth",
    )
    code = secrets.token_urlsafe(32)
    code_payload: dict[str, str] = {
        "grant": str(grant.id),
        "client_pk": str(pending.client_pk),
        "redirect_uri": pending.redirect_uri,
        "challenge": pending.challenge,
    }
    if tno_bundle is not None:
        try:
            code_payload["wrapped_dk"] = b64u_encode(
                wrap_dk_for_mcp_code(
                    code,
                    family_id=family_id,
                    dk_standard=tno_bundle.dk_standard,
                    priv_vault_seed=tno_bundle.priv_vault_seed,
                )
            )
        finally:
            tno_bundle.zeroize()
    record = json.dumps(code_payload)
    store = _require_store(redis)
    await _store(lambda: store.set(_CODE + _digest(code), record, ex=CODE_TTL_S))
    await session.commit()
    query = {"code": code}
    if pending.state is not None:
        query["state"] = pending.state
    return with_query(pending.redirect_uri, query)


def _form(form: Mapping[str, list[str]], name: str) -> str | None:
    try:
        return _single(form, name)
    except ValueError:
        raise OAuthError("invalid_request", "a parameter was repeated") from None


def _token_response(access: str, refresh: str, scopes: frozenset[str]) -> dict[str, Any]:
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": int(tokens.ACCESS_TTL.total_seconds()),
        "refresh_token": refresh,
        "scope": tokens.oauth_scope(scopes),
    }


async def _usable(session: AsyncSession, grant: McpGrant) -> frozenset[str]:
    if grant.revoked_at is not None:
        raise OAuthError("invalid_grant", "the grant is no longer valid")
    try:
        _, scopes = await tokens.grant_scopes(session, grant)
    except tokens.GrantUnusable:
        raise OAuthError("invalid_grant", "the grant is no longer valid") from None
    return scopes


async def exchange_code(
    session: AsyncSession, redis: Any, form: Mapping[str, list[str]], *, now: datetime
) -> dict[str, Any]:
    code, verifier = _form(form, "code"), _form(form, "code_verifier")
    client_id, redirect_uri = _form(form, "client_id"), _form(form, "redirect_uri")
    resource = _form(form, "resource")
    if not code or not client_id or not verifier:
        raise OAuthError("invalid_request", "code, code_verifier and client_id are required")
    store = _require_store(redis)
    raw = await _store(lambda: store.getdel(_CODE + _digest(code)))
    try:
        text = raw.decode() if isinstance(raw, bytes) else raw
        record = json.loads(text) if isinstance(text, str) else None
        if not isinstance(record, dict):
            raise ValueError
        grant_id, client_pk = uuid.UUID(record["grant"]), uuid.UUID(record["client_pk"])
    except (KeyError, TypeError, ValueError):
        # No code by that value (unknown, expired out of the store or already spent): nothing
        # matched. A code that matched but fails a later check keeps invalid_grant.
        raise OAuthError(
            "invalid_grant", "the code is invalid, expired or already used", failed_lookup=True
        ) from None
    if resource is not None and not _resource_matches(resource):
        raise OAuthError("invalid_target", "resource must be this server's MCP endpoint")
    client = await session.get(McpClient, client_pk)
    if (
        client is None
        or client.client_id != client_id
        or (redirect_uri is not None and redirect_uri != record.get("redirect_uri"))
        or not _VERIFIER_RE.fullmatch(verifier)
        or not _pkce_matches(verifier, str(record.get("challenge")))
    ):
        raise OAuthError("invalid_grant", "the code is invalid, expired or already used")
    grant = (
        await session.execute(
            select(McpGrant)
            .where(McpGrant.id == grant_id, McpGrant.client_id == client.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if grant is None:
        raise OAuthError("invalid_grant", "the grant is no longer valid")
    scopes = await _usable(session, grant)
    dk_std: bytearray | None = None
    pv_seed: bytearray | None = None
    if isinstance(record.get("wrapped_dk"), str) and record["wrapped_dk"]:
        from app.security.capability_wrap import unwrap_dk_for_mcp_code
        from app.security.opaque import b64u_decode

        try:
            dk_std, pv_seed = unwrap_dk_for_mcp_code(
                code, family_id=grant.family_id, wrapped=b64u_decode(record["wrapped_dk"])
            )
        except Exception:
            raise OAuthError(
                "invalid_grant", "the code is invalid, expired or already used"
            ) from None
    try:
        access, _, refresh_raw = await tokens.issue_pair(
            session,
            grant,
            chain_id=uuid.uuid4(),
            now=now,
            dk_standard=dk_std,
            priv_vault_seed=pv_seed,
        )
    finally:
        if dk_std is not None:
            dk_std[:] = b"\x00" * len(dk_std)
        if pv_seed is not None:
            pv_seed[:] = b"\x00" * len(pv_seed)
    return _token_response(access, refresh_raw, scopes)


async def _locked_token(
    session: AsyncSession, presented: str
) -> tuple[McpToken | None, McpGrant | None]:
    """The token a raw value names and its grant, both locked in the order every revocation
    takes them (grant, then token: ``revoke_grant``, ``revoke_all_grants_locked``, the reset
    path), so a rotation racing a revocation waits instead of deadlocking."""
    grant_id = await session.scalar(
        select(McpToken.grant_id).where(McpToken.token_hash == hash_token(presented))
    )
    if grant_id is None:
        return None, None
    grant = (
        await session.execute(
            select(McpGrant)
            .where(McpGrant.id == grant_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    row = (
        await session.execute(
            select(McpToken)
            .where(McpToken.token_hash == hash_token(presented), McpToken.grant_id == grant_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    return row, grant


async def refresh(
    session: AsyncSession, form: Mapping[str, list[str]], *, now: datetime
) -> dict[str, Any]:
    presented, client_id = _form(form, "refresh_token"), _form(form, "client_id")
    resource = _form(form, "resource")
    if not presented or not client_id:
        raise OAuthError("invalid_request", "refresh_token and client_id are required")
    if resource is not None and not _resource_matches(resource):
        raise OAuthError("invalid_target", "resource must be this server's MCP endpoint")
    message = "the refresh token is invalid, expired or revoked"
    # Malformed or matching no row: the only refusal that spends, and may be answered
    # by, the global budget. Every later refusal matched a row and stays invalid_grant.
    unknown = OAuthError("invalid_grant", message, failed_lookup=True)
    invalid = OAuthError("invalid_grant", message)
    if not presented.startswith(tokens.REFRESH_PREFIX) or len(presented) > 200:
        raise unknown
    row, grant = await _locked_token(session, presented)
    if row is None or grant is None:
        raise unknown
    if row.kind != "refresh":
        raise invalid
    if grant.revoked_at is not None or grant.client_id is None:
        raise invalid
    if row.used_at is not None or row.revoked_at is not None:
        # A spent refresh token came back: one of the two holders is not the client. End the
        # grant for both (OAuth 2.1 §4.3.1); the caller commits before answering. The row is
        # the account's, so it names the account it protects.
        await tokens.revoke_grant(
            session,
            grant,
            principal=Principal.user(str(grant.user_id)),
            now=now,
            action=AuditAction.mcp_refresh_reuse,
        )
        raise invalid
    client = await session.get(McpClient, grant.client_id)
    if client is None or client.client_id != client_id:
        raise invalid
    if tokens._aware(row.expires_at) <= now:
        raise invalid
    scopes = await _usable(session, grant)
    dk_std: bytearray | None = None
    pv_seed: bytearray | None = None
    if row.wrapped_dk_standard is not None:
        from app.security.capability_wrap import unwrap_dk_for_mcp

        try:
            dk_std, pv_seed = unwrap_dk_for_mcp(
                presented, family_id=grant.family_id, wrapped=row.wrapped_dk_standard
            )
        except Exception:
            raise invalid from None
    # A chain holds one live access token at a time: the rotation ends its earlier
    # ones under the grant lock taken above, so refreshing cannot pile up live tokens. The
    # grant's other chains keep theirs.
    await tokens.end_access_tokens(session, grant, chain_id=row.chain_id, now=now)
    try:
        access, replacement, refresh_raw = await tokens.issue_pair(
            session,
            grant,
            # A token issued before chains were stored has none; its replacement starts one.
            chain_id=row.chain_id or uuid.uuid4(),
            now=now,
            dk_standard=dk_std,
            priv_vault_seed=pv_seed,
        )
    finally:
        if dk_std is not None:
            dk_std[:] = b"\x00" * len(dk_std)
        if pv_seed is not None:
            pv_seed[:] = b"\x00" * len(pv_seed)
    row.used_at, row.revoked_at, row.replaced_by = now, now, replacement.id
    row.wrapped_dk_standard = None
    await session.flush()
    return _token_response(access, refresh_raw, scopes)


async def revoke(session: AsyncSession, form: Mapping[str, list[str]], *, now: datetime) -> bool:
    """RFC 7009: always answers 200. A refresh token ends its whole grant; an access token ends
    itself. Only the client the token was issued to can revoke it; anything else is a no-op.
    Returns False only when the presented token is malformed or matches no row (a failed
    lookup, which the route charges to the global budget); a token that
    matched but is not this client's, or not an OAuth token, is a quiet no-op that returns
    True."""
    presented, client_id = _form(form, "token"), _form(form, "client_id")
    if not presented or not client_id or len(presented) > 200:
        return False
    if not presented.startswith((tokens.ACCESS_PREFIX, tokens.REFRESH_PREFIX)):
        return False
    row, grant = await _locked_token(session, presented)
    if row is None or grant is None:
        return False
    if row.kind not in ("access", "refresh"):
        return True
    client = None if grant.client_id is None else await session.get(McpClient, grant.client_id)
    if client is None or client.client_id != client_id:
        return True
    principal = Principal.user(str(grant.user_id))
    if row.kind == "refresh":
        if grant.revoked_at is None:
            await tokens.revoke_grant(session, grant, principal=principal, now=now)
        return True
    if row.revoked_at is None:
        row.revoked_at = now
        row.wrapped_dk_standard = None
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.mcp_token_revoke,
            family_id=grant.family_id,
            resource=str(row.id),
        )
    return True
