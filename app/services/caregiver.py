"""Caregiver overview — "how are the people I care for doing?"

A READ-ONLY aggregation over data that already exists: per family member, a compact health
pulse — overdue appointments, upcoming appointments, recent abnormal/critical lab flags, and
supplement/medication adherence. It creates nothing and duplicates no other feature; it reuses
the same derived-adherence definition the supplement list uses (``supplement.compute_adherence``)
and the same lab-flag decryption the labs page uses.

Two entry points:
- ``caregiver_overview`` — the endpoint aggregation (opens the crypto boundary ONCE to read the
  Tier-1 lab flags, audits a single ``lab_read``).
- ``find_adherence_drops`` — the cron core: create a gentle ``adherence_drop`` Notification when
  a member's recent adherence to a scheduled supplement/medication falls below a threshold. Fully
  Tier-0 (adherence is intake-count ÷ expected — no decryption), deduped so it nudges monthly at
  most, never daily.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer
from sqlalchemy.sql.elements import ColumnElement

from app.audit.log import AUDIT_FIXED_REASON, record_audit
from app.models.audit import AuditAction
from app.models.family import FamilyMember
from app.models.lab import LabPanel, LabResult, ResultFlag
from app.models.schedule import CalendarEvent, EventStatus, Notification
from app.models.supplement import Supplement, SupplementIntake
from app.schemas import CaregiverMemberRow, CaregiverOverviewOut, DoseSchedule
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.security.tno_metadata import hydrate_member_display_names
from app.services.digest import appointment_sql, overdue_appointments
from app.services.dose_schedule import effective_schedule
from app.services.lab import decrypt_result, resolve_flag
from app.services.private_egress import source_predicate
from app.services.supplement import (
    _active_days,
    compute_adherence,
    has_measurable_schedule,
    schedule_today,
    scored_days,
    spans_by_supplement,
)

# Lab flags that read as "worth a caregiver's attention".
_ABNORMAL_FLAGS = {
    ResultFlag.low.value,
    ResultFlag.high.value,
    ResultFlag.abnormal.value,
    ResultFlag.critical_low.value,
    ResultFlag.critical_high.value,
}
_CRITICAL_FLAGS = {ResultFlag.critical_low.value, ResultFlag.critical_high.value}

# A supplement counts as "below target" for the overview if recent adherence < this.
_OVERVIEW_ADHERENCE_TARGET = 0.8
_OVERVIEW_ADHERENCE_WINDOW = 14
# A regimen with too few doses in that window for a figure (a weekly one) is scored over this one
# instead. Whole weeks: 30 days hold 4 or 5 weekly doses depending on the day, so one missed dose
# would switch between "behind" and not. The digest's intake locks cover this wider window.
WIDEST_ADHERENCE_WINDOW = 28


_STATUS_ORDER = ("attention", "review", "coverage", "clear", "untracked")


def caregiver_status(row: CaregiverMemberRow) -> str:
    """The status each client shows for a row, used here only to order the rows.
    TWIN: web/src/lib/caregiver.ts ↔ Android ui/Caregiver.kt ↔ iOS UI/Caregiver.swift."""
    if row.critical_labs_recent or row.overdue_reminders or row.supplements_behind:
        return "attention"
    if row.abnormal_labs_recent:
        return "review"
    if row.supplements_unassessed:
        return "coverage"
    if row.labs_recent or row.appointments_tracked or row.supplements_tracked:
        return "clear"
    return "untracked"


def attention_events(family_id: uuid.UUID, today: datetime.date) -> ColumnElement[bool]:
    """The caregiver count and its dispatch guard discover the same overdue sources."""
    return and_(
        source_predicate("calendar_events", family_id=family_id),
        overdue_appointments(today),
        CalendarEvent.member_id.in_(
            select(FamilyMember.id).where(
                FamilyMember.family_id == family_id, FamilyMember.is_deceased.is_(False)
            )
        ),
    )


def attention_supplements(family_id: uuid.UUID) -> ColumnElement[bool]:
    return and_(
        source_predicate("supplements", family_id=family_id),
        Supplement.active.is_(True),
        Supplement.member_id.in_(
            select(FamilyMember.id).where(
                FamilyMember.family_id == family_id, FamilyMember.is_deceased.is_(False)
            )
        ),
    )


def adherence_schedules(
    supps: list[Supplement],
    today: datetime.date,
    now: datetime.datetime | None,
) -> tuple[dict[uuid.UUID, DoseSchedule], dict[uuid.UUID, datetime.date]]:
    """One schedule-local day basis for the count and the intake locks that protect it."""
    at = now or datetime.datetime.now(datetime.UTC)
    schedules = {s.id: effective_schedule(s, today=today) for s in supps}
    return schedules, {
        sid: schedule_today(schedule, at, today) for sid, schedule in schedules.items()
    }


def adherence_intakes(
    day_of: dict[uuid.UUID, datetime.date],
    window: int,
) -> ColumnElement[bool]:
    if not day_of:
        return SupplementIntake.supplement_id.in_([])
    return and_(
        SupplementIntake.supplement_id.in_(day_of),
        SupplementIntake.status == "taken",
        SupplementIntake.taken_on >= min(day_of.values()) - datetime.timedelta(days=window - 1),
        SupplementIntake.taken_on <= max(day_of.values()),
    )


def _coverage_eligible(supp: Supplement, day: datetime.date, window: int) -> bool:
    return (
        has_measurable_schedule(supp)
        and _active_days(supp, day, window) > 0
        and (supp.ended_on is None or supp.ended_on >= day)
    )


async def _recent_adherence(
    session: AsyncSession,
    supps: list[Supplement],
    today: datetime.date,
    now: datetime.datetime | None,
    window: int,
    widest: int | None = None,
) -> dict[uuid.UUID, tuple[datetime.date, float | None, int, int]]:
    """Each supplement's day, its adherence over the ``window`` days ending on it and the window
    that figure used (``widest`` days when ``window`` holds too few doses for one), then how many
    of the ``window`` days it could be scored on. The day is
    the schedule's own (``schedule_today`` at ``now``, default the real clock) — the one its
    reminders and one-tap doses are dated by, as in ``list_supplements``; a schedule
    without a timezone keeps the server's ``today``. Tier-0: intake counts only."""
    if not supps:
        return {}
    schedule_of, day_of = adherence_schedules(supps, today, now)
    counts: dict[uuid.UUID, dict[datetime.date, int]] = {}
    for sid, taken_on, n in (
        await session.execute(
            select(SupplementIntake.supplement_id, SupplementIntake.taken_on, func.count())
            .where(
                adherence_intakes(day_of, widest or window),
            )
            .group_by(SupplementIntake.supplement_id, SupplementIntake.taken_on)
        )
    ).all():
        counts.setdefault(sid, {})[taken_on] = n
    spans_of = await spans_by_supplement(session, [s.id for s in supps])
    out: dict[uuid.UUID, tuple[datetime.date, float | None, int, int]] = {}
    for s in supps:
        day, schedule, taken = day_of[s.id], schedule_of[s.id], counts.get(s.id, {})
        spans = spans_of.get(s.id, [])
        used = window
        adherence = compute_adherence(s, taken, day, spans=spans, window=window, schedule=schedule)
        if adherence is None and widest is not None:
            used = widest
            adherence = compute_adherence(
                s, taken, day, spans=spans, window=widest, schedule=schedule
            )
        out[s.id] = (day, adherence, used, len(scored_days(s, spans, day, window)))
    return out


async def caregiver_overview(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    today: datetime.date,
    caller_user_id: uuid.UUID | None = None,
    upcoming_days: int = 14,
    lab_window_days: int = 90,
    adherence_window: int = _OVERVIEW_ADHERENCE_WINDOW,
    now: datetime.datetime | None = None,
) -> CaregiverOverviewOut:
    """Per-member health pulse for a family. One crypto-boundary open for the lab flags."""
    members = list(
        (
            await session.execute(
                select(FamilyMember).where(
                    FamilyMember.family_id == family_id,
                    FamilyMember.is_deceased.is_(False),
                )
            )
        ).scalars()
    )
    if not members:
        return CaregiverOverviewOut(
            members=[], generated_on=today, adherence_window_days=adherence_window
        )
    member_ids = [m.id for m in members]

    # --- Tier-0 event counts (no key) ---
    # Only appointments count: a logging nudge rolls itself forward, and a missed fitness class
    # is not a missed visit.
    overdue_rows = (
        await session.execute(
            select(CalendarEvent.member_id, func.count())
            .where(
                CalendarEvent.family_id == family_id,
                CalendarEvent.member_id.in_(member_ids),
                overdue_appointments(today),
                source_predicate("calendar_events", family_id=family_id),
            )
            .group_by(CalendarEvent.member_id)
        )
    ).all()
    overdue = {mid: n for mid, n in overdue_rows}

    upcoming_rows = (
        await session.execute(
            select(CalendarEvent.member_id, func.count())
            .where(
                CalendarEvent.family_id == family_id,
                CalendarEvent.member_id.in_(member_ids),
                CalendarEvent.status == EventStatus.scheduled,
                CalendarEvent.scheduled_for >= today,
                CalendarEvent.scheduled_for <= today + datetime.timedelta(days=upcoming_days),
                appointment_sql(),
                source_predicate("calendar_events", family_id=family_id),
            )
            .group_by(CalendarEvent.member_id)
        )
    ).all()
    upcoming = {mid: n for mid, n in upcoming_rows}

    # Coverage: any real appointment on record (scheduled or completed, any date) — so a
    # client can tell "nothing on record" from "nothing overdue". The last one attended rides
    # along; a scheduled date that passed is overdue, not attended. A visit moved up counts on
    # the day it was marked attended, one marked late on the day it was for.
    visit_on = case(
        (CalendarEvent.completed_on < CalendarEvent.scheduled_for, CalendarEvent.completed_on),
        else_=CalendarEvent.scheduled_for,
    )
    attended_on = case(
        (and_(CalendarEvent.status == EventStatus.completed, visit_on <= today), visit_on)
    )
    tracked_rows = (
        await session.execute(
            select(CalendarEvent.member_id, func.count(), func.max(attended_on))
            .where(
                CalendarEvent.family_id == family_id,
                CalendarEvent.member_id.in_(member_ids),
                CalendarEvent.status.in_((EventStatus.scheduled, EventStatus.completed)),
                appointment_sql(),
                source_predicate("calendar_events", family_id=family_id),
            )
            .group_by(CalendarEvent.member_id)
        )
    ).all()
    appointments_tracked = {mid: n for mid, n, _ in tracked_rows}
    last_appointment = {mid: day for mid, _, day in tracked_rows}

    # --- Tier-0 supplement adherence (intake counts ÷ expected) ---
    supps = list(
        (
            await session.execute(
                select(Supplement).where(
                    Supplement.family_id == family_id,
                    Supplement.member_id.in_(member_ids),
                    Supplement.active.is_(True),
                    # "Keep private" meds never ride the caregiver digest email.
                    source_predicate("supplements", family_id=family_id),
                )
            )
        ).scalars()
    )
    recent = await _recent_adherence(
        session, supps, today, now, adherence_window, WIDEST_ADHERENCE_WINDOW
    )
    # Per member: worst-case (min) adherence across measurable supplements + how many are behind.
    worst_adherence: dict[uuid.UUID, tuple[float, int]] = {}
    tracked: dict[uuid.UUID, int] = {}
    assessed: dict[uuid.UUID, int] = {}
    behind: dict[uuid.UUID, int] = {}
    for s in supps:
        day, adh, used, _ = recent[s.id]
        # "Tracked" is whether we are tracking the regimen, NOT whether we have a percentage
        # for it — the two came apart when compute_adherence gained a minimum-history floor:
        # a monthly regimen never reaches the floor in either window, so counting
        # only the ones that produced a number showed "no regimen" on the tile of someone whose
        # only medication is monthly. A completed course keeps active=True; exclude it from
        # all counts and the minimum once its end is before the schedule-local day.
        if not _coverage_eligible(s, day, adherence_window):
            continue
        tracked[s.member_id] = tracked.get(s.member_id, 0) + 1
        # Being BEHIND still needs a real figure — you cannot be behind on a number we don't have.
        if adh is None:
            continue
        assessed[s.member_id] = assessed.get(s.member_id, 0) + 1
        prev = worst_adherence.get(s.member_id)
        if prev is None or adh < prev[0]:
            worst_adherence[s.member_id] = (adh, used)
        if adh < _OVERVIEW_ADHERENCE_TARGET:
            behind[s.member_id] = behind.get(s.member_id, 0) + 1

    # --- Tier-1 lab flags (ONE boundary open) ---
    lab_start = today - datetime.timedelta(days=lab_window_days)
    recent_results = list(
        (
            await session.execute(
                select(LabResult)
                # A "keep private" panel is excluded from the caregiver overview the way a
                # private supplement already is — its flags must not raise a count someone
                # else reads. LabResult has no flag of its own; it inherits its panel's.
                .join(LabPanel, LabPanel.id == LabResult.panel_id)
                .where(
                    LabResult.family_id == family_id,
                    LabResult.member_id.in_(member_ids),
                    LabResult.collected_on >= lab_start,
                    source_predicate("lab_results", family_id=family_id),
                )
            )
        ).scalars()
    )
    # The newest result at any age, so an old one is not mistaken for none. Same private filter.
    last_lab_rows = (
        await session.execute(
            select(LabResult.member_id, func.max(LabResult.collected_on))
            .join(LabPanel, LabPanel.id == LabResult.panel_id)
            .where(
                LabResult.family_id == family_id,
                LabResult.member_id.in_(member_ids),
                source_predicate("lab_results", family_id=family_id),
            )
            .group_by(LabResult.member_id)
        )
    ).all()
    last_lab = {mid: day for mid, day in last_lab_rows}
    # Coverage denominator for the flag counts, from the SAME non-private rows: counting
    # LabResult directly would reveal that a "keep private" panel exists.
    labs_recent: dict[uuid.UUID, int] = {}
    for r in recent_results:
        labs_recent[r.member_id] = labs_recent.get(r.member_id, 0) + 1
    abnormal: dict[uuid.UUID, int] = {}
    critical: dict[uuid.UUID, int] = {}
    if recent_results:
        async with open_family_cipher(
            session, family_id, principal, reason=AUDIT_FIXED_REASON, for_write=False
        ) as cipher:
            for r in recent_results:
                # Derived on read like every other lab surface, so a caregiver's "abnormal
                # results" count can't miss a qualitative result stamped `normal` at write time.
                flag = resolve_flag(decrypt_result(cipher, r), r.analyte).value
                if flag in _ABNORMAL_FLAGS:
                    abnormal[r.member_id] = abnormal.get(r.member_id, 0) + 1
                if flag in _CRITICAL_FLAGS:
                    critical[r.member_id] = critical.get(r.member_id, 0) + 1
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.lab_read,
            family_id=family_id,
            reason=AUDIT_FIXED_REASON,
        )

    # After the lab read: opening the key there can re-seal a name and empty its stored column.
    await hydrate_member_display_names(session, family_id, members, skip_damaged=True)
    rows_out = [
        CaregiverMemberRow(
            member_id=m.id,
            member_name=m.display_name,
            is_self=caller_user_id is not None and m.user_id == caller_user_id,
            overdue_reminders=overdue.get(m.id, 0),
            upcoming_events=upcoming.get(m.id, 0),
            abnormal_labs_recent=abnormal.get(m.id, 0),
            critical_labs_recent=critical.get(m.id, 0),
            labs_recent=labs_recent.get(m.id, 0),
            appointments_tracked=appointments_tracked.get(m.id, 0),
            last_lab_on=last_lab.get(m.id),
            last_appointment_on=last_appointment.get(m.id),
            supplements_tracked=tracked.get(m.id, 0),
            supplements_assessed=assessed.get(m.id, 0),
            supplements_unassessed=tracked.get(m.id, 0) - assessed.get(m.id, 0),
            supplements_behind=behind.get(m.id, 0),
            supplement_adherence=worst_adherence.get(m.id, (None, None))[0],
            supplement_adherence_window_days=worst_adherence.get(m.id, (None, None))[1],
        )
        for m in members
    ]
    # The order of the status each client shows, then the counts behind it. Clients never re-sort.
    rows_out.sort(
        key=lambda r: (
            _STATUS_ORDER.index(caregiver_status(r)),
            -r.critical_labs_recent,
            -r.overdue_reminders,
            -r.supplements_behind,
            -r.abnormal_labs_recent,
            -r.supplements_unassessed,
            r.member_id,
        )
    )
    return CaregiverOverviewOut(
        members=rows_out, generated_on=today, adherence_window_days=adherence_window
    )


async def members_needing_attention(
    session: AsyncSession,
    family_id: uuid.UUID,
    today: datetime.date,
    *,
    adherence_window: int = _OVERVIEW_ADHERENCE_WINDOW,
    now: datetime.datetime | None = None,
) -> int:
    """Tier-0 count of living members with an overdue appointment OR a supplement they're behind
    on — the weekly caregiver-digest trigger. No decryption, no PHI (a count only), so the digest
    email can carry it safely."""
    members = list(
        (
            await session.execute(
                select(FamilyMember.id).where(
                    FamilyMember.family_id == family_id,
                    FamilyMember.is_deceased.is_(False),
                )
            )
        ).scalars()
    )
    if not members:
        return 0
    flagged: set[uuid.UUID] = set(
        (
            await session.execute(
                select(CalendarEvent.member_id)
                .where(
                    attention_events(family_id, today),
                )
                .distinct()
            )
        ).scalars()
    )
    supps = list(
        (
            await session.execute(
                select(Supplement)
                .options(defer(Supplement.payload_ciphertext))
                .where(attention_supplements(family_id))
            )
        ).scalars()
    )
    recent = await _recent_adherence(
        session, supps, today, now, adherence_window, WIDEST_ADHERENCE_WINDOW
    )
    for s in supps:
        day, adh, _, _ = recent[s.id]
        if not _coverage_eligible(s, day, adherence_window):
            continue
        if adh is not None and adh < _OVERVIEW_ADHERENCE_TARGET:
            flagged.add(s.member_id)
    return len(flagged)


# --- adherence-drop nudge (cron core) ---------------------------------------------------

#: A recent adherence below this triggers a nudge (missing half+ of expected doses).
_DROP_THRESHOLD = 0.5
#: The supplement must have been active at least this long before we judge adherence (don't
#: nag a brand-new regimen).
_DROP_MIN_ACTIVE_DAYS = 7
#: The recent window the drop is measured over.
_DROP_WINDOW = 14
#: Re-nudge for the same supplement at most this often (so a persistent gap resurfaces
#: monthly, never daily).
_DROP_COOLDOWN_DAYS = 30


async def find_adherence_drops(
    session: AsyncSession,
    family_id: uuid.UUID,
    today: datetime.date,
    principal: Principal,
    *,
    threshold: float = _DROP_THRESHOLD,
    now: datetime.datetime | None = None,
) -> list[Notification]:
    """Create one ``adherence_drop`` Notification per member+supplement whose recent adherence
    to a scheduled regimen has fallen below ``threshold``. Deduped on the supplement id within a
    cooldown so it nudges monthly at most. Stores no text; the client composes the copy from the
    decrypted supplement (``source_record_id`` = the supplement id). Fully Tier-0."""
    supps = list(
        (
            await session.execute(
                # Join FamilyMember to skip deceased people — otherwise a dead person's active,
                # never-deactivated medication nudges forever (the row is never read/acked, so the
                # cooldown lapses and it re-fires daily). Mirrors caregiver_overview's filter.
                select(Supplement)
                .options(defer(Supplement.payload_ciphertext))
                .join(FamilyMember, FamilyMember.id == Supplement.member_id)
                .where(
                    Supplement.family_id == family_id,
                    Supplement.active.is_(True),
                    # "Keep private" meds are excluded from derived caregiver processing too.
                    source_predicate("supplements", family_id=family_id),
                    FamilyMember.is_deceased.is_(False),
                )
            )
        ).scalars()
    )
    recent = await _recent_adherence(session, supps, today, now, _DROP_WINDOW)
    dropped = [
        s
        for s in supps
        # Only measurable, established regimens are candidates (enough days scored since it
        # started, was resumed or had its schedule changed).
        if recent[s.id][3] >= _DROP_MIN_ACTIVE_DAYS
        and (adh := recent[s.id][1]) is not None
        and adh < threshold
    ]
    if not dropped:
        return []
    # Dedup: skip any supplement already nudged within the cooldown window.
    cutoff = today - datetime.timedelta(days=_DROP_COOLDOWN_DAYS)
    recent_nudges = {
        sid
        for (sid,) in (
            await session.execute(
                select(Notification.source_record_id).where(
                    Notification.family_id == family_id,
                    Notification.kind == "adherence_drop",
                    Notification.source_record_id.in_([s.id for s in dropped]),
                    Notification.due_on >= cutoff,
                )
            )
        ).all()
    }
    created: list[Notification] = []
    for s in dropped:
        if s.id in recent_nudges:
            continue
        n = Notification(
            family_id=family_id,
            kind="adherence_drop",
            member_id=s.member_id,
            source_record_id=s.id,
            due_on=today,
        )
        session.add(n)
        created.append(n)
    if created:
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.reminder_create,
            family_id=family_id,
            reason=f"{len(created)} adherence-drop nudges",
        )
    return created
