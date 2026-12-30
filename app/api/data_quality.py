"""Data-quality console — Tier-0 metadata only, ZERO boundary opens.

Answers "where are the holes in our records?" entirely from plaintext
operational columns: per-person per-domain counts + most-recent activity dates,
missing demographics, impossible life dates and parent loops, documents stuck in parse
limbo, and overdue calendar events. Nothing here decrypts anything — that property is
the point (it is safe to poll and costs no `key_unwrap` audit rows), so keep any future
addition Tier-0-only.
"""

from __future__ import annotations

import datetime
import uuid

from fastapi import APIRouter, Depends
from sqlalchemy import func, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import CurrentUser, require_family_access
from app.models.document import Document, ParseStatus
from app.models.episode import Episode
from app.models.exercise import WorkoutSession
from app.models.family import FamilyMember
from app.models.lab import LabPanel
from app.models.measurement import Measurement, MeasurementChunk
from app.models.nutrition import FoodEntry
from app.models.record import MedicalRecord
from app.models.relationship import MemberRelationship
from app.models.schedule import CalendarEvent, EventStatus
from app.models.sleep import SleepEntry
from app.schemas import DataQualityOut, DomainFreshness, MemberDataQuality
from app.services.life_dates import LIFE_DATE_FIELDS, life_date_errors
from app.services.measurement import listed_once
from app.services.schedule import off_reminder_sql
from app.services.tree import EdgeGuard

router = APIRouter(prefix="/families/{family_id}", tags=["data-quality"])

# (domain key, model, member column, date column). All Tier-0 columns.
_DOMAINS = (
    ("measurements", Measurement, Measurement.member_id, Measurement.measured_at),
    ("records", MedicalRecord, MedicalRecord.member_id, MedicalRecord.created_at),
    ("documents", Document, Document.member_id, Document.created_at),
    ("labs", LabPanel, LabPanel.member_id, LabPanel.collected_on),
    ("workouts", WorkoutSession, WorkoutSession.member_id, WorkoutSession.performed_on),
    ("nutrition", FoodEntry, FoodEntry.member_id, FoodEntry.logged_on),
    ("sleep", SleepEntry, SleepEntry.member_id, SleepEntry.night_of),
    ("episodes", Episode, Episode.member_id, Episode.started_at),
)


def _as_date(value: object) -> datetime.date | None:
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    return None


@router.get("/data-quality", response_model=DataQualityOut)
async def data_quality(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> DataQualityOut:
    members = list(
        (
            await session.execute(select(FamilyMember).where(FamilyMember.family_id == family_id))
        ).scalars()
    )

    per_member: dict[uuid.UUID, dict[str, DomainFreshness]] = {m.id: {} for m in members}
    for key, model, member_col, date_col in _DOMAINS:
        rows = (
            await session.execute(
                select(member_col, func.count(), func.max(date_col))
                .where(
                    model.family_id == family_id,
                    listed_once() if model is Measurement else true(),
                )
                .group_by(member_col)
            )
        ).all()
        for member_id, count, last in rows:
            if member_id in per_member:
                per_member[member_id][key] = DomainFreshness(count=count, last=_as_date(last))
    # Device readings older than the compaction watermark live packed in chunks, not
    # rows — fold their Tier-0 counts in so the per-member figure doesn't collapse
    # ~100x after compaction. Freshness is unaffected (recent data is always rows).
    chunk_rows = (
        await session.execute(
            select(MeasurementChunk.member_id, func.coalesce(func.sum(MeasurementChunk.count), 0))
            .where(MeasurementChunk.family_id == family_id)
            .group_by(MeasurementChunk.member_id)
        )
    ).all()
    for member_id, packed in chunk_rows:
        if member_id in per_member and packed:
            existing = per_member[member_id].get("measurements")
            per_member[member_id]["measurements"] = DomainFreshness(
                count=(existing.count if existing else 0) + int(packed),
                last=existing.last if existing else None,
            )

    # Problems stored before every write path checked for them. This family's edges only.
    in_loops = EdgeGuard(
        (
            await session.execute(
                select(MemberRelationship).where(MemberRelationship.family_id == family_id)
            )
        ).scalars()
    ).people_in_loops()

    members_out: list[MemberDataQuality] = []
    for m in members:
        missing: list[str] = []
        if m.sex is None:
            missing.append("sex")
        if m.birth_year is None:
            missing.append("birth_year")
        problems: list[str] = []
        if life_date_errors(
            birth_year=m.birth_year,
            birth_date=m.birth_date,
            is_deceased=m.is_deceased,
            deceased_on=m.deceased_on,
            deceased_on_approximate=m.deceased_on_approximate,
            changed=LIFE_DATE_FIELDS,
        ):
            problems.append("impossible_dates")
        if m.id in in_loops:
            problems.append("ancestry_loop")
        members_out.append(
            MemberDataQuality(
                member_id=m.id,
                is_deceased=m.is_deceased,
                missing_demographics=missing,
                problems=problems,
                domains=per_member[m.id],
            )
        )

    parse_rows = (
        await session.execute(
            select(Document.parse_status, func.count())
            .where(Document.family_id == family_id)
            .group_by(Document.parse_status)
        )
    ).all()
    parse_counts = {status.value: count for status, count in parse_rows}

    overdue = (
        await session.execute(
            select(func.count())
            .select_from(CalendarEvent)
            .where(
                CalendarEvent.family_id == family_id,
                CalendarEvent.status == EventStatus.scheduled,
                CalendarEvent.scheduled_for < datetime.date.today(),
                ~off_reminder_sql(),
            )
        )
    ).scalar_one()

    return DataQualityOut(
        members=members_out,
        documents_pending=parse_counts.get(ParseStatus.pending.value, 0),
        documents_failed=parse_counts.get(ParseStatus.failed.value, 0),
        documents_skipped=parse_counts.get(ParseStatus.skipped.value, 0),
        overdue_events=overdue,
    )
