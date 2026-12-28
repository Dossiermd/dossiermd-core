"""Pregnancy + kick/contraction logs — Tier-1 details encrypted through the audited boundary.

The scheduling dates (due date / LMP / started / ended) are Tier-0 so gestational age, trimester
and the countdown compute client-side without a key. The free-text note (pregnancy) and the
``{count, intensity, notes}`` payload (each log) are Tier-1.
"""

from __future__ import annotations

import datetime
import json
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.pregnancy import Pregnancy, PregnancyLog
from app.security.boundary import open_family_cipher
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.history_pages import HistoryPage, history_scope, read_history_page
from app.services.read_budgets import HISTORY_DEFAULT_LIMIT

LOG_PAYLOAD_FIELDS = ("count", "intensity", "notes")


async def create_pregnancy(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    due_date: datetime.date | None,
    last_period_date: datetime.date | None,
    started_on: datetime.date | None,
    notes: str | None,
    principal: Principal,
    exclude_from_processing: bool | None = None,
) -> Pregnancy:
    from app.services.private_egress import creation_private

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    preg = Pregnancy(
        family_id=family_id,
        member_id=member_id,
        due_date=due_date,
        last_period_date=last_period_date,
        started_on=started_on or datetime.date.today(),
        active=True,
        exclude_from_processing=await creation_private(
            session, family_id=family_id, explicit=exclude_from_processing, member_id=member_id
        ),
    )
    session.add(preg)
    await session.flush()
    if notes:
        async with open_family_cipher(
            session, family_id, principal, reason="record pregnancy"
        ) as cipher:
            preg.notes_ciphertext = cipher.encrypt_str(
                notes,
                context=preg.aad_context("notes_ciphertext"),
                private=bool(preg.exclude_from_processing),
            )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.pregnancy_create,
        family_id=family_id,
        resource=str(preg.id),
    )
    return preg


async def update_pregnancy(
    session: AsyncSession,
    *,
    pregnancy: Pregnancy,
    fields: dict,
    principal: Principal,
) -> Pregnancy:
    prev_private = bool(pregnancy.exclude_from_processing)
    if prev_private and "notes" in fields and pregnancy.notes_ciphertext:
        # A new note replaces the stored one: without the private key it may not.
        await read_pregnancy_note(session, pregnancy, principal=principal)
    for key in ("due_date", "last_period_date", "active", "ended_on"):
        if key in fields:
            setattr(pregnancy, key, fields[key])
    if "exclude_from_processing" in fields:
        pregnancy.exclude_from_processing = fields["exclude_from_processing"]
    privacy_changed = bool(pregnancy.exclude_from_processing) != prev_private
    if "notes" in fields or privacy_changed:
        async with open_family_cipher(
            session, pregnancy.family_id, principal, reason="update pregnancy"
        ) as cipher:
            priv = bool(pregnancy.exclude_from_processing)
            if "notes" in fields:
                notes = fields["notes"]
                pregnancy.notes_ciphertext = (
                    cipher.encrypt_str(
                        notes, context=pregnancy.aad_context("notes_ciphertext"), private=priv
                    )
                    if notes
                    else None
                )
            elif pregnancy.notes_ciphertext:
                existing_notes = cipher.decrypt_str(
                    pregnancy.notes_ciphertext, context=pregnancy.aad_context("notes_ciphertext")
                )
                pregnancy.notes_ciphertext = cipher.encrypt_str(
                    existing_notes, context=pregnancy.aad_context("notes_ciphertext"), private=priv
                )
            if privacy_changed:
                logs = (
                    await session.scalars(
                        select(PregnancyLog).where(PregnancyLog.pregnancy_id == pregnancy.id)
                    )
                ).all()
                for lg in logs:
                    if lg.payload_ciphertext:
                        raw_lg = cipher.decrypt(
                            lg.payload_ciphertext, context=lg.aad_context("payload_ciphertext")
                        )
                        lg.payload_ciphertext = cipher.encrypt(
                            raw_lg, context=lg.aad_context("payload_ciphertext"), private=priv
                        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.pregnancy_update,
        family_id=pregnancy.family_id,
        resource=str(pregnancy.id),
    )
    return pregnancy


async def read_pregnancy_note(
    session: AsyncSession,
    pregnancy: Pregnancy,
    *,
    principal: Principal,
) -> str | None:
    """Decrypt one pregnancy's note through the boundary — so a PATCH that didn't touch `notes`
    can still report the note that is actually stored."""
    if not pregnancy.notes_ciphertext:
        return None
    async with open_family_cipher(
        session, pregnancy.family_id, principal, reason="read pregnancy"
    ) as cipher:
        return cipher.decrypt_str(
            pregnancy.notes_ciphertext, context=pregnancy.aad_context("notes_ciphertext")
        )


async def list_pregnancies(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
    principal: Principal,
    *,
    limit: int = HISTORY_DEFAULT_LIMIT,
    cursor: str | None = None,
) -> HistoryPage[tuple[Pregnancy, str | None]]:
    """One keyset page of pregnancies, newest ``(started_on, id)`` first. Inactive
    pregnancies are included: there is no date exclusion."""
    where = [Pregnancy.family_id == family_id]
    if member_id is not None:
        where.append(Pregnancy.member_id == member_id)
    page = await read_history_page(
        session,
        model=Pregnancy,
        where=where,
        date_key=Pregnancy.started_on,
        date_kind="date",
        scope=history_scope("pregnancies", family_id, member=member_id),
        limit=limit,
        cursor=cursor,
        ciphertext=[Pregnancy.notes_ciphertext],
    )
    rows = page.items
    if not rows:
        return HistoryPage([], page.next_cursor)
    out: list[tuple[Pregnancy, str | None]] = []
    async with open_family_cipher(
        session, family_id, principal, reason="read pregnancy", for_write=False
    ) as cipher:
        for preg in rows:
            try:
                note = (
                    cipher.decrypt_str(
                        preg.notes_ciphertext, context=preg.aad_context("notes_ciphertext")
                    )
                    if preg.notes_ciphertext
                    else None
                )
            except PrivateSlotUnavailableError:
                if cipher.has_private_key:
                    raise
                continue  # a private pregnancy while its key is locked is left out
            out.append((preg, note))
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.pregnancy_read,
        family_id=family_id,
    )
    return HistoryPage(out, page.next_cursor)


async def add_pregnancy_log(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    pregnancy_id: uuid.UUID,
    kind: str,
    started_at: datetime.datetime,
    ended_at: datetime.datetime | None,
    payload: dict,
    principal: Principal,
) -> PregnancyLog:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    log = PregnancyLog(
        family_id=family_id,
        member_id=member_id,
        pregnancy_id=pregnancy_id,
        kind=kind,
        started_at=started_at,
        ended_at=ended_at,
    )
    session.add(log)
    await session.flush()
    preg_private = bool(
        await session.scalar(
            select(Pregnancy.exclude_from_processing).where(Pregnancy.id == pregnancy_id)
        )
    )
    body = json.dumps({k: payload.get(k) for k in LOG_PAYLOAD_FIELDS})
    async with open_family_cipher(
        session, family_id, principal, reason="record pregnancy log"
    ) as cipher:
        log.payload_ciphertext = cipher.encrypt_str(
            body, context=log.aad_context("payload_ciphertext"), private=preg_private
        )
    await record_audit(
        session,
        actor_type=principal.actor_type,
        actor_id=principal.actor_id,
        action=AuditAction.pregnancy_log_create,
        family_id=family_id,
        resource=str(log.id),
    )
    return log


def decrypt_log(cipher: FamilyCipher, log: PregnancyLog) -> dict:
    if not log.payload_ciphertext:
        return {}
    return json.loads(
        cipher.decrypt_str(log.payload_ciphertext, context=log.aad_context("payload_ciphertext"))
    )


async def list_pregnancy_logs(
    session: AsyncSession,
    family_id: uuid.UUID,
    pregnancy_id: uuid.UUID,
    principal: Principal,
    *,
    start: datetime.datetime | None = None,
    end: datetime.datetime | None = None,
    limit: int = HISTORY_DEFAULT_LIMIT,
    cursor: str | None = None,
) -> HistoryPage[tuple[PregnancyLog, dict]]:
    """One keyset page of a pregnancy's logs, newest ``(started_at, id)`` first."""
    where = [PregnancyLog.family_id == family_id, PregnancyLog.pregnancy_id == pregnancy_id]
    if start is not None:
        where.append(PregnancyLog.started_at >= start)
    if end is not None:
        where.append(PregnancyLog.started_at <= end)
    page = await read_history_page(
        session,
        model=PregnancyLog,
        where=where,
        date_key=PregnancyLog.started_at,
        date_kind="datetime",
        scope=history_scope(
            "pregnancy-logs", family_id, pregnancy=pregnancy_id, start=start, end=end
        ),
        limit=limit,
        cursor=cursor,
        ciphertext=[PregnancyLog.payload_ciphertext],
    )
    rows = page.items
    if not rows:
        return HistoryPage([], page.next_cursor)
    out: list[tuple[PregnancyLog, dict]] = []
    async with open_family_cipher(
        session, family_id, principal, reason="read pregnancy logs", for_write=False
    ) as cipher:
        for log in rows:
            try:
                out.append((log, decrypt_log(cipher, log)))
            except PrivateSlotUnavailableError:
                if cipher.has_private_key:
                    raise
    return HistoryPage(out, page.next_cursor)
