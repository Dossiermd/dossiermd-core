"""Episode / flare diary writes — the one creation path (API + demo seed).

Tier-0 is timing only; the kind + severity + notes ride the encrypted payload
(see app/models/episode.py for the privacy rationale).
"""

from __future__ import annotations

import datetime
import json
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.episode import Episode
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal


def episode_payload(
    kind: str, severity: int | None, notes: str | None, fields: dict | None
) -> dict:
    data: dict = {"kind": kind}
    if severity is not None:
        data["severity"] = severity
    if notes:
        data["notes"] = notes
    if fields:
        data["fields"] = {k: v for k, v in fields.items() if v}
    return data


async def create_episode(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    started_at: datetime.datetime,
    ended_at: datetime.datetime | None,
    kind: str,
    severity: int | None = None,
    notes: str | None = None,
    fields: dict | None = None,
    principal: Principal,
) -> Episode:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    episode = Episode(
        family_id=family_id,
        member_id=member_id,
        started_at=started_at,
        ended_at=ended_at,
        payload_ciphertext=b"",
    )
    session.add(episode)
    await session.flush()
    data = episode_payload(kind, severity, notes, fields)
    async with open_family_cipher(session, family_id, principal, reason="create episode") as cipher:
        episode.payload_ciphertext = cipher.encrypt_str(
            json.dumps(data), context=episode.aad_context("payload_ciphertext")
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.episode_create,
        family_id=family_id,
        resource=str(episode.id),
    )
    return episode
