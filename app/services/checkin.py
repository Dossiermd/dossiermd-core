"""Daily check-in writes — encrypted through the audited boundary, upsert per (member, day).

Mirrors the cycle service: a Tier-0 ``logged_on`` for ordering; stress + toggles + notes
encrypted together as JSON under the family DEK.
"""

from __future__ import annotations

import datetime
import json
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.checkin import DailyCheckin
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal


def checkin_payload(stress: int | None, toggles: dict | None, notes: str | None) -> dict:
    return {
        "stress": stress,
        "toggles": {k: True for k, v in (toggles or {}).items() if v},
        "notes": notes or None,
    }


async def log_checkin(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    logged_on: datetime.date,
    stress: int | None,
    toggles: dict | None,
    notes: str | None,
    principal: Principal,
) -> DailyCheckin:
    """Create or update (upsert) the check-in for one person on one day."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    entry = (
        await session.execute(
            select(DailyCheckin).where(
                DailyCheckin.family_id == family_id,
                DailyCheckin.member_id == member_id,
                DailyCheckin.logged_on == logged_on,
            )
        )
    ).scalar_one_or_none()
    if entry is None:
        entry = DailyCheckin(
            family_id=family_id, member_id=member_id, logged_on=logged_on, payload_ciphertext=b""
        )
        session.add(entry)
        await session.flush()
    payload = checkin_payload(stress, toggles, notes)
    async with open_family_cipher(
        session, family_id, principal, reason="record check-in"
    ) as cipher:
        entry.payload_ciphertext = cipher.encrypt_str(
            json.dumps(payload), context=entry.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.checkin_create,
        family_id=family_id,
        resource=str(entry.id),
    )
    return entry


def decrypt_checkin(cipher: FamilyCipher, entry: DailyCheckin) -> dict:
    if not entry.payload_ciphertext:
        return {}
    return json.loads(
        cipher.decrypt_str(
            entry.payload_ciphertext, context=entry.aad_context("payload_ciphertext")
        )
    )


async def satisfied_checkin_days(
    session: AsyncSession, pairs: set[tuple[uuid.UUID, datetime.date]]
) -> set[tuple[uuid.UUID, datetime.date]]:
    """Of the given ``(member_id, date)`` pairs, the subset where a check-in already exists —
    i.e. the "daily check-in" reminder is done for the day (decoupled; mirrors
    ``satisfied_cycle_days``)."""
    if not pairs:
        return set()
    members = {m for m, _ in pairs}
    days = {d for _, d in pairs}
    rows = (
        await session.execute(
            select(DailyCheckin.member_id, DailyCheckin.logged_on)
            .where(DailyCheckin.member_id.in_(members), DailyCheckin.logged_on.in_(days))
            .distinct()
        )
    ).all()
    have = {(mid, day) for mid, day in rows}
    return {p for p in pairs if p in have}
