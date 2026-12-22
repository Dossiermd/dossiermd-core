"""Connector and OAuth tokens for the patient MCP endpoint, and the resolver it calls.


- Three prefixes, one table: ``dmc_`` (a connector token the patient minted), ``dma_`` (an OAuth
  access token, 60 minutes) and ``dmr_`` (an OAuth refresh token, 30 days, rotating). Each is
  stored as its SHA-256 digest (``api_key.hash_token``); the raw value is returned once.
- ``resolve`` accepts ``dmc_`` and ``dma_`` only. A PAT (``dmk_``) or a refresh token never
  authenticates a call here, and these tokens never authenticate ``/api/v1`` or a session route.
- The PAT rule: every account-security event that revokes PATs ends every grant and token
  of the login too (``revoke_all_grants_locked``, called by ``api_key.revoke_all_for_user``);
  sign-out-everywhere does not. Nothing here reads ``User.token_version``.
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import AuditDetails, record_audit
from app.models.audit import AuditAction
from app.models.family import Membership
from app.models.mcp_connector import McpGrant, McpToken
from app.models.user import User
from app.security.principal import Principal
from app.services.api_key import hash_token
from app.services.email import web_base_url
from app.services.feature_flags import (
    PolicyAction,
    PolicyActor,
    feature_may_be_enabled,
    require_target_policy,
)
from app.services.integration_authority import family_actor_allowed
from app.services.secops import SignalKind, emit

CONNECTOR_PREFIX = "dmc_"
ACCESS_PREFIX = "dma_"  # noqa: S105 - a public token prefix label, not a secret
REFRESH_PREFIX = "dmr_"  # noqa: S105 - a public token prefix label, not a secret
_KIND_BY_PREFIX = {CONNECTOR_PREFIX: "connector", ACCESS_PREFIX: "access"}

ACCESS_TTL = timedelta(seconds=3600)
REFRESH_TTL = timedelta(days=30)
CONNECTOR_LIFETIMES = {"30d": 30, "90d": 90, "365d": 365}
# ``last_used_at`` is written at most this often per grant, so a busy assistant does not write
# the grant row on every call.
LAST_USED_EVERY = timedelta(minutes=5)
# Live connections one login may hold (connector tokens plus hosted assistants).
MAX_LIVE_GRANTS = 25

FLAG = "mcp_connector"
MCP_PATH = "/api/v1/mcp"
ISSUER_PATH = "/api/v1/oauth"
SCOPES_SUPPORTED = ("mcp:read", "mcp:write")


def _aware(value: datetime) -> datetime:
    # SQLite (tests) drops tzinfo; PostgreSQL keeps it.
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def public_origin() -> str:
    """The origin every outward link is built from (``DM_WEB_BASE_URL``); the edge serves the
    API under ``/api`` on the same origin."""
    return web_base_url()


def mcp_resource_url() -> str:
    """The patient MCP endpoint: the URL to paste into an assistant, and the OAuth resource."""
    return public_origin() + MCP_PATH


def issuer_url() -> str:
    return public_origin() + ISSUER_PATH


def resource_metadata_url() -> str:
    """RFC 9728 path-insertion form of the protected resource metadata URL."""
    return public_origin() + "/.well-known/oauth-protected-resource" + MCP_PATH


def www_authenticate() -> str:
    """The ``WWW-Authenticate`` value of every 401 from the patient MCP endpoint."""
    return f'Bearer resource_metadata="{resource_metadata_url()}"'


class InvalidToken(HTTPException):
    """The one 401 ``invalid_token``. ``matched`` is False when the bearer is malformed or
    matches no token row (the guessing case, the only one that spends the endpoint's global
    budget); a matched token that is expired, revoked or on a dead grant keeps its
    401 with ``WWW-Authenticate`` whatever that budget says, so a client learns to refresh."""

    def __init__(self, *, matched: bool) -> None:
        super().__init__(
            401,
            {"code": "invalid_token", "message": "invalid, expired or revoked token"},
            headers={"WWW-Authenticate": www_authenticate()},
        )
        self.matched = matched


def invalid_token(*, matched: bool = True) -> InvalidToken:
    return InvalidToken(matched=matched)


async def mcp_connector_available(session: AsyncSession) -> bool:
    """False when the flag's registered default is off and no ``feature_flags`` row enables it
    anywhere: discovery and the OAuth endpoints then answer 404. Per-family enforcement still
    runs at consent and on every call."""
    return await feature_may_be_enabled(session, FLAG)


def oauth_scope(scopes: frozenset[str]) -> str:
    return "mcp:read mcp:write" if "write" in scopes else "mcp:read"


GRANT_NAME_MAX = 120  # McpGrant.name, and the source_app it becomes on an assistant's entries


def consent_label(client_name: str, host: str) -> str:
    """A hosted connection's name, frozen at consent: the client's declared name
    with the redirect host the patient approved, e.g. "Claude (claude.ai)". The name is cut to
    fit; the host is always kept whole, since the name is self-declared and the host is what
    identifies the client (a host too long to fit leaves only the host)."""
    room = GRANT_NAME_MAX - len(host) - 3
    if room < 1:
        return host[:GRANT_NAME_MAX]
    return f"{client_name[:room]} ({host})"


def _new(prefix: str) -> tuple[str, str, str]:
    raw = prefix + secrets.token_urlsafe(32)
    return raw, hash_token(raw), raw[-4:]


def add_token(
    session: AsyncSession,
    grant: McpGrant,
    *,
    kind: str,
    expires_at: datetime,
    chain_id: uuid.UUID | None = None,
) -> tuple[McpToken, str]:
    prefix = {"connector": CONNECTOR_PREFIX, "access": ACCESS_PREFIX, "refresh": REFRESH_PREFIX}
    raw, digest, last_four = _new(prefix[kind])
    row = McpToken(
        id=uuid.uuid4(),
        grant_id=grant.id,
        family_id=grant.family_id,
        kind=kind,
        token_hash=digest,
        last_four=last_four,
        expires_at=expires_at,
        chain_id=chain_id,
    )
    session.add(row)
    return row, raw


async def live_connector_expiry(
    session: AsyncSession, grant_id: uuid.UUID, now: datetime
) -> datetime | None:
    """When a connector grant's one unrevoked ``dmc_`` expires, or None once it has ended. A
    connector grant whose token has ended has nothing left to show or revoke: Settings hides it
    and it holds no slot (``count_live_grants``)."""
    expires_at = await session.scalar(
        select(McpToken.expires_at).where(
            McpToken.grant_id == grant_id,
            McpToken.kind == "connector",
            McpToken.revoked_at.is_(None),
        )
    )
    if expires_at is None or _aware(expires_at) <= now:
        return None
    return expires_at


async def count_live_grants(session: AsyncSession, user_id: uuid.UUID) -> int:
    """Grants the login can still use or remove: not revoked, not outlived by a departure
    (``grant_outlived_membership``, the rule the resolver and the overview use) and, for a
    connector grant, still holding an unexpired token (``live_connector_expiry``, the rule the
    overview hides by). A dead grant is hidden, so it must not hold a slot the login cannot
    free."""
    now = datetime.now(UTC)
    live = (
        await session.execute(
            select(McpGrant).where(McpGrant.user_id == user_id, McpGrant.revoked_at.is_(None))
        )
    ).scalars()
    count = 0
    for grant in list(live):
        if await grant_outlived_membership(session, grant):
            continue
        if grant.client_id is None and await live_connector_expiry(session, grant.id, now) is None:
            continue
        count += 1
    return count


async def require_grant_capacity(session: AsyncSession, user_id: uuid.UUID) -> None:
    if await count_live_grants(session, user_id) >= MAX_LIVE_GRANTS:
        raise HTTPException(
            409,
            {
                "code": "mcp_grant_limit",
                "message": f"You already have {MAX_LIVE_GRANTS} AI assistant connections. "
                "Remove one before adding another.",
            },
        )


async def mint_connector(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    name: str,
    scope: str,
    expires_in: str,
    principal: Principal,
    now: datetime,
) -> tuple[McpGrant, McpToken, str]:
    """A connector grant and its one token. The caller has checked the policy, the role
    ceiling and the sharing proof, and holds the credential lock."""
    await require_grant_capacity(session, user_id)
    grant = McpGrant(
        id=uuid.uuid4(),
        user_id=user_id,
        family_id=family_id,
        client_id=None,
        name=name.strip()[:120] or "AI assistant",
        scope=scope,
    )
    session.add(grant)
    await session.flush()
    expires_at = now + timedelta(days=CONNECTOR_LIFETIMES[expires_in])
    token, raw = add_token(session, grant, kind="connector", expires_at=expires_at)
    from app.config import get_settings
    from app.models.family_key import FamilyKey
    from app.security.boundary import CUSTODY_TNO_V3
    from app.security.capability_wrap import wrap_dk_for_mcp
    from app.security.grant_context import peek_vault_bundle_for_family, vault_locked_exception

    custody = await session.scalar(
        select(FamilyKey.custody_mode).where(FamilyKey.family_id == family_id)
    )
    if custody == CUSTODY_TNO_V3:
        bundle = peek_vault_bundle_for_family(family_id)
        if bundle is None:
            if get_settings().tno_mode == "enforce":
                raise vault_locked_exception()
        else:
            try:
                token.wrapped_dk_standard = wrap_dk_for_mcp(
                    raw,
                    family_id=family_id,
                    dk_standard=bundle.dk_standard,
                    priv_vault_seed=bundle.priv_vault_seed,
                )
            finally:
                bundle.zeroize()
    await session.flush()
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.mcp_grant_create,
        family_id=family_id,
        resource=str(grant.id),
        reason="connector",
    )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.mcp_token_create,
        family_id=family_id,
        resource=str(token.id),
        reason="connector",
        details=AuditDetails(related_ids=(grant.id,)),
    )
    return grant, token, raw


async def issue_pair(
    session: AsyncSession,
    grant: McpGrant,
    *,
    chain_id: uuid.UUID | None,
    now: datetime,
    dk_standard: bytes | bytearray | None = None,
    priv_vault_seed: bytes | bytearray | None = None,
) -> tuple[str, McpToken, str]:
    """A fresh access + refresh pair on one chain of an OAuth grant: ``(access_raw, refresh_row,
    refresh_raw)``. Rotation is not audited row by row; reuse is (``mcp_refresh_reuse``)."""
    from app.security.capability_wrap import wrap_dk_for_mcp

    access_row, access_raw = add_token(
        session, grant, kind="access", expires_at=now + ACCESS_TTL, chain_id=chain_id
    )
    refresh, refresh_raw = add_token(
        session, grant, kind="refresh", expires_at=now + REFRESH_TTL, chain_id=chain_id
    )
    if dk_standard is not None:
        access_row.wrapped_dk_standard = wrap_dk_for_mcp(
            access_raw,
            family_id=grant.family_id,
            dk_standard=dk_standard,
            priv_vault_seed=priv_vault_seed,
        )
        refresh.wrapped_dk_standard = wrap_dk_for_mcp(
            refresh_raw,
            family_id=grant.family_id,
            dk_standard=dk_standard,
            priv_vault_seed=priv_vault_seed,
        )
    await session.flush()
    return access_raw, refresh, refresh_raw


async def end_access_tokens(
    session: AsyncSession, grant: McpGrant, *, chain_id: uuid.UUID | None, now: datetime
) -> None:
    """End every live access token of one chain: a refresh rotation's step, so a chain holds at
    most one live access token and the grant's other chains (another account of the same
    assistant) keep theirs. The caller holds the grant row lock."""
    await session.execute(
        update(McpToken)
        .where(
            McpToken.grant_id == grant.id,
            McpToken.chain_id == chain_id,
            McpToken.kind == "access",
            McpToken.revoked_at.is_(None),
        )
        .values(revoked_at=now, wrapped_dk_standard=None)
        .execution_options(synchronize_session=False)
    )


async def _end_tokens(session: AsyncSession, grant_ids: list[uuid.UUID], now: datetime) -> None:
    if grant_ids:
        await session.execute(
            update(McpToken)
            .where(McpToken.grant_id.in_(grant_ids), McpToken.revoked_at.is_(None))
            .values(revoked_at=now, wrapped_dk_standard=None)
            .execution_options(synchronize_session=False)
        )


async def revoke_grant(
    session: AsyncSession,
    grant: McpGrant,
    *,
    principal: Principal,
    now: datetime,
    action: AuditAction = AuditAction.mcp_grant_revoke,
) -> None:
    """End one grant and every token it issued, in one audited step."""
    grant.revoked_at = now
    await session.flush()
    await _end_tokens(session, [grant.id], now)
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=action,
        family_id=grant.family_id,
        resource=str(grant.id),
        reason="refresh_reuse" if action == AuditAction.mcp_refresh_reuse else None,
    )


async def revoke_all_grants_locked(
    session: AsyncSession, user_id: uuid.UUID, *, principal: Principal, now: datetime
) -> int:
    """The PAT rule's MCP half: every live grant of the login and every token under any of its
    grants. The caller holds the login's credential lock (``api_key.revoke_all_for_user``).
    Lock order matches ``password_reset.consume_reset_reference_locked``: grants, then tokens.
    Returns the number of grants ended; one count row is audited when any were."""
    live = list(
        (
            await session.execute(
                select(McpGrant)
                .where(McpGrant.user_id == user_id, McpGrant.revoked_at.is_(None))
                .order_by(McpGrant.id)
                .with_for_update()
            )
        ).scalars()
    )
    for grant in live:
        grant.revoked_at = now
    await session.flush()
    every = select(McpGrant.id).where(McpGrant.user_id == user_id)
    await session.execute(
        update(McpToken)
        .where(McpToken.grant_id.in_(every), McpToken.revoked_at.is_(None))
        .values(revoked_at=now, wrapped_dk_standard=None)
        .execution_options(synchronize_session=False)
    )
    if live:
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.mcp_grant_revoke,
            resource=None,
            details=AuditDetails(count=len(live)),
        )
    return len(live)


@dataclass(frozen=True)
class ResolvedPatient:
    """An authenticated patient MCP request: the token, its grant, the login, the ONE family
    the grant is bound to, and the effective scopes (``{"read"}`` or ``{"read", "write"}``)."""

    token_id: uuid.UUID
    grant: McpGrant
    user: User
    family_id: uuid.UUID
    scopes: frozenset[str]


class GrantUnusable(Exception):
    """The grant's login, membership or policy no longer allows it (``grant_scopes``)."""


async def grant_outlived_membership(session: AsyncSession, grant: McpGrant) -> bool:
    """True when the login has no membership of the grant's family, or only one newer than the
    grant. Leaving deletes the membership row and a rejoin makes a new one, so a grant made
    before a departure never comes back to life (an invite back to the same account)."""
    joined = await session.scalar(
        select(Membership.created_at).where(
            Membership.user_id == grant.user_id, Membership.family_id == grant.family_id
        )
    )
    return joined is None or _aware(joined) > _aware(grant.created_at)


async def grant_scopes(
    session: AsyncSession, grant: McpGrant, *, keep_policy_refusal: bool = False
) -> tuple[User, frozenset[str]]:
    """Current authority behind a live grant: an active non-demo login that is still a member
    of the grant's family since before the grant was made, ``public_api`` and ``mcp_connector``
    allowed for it, and write only
    while the grant has it and the login can write there. ``GrantUnusable`` names nothing;
    ``keep_policy_refusal`` lets a policy refusal keep its 404 (the resolver's case)."""
    user = await session.get(User, grant.user_id, populate_existing=True)
    if user is None or not user.is_active or user.is_demo:
        raise GrantUnusable
    if not await family_actor_allowed(
        session, user_id=user.id, family_id=grant.family_id, write=False
    ):
        raise GrantUnusable
    if await grant_outlived_membership(session, grant):
        raise GrantUnusable
    actor = PolicyActor(user.id)
    try:
        for feature in ("public_api", FLAG):
            await require_target_policy(
                session, actor, grant.family_id, feature, PolicyAction("use", "token")
            )
    except HTTPException:
        if keep_policy_refusal:
            raise
        raise GrantUnusable from None
    write = grant.scope == "write" and await family_actor_allowed(
        session, user_id=user.id, family_id=grant.family_id, write=True
    )
    return user, frozenset({"read", "write"} if write else {"read"})


async def resolve(session: AsyncSession, raw: str, *, now: datetime) -> ResolvedPatient:
    """The live credential behind a patient MCP request, or the one 401 ``invalid_token`` with
    ``WWW-Authenticate: Bearer resource_metadata="…"``. A family whose policy turns the
    connector or the public API off answers the policy's 404, as ``/api/v1`` does."""
    kind = _KIND_BY_PREFIX.get(raw[:4]) if isinstance(raw, str) else None
    if kind is None or len(raw) > 200:
        raise invalid_token(matched=False)
    token = (
        await session.execute(
            select(McpToken)
            .where(McpToken.token_hash == hash_token(raw))
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if token is None:
        emit(SignalKind.PAT_INVALID, token_ref=raw[:16])
        raise invalid_token(matched=False)
    if token.kind != kind or token.revoked_at is not None or _aware(token.expires_at) <= now:
        raise invalid_token()
    grant = await session.get(McpGrant, token.grant_id, populate_existing=True)
    if (
        grant is None
        or grant.revoked_at is not None
        or grant.family_id != token.family_id
        or (grant.client_id is None) != (kind == "connector")
    ):
        raise invalid_token()
    try:
        user, scopes = await grant_scopes(session, grant, keep_policy_refusal=True)
    except GrantUnusable:
        raise invalid_token() from None
    if grant.last_used_at is None or now - _aware(grant.last_used_at) >= LAST_USED_EVERY:
        grant.last_used_at = now
        await session.flush()
    if token.wrapped_dk_standard is not None:
        from app.models.family_key import FamilyKey
        from app.security.capability_wrap import unwrap_dk_for_mcp
        from app.security.grant_context import install_request_vault_bundle
        from app.security.vault_grant import VaultKeyBundle

        try:
            dk_std, pv_seed = unwrap_dk_for_mcp(
                raw, family_id=grant.family_id, wrapped=token.wrapped_dk_standard
            )
        except Exception:
            raise invalid_token() from None
        key_epoch = await session.scalar(
            select(FamilyKey.key_epoch).where(FamilyKey.family_id == grant.family_id)
        )
        install_request_vault_bundle(
            VaultKeyBundle(
                family_id=grant.family_id,
                key_epoch=key_epoch or 1,
                dk_standard=dk_std,
                dk_private=None,
                priv_vault_seed=pv_seed,
                priv_vault_private_seed=None,
            )
        )
    return ResolvedPatient(token.id, grant, user, grant.family_id, scopes)
