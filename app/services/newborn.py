"""Newborn care log writes — the one creation path (API + demo seed + archive import).

Tier-0 is kind + interval timing (mirrors PregnancyLog); the details (side,
volume, nappy type, notes) ride the Tier-1 payload.
"""

from __future__ import annotations

import datetime
import json
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.newborn import NewbornLog
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal


def newborn_payload(
    side: str | None,
    volume_ml: float | None,
    diaper: str | None,
    notes: str | None,
) -> dict:
    data: dict = {}
    if side:
        data["side"] = side
    if volume_ml is not None:
        data["volume_ml"] = volume_ml
    if diaper:
        data["diaper"] = diaper
    if notes:
        data["notes"] = notes
    return data


async def create_newborn_log(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    kind: str,
    started_at: datetime.datetime,
    ended_at: datetime.datetime | None,
    side: str | None = None,
    volume_ml: float | None = None,
    diaper: str | None = None,
    notes: str | None = None,
    principal: Principal,
) -> NewbornLog:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    log = NewbornLog(
        family_id=family_id,
        member_id=member_id,
        kind=kind,
        started_at=started_at,
        ended_at=ended_at,
    )
    session.add(log)
    await session.flush()
    data = newborn_payload(side, volume_ml, diaper, notes)
    if data:
        async with open_family_cipher(
            session, family_id, principal, reason="create newborn log"
        ) as cipher:
            log.payload_ciphertext = cipher.encrypt_str(
                json.dumps(data), context=log.aad_context("payload_ciphertext")
            )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.newborn_log_create,
        family_id=family_id,
        resource=str(log.id),
    )
    return log
