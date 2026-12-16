"""Retain private-source policy before a surviving calendar event loses its FK."""

from typing import Any

from sqlalchemy import Table, Uuid, any_, cast, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.models.schedule import CalendarEvent
from app.security.tno_metadata import (
    is_tno_v3_family,
    open_private_latch_cipher,
    private_latch_needs_key,
)


async def preserve_linked_event_privacy(
    session: AsyncSession, source: Table, predicate: ColumnElement[bool]
) -> ColumnElement[bool]:
    # Lock every deletion candidate, including currently public rows. A concurrent
    # privacy edit must finish before marking; FK KEY SHARE locks for new event links
    # must wait until deletion commits. SQLite's single writer provides the equivalent.
    rows = (
        await session.execute(
            select(source.c.id, source.c.family_id, source.c.exclude_from_processing)
            .where(predicate)
            .order_by(source.c.id)
            .with_for_update()
        )
    ).all()
    ids = [row.id for row in rows]
    # Mark and delete the same locked cohort, never an unlocked late insertion.
    # One array bind avoids PostgreSQL's parameter limit on a large family sweep.
    cohort = (
        source.c.id == any_(cast(list(ids), ARRAY(Uuid())))
        if session.get_bind().dialect.name == "postgresql"
        else source.c.id.in_(ids)
    )
    link = {
        "medical_records": CalendarEvent.record_id,
        "documents": CalendarEvent.document_id,
    }[source.name]
    private_by_family: dict[Any, list[Any]] = {}
    for row in rows:
        if row.exclude_from_processing:
            private_by_family.setdefault(row.family_id, []).append(row.id)
    for family_id, private_ids in private_by_family.items():
        linked = (
            link == any_(cast(private_ids, ARRAY(Uuid())))
            if session.get_bind().dialect.name == "postgresql"
            else link.in_(private_ids)
        )
        tno = await is_tno_v3_family(session, family_id)
        if tno:
            has_linked = await session.scalar(
                select(CalendarEvent.id)
                .where(CalendarEvent.family_id == family_id, linked)
                .limit(1)
            )
            if has_linked is None:
                continue
        # Before the flag: a tno_v3 event marked private must also move to the private slot.
        must_reencrypt = tno and private_latch_needs_key(family_id)
        await session.execute(
            update(CalendarEvent)
            .where(CalendarEvent.family_id == family_id, linked)
            .values(exclude_from_processing=True)
        )
        if tno:
            tc = await open_private_latch_cipher(session, family_id, required=must_reencrypt)
            if tc is not None:
                try:
                    for ev in await session.scalars(
                        select(CalendarEvent)
                        .where(CalendarEvent.family_id == family_id, linked)
                        .execution_options(populate_existing=True)
                    ):
                        for attr in (
                            "title_ciphertext",
                            "notes_ciphertext",
                            "location_ciphertext",
                        ):
                            blob = getattr(ev, attr)
                            if blob:
                                ectx = ev.aad_context(attr)
                                pt = tc.decrypt(blob, context=ectx)
                                setattr(ev, attr, tc.encrypt(pt, context=ectx, private=True))
                finally:
                    tc.close()
    return cohort
