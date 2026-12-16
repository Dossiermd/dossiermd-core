# app/services/inbound_mail/addresses.py
"""Email in — personal forwarding addresses.

An address is ``<local_prefix><slug>-<token>@<DM_INBOUND_ADDRESS_DOMAIN>``. The slug is
cosmetic (the login's first name, ASCII-folded); the 12-character token is the capability.
Only its SHA-256 is indexed, so the receive path resolves an address without decrypting
anything; the token itself is kept wrapped under the KMS master key (AAD
``inbound_address:<id>``, the TOTP precedent) as a NUL-padded 32-byte ASCII frame so
the hosted KMS accepts it and Settings can always show it. One LIVE
address per login (partial unique index); rotated/disabled rows remain for Inbox FKs.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import re
import secrets
import unicodedata
import uuid
from email.headerregistry import Address
from email.utils import getaddresses
from typing import cast

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.config import Settings, get_settings
from app.models.audit import AuditAction
from app.models.family import Membership, Role
from app.models.inbound_mail import InboundAddress, InboundVia
from app.models.user import User
from app.schemas.inbound_mail import InboundProcessorConsent
from app.security.kms import get_kms
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.inbound_mail.constants import SLUG_MAX, TOKEN_ALPHABET, TOKEN_LENGTH
from app.services.inbound_mail.gate import inbound_eligibility, require_eligibility

_WRITE_ROLES = (Role.owner, Role.admin, Role.member)
_TOKEN_RE = re.compile(rf"^[{TOKEN_ALPHABET}]{{{TOKEN_LENGTH}}}$")


class NoWritableFamily(Exception):
    """A viewer-only login (or one with no unit) gets no address."""


class InvalidTokenFrame(ValueError):
    """Permanent token-format failure, distinct from an operational KMS error."""


def token_from_frame(frame: bytes) -> str:
    token = frame.rstrip(b"\x00")
    alphabet = TOKEN_ALPHABET.encode("ascii")
    if (
        len(frame) != 32
        or len(token) != TOKEN_LENGTH
        or any(byte not in alphabet for byte in token)
    ):
        raise InvalidTokenFrame("invalid inbound token frame")
    return token.decode("ascii")


def mint_token() -> str:
    return "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(TOKEN_LENGTH))


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def make_slug(display_name: str | None) -> str:
    words = (display_name or "").strip().split()
    first = words[0] if words else ""
    folded = unicodedata.normalize("NFKD", first).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", folded)[:SLUG_MAX] or "inbox"


def format_address(slug: str, token: str, settings: Settings | None = None) -> str:
    s = settings or get_settings()
    prefix = s.inbound_local_prefix.strip().lower()
    domain = s.inbound_address_domain.strip().lower()
    return f"{prefix}{slug}-{token}@{domain}"


def recipient_addresses(value: str) -> list[str]:
    """One bounded stdlib parser for every inbound recipient surface; bad values drop."""
    if (
        not value
        or len(value) > 1024
        or value.count("(") > 16
        or value.count(",") + value.count(";") >= 16
    ):
        return []
    try:
        pairs = getaddresses([value], strict=False)
    except Exception:  # noqa: BLE001 - hostile parser failures drop this value only
        return []
    out = []
    for _name, addr in pairs:
        try:
            parsed = Address(addr_spec=addr)
            if parsed.username and parsed.domain:
                out.append(parsed.addr_spec.lower())
        except Exception:  # noqa: BLE001, S112 - invalid entries must not lose valid neighbours
            continue
    return out


def parse_recipient(address: str, settings: Settings | None = None) -> str | None:
    """The token in one of OUR addresses, else None. Case-insensitive; tolerates a display
    name and plus-addressing (everything up to the last '+' is ignored)."""
    s = settings or get_settings()
    domain = s.inbound_address_domain.strip().lower()
    if not domain:
        return None
    parsed = recipient_addresses(address)
    if len(parsed) != 1:
        return None
    addr = parsed[0]
    local, at, host = addr.rpartition("@")
    if not at or host != domain:
        return None
    if "+" in local:
        local = local.rsplit("+", 1)[1]
    token = local.rsplit("-", 1)[-1]
    return token if _TOKEN_RE.match(token) else None


async def wrap_token(address_id: uuid.UUID, token: str, *, owner_id: uuid.UUID) -> str:
    """``owner_id`` is the address's trusted login: the key service bounds work per
    login AND per address, so minting new addresses cannot escape the login's bound. It is
    admission metadata only — the AAD and the 32-byte frame are unchanged."""
    wrapped = await get_kms().wrap_async(
        token.encode("ascii").ljust(32, b"\x00"),
        aad=f"inbound_address:{address_id}".encode(),
        owner_id=owner_id,
    )
    return base64.b64encode(wrapped).decode()


async def unwrap_token(row: InboundAddress) -> str:
    raw = base64.b64decode(row.token_wrapped, validate=True)
    frame = await get_kms().unwrap_async(
        raw, aad=f"inbound_address:{row.id}".encode(), owner_id=row.user_id
    )
    return token_from_frame(frame)


async def get_active_address(session: AsyncSession, user_id: uuid.UUID) -> InboundAddress | None:
    return (
        await session.execute(
            select(InboundAddress)
            .where(InboundAddress.user_id == user_id, InboundAddress.enabled.is_(True))
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def writable_family_id(session: AsyncSession, user_id: uuid.UUID) -> uuid.UUID | None:
    return (
        await session.execute(
            select(Membership.family_id)
            .where(Membership.user_id == user_id, Membership.role.in_(_WRITE_ROLES))
            .order_by(Membership.created_at)
            .limit(1)
        )
    ).scalar_one_or_none()


async def owner_accepts(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    address_id: uuid.UUID,
    via: InboundVia | None = None,
) -> bool:
    """Use only this exact immutable address binding's receipt."""
    return (
        await inbound_eligibility(
            session, user_id=user_id, family_id=family_id, address_id=address_id, via=via
        )
    ).allowed


async def _mint(
    session: AsyncSession,
    *,
    user: User,
    family_id: uuid.UUID,
    processor_consent: InboundProcessorConsent,
) -> InboundAddress:
    address_id = uuid.uuid4()
    token = mint_token()
    row = InboundAddress(
        id=address_id,
        user_id=user.id,
        family_id=family_id,
        token_hash=hash_token(token),
        token_wrapped=await wrap_token(address_id, token, owner_id=user.id),
        slug=make_slug(user.display_name),
        enabled=True,
        processor_consent_version=processor_consent.version,
        processor_policy_digest=processor_consent.fingerprint,
        processor_consented_at=datetime.datetime.now(datetime.UTC),
    )
    session.add(row)
    await session.flush()
    return row


async def _audit(
    session: AsyncSession, principal: Principal, action: AuditAction, row: InboundAddress
) -> None:
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=action,
        family_id=row.family_id,
        resource=str(row.id),
    )


async def _lock_user(session: AsyncSession, user_id: uuid.UUID) -> None:
    # Same stable per-login lock as invitations and trusted-sender mutations. Held until
    # the caller commits so every address mutation reads the preceding mutation's state.
    await session.execute(select(User.id).where(User.id == user_id).with_for_update())


async def lock_address_owner(
    session: AsyncSession, user_id: uuid.UUID, *, setup: bool = False
) -> tuple[uuid.UUID | None, InboundAddress | None]:
    """Family locks precede the user lock, including a move from a former family."""
    proposed = await writable_family_id(session, user_id) if setup else None
    old = await get_active_address(session, user_id)
    families = {fid for fid in (proposed, old.family_id if old else None) if fid is not None}
    for fid in sorted(families, key=str):
        await acquire_family_crypto_lock(session, fid, blocking=True)
    await _lock_user(session, user_id)
    selected = await writable_family_id(session, user_id) if setup else None
    current = await get_active_address(session, user_id)
    if selected != proposed or (current is not None and current.family_id not in families):
        raise HTTPException(409, "inbound_address_changed")
    if current is not None:
        current = await session.scalar(
            select(InboundAddress)
            .where(InboundAddress.id == current.id, InboundAddress.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    return selected, current


async def enable_address(
    session: AsyncSession,
    *,
    user: User,
    principal: Principal,
    processor_consent: InboundProcessorConsent | None,
) -> InboundAddress:
    family_id, existing = await lock_address_owner(session, user.id, setup=True)
    if family_id is None:
        raise NoWritableFamily()
    require_eligibility(
        await inbound_eligibility(
            session,
            user_id=user.id,
            family_id=family_id,
            processor_consent=cast(InboundProcessorConsent, processor_consent),
        )
    )
    if existing is not None:
        if await owner_accepts(
            session, user_id=user.id, family_id=existing.family_id, address_id=existing.id
        ):
            return existing
        await _retire(session, existing)
    try:
        async with session.begin_nested():
            row = await _mint(
                session,
                user=user,
                family_id=family_id,
                processor_consent=cast(InboundProcessorConsent, processor_consent),
            )
    except IntegrityError as exc:
        # Only the enabled-user index can be an idempotent winner. Token/FK failures propagate.
        constraint = getattr(getattr(exc.orig, "__cause__", None), "constraint_name", None)
        if (
            constraint != "uq_inbound_addresses_user_enabled"
            and "inbound_addresses.user_id" not in str(exc.orig)
        ):
            raise
        winner = await get_active_address(session, user.id)
        if winner is None or not await owner_accepts(
            session, user_id=user.id, family_id=winner.family_id, address_id=winner.id
        ):
            raise
        return winner
    session.info["inbound_address_minted"] = True
    await _audit(session, principal, AuditAction.inbound_address_enabled, row)
    return row


async def _retire(session: AsyncSession, row: InboundAddress) -> None:
    row.enabled = False
    row.disabled_at = datetime.datetime.now(datetime.UTC)
    await session.flush()  # before minting: one enabled row per login (partial unique index)


async def rotate_address(
    session: AsyncSession,
    *,
    user: User,
    principal: Principal,
    processor_consent: InboundProcessorConsent | None,
    previous_address_id: uuid.UUID | None,
) -> InboundAddress:
    family_id, existing = await lock_address_owner(session, user.id, setup=True)
    if family_id is None:
        raise NoWritableFamily()
    require_eligibility(
        await inbound_eligibility(
            session,
            user_id=user.id,
            family_id=family_id,
            processor_consent=cast(InboundProcessorConsent, processor_consent),
        )
    )
    previous = (
        await session.scalar(
            select(InboundAddress).where(
                InboundAddress.id == previous_address_id, InboundAddress.user_id == user.id
            )
        )
        if previous_address_id
        else None
    )
    if previous is None or existing is None:
        raise HTTPException(409, "inbound_address_changed")
    if previous.id != existing.id:
        if not previous.enabled and await owner_accepts(
            session, user_id=user.id, family_id=existing.family_id, address_id=existing.id
        ):
            return existing
        raise HTTPException(409, "inbound_address_changed")
    require_eligibility(
        await inbound_eligibility(
            session, user_id=user.id, family_id=existing.family_id, address_id=existing.id
        )
    )
    await _retire(session, existing)
    row = await _mint(
        session,
        user=user,
        family_id=family_id,
        processor_consent=cast(InboundProcessorConsent, processor_consent),
    )
    await _audit(session, principal, AuditAction.inbound_address_rotated, row)
    return row


async def disable_address(
    session: AsyncSession, *, user_id: uuid.UUID, principal: Principal
) -> None:
    _, existing = await lock_address_owner(session, user_id)
    if existing is None:
        return
    await _retire(session, existing)
    await _audit(session, principal, AuditAction.inbound_address_disabled, existing)


async def address_string(row: InboundAddress, settings: Settings | None = None) -> str:
    return format_address(row.slug, await unwrap_token(row), settings)


async def resolve_token(session: AsyncSession, token: str) -> InboundAddress | None:
    return (
        await session.execute(
            select(InboundAddress).where(
                InboundAddress.token_hash == hash_token(token),
                InboundAddress.enabled.is_(True),
            )
        )
    ).scalar_one_or_none()
