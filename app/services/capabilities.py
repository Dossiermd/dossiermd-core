"""Typed, hash-only capability handles for mailed links.

A mailed bearer token travels in the URL fragment, never to a server-visible URL. The
browser exchanges it once (``POST /capabilities/open``) for a random 32-byte handle, sent
only in the ``X-Capability-Handle`` header on later POST actions.

Exchange is NOT consumption. ``open_capability`` validates the original authority without
changing it and stores a frozen :class:`CapabilityReference` — SQL ids, stored hashes and
validated claims only, never the raw token, a password, a request or a JWT — under
``capability:v1:handle:<sha256(handle)>`` with ``SET NX PX``. The TTL is
``min(10 minutes, original expiry - now)`` and is never refreshed. Every action resolves the
reference and then rechecks the stored row's CURRENT hash/expiry/revocation/role/privacy/
erasure state through the domain's by-reference resolver; deleting a handle is never how an
authority is consumed, and two handles for one token share the domain's single final
consumption. No key is written for a random raw token or a random missing handle.

Handles are transient authorization: they never enter a family backup, readable export or
portable archive, and a restored instance cannot revive one.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import secrets
import uuid
from collections.abc import Awaitable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, get_args

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.extensions import capability_opener
from app.models.user import User
from app.schemas import CapabilityOpenOut, CapabilityPurpose
from app.security.locks import FamilyAccessChanged, FamilyBusy
from app.services import ratelimit as admission
from app.services.cost_admission import work_busy
from app.services.ratelimit import (
    AuthDecision,
    auth_store_transaction,
    client_identity,
    require_auth_admission,
)
from app.services.share_link import hash_token

if TYPE_CHECKING:
    from app.services.password_reset_hold import HeldReset

HANDLE_TTL_MS = 600_000
HANDLE_BYTES = 32
_HANDLE_PREFIX = "capability:v1:handle:"
_HANDLE_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}

ReferenceKind = Literal[
    "invite_offer",
    "invite_proof",
    "verify_email",
    "reset",
    "signin",
    "intake",
    "report",
    "document",
    "support",
    "gift",
    "sender_confirmation",
]
_KIND_PURPOSE: dict[str, str] = {
    "invite_offer": "invite",
    "invite_proof": "invite",
    "verify_email": "verify_email",
    "reset": "reset",
    "signin": "signin",
    "intake": "intake",
    "report": "report",
    "document": "document",
    "support": "support",
    "gift": "gift",
    "sender_confirmation": "sender_confirmation",
}


@dataclass(frozen=True)
class CapabilityReference:
    """The only state a handle carries. ``authority_hash`` is the STORED hash of the original
    authority (SHA-256 for SQL capabilities and reset links, the keyed mail-token hash for
    sign-in), compared
    against the row's current value on every use. ``expires_at_ms`` is the original
    authority's expiry (None where it has none, such as a guest support thread)."""

    purpose: CapabilityPurpose
    kind: ReferenceKind
    record_id: str
    authority_hash: str
    expires_at_ms: int | None
    # signin: the account HMAC and credential epoch the record was issued under.
    account_key: str | None = None
    credential_epoch: str | None = None
    # invite_proof: the bound challenge, its link hash and mode (create|existing).
    challenge_id: str | None = None
    proof_hash: str | None = None
    mode: str | None = None


@dataclass(frozen=True)
class OfferReference:
    """An opened invitation offer as the starters/acceptance consume it: never a raw token."""

    token_hash: str
    invitation_id: uuid.UUID


def _now() -> datetime:
    return datetime.now(UTC)


def _ms(value: datetime) -> int:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return int(value.timestamp() * 1000)


def capability_unavailable() -> HTTPException:
    """Unknown, expired, revoked, wrong-purpose, consumed or removed authority — one shape."""
    return HTTPException(
        status.HTTP_404_NOT_FOUND, {"code": "capability_unavailable"}, headers=_NO_STORE
    )


def reset_prepare_transport() -> HTTPException:
    """Prepare mode has no hash-indexed reset row for a handle to name: the mailed
    reset link keeps its existing transport. The answer is identical for every token."""
    return HTTPException(
        status.HTTP_409_CONFLICT, {"code": "reset_prepare_transport"}, headers=_NO_STORE
    )


def capability_store_unavailable() -> HTTPException:
    """The handle or admission store failed: retry in five seconds (same code as sign-in)."""
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        {
            "code": "security_store_unavailable",
            "message": "Link checks are temporarily unavailable. Try again in 5 seconds.",
        },
        headers={"Retry-After": "5"},
    )


@contextmanager
def link_store() -> Iterator[None]:
    """The shared admission/handle stores raise the sign-in wording on loss; a capability
    route reports the same code and Retry-After as link checks."""
    try:
        yield
    except HTTPException as exc:
        detail = exc.detail
        if (
            exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
            and isinstance(detail, dict)
            and detail.get("code") == "security_store_unavailable"
        ):
            raise capability_store_unavailable() from None
        raise


def _handle_key(handle: str | None) -> str | None:
    """The canonical 43-character base64url encoding of 32 bytes, else None (no key)."""
    if handle is None or not _HANDLE_RE.fullmatch(handle):
        return None
    try:
        raw = base64.urlsafe_b64decode(handle + "=")
    except (binascii.Error, ValueError):
        return None
    if len(raw) != HANDLE_BYTES or base64.urlsafe_b64encode(raw).rstrip(b"=").decode() != handle:
        return None
    return _HANDLE_PREFIX + hashlib.sha256(handle.encode("ascii")).hexdigest()


async def capacity_as_retry[T](admission_step: Awaitable[T]) -> T:
    """Only the explicit capacity refusal (503 ``resource_busy``) becomes the retry
    envelope (429, Retry-After 1); a failed store stays 503 (Retry-After 5)."""
    try:
        return await admission_step
    except HTTPException as exc:
        detail = exc.detail
        if (
            exc.status_code == 503
            and isinstance(detail, dict)
            and detail.get("code") == "resource_busy"
        ):
            require_auth_admission(AuthDecision(None, 1))
        raise


async def admit_capability_request(redis: Any) -> None:
    """The fixed global gate before any handle or model read."""
    with link_store():
        await capacity_as_retry(admission._admit_global(redis))


def _encode(reference: CapabilityReference, deadline_ms: int) -> str:
    return json.dumps(
        {"v": 1, "deadline_ms": deadline_ms, **asdict(reference)}, separators=(",", ":")
    )


def _decode(raw: object) -> tuple[CapabilityReference, int]:
    """A malformed stored value is a store fault (503), never an authority."""
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        if not isinstance(raw, str):
            raise ValueError
        value = json.loads(raw)
        names = {f.name for f in fields(CapabilityReference)}
        if (
            not isinstance(value, dict)
            or set(value) != names | {"v", "deadline_ms"}
            or value["v"] != 1
            or type(value["deadline_ms"]) is not int
            or value["purpose"] not in get_args(CapabilityPurpose)
            or _KIND_PURPOSE.get(value["kind"]) != value["purpose"]
            or not isinstance(value["record_id"], str)
            or not isinstance(value["authority_hash"], str)
            or (value["expires_at_ms"] is not None and type(value["expires_at_ms"]) is not int)
            or any(
                value[name] is not None and not isinstance(value[name], str)
                for name in (
                    "account_key",
                    "credential_epoch",
                    "challenge_id",
                    "proof_hash",
                    "mode",
                )
            )
        ):
            raise ValueError
    except (ValueError, TypeError, KeyError, UnicodeDecodeError):
        raise capability_store_unavailable() from None
    deadline = value.pop("deadline_ms")
    value.pop("v")
    return CapabilityReference(**value), deadline


async def _store_handle(redis: Any, reference: CapabilityReference, ttl_ms: int) -> str:
    if redis is None:
        raise capability_store_unavailable()
    handle = base64.urlsafe_b64encode(secrets.token_bytes(HANDLE_BYTES)).rstrip(b"=").decode()
    key = _handle_key(handle)
    assert key is not None  # noqa: S101 — our own canonical encoding
    deadline_ms = _ms(_now()) + ttl_ms
    with link_store():
        async with auth_store_transaction():
            try:
                stored = await redis.set(key, _encode(reference, deadline_ms), nx=True, px=ttl_ms)
            except HTTPException:
                raise
            except Exception:
                raise capability_store_unavailable() from None
    if stored is not True:
        # A lost write reply or a refused NX write returns no handle; an orphan expires.
        raise capability_store_unavailable()
    return handle


async def resolve_capability(
    redis: Any, *, handle: str | None, purpose: CapabilityPurpose
) -> CapabilityReference:
    """The reference a live handle names, or 404 ``capability_unavailable``. Callers spend
    global admission first. Never extends the handle's TTL; never touches SQL."""
    key = _handle_key(handle)
    if key is None:
        raise capability_unavailable()
    if redis is None:
        raise capability_store_unavailable()
    with link_store():
        async with auth_store_transaction():
            try:
                raw = await redis.get(key)
            except HTTPException:
                raise
            except Exception:
                raise capability_store_unavailable() from None
    if raw is None:
        raise capability_unavailable()
    reference, deadline_ms = _decode(raw)
    if reference.purpose != purpose or deadline_ms <= _ms(_now()):
        raise capability_unavailable()
    return reference


async def confirm_reset_capability(
    session: AsyncSession, redis: Any, request: Request, *, handle: str | None, new_password: str
) -> HeldReset | None:
    """``/capabilities/reset/confirm``: the one global spend per HTTP action (global
    capacity → 429/Retry-After 1, store loss → the link-checks 503) before the handle store,
    then the row by id AND its stored hash, then the shared ``confirm_reset_reference`` —
    the same locked, single-use transaction as the direct link. Stale authority is the
    uniform 404; no session, token or cookie is issued. A held reset comes back for the 202."""
    from app.services import password_reset

    with link_store():
        await capacity_as_retry(password_reset.admit_reset_request(redis, request))
    reference = await resolve_capability(redis, handle=handle, purpose="reset")
    current = await password_reset.resolve_reset_reference(
        session, reference_id=uuid.UUID(reference.record_id)
    )
    if current is None or current.token_hash != reference.authority_hash:
        raise capability_unavailable()
    await session.rollback()  # the shared confirmation starts from a clean session
    try:
        with link_store():
            return await password_reset.confirm_reset_reference(
                session, redis, request, reference=current, new_password=new_password
            )
    except HTTPException as exc:
        if exc.status_code == status.HTTP_400_BAD_REQUEST and exc.detail == (
            password_reset.reset_invalid().detail
        ):
            raise capability_unavailable() from None
        raise


def offer_reference(reference: CapabilityReference) -> OfferReference:
    return OfferReference(reference.authority_hash, uuid.UUID(reference.record_id))


# --- per-purpose nonconsuming resolution of an ORIGINAL token ---------------------------


def _ref(
    purpose: CapabilityPurpose,
    kind: ReferenceKind,
    record_id: object,
    authority_hash: str,
    expires_at: datetime | None,
    **extra: str | None,
) -> CapabilityReference:
    return CapabilityReference(
        purpose,
        kind,
        str(record_id),
        authority_hash,
        _ms(expires_at) if expires_at is not None else None,
        **extra,
    )


async def _open_report(session: AsyncSession, token: str) -> CapabilityReference | None:
    from app.services.report_share import resolve_active_report

    try:
        link = await resolve_active_report(session, token)
    except FamilyAccessChanged:
        # A public holder never sees the signed-in member's "access changed" 409.
        return None
    except FamilyBusy:
        raise work_busy() from None
    if link is None:
        return None
    return _ref("report", "report", link.id, link.token, link.expires_at)


async def _open_document(session: AsyncSession, token: str) -> CapabilityReference | None:
    from app.services.share_link import resolve_active

    try:
        # Includes servability: a pending/blocked file never mints a handle.
        link = await resolve_active(session, token)
    except FamilyAccessChanged:
        return None
    except FamilyBusy:
        raise work_busy() from None
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise
    if link is None:
        return None
    return _ref("document", "document", link.id, link.token, link.expires_at)


async def _open_intake(session: AsyncSession, token: str) -> CapabilityReference | None:
    from app.services.intake import resolve_active_intake

    link = await resolve_active_intake(session, token)
    if link is None:
        return None
    return _ref("intake", "intake", link.id, link.token_hash, link.expires_at)


async def _open_sender(session: AsyncSession, token: str) -> CapabilityReference | None:
    from app.services.inbound_mail.gate import email_in_configured
    from app.services.inbound_mail.senders import pending_confirmation

    if not email_in_configured():
        return None
    sender = await pending_confirmation(session, hash_token(token))
    if sender is None or sender.confirm_token_hash is None:
        return None
    return _ref(
        "sender_confirmation",
        "sender_confirmation",
        sender.id,
        sender.confirm_token_hash,
        sender.confirm_expires_at,
    )


async def _open_verify_email(session: AsyncSession, token: str) -> CapabilityReference | None:
    from app.services import email_verification as ev

    if not ev.verification_enabled():
        return None
    ch = await ev.challenge_for_link(session, token, lock=False)
    # Invitation proofs never enter the generic verification path.
    if ch is None or ch.purpose not in ("signup", "change", "verify"):
        return None
    # The link presented, not the row's current one: a handle never outlives its own link.
    return _ref("verify_email", "verify_email", ch.id, hash_token(token), ch.expires_at)


async def _open_invite(session: AsyncSession, token: str) -> CapabilityReference | None:
    from app.services import invitation_proof as ip
    from app.services.invitations import get_valid_invitation_by_hash

    digest = hash_token(token)
    try:
        invitation = await get_valid_invitation_by_hash(session, digest, lock=False)
    except HTTPException:
        invitation = None
    if invitation is not None:
        # A plain offer proves no inbox; acceptance still needs a separate proof.
        # The handle names the link presented, so it never outlives that link.
        return _ref("invite", "invite_offer", invitation.id, digest, invitation.expires_at)
    proof = await ip.lookup_invite_proof_reference(session, proof_hash=digest)
    if proof is None:
        return None
    return _ref(
        "invite",
        "invite_proof",
        proof.invitation_id,
        proof.invitation_token_hash,
        proof.expires_at,
        challenge_id=str(proof.challenge_id),
        proof_hash=proof.proof_hash,
        mode=proof.mode,
    )


async def _open_reset(session: AsyncSession, token: str) -> CapabilityReference | None:
    """The direct link's checks, unchanged: a strict decode, the hash-indexed
    row and exact claim-to-reference equality. Enforce only (the lookup is None in prepare).
    A real link is ASCII; the check keeps a lone surrogate from reaching the decoder."""
    import jwt

    from app.security.tokens import decode_token
    from app.services import password_reset

    if not token.isascii():
        return None
    try:
        payload = decode_token(token, expected_type="reset")
    except jwt.PyJWTError:
        return None
    reference = await password_reset.lookup_reset_authority(
        session, token_hash=password_reset.reset_token_hash(token)
    )
    if reference is None or not password_reset.claims_match_reference(payload, reference):
        return None
    return _ref(
        "reset", "reset", reference.reference_id, reference.token_hash, reference.expires_at
    )


async def _open_signin(session: AsyncSession, redis: Any, token: str) -> CapabilityReference | None:
    from app.services import auth_links

    token_hash = auth_links.mail_token_hash(token)
    authority = await auth_links.lookup_signin_authority(redis, token_hash=token_hash)
    if authority is None:
        return None
    user = await session.get(User, authority.user_id)
    if (
        user is None
        or not user.is_active
        or user.is_demo
        or auth_links.auth_credential_epoch(user) != authority.credential_epoch
    ):
        return None
    return CapabilityReference(
        "signin",
        "signin",
        authority.id,
        token_hash,
        authority.auth_expires_at * 1000,
        account_key=authority.account_key,
        credential_epoch=authority.credential_epoch,
    )


_SQL_OPENERS = {
    "report": _open_report,
    "document": _open_document,
    "intake": _open_intake,
    "sender_confirmation": _open_sender,
    "verify_email": _open_verify_email,
    "invite": _open_invite,
}


async def open_capability(
    session: AsyncSession,
    redis: Any,
    request: Request,
    *,
    purpose: CapabilityPurpose,
    token: str,
) -> CapabilityOpenOut:
    """Validate the original authority without consuming it; return a fresh handle.

    Ordinary purposes spend the verified-network open budget, then the global gate, then a
    bounded hash lookup. Sign-in and reset spend the global gate and the cheap hash lookup
    first: a live proof bypasses the ordinary network budget, a missing/expired one spends it.
    Unknown, expired and wrong-purpose input get the same 404 and allocate no key.
    """
    identity = client_identity(request)
    if purpose in ("signin", "reset"):
        await admit_capability_request(redis)
        if purpose == "reset" and get_settings().session_mode != "enforce":
            # Before any lookup: the signal depends on the mode alone, not on the token.
            raise reset_prepare_transport()
        if purpose == "signin":
            reference = await _open_signin(session, redis, token)
        else:
            reference = await _open_reset(session, token)
        if reference is None:
            with link_store():
                await admission.network_guess_admit(
                    redis, purpose="capability_open", identity=identity
                )
    else:
        with link_store():
            await admission.network_guess_admit(redis, purpose="capability_open", identity=identity)
        await admit_capability_request(redis)
        # A purpose whose opener an extension provides (a guest support thread) has none
        # in the core alone, and then answers like an unknown token.
        opener = _SQL_OPENERS.get(purpose) or capability_opener(purpose)
        reference = None if opener is None else await opener(session, token)
    # No SQL/domain lock is held while waiting on the handle store.
    await session.rollback()
    if reference is None:
        raise capability_unavailable()
    now_ms = _ms(_now())
    ttl_ms = HANDLE_TTL_MS
    if reference.expires_at_ms is not None:
        ttl_ms = min(ttl_ms, reference.expires_at_ms - now_ms)
    if ttl_ms <= 0:
        raise capability_unavailable()
    handle = await _store_handle(redis, reference, ttl_ms)
    return CapabilityOpenOut(
        handle=handle,
        expires_at=datetime.fromtimestamp(now_ms / 1000, UTC) + timedelta(milliseconds=ttl_ms),
    )
