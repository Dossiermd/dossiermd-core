"""``GET …/hub-series``: the series a person has data for.

Tier-0 aggregates wherever the domain allows (counts and first/last dates never need a
key). Decrypted only where a label or a Tier-1 discriminator requires it — supplement
names, episode kinds, check-in toggle keys — and each of those sections is SKIPPED (not
failed) if it would exceed the decrypt budget.
"""

from __future__ import annotations

import datetime
import json
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.assessment import Assessment
from app.models.checkin import DailyCheckin
from app.models.dose import DoseLog
from app.models.episode import Episode
from app.models.exercise import WorkoutSession
from app.models.journal import JournalEntry
from app.models.lab import LabResult
from app.models.measurement import Measurement, MeasurementChunk, MetricType, promoted_metric_for
from app.models.nutrition import FoodEntry
from app.models.sleep import SleepEntry
from app.models.supplement import Supplement, SupplementIntake
from app.schemas.hubs import HubSeriesOut, SeriesRef
from app.security.envelope import PRIVATE_UNREADABLE, FamilyCipher
from app.security.tno_metadata import index_values_with_cipher
from app.services import questionnaire_catalog
from app.services.checkin import decrypt_checkin
from app.services.hubs.context import DecryptBudget, TileError
from app.services.hubs.labs import analyte_names
from app.services.hubs.metrics import is_cumulative_metric, metric_label
from app.services.hubs.series import nutrient_unit
from app.services.measurement import chunks_available, listed_once, sealed_series_names
from app.services.supplement import decrypt_payload as decrypt_supplement

MACRO_KEYS = ("calories", "protein_g", "carbs_g", "fat_g", "fiber_g", "sugar_g", "sodium_mg")


def _dt(v: Any) -> datetime.datetime | None:
    if v is None:
        return None
    if isinstance(v, datetime.datetime):
        return v if v.tzinfo else v.replace(tzinfo=datetime.UTC)
    return datetime.datetime.combine(v, datetime.time(12), tzinfo=datetime.UTC)


def _out(
    domain: Any,
    key: Any,
    field: Any,
    label: Any,
    unit: Any,
    grain: Any,
    cumulative: Any,
    count: Any,
    first: Any,
    last: Any,
) -> HubSeriesOut:
    return HubSeriesOut(
        ref=SeriesRef(domain=domain, key=key, field=field),
        label=label,
        unit=unit,
        native_grain=grain,
        cumulative=cumulative,
        count=int(count),
        first_at=_dt(first),
        last_at=_dt(last),
    )


async def _measurements(
    session: Any, cipher: FamilyCipher, family_id: Any, member_id: Any
) -> list[HubSeriesOut]:
    # A custom series is stored under a blind index of its name.
    names = await sealed_series_names(session, family_id, member_id, cipher)
    agg: dict[tuple[MetricType, str | None], list[Any]] = {}

    def merge(metric: Any, custom: Any, n: Any, first: Any, last: Any, unit: Any) -> None:
        custom = names.get(custom, custom)
        promoted = promoted_metric_for(custom) if metric == MetricType.other else None
        key = (promoted, None) if promoted else (metric, custom)
        cur = agg.setdefault(key, [0, None, None, None])
        cur[0] += n
        first_at, last_at = _dt(first), _dt(last)
        if first_at is not None and (cur[1] is None or first_at < cur[1]):
            cur[1] = first_at
        if last_at is not None and (cur[2] is None or last_at > cur[2]):
            cur[2] = last_at
        cur[3] = cur[3] or unit

    rows = await session.execute(
        select(
            Measurement.metric_type,
            Measurement.custom_metric,
            func.count(),
            func.min(Measurement.measured_at),
            func.max(Measurement.measured_at),
            func.max(Measurement.unit),
        )
        .where(
            Measurement.family_id == family_id, Measurement.member_id == member_id, listed_once()
        )
        .group_by(Measurement.metric_type, Measurement.custom_metric)
    )
    for metric, custom, n, first, last, unit in rows.all():
        merge(metric, custom, n, first, last, unit)
    if await chunks_available(session):
        crows = await session.execute(
            select(
                MeasurementChunk.metric_type,
                MeasurementChunk.custom_metric,
                func.sum(MeasurementChunk.count),
                func.min(MeasurementChunk.start_at),
                func.max(MeasurementChunk.end_at),
                func.max(MeasurementChunk.unit),
            )
            .where(MeasurementChunk.family_id == family_id, MeasurementChunk.member_id == member_id)
            .group_by(MeasurementChunk.metric_type, MeasurementChunk.custom_metric)
        )
        for metric, custom, n, first, last, unit in crows.all():
            merge(metric, custom, int(n or 0), first, last, unit)
    out: list[HubSeriesOut] = []
    for (metric, custom), (n, first, last, unit) in sorted(
        agg.items(), key=lambda kv: (kv[0][0].value, kv[0][1] or "")
    ):
        if metric == MetricType.other and not custom:
            continue
        key = f"other:{custom}" if metric == MetricType.other else metric.value
        label = metric_label(metric, custom)
        cum = is_cumulative_metric(metric, custom)
        out.append(_out("measurement", key, "value", label, unit, "reading", cum, n, first, last))
        if metric == MetricType.blood_pressure:
            out.append(
                _out(
                    "measurement",
                    key,
                    "value2",
                    f"{label} (diastolic)",
                    unit,
                    "reading",
                    False,
                    n,
                    first,
                    last,
                )
            )
    return out


async def list_series(
    session: AsyncSession,
    cipher: FamilyCipher,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    *,
    journal_readable: bool,
    budget: DecryptBudget,
) -> list[HubSeriesOut]:
    out = await _measurements(session, cipher, family_id, member_id)
    own = (Supplement.family_id == family_id, Supplement.member_id == member_id)

    names = await analyte_names(session, cipher, family_id, member_id)
    for stored, n, first, last in (
        await session.execute(
            select(
                LabResult.analyte,
                func.count(),
                func.min(LabResult.collected_on),
                func.max(LabResult.collected_on),
            )
            .where(LabResult.family_id == family_id, LabResult.member_id == member_id)
            .group_by(LabResult.analyte)
        )
    ).all():
        if (analyte := names.get(stored)) is None:
            continue
        out.append(
            _out(
                "lab",
                analyte,
                None,
                analyte.replace("_", " ").capitalize(),
                None,
                "reading",
                False,
                n,
                first,
                last,
            )
        )

    supps = list((await session.execute(select(Supplement).where(*own))).scalars())
    try:
        budget.charge(len(supps))
        counts = (
            dict(
                (
                    await session.execute(
                        select(SupplementIntake.supplement_id, func.count())
                        .where(
                            SupplementIntake.supplement_id.in_([s.id for s in supps]),
                            SupplementIntake.status == "taken",
                        )
                        .group_by(SupplementIntake.supplement_id)
                    )
                ).all()
            )
            if supps
            else {}
        )
        for s in supps:
            try:
                name = decrypt_supplement(cipher, s).get("name") or "Supplement"
            except PRIVATE_UNREADABLE:
                continue
            out.append(
                _out(
                    "supplement",
                    str(s.id),
                    "intakes",
                    name,
                    "doses",
                    "day",
                    True,
                    counts.get(s.id, 0),
                    s.started_on,
                    s.ended_on,
                )
            )
    except TileError:
        pass

    for kind, n, first, last in (
        await session.execute(
            select(
                DoseLog.kind, func.count(), func.min(DoseLog.taken_at), func.max(DoseLog.taken_at)
            )
            .where(DoseLog.family_id == family_id, DoseLog.member_id == member_id)
            .group_by(DoseLog.kind)
        )
    ).all():
        out.append(
            _out(
                "dose",
                kind,
                "amount",
                f"{kind.capitalize()} amount",
                None,
                "reading",
                True,
                n,
                first,
                last,
            )
        )
        out.append(
            _out(
                "dose",
                kind,
                "count",
                f"{kind.capitalize()} doses",
                "doses",
                "reading",
                True,
                n,
                first,
                last,
            )
        )

    n, first, last = (
        await session.execute(
            select(
                func.count(), func.min(SleepEntry.night_of), func.max(SleepEntry.night_of)
            ).where(SleepEntry.family_id == family_id, SleepEntry.member_id == member_id)
        )
    ).one()
    if n:
        for field, label, unit in (
            ("duration", "Sleep duration", "min"),
            ("quality", "Sleep quality", "/5"),
            ("efficiency", "Sleep efficiency", "%"),
        ):
            out.append(_out("sleep", "night", field, label, unit, "day", False, n, first, last))

    if journal_readable:
        n, first, last = (
            await session.execute(
                select(
                    func.count(),
                    func.min(JournalEntry.entry_date),
                    func.max(JournalEntry.entry_date),
                ).where(JournalEntry.family_id == family_id, JournalEntry.member_id == member_id)
            )
        ).one()
        if n:
            out.append(_out("mood", "journal", "mood", "Mood", None, "day", False, n, first, last))

    n, first, last = (
        await session.execute(
            select(
                func.count(), func.min(FoodEntry.logged_on), func.max(FoodEntry.logged_on)
            ).where(FoodEntry.family_id == family_id, FoodEntry.member_id == member_id)
        )
    ).one()
    if n:
        for key in MACRO_KEYS:
            out.append(
                _out(
                    "nutrition",
                    key,
                    None,
                    key.replace("_", " ").capitalize(),
                    nutrient_unit(key),
                    "day",
                    True,
                    n,
                    first,
                    last,
                )
            )

    n, first, last = (
        await session.execute(
            select(
                func.count(),
                func.min(WorkoutSession.performed_on),
                func.max(WorkoutSession.performed_on),
            ).where(WorkoutSession.family_id == family_id, WorkoutSession.member_id == member_id)
        )
    ).one()
    if n:
        out.append(
            _out(
                "exercise",
                "activity",
                "active_minutes",
                "Active minutes",
                "min",
                "day",
                True,
                n,
                first,
                last,
            )
        )
        out.append(
            _out(
                "exercise",
                "activity",
                "sessions",
                "Workouts",
                "sessions",
                "day",
                True,
                n,
                first,
                last,
            )
        )

    episodes = list(
        (
            await session.execute(
                select(Episode).where(
                    Episode.family_id == family_id, Episode.member_id == member_id
                )
            )
        ).scalars()
    )
    try:
        budget.charge(len(episodes))
        by_kind: dict[str, list[Any]] = {}
        for e in episodes:
            kind = json.loads(
                cipher.decrypt_str(
                    e.payload_ciphertext, context=e.aad_context("payload_ciphertext")
                )
            ).get("kind")
            if kind:
                cur = by_kind.setdefault(kind, [0, e.started_at, e.started_at])
                cur[0] += 1
                cur[1] = min(cur[1], e.started_at)
                cur[2] = max(cur[2], e.started_at)
        for kind, (n, first, last) in sorted(by_kind.items()):
            out.append(
                _out(
                    "episode",
                    kind,
                    "count",
                    kind.replace("_", " ").capitalize(),
                    "episodes",
                    "day",
                    True,
                    n,
                    first,
                    last,
                )
            )
    except TileError:
        pass

    checkins = list(
        (
            await session.execute(
                select(DailyCheckin).where(
                    DailyCheckin.family_id == family_id, DailyCheckin.member_id == member_id
                )
            )
        ).scalars()
    )
    try:
        budget.charge(len(checkins))
        if checkins:
            first = min(c.logged_on for c in checkins)
            last = max(c.logged_on for c in checkins)
            stress = 0
            toggles: dict[str, int] = {}
            for c in checkins:
                p = decrypt_checkin(cipher, c)
                if p.get("stress") is not None:
                    stress += 1
                for k, v in (p.get("toggles") or {}).items():
                    if v:
                        toggles[k] = toggles.get(k, 0) + 1
            if stress:
                out.append(
                    _out(
                        "checkin", "stress", None, "Stress", None, "day", False, stress, first, last
                    )
                )
            for k in sorted(toggles):
                out.append(
                    _out(
                        "checkin",
                        k,
                        None,
                        k.replace("_", " ").capitalize(),
                        None,
                        "day",
                        False,
                        len(checkins),
                        first,
                        last,
                    )
                )
    except TileError:
        pass

    questionnaires = {
        stored: key
        for key in questionnaire_catalog.CATALOG
        for stored in index_values_with_cipher(cipher, "questionnaire_key", key)
    }
    for stored, n, first, last in (
        await session.execute(
            select(
                Assessment.questionnaire_key,
                func.count(),
                func.min(Assessment.taken_on),
                func.max(Assessment.taken_on),
            )
            .where(Assessment.family_id == family_id, Assessment.member_id == member_id)
            .group_by(Assessment.questionnaire_key)
        )
    ).all():
        if (key := questionnaires.get(stored)) is None:
            continue
        out.append(
            _out("assessment", key, "score", key.upper(), None, "reading", False, n, first, last)
        )
    return out
