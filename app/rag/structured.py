"""Structured health-snapshot retrieval for the assistant (Tier-A grounding).

Semantic search (``app/rag/retrieval.py``) only covers free-text records + documents, so the
assistant couldn't answer "what medications am I taking?" or "recent lab results" — that data
lives in structured tables (supplements, labs, measurements, events), not prose. This module
assembles a compact, decrypted snapshot of one person's structured health data and returns it
as ``RetrievedChunk``s, so the assistant grounds in it exactly like a document excerpt.

Subject: the thread's ``member_id`` when scoped, else the caller's own "self" person — the
suggestions are first-person ("my meds"). Everything is read **through the audited crypto
boundary**, and Tier-2 rows (``exclude_from_processing`` on records, supplements, treatment
cycles, lab panels and cycle logs) are excluded, like every other agent path. Domains without
that flag (measurements/sleep/workouts/nutrition) are Tier-1 = agent-readable by design, the
same contract the RAG indexer relies on. The daily
**journal** is deliberately absent — it never rides a report/share and stays out of the
assistant index; don't add it here.
"""

from __future__ import annotations

import datetime
import json
import re
import uuid
import zoneinfo
from collections import Counter
from collections.abc import Callable, Sequence
from typing import Any

from cryptography.exceptions import InvalidTag
from sqlalchemy import Result, Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cycle import CycleLog
from app.models.exercise import WorkoutSession
from app.models.family import FamilyMember
from app.models.lab import LabPanel, LabResult, ResultFlag
from app.models.measurement import Measurement, MetricType
from app.models.nutrition import FoodEntry
from app.models.record import MedicalRecord, RecordType
from app.models.schedule import CalendarEvent, EventType
from app.models.sleep import SleepEntry
from app.models.supplement import Supplement
from app.models.treatment import TreatmentCycle
from app.models.user import User
from app.rag.retrieval import Fact, RetrievedChunk
from app.security.boundary import open_family_cipher
from app.security.envelope import PRIVATE_UNREADABLE, FamilyCipher
from app.security.principal import Principal
from app.security.tno_metadata import is_blinded
from app.services import lab_catalog
from app.services.cycle import period_starts
from app.services.dose_schedule import describe_schedule, effective_schedule
from app.services.lab import decrypt_panel, resolve_flag
from app.services.measurement import latest_per_series, listed_once, measurement_computation
from app.services.measurement_units import convert_metric_value, measurement_display_unit
from app.services.private_egress import (
    EVENT_PARENTS,
    SourceRef,
    eligible_processing_sources,
    lock_source_egress_families,
    processing_sources_eligible,
    source_predicate,
)
from app.services.render_preferences import render_clock, render_preferences_for_user
from app.services.schedule import public_event_filters
from app.services.sleep import eligible_asleep_minutes, sleep_payload_for_read
from app.services.treatment import cycle_position

_PER_DOMAIN = 20  # cap rows per diary-style domain so the snapshot stays compact
# Lists a person expects to be complete (allergies, medications, conditions, vaccinations): the
# answer without a model says how many it leaves out, so it has to see them all.
_LIST_ROWS = 200
LAB_PANELS = 6  # panels carried per snapshot — enough to show a year of quarterly tests
_MAX_TEXT = 700  # cap each chunk's text length

# Lookback windows for the diary-style domains. Each is the shortest window that still
# answers the question the domain gets asked ("how am I sleeping / training / eating?") —
# a longer one costs a decrypt per row and would only be clipped away by _MAX_TEXT anyway.
_SLEEP_DAYS = 14  # two weeks of nights: enough for a stable average, ≤ _PER_DOMAIN rows
_WORKOUT_DAYS = 28  # four whole weeks, so "sessions per week" is a clean rate
_NUTRITION_DAYS = 7  # a week of DAILY totals; a month of individual meals would blow the cap
_NUTRITION_MAX_ENTRIES = 200  # foods (not days) are the row cost here — bound it like measurements


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _MAX_TEXT else text[:_MAX_TEXT].rsplit(" ", 1)[0] + "…"


async def _self_member_id(
    session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID
) -> uuid.UUID | None:
    return (
        await session.execute(
            select(FamilyMember.id)
            .where(FamilyMember.family_id == family_id, FamilyMember.user_id == user_id)
            .order_by(FamilyMember.is_self.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def gather_structured_context(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    *,
    user_id: uuid.UUID,
    member_id: uuid.UUID | None = None,
) -> list[RetrievedChunk]:
    """A compact snapshot of one person's structured health data as citation-bearing chunks."""
    await lock_source_egress_families(session, family_id=family_id, sources=())
    target = member_id or await _self_member_id(session, family_id, user_id)
    if target is None:
        return []
    if not await processing_sources_eligible(
        session, family_id=family_id, sources=(), member_ids=frozenset({target})
    ):
        return []

    async def read_source(
        statement: Select[*tuple[Any, ...]], model: type[Any]
    ) -> Result[*tuple[Any, ...]]:
        # Keep the caller's existing ordering/window/cap on the metadata read too.
        # Lock admitted roots before selecting their ciphertext; a raw UPDATE conflicts.
        metadata = (
            await session.execute(statement.with_only_columns(model.id, model.member_id))
        ).all()
        allowed = await eligible_processing_sources(
            session,
            family_id=family_id,
            sources=tuple(SourceRef(model.__tablename__, sid, mid) for sid, mid in metadata),
            member_ids=frozenset(mid for _, mid in metadata if mid is not None),
        )
        ids = [ref.source_id for ref in allowed]
        result: Result[*tuple[Any, ...]] = await session.execute(statement.where(model.id.in_(ids)))
        return result

    # --- Tier-0 fetch (orderable/filterable without a key) -------------------------------
    meds = (
        (
            await read_source(
                select(Supplement)
                .where(
                    source_predicate("supplements", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    Supplement.family_id == family_id,
                    Supplement.member_id == target,
                    Supplement.active.is_(True),
                    Supplement.kind == "medication",
                    # Tier-2 "keep private" meds are excluded from the assistant, like records.
                    Supplement.exclude_from_processing.is_(False),
                )
                .limit(_LIST_ROWS),
                Supplement,
            )
        )
        .scalars()
        .all()
    )
    supps = (
        (
            await read_source(
                select(Supplement)
                .where(
                    source_predicate("supplements", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    Supplement.family_id == family_id,
                    Supplement.member_id == target,
                    Supplement.active.is_(True),
                    Supplement.kind == "supplement",
                    Supplement.exclude_from_processing.is_(False),
                )
                .limit(_LIST_ROWS),
                Supplement,
            )
        )
        .scalars()
        .all()
    )
    # Only ACTIVE regimens. A stopped course is history, and an assistant that answers
    # "what am I on?" with a treatment the person finished would be telling someone they are
    # still on chemo.
    treatments = (
        (
            await read_source(
                select(TreatmentCycle)
                .where(
                    source_predicate("treatment_cycles", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    TreatmentCycle.family_id == family_id,
                    TreatmentCycle.member_id == target,
                    TreatmentCycle.status == "active",
                    # Tier-2 "Keep private" regimens are excluded from the assistant, exactly
                    # as they are from the physician report — a regimen name is a diagnosis.
                    TreatmentCycle.exclude_from_processing.is_(False),
                )
                .order_by(TreatmentCycle.started_on.desc())
                .limit(_LIST_ROWS),
                TreatmentCycle,
            )
        )
        .scalars()
        .all()
    )
    allergies = (
        (
            await read_source(
                select(MedicalRecord)
                .where(
                    source_predicate("medical_records", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    MedicalRecord.family_id == family_id,
                    MedicalRecord.member_id == target,
                    MedicalRecord.exclude_from_processing.is_(False),
                    MedicalRecord.record_type.in_([RecordType.allergy, RecordType.intolerance]),
                )
                .limit(_LIST_ROWS),
                MedicalRecord,
            )
        )
        .scalars()
        .all()
    )
    conditions = (
        (
            await read_source(
                select(MedicalRecord)
                .where(
                    source_predicate("medical_records", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    MedicalRecord.family_id == family_id,
                    MedicalRecord.member_id == target,
                    MedicalRecord.exclude_from_processing.is_(False),
                    MedicalRecord.record_type == RecordType.condition,
                )
                .order_by(MedicalRecord.occurred_on.desc().nullslast())
                .limit(_LIST_ROWS),
                MedicalRecord,
            )
        )
        .scalars()
        .all()
    )
    immunizations = (
        (
            await read_source(
                select(MedicalRecord)
                .where(
                    source_predicate("medical_records", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    MedicalRecord.family_id == family_id,
                    MedicalRecord.member_id == target,
                    MedicalRecord.exclude_from_processing.is_(False),
                    MedicalRecord.record_type == RecordType.immunization,
                )
                .order_by(MedicalRecord.occurred_on.desc().nullslast())
                .limit(_LIST_ROWS),
                MedicalRecord,
            )
        )
        .scalars()
        .all()
    )
    vaccinations = (
        (
            await read_source(
                select(CalendarEvent)
                .where(
                    source_predicate("calendar_events", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    CalendarEvent.family_id == family_id,
                    CalendarEvent.member_id == target,
                    CalendarEvent.event_type == EventType.vaccination,
                    *public_event_filters(),
                )
                .order_by(CalendarEvent.scheduled_for.desc())
                .limit(_LIST_ROWS),
                CalendarEvent,
            )
        )
        .scalars()
        .all()
    )
    panels = (
        (
            await read_source(
                select(LabPanel)
                .where(
                    source_predicate("lab_panels", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    LabPanel.family_id == family_id,
                    LabPanel.member_id == target,
                    # Tier-2 holds here too — this module's docstring already promises it,
                    # and lab_panels only just gained the column to honour it with.
                    LabPanel.exclude_from_processing.is_(False),
                )
                .order_by(LabPanel.collected_on.desc())
                .limit(LAB_PANELS),
                LabPanel,
            )
        )
        .scalars()
        .all()
    )
    panel_results: dict[uuid.UUID, list[LabResult]] = {}
    if panels:
        results = (
            (
                await read_source(
                    select(LabResult)
                    .where(
                        source_predicate("lab_results", family_id=family_id),
                    )
                    .execution_options(populate_existing=True)
                    .where(LabResult.panel_id.in_([p.id for p in panels]))
                    # Budgeted per carried panel — this batch is unordered, so a budget that is
                    # too small drops rows arbitrarily, and "none out of range" would be said
                    # of results nobody looked at.
                    .limit(_LIST_ROWS * LAB_PANELS),
                    LabResult,
                )
            )
            .scalars()
            .all()
        )
        for r in results:
            panel_results.setdefault(r.panel_id, []).append(r)
    measurements = (
        (
            await read_source(
                select(Measurement)
                .where(
                    source_predicate("measurements", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    Measurement.family_id == family_id,
                    Measurement.member_id == target,
                    listed_once(),
                )
                .order_by(Measurement.measured_at.desc())
                .limit(200),
                Measurement,
            )
        )
        .scalars()
        .all()
    )

    cycle_logs = (
        (
            await read_source(
                select(CycleLog)
                .where(
                    source_predicate("cycle_logs", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    CycleLog.family_id == family_id,
                    CycleLog.member_id == target,
                    # Tier-2 holds here too: a day marked "Keep private" never enters the model's
                    # context. This is the path that leaves the deployment when an operator
                    # enables external AI.
                    CycleLog.exclude_from_processing.is_(False),
                )
                .order_by(CycleLog.logged_on.desc())
                .limit(120),
                CycleLog,
            )
        )
        .scalars()
        .all()
    )
    # Sleep / workouts / nutrition are windowed as well as capped (see the constants above).
    # Of these, only CycleLog carries `exclude_from_processing` (records, supplements and
    # documents have it too, and are filtered where they're read); if another gains the flag,
    # filter it here as well.
    today = datetime.datetime.now(tz=datetime.UTC).date()
    nights = (
        (
            await read_source(
                select(SleepEntry)
                .where(
                    source_predicate("sleep_entries", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    SleepEntry.family_id == family_id,
                    SleepEntry.member_id == target,
                    SleepEntry.night_of >= today - datetime.timedelta(days=_SLEEP_DAYS),
                )
                .order_by(SleepEntry.night_of.desc())
                .limit(_PER_DOMAIN),
                SleepEntry,
            )
        )
        .scalars()
        .all()
    )
    workouts = (
        (
            await read_source(
                select(WorkoutSession)
                .where(
                    source_predicate("workout_sessions", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    WorkoutSession.family_id == family_id,
                    WorkoutSession.member_id == target,
                    WorkoutSession.performed_on >= today - datetime.timedelta(days=_WORKOUT_DAYS),
                )
                .order_by(WorkoutSession.performed_on.desc(), WorkoutSession.position)
                .limit(_PER_DOMAIN),
                WorkoutSession,
            )
        )
        .scalars()
        .all()
    )
    food_entries = (
        (
            await read_source(
                select(FoodEntry)
                .where(
                    source_predicate("food_entries", family_id=family_id),
                )
                .execution_options(populate_existing=True)
                .where(
                    FoodEntry.family_id == family_id,
                    FoodEntry.member_id == target,
                    FoodEntry.logged_on >= today - datetime.timedelta(days=_NUTRITION_DAYS),
                )
                .order_by(FoodEntry.logged_on.desc(), FoodEntry.meal, FoodEntry.position)
                .limit(_NUTRITION_MAX_ENTRIES),
                FoodEntry,
            )
        )
        .scalars()
        .all()
    )

    if not any(
        [
            meds,
            supps,
            treatments,
            allergies,
            conditions,
            immunizations,
            vaccinations,
            panels,
            measurements,
            cycle_logs,
            nights,
            workouts,
            food_entries,
        ]
    ):
        return []

    # Lock/check processing metadata before plaintext materialization. Event dependencies
    # include all linked parents so a later privacy flip also hides derived history.
    dependencies: dict[tuple[str, uuid.UUID], tuple[SourceRef, ...]] = {}

    def refs(row: Any) -> tuple[SourceRef, ...]:
        result = [SourceRef(row.__tablename__, row.id, row.member_id)]
        if isinstance(row, CalendarEvent):
            for column, kind in EVENT_PARENTS.items():
                sid = getattr(row, column)
                if sid is not None:
                    result.append(SourceRef(kind, sid, row.member_id))
        if isinstance(row, LabResult):
            result.append(SourceRef("lab_panels", row.panel_id, row.member_id))
        return tuple(result)

    async def admitted(rows: Sequence[Any]) -> list[Any]:
        sources = tuple(SourceRef(row.__tablename__, row.id, row.member_id) for row in rows)
        allowed = await eligible_processing_sources(
            session, family_id=family_id, sources=sources, member_ids=frozenset({target})
        )
        eligible = []
        for row, source in zip(rows, sources, strict=True):
            if source in allowed:
                dependencies[(row.__tablename__, row.id)] = refs(row)
                eligible.append(row)
        return eligible

    meds = await admitted(meds)
    supps = await admitted(supps)
    treatments = await admitted(treatments)
    allergies = await admitted(allergies)
    conditions = await admitted(conditions)
    immunizations = await admitted(immunizations)
    vaccinations = await admitted(vaccinations)
    panels = await admitted(panels)
    measurements = await admitted(measurements)
    cycle_logs = await admitted(cycle_logs)
    nights = await admitted(nights)
    workouts = await admitted(workouts)
    food_entries = await admitted(food_entries)
    panel_results = {pid: await admitted(rows) for pid, rows in panel_results.items()}

    if not any(
        (
            meds,
            supps,
            treatments,
            allergies,
            conditions,
            immunizations,
            vaccinations,
            panels,
            measurements,
            cycle_logs,
            nights,
            workouts,
            food_entries,
        )
    ):
        return []

    out: list[RetrievedChunk] = []

    def snap(
        label: str,
        facts: Sequence[str | Fact],
        source: str,
        kind: str,
        sid: uuid.UUID,
        rows: Sequence[Any],
        *,
        empty: str = "",
    ) -> None:
        lines = tuple(Fact(f) if isinstance(f, str) else f for f in facts)
        if not lines and not empty:
            return
        sources = tuple(
            dict.fromkeys(ref for row in rows for ref in dependencies[(row.__tablename__, row.id)])
        )
        subjects = tuple(sorted({ref.member_id for ref in sources if ref.member_id is not None}))
        text = _clip(f"{label}: {'; '.join(line.text for line in lines) or empty}")
        out.append(RetrievedChunk(text, source, kind, sid, 0.0, subjects, sources, lines))

    user = await session.get(User, user_id)

    async with open_family_cipher(
        session, family_id, principal, reason="assistant structured snapshot", for_write=False
    ) as cipher:
        preferences = render_preferences_for_user(user)
        for label, kind, rows in (
            ("Current medications", "medication", meds),
            ("Supplements", "supplement", supps),
        ):
            snap(
                label,
                [
                    _supplement_line(cipher, row, lambda t: render_clock(t, preferences))
                    for row in rows
                ],
                label,
                kind,
                target,
                rows,
            )
        snap(
            "Current treatment cycles",
            [_treatment_line(cipher, t) for t in treatments],
            "Treatment cycles",
            "treatment",
            target,
            treatments,
        )
        snap(
            "Allergies & intolerances",
            [_allergy_line(cipher, a) for a in allergies],
            "Allergies & intolerances",
            "allergy",
            target,
            allergies,
        )
        snap(
            "Conditions",
            [_dated_title(cipher, c) for c in conditions],
            "Conditions",
            "condition",
            target,
            conditions,
        )
        snap(
            "Vaccinations & immunizations",
            _immunization_lines(cipher, immunizations, vaccinations),
            "Vaccinations",
            "immunization",
            target,
            [*immunizations, *vaccinations],
        )
        # Oldest-first: the query selects the most recent panels, but a model reading a
        # newest-first list top-to-bottom reports a falling series as rising.
        analyte_history: dict[str, list[tuple[str, str]]] = {}
        for p in reversed(panels):
            name, facts = _panel_facts(cipher, p, panel_results.get(p.id, []))
            snap(
                f"{name} ({p.collected_on})",
                facts,
                f"{name} ({p.collected_on})",
                "lab_panel",
                p.id,
                [p, *panel_results.get(p.id, [])],
                empty="no results",
            )
            for r in panel_results.get(p.id, []):
                try:
                    data = json.loads(
                        cipher.decrypt_str(
                            r.data_ciphertext, context=r.aad_context("data_ciphertext")
                        )
                    )
                except Exception:  # noqa: BLE001, S112
                    continue
                value = data.get("value")
                if value is None:
                    continue
                unit = data.get("unit") or ""
                analyte_history.setdefault(_analyte_of(r, data), []).append(
                    (str(p.collected_on), f"{_plain(value)} {unit}".strip())
                )
        # One chunk per analyte seen in 2+ panels: the values in order, never a verdict. The
        # model must be able to compare without inferring chronology from position.
        for analyte, points in analyte_history.items():
            if len(points) < 2:
                continue
            label = _analyte_label(analyte)
            snap(
                f"{label} over time (oldest first)",
                [f"{on} {val}" for on, val in points],
                f"{label} history",
                "lab_trend",
                target,
                [row for p in panels for row in (p, *panel_results.get(p.id, []))],
            )
        latest = (
            await latest_per_series(session, family_id, principal, member_id=target, cipher=cipher)
            if measurements
            else []
        )
        snap(
            "Latest measurements",
            _measurement_lines(latest, user, preferences.timezone),
            "Latest measurements",
            "measurement",
            target,
            measurements,
        )
        snap(
            "Menstrual cycle",
            _cycle_lines(cipher, cycle_logs),
            "Menstrual cycle",
            "cycle",
            target,
            cycle_logs,
        )
        snap("Recent sleep", _sleep_lines(cipher, nights), "Recent sleep", "sleep", target, nights)
        snap(
            "Recent workouts",
            _workout_lines(cipher, workouts),
            "Recent workouts",
            "workout",
            target,
            workouts,
        )
        snap(
            "Recent nutrition",
            _nutrition_lines(cipher, food_entries),
            "Recent nutrition",
            "nutrition",
            target,
            food_entries,
        )
    return out


def _cycle_lines(cipher: FamilyCipher, logs: Sequence[CycleLog]) -> list[str]:
    """A compact cycle summary for the assistant: recent period starts + typical cycle length +
    recent symptoms. Rough server-side summary only — the page computes the authoritative
    predictions client-side (Tier-1-derived math stays on the client)."""
    if not logs:
        return []
    # logs arrive newest-first; build a date→flow map.
    flow_by_day: dict[datetime.date, str | None] = {}
    unreadable: set[datetime.date] = set()
    symptoms: list[str] = []
    for cl in logs:
        try:
            p = json.loads(
                cipher.decrypt_str(
                    cl.payload_ciphertext, context=cl.aad_context("payload_ciphertext")
                )
            )
        except Exception:  # noqa: BLE001
            unreadable.add(cl.logged_on)
            continue
        flow_by_day[cl.logged_on] = p.get("flow")
        symptoms.extend(p.get("symptoms") or [])
    starts = period_starts(flow_by_day, unreadable)
    parts: list[str] = []
    if starts:
        parts.append(f"last period started {starts[-1].isoformat()}")
        if len(starts) >= 2:
            gaps = [(starts[i] - starts[i - 1]).days for i in range(1, len(starts))]
            parts.append(f"typical cycle ~{round(sum(gaps) / len(gaps))} days")
    if symptoms:
        top = [s for s, _ in Counter(symptoms).most_common(4)]
        parts.append("frequent symptoms: " + ", ".join(top))
    return parts


def _supplement_line(cipher: FamilyCipher, supp: Supplement, fmt_time: Callable[[str], str]) -> str:
    try:
        p = json.loads(
            cipher.decrypt_str(
                supp.payload_ciphertext, context=supp.aad_context("payload_ciphertext")
            )
        )
    except Exception:  # noqa: BLE001 — skip an undecryptable row rather than fail the snapshot
        return "(unreadable)"
    name = p.get("name", "?")
    dose = " ".join(str(x) for x in [p.get("dose"), p.get("dose_unit")] if x)
    bits = [name]
    if dose:
        bits.append(dose)
    bits.append(f"({describe_schedule(effective_schedule(supp), fmt_time)})")
    return " ".join(bits)


def _treatment_line(cipher: FamilyCipher, cycle: TreatmentCycle) -> str:
    """One regimen, with WHERE IN THE COURSE the person is — that is the question people
    actually ask, and the schedule is Tier-0 so it costs nothing to answer."""
    data = json.loads(
        cipher.decrypt_str(
            cycle.payload_ciphertext, context=cycle.aad_context("payload_ciphertext")
        )
    )
    name = data.get("regimen") or "treatment"
    number, day = cycle_position(cycle, datetime.date.today())
    parts = [name, f"C{number}D{day}"]
    if cycle.cycles_planned:
        parts.append(f"cycle {number} of {cycle.cycles_planned}")
    parts.append(f"{cycle.cycle_length_days}-day cycles")
    parts.append(f"started {cycle.started_on.isoformat()}")
    return " — ".join(parts)


def _allergy_line(cipher: FamilyCipher, rec: MedicalRecord) -> str:
    title = cipher.decrypt_str(rec.title_ciphertext, context=rec.aad_context("title_ciphertext"))
    details = {}
    if rec.details_ciphertext:
        try:
            raw = cipher.decrypt_str(
                rec.details_ciphertext, context=rec.aad_context("details_ciphertext")
            )
            details = json.loads(raw)
        except Exception:  # noqa: BLE001
            details = {}
    extra = ", ".join(str(x) for x in [details.get("reaction"), details.get("severity")] if x)
    return f"{title} ({extra})" if extra else title


def _dated_title(cipher: FamilyCipher, rec: MedicalRecord) -> str:
    try:
        title = cipher.decrypt_str(
            rec.title_ciphertext, context=rec.aad_context("title_ciphertext")
        )
    except (*PRIVATE_UNREADABLE, InvalidTag):  # one damaged record must not hide the others
        return "(unreadable)"
    since = rec.occurred_on or rec.occurred_year
    return f"{title} ({since})" if since else title


def _immunization_lines(
    cipher: FamilyCipher, records: Sequence[MedicalRecord], events: Sequence[CalendarEvent]
) -> list[str]:
    lines = [_dated_title(cipher, rec) for rec in records]
    for ev in events:
        title = cipher.decrypt_str(ev.title_ciphertext, context=ev.aad_context("title_ciphertext"))
        lines.append(f"{title} ({ev.scheduled_for}, {ev.status.value})")
    return lines


def _analyte_of(result: LabResult, data: dict[str, Any]) -> str:
    """A result's real analyte key: a self-keyed family's column holds only a blind index,
    and the key itself rides the decrypted result."""
    if is_blinded(result.analyte) and data.get("analyte"):
        return str(data["analyte"])
    return result.analyte


def _analyte_label(analyte: str) -> str:
    """The catalog's human label for a Tier-0 analyte key ("hba1c" -> "HbA1c"), falling back to
    the key for custom slugs. Tier-0 lookup only — no decryption, nothing person-specific."""
    label = lab_catalog.CATALOG.get(analyte, {}).get("label")
    return str(label) if label else analyte.replace("_", " ")


#: How a result compares with its own range, in words. ``normal`` needs none.
_FLAG_TEXT = {
    ResultFlag.low: "low",
    ResultFlag.high: "high",
    ResultFlag.critical_low: "critically low",
    ResultFlag.critical_high: "critically high",
    ResultFlag.abnormal: "abnormal",
    ResultFlag.indeterminate: "no reference range",
}


def _panel_facts(
    cipher: FamilyCipher, panel: LabPanel, results: list[LabResult]
) -> tuple[str, list[Fact]]:
    """(panel name, one line per result). The caller needs the decrypted name for the citation —
    citing the Tier-0 catalog key showed the person "Lab panel: metabolic" for their own
    "Diabetes review"."""
    # decrypt_panel unwraps a self-keyed family's {panel_name, panel_type} envelope.
    name = decrypt_panel(cipher, panel, hydrate_orm=False).panel_name
    facts: list[Fact] = []
    for r in results:
        try:
            d = json.loads(
                cipher.decrypt_str(r.data_ciphertext, context=r.aad_context("data_ciphertext"))
            )
        except Exception:  # noqa: BLE001
            facts.append(Fact("A result that can't be read", None))
            continue
        value = d.get("value")
        if value is None:
            value = d.get("value_text")
        if value is None:
            continue
        # Derived on read like every other lab surface — the assistant must not describe a
        # REACTIVE serology as unflagged off a stale write-time `normal`.
        analyte = _analyte_of(r, d)
        flag = resolve_flag(d, analyte)
        text = f"{_analyte_label(analyte)} {_plain(value)} {d.get('unit') or ''}".strip()
        if flag in _FLAG_TEXT:
            text += f" ({_FLAG_TEXT[flag]})"
        facts.append(
            Fact(text, None if flag == ResultFlag.indeterminate else flag == ResultFlag.normal)
        )
    return name, facts


def _plain(value: Any) -> str:
    """A reported value as printed: no float noise and no trailing ".0"."""
    return f"{value:.10g}" if isinstance(value, float) else str(value)


def _rounded(value: float) -> str:
    """A measured or converted value at the precision a person reads it."""
    size = abs(value)
    if size and size < 1:
        return f"{value:.2g}"
    text = f"{value:,.{0 if size >= 1000 else 1 if size >= 10 else 2}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


# TWIN: web lib/schedule.ts METRIC_ACRONYMS / customMetricLabel ↔ Android ui/Metrics.kt ↔ iOS
# UI/Metrics.swift.
_METRIC_ACRONYMS = {
    "VO2MAX": "VO2 max",
    "SPO2": "SpO2",
    **{a: a for a in ("HRV", "SDNN", "RMSSD", "BBT", "BMI", "BMR", "BP", "VO2", "LDL", "HDL")},
}


def _metric_label(metric: MetricType, custom: str | None) -> str:
    """A series' name as the apps show it: a machine key is put into words, and a name somebody
    typed is left alone."""
    raw = (custom or "").strip() if metric == MetricType.other else metric.value
    if metric == MetricType.inr:
        return "INR"
    if not re.search(r"[_-]", raw) and (re.search(r"\s", raw) or raw != raw.lower()):
        return raw
    words = [_METRIC_ACRONYMS.get(w.upper(), w.lower()) for w in re.split(r"[\s_-]+", raw) if w]
    if not words:
        return raw or "Other"
    return " ".join([words[0][:1].upper() + words[0][1:], *words[1:]])


def _measurement_lines(measurements: Sequence[Any], user: User | None, timezone: str) -> list[str]:
    """The newest reading of each series, newest first, in the unit the account reads it in."""
    zone = zoneinfo.ZoneInfo(timezone)
    lines = []
    for m, reading in reversed(measurements):
        custom = getattr(m, "_raw_custom_metric", None) or m.custom_metric
        label = _metric_label(m.metric_type, custom)
        at = m.measured_at
        on = (at if at.tzinfo else at.replace(tzinfo=datetime.UTC)).astimezone(zone).date()
        p = measurement_computation(m, reading)
        if p is None:
            lines.append(f"{label} can't be shown, its unit needs a review ({on})")
            continue
        values = [v for v in (p.value, p.value2) if v is not None]
        unit = p.unit
        target = measurement_display_unit(
            m.metric_type.value,
            user.unit_system if user else None,
            user.country if user else None,
            user.temperature_unit if user else None,
        )
        if target and target != unit:
            converted = [
                c.value
                for v in values
                if (c := convert_metric_value(m.metric_type, v, unit, target)).value is not None
            ]
            if len(converted) == len(values):
                values, unit = converted, target
        shown = "/".join(_rounded(v) for v in values)
        lines.append(f"{label} {shown}{f' {unit}' if unit else ''} ({on})")
    return lines


def _hm(minutes: float) -> str:
    return f"{int(minutes) // 60}h{int(minutes) % 60:02d}m"


def _sleep_lines(cipher: FamilyCipher, nights: Sequence[SleepEntry]) -> list[str]:
    """Recent nights (duration + perceived quality) with the window average. The night's
    free-text ``journal`` is deliberately NOT included — the assistant gets the numbers, not
    the diary."""
    lines: list[str] = []
    durations: list[float] = []
    qualities: list[float] = []
    for entry in nights:
        try:
            raw = cipher.decrypt_str(
                entry.payload_ciphertext, context=entry.aad_context("payload_ciphertext")
            )
            p = sleep_payload_for_read(json.loads(raw))
        except Exception:  # noqa: BLE001, S112
            continue
        bits: list[str] = []
        # Only a device/reported asleep total is time asleep; a legacy or
        # bed/wake-only night's span is never stated as sleep.
        asleep = eligible_asleep_minutes(p)
        if asleep is not None:
            durations.append(float(asleep))
            bits.append(_hm(durations[-1]))
        if p.get("quality") is not None:
            qualities.append(float(p["quality"]))
            bits.append(f"quality {p['quality']}/5")
        if p.get("awakenings"):
            bits.append(f"{p['awakenings']} awakenings")
        if bits:
            lines.append(f"{entry.night_of.isoformat()} " + ", ".join(bits))
    if not lines:
        return []
    parts = [f"{len(lines)} nights logged"]
    if durations:
        parts.append(f"average {_hm(sum(durations) / len(durations))}")
    if qualities:
        parts.append(f"average quality {round(sum(qualities) / len(qualities), 1)}/5")
    return ["; ".join(parts), *lines]


def _workout_lines(cipher: FamilyCipher, sessions: Sequence[WorkoutSession]) -> list[str]:
    """Recent sessions (date, activity, title, duration/distance) plus how often they train.
    Only the session row is read: pulling every exercise + set would cost two more queries and
    be clipped away anyway — the per-exercise detail lives in the clinician report."""
    lines: list[str] = []
    for s in sessions:
        title = ""
        duration: float | None = None
        if s.payload_ciphertext:
            try:
                p = json.loads(
                    cipher.decrypt_str(
                        s.payload_ciphertext, context=s.aad_context("payload_ciphertext")
                    )
                )
                title = p.get("title") or ""
                duration = float(p["duration_min"]) if p.get("duration_min") else None
            except Exception:  # noqa: BLE001
                title, duration = "", None
        # Duration precedence follows the clients' twin, minus the summed-sets rung (no sets
        # loaded): a positive started/ended span > the logged duration > a route's moving time.
        if s.started_at and s.ended_at:
            span = (s.ended_at - s.started_at).total_seconds() / 60
            if span > 0:
                duration = span
        if duration is None and s.moving_seconds:
            duration = s.moving_seconds / 60
        bits = [s.performed_on.isoformat(), s.activity_type.replace("_", " ")]
        if title:
            bits.append(f'"{title}"')
        if duration:
            bits.append(f"{round(duration)} min")
        if s.total_distance_m:
            bits.append(f"{round(s.total_distance_m / 1000, 1)} km")
        lines.append(" ".join(bits))
    if not lines:
        return []
    # Rate over the span actually covered, so a capped fetch still describes itself honestly.
    span_days = (sessions[0].performed_on - sessions[-1].performed_on).days + 1
    rate = len(sessions) / max(span_days, 1) * 7
    head = f"{len(sessions)} sessions over the last {max(span_days, 1)} days (~{rate:.1f}/week)"
    return [head, *lines]


def _nutrition_lines(cipher: FamilyCipher, entries: Sequence[FoodEntry]) -> list[str]:
    """DAILY calorie/macro totals, not individual foods — a week of diary is hundreds of rows
    but only a handful of numbers worth grounding an answer in."""
    macros = ("calories", "protein_g", "carbs_g", "fat_g")
    totals: dict[datetime.date, dict[str, float]] = {}
    # Calories that were ESTIMATED (from a photo or a written description) rather than looked
    # up. Grounding an answer in numbers without saying which of them were guessed is how a
    # rough estimate gets quoted back as a measurement.
    estimated: dict[datetime.date, float] = {}
    for e in entries:
        try:
            p = json.loads(
                cipher.decrypt_str(
                    e.payload_ciphertext, context=e.aad_context("payload_ciphertext")
                )
            )
        except Exception:  # noqa: BLE001, S112
            continue
        nutrients = p.get("nutrients") or {}
        day = totals.setdefault(e.logged_on, dict.fromkeys(macros, 0.0))
        estimated.setdefault(e.logged_on, 0.0)
        for key in macros:
            try:
                day[key] += float(nutrients.get(key) or 0)
            except (TypeError, ValueError):
                continue
        source = getattr(e.source, "value", e.source)
        if source in ("text_estimate", "photo_estimate"):
            try:
                estimated[e.logged_on] += float(nutrients.get("calories") or 0)
            except (TypeError, ValueError):
                pass
    if not totals:
        return []
    lines = []
    for d, t in sorted(totals.items(), reverse=True):
        line = (
            f"{d.isoformat()} {round(t['calories'])} kcal (protein {round(t['protein_g'])}g, "
            f"carbs {round(t['carbs_g'])}g, fat {round(t['fat_g'])}g)"
        )
        share = estimated.get(d, 0.0) / t["calories"] if t["calories"] else 0.0
        if share >= 0.05:
            line += f" [~{round(share * 100)}% estimated]"
        lines.append(line)
    avg = round(sum(t["calories"] for t in totals.values()) / len(totals))
    head = f"{len(totals)} days logged, average {avg} kcal/day"
    total_kcal = sum(t["calories"] for t in totals.values())
    if total_kcal and sum(estimated.values()) / total_kcal >= 0.05:
        head += (
            ". Some of these figures were estimated from a photo or a description rather "
            "than measured or looked up, and are marked below"
        )
    return [head, *lines]
