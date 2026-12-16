"""Connection discovery; parser twins: web/src/lib/pairing.ts, Android ui/Pairing.kt,
iOS Screens/Pairing.swift. Conformance: tests/fixtures/connection_codes_v1.json.
"""

import datetime as dt
import hashlib
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.deps import CurrentUser, refresh_current_user, user_is_admin
from app.models.audit import ActorType, AuditAction
from app.models.connection_code import ConnectionCode
from app.models.family import Family
from app.models.user import User
from app.schemas import ConnectionCodeIssued, ConnectionCodeStatus
from app.security.locks import acquire_family_crypto_lock
from app.services.erasure.guard import pending_login_erasure

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
PAIR_PREFIX = "dossiermd:connect:v1:"
INVALID_MESSAGE = "That connection code is invalid or has expired. Ask your relative for a new one."
UPGRADE_MESSAGE = (
    "Update DossierMD, then ask your relative for a new connection code. "
    "Family IDs can no longer be used to request a connection."
)


def parse_connection_code(raw: str) -> str | None:
    if len(raw) > 256 or not raw.isascii():
        return None
    body = raw.strip(" ")
    if body.startswith(PAIR_PREFIX):
        body = body[len(PAIR_PREFIX) :]
    compact = body.upper().replace("-", "").replace(" ", "")
    compact = compact.translate(str.maketrans("OIL", "011"))
    if len(compact) != 23 or not compact.startswith("DC1"):
        return None
    symbols = compact[3:]
    if any(symbol not in ALPHABET for symbol in symbols):
        return None
    return "DC1-" + "-".join(symbols[index : index + 4] for index in range(0, 20, 4))


def connection_code_hash(code: str) -> str:
    canonical = parse_connection_code(code)
    if canonical is None:
        raise ValueError("invalid connection code")
    symbols = canonical.replace("-", "")[3:]
    return hashlib.sha256(b"dossiermd/connection-code/v1\0" + symbols.encode("ascii")).hexdigest()


def invalid_connection_code() -> HTTPException:
    return HTTPException(404, {"code": "connection_code_invalid", "message": INVALID_MESSAGE})


def _utc(value: dt.datetime) -> dt.datetime:
    return value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)


async def _require_code_admin(session: AsyncSession, family: Family | None, user_id: UUID) -> None:
    user = await session.scalar(
        select(User)
        .where(User.id == user_id, ~pending_login_erasure(User.id))
        .execution_options(populate_existing=True)
    )
    if (
        user is None
        or not user.is_active
        or family is None
        or family.erasure_requested_at is not None
        or not await user_is_admin(session, user_id, family.id)
    ):
        raise HTTPException(403, "requires owner/admin role on this unit")


async def _lock_connection_families(
    session: AsyncSession, family_ids: Iterable[UUID]
) -> dict[UUID, Family]:
    ids = sorted(set(family_ids))
    for family_id in ids:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
    # All advisory locks precede all row locks; FOR NO KEY UPDATE permits child FK checks.
    return {
        row.id: row
        for row in (
            await session.scalars(
                select(Family)
                .where(Family.id.in_(ids))
                .order_by(Family.id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
        ).all()
    }


async def _code_row(
    session: AsyncSession, family_id: UUID, *, lock: bool = False
) -> ConnectionCode | None:
    query = (
        select(ConnectionCode)
        .where(ConnectionCode.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update()
    return await session.scalar(query)


async def connection_code_status(
    session: AsyncSession, *, family_id: UUID, user_id: UUID
) -> ConnectionCodeStatus:
    family = await session.get(Family, family_id, populate_existing=True)
    await _require_code_admin(session, family, user_id)
    row = await _code_row(session, family_id)
    if row is None:
        return ConnectionCodeStatus(exists=False)
    return ConnectionCodeStatus(
        exists=True,
        expires_at=_utc(row.expires_at),
        revoked_at=_utc(row.revoked_at) if row.revoked_at else None,
    )


async def mint_connection_code(
    session: AsyncSession, *, family_id: UUID, current: CurrentUser, now: dt.datetime | None = None
) -> ConnectionCodeIssued:
    families = await _lock_connection_families(session, (family_id,))
    await refresh_current_user(session, current)
    await _require_code_admin(session, families.get(family_id), current.user_id)
    row = await _code_row(session, family_id, lock=True)
    stamp = _utc(now or dt.datetime.now(dt.UTC))
    raw = "DC1-" + "-".join("".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(5))
    if row is None:
        row = ConnectionCode(family_id=family_id)
        session.add(row)
    row.token_hash = connection_code_hash(raw)
    row.created_by_user_id = current.user_id
    row.created_at = stamp
    row.expires_at = stamp + dt.timedelta(days=30)
    row.revoked_at = None
    await session.flush()
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(current.user_id),
        action=AuditAction.unit_update,
        family_id=family_id,
        resource=str(row.id),
        reason="Action recorded.",
    )
    return ConnectionCodeIssued(code=raw, expires_at=row.expires_at)


async def revoke_connection_code(
    session: AsyncSession, *, family_id: UUID, current: CurrentUser, now: dt.datetime | None = None
) -> None:
    families = await _lock_connection_families(session, (family_id,))
    await refresh_current_user(session, current)
    await _require_code_admin(session, families.get(family_id), current.user_id)
    row = await _code_row(session, family_id, lock=True)
    if row is not None and row.revoked_at is None:
        row.revoked_at = _utc(now or dt.datetime.now(dt.UTC))
        await session.flush()
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(current.user_id),
            action=AuditAction.unit_update,
            family_id=family_id,
            resource=str(row.id),
            reason="Action recorded.",
        )


@dataclass(frozen=True)
class ConnectionCodeCandidate:
    family_id: UUID
    token_hash: str


async def resolve_connection_code(
    session: AsyncSession, *, raw: str, now: dt.datetime | None = None
) -> ConnectionCodeCandidate:
    canonical = parse_connection_code(raw)
    if canonical is None:
        raise invalid_connection_code()
    token_hash = connection_code_hash(canonical)
    family_id = await session.scalar(
        select(ConnectionCode.family_id)
        .join(Family, Family.id == ConnectionCode.family_id)
        .where(
            ConnectionCode.token_hash == token_hash,
            ConnectionCode.revoked_at.is_(None),
            ConnectionCode.expires_at > (now or dt.datetime.now(dt.UTC)),
            Family.erasure_requested_at.is_(None),
        )
    )
    if family_id is None:
        raise invalid_connection_code()
    return ConnectionCodeCandidate(family_id, token_hash)


async def refuse_demo_target(session: AsyncSession, family_id: UUID) -> None:
    """The public demo family takes no cross-family writes: every visitor sees
    it and no demo login can answer, so it reads exactly like an invalid code."""
    from app.services.instance_settings import get_demo_state

    if str(family_id) in {str(f) for f in (await get_demo_state(session)).get("family_ids", [])}:
        raise invalid_connection_code()


async def lock_legacy_connection_target(
    session: AsyncSession, *, source_family_id: UUID, target_family_id: UUID, current: CurrentUser
) -> UUID:
    """Serialized legacy selector, removed at the client cutover."""
    families = await _lock_connection_families(session, (source_family_id, target_family_id))
    await refresh_current_user(session, current)
    await _require_code_admin(session, families.get(source_family_id), current.user_id)
    target = families.get(target_family_id)
    if target is None or target.erasure_requested_at is not None:
        raise invalid_connection_code()
    return target.id


async def lock_connection_code_target(
    session: AsyncSession,
    *,
    source_family_id: UUID,
    current: CurrentUser,
    candidate: ConnectionCodeCandidate,
    now: dt.datetime | None = None,
) -> UUID:
    families = await _lock_connection_families(session, (source_family_id, candidate.family_id))
    await refresh_current_user(session, current)
    await _require_code_admin(session, families.get(source_family_id), current.user_id)
    target = families.get(candidate.family_id)
    if target is None or target.erasure_requested_at is not None:
        raise invalid_connection_code()
    row = await _code_row(session, candidate.family_id, lock=True)
    # Fresh clock and populate_existing defeat expiry while waiting and stale identity maps.
    if (
        row is None
        or row.token_hash != candidate.token_hash
        or row.revoked_at is not None
        or _utc(row.expires_at) <= _utc(now or dt.datetime.now(dt.UTC))
    ):
        raise invalid_connection_code()
    return target.id
