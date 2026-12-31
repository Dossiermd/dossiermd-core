"""Glance tile resolvers. Each resolver takes
``(ctx, tile, win)`` and returns a TileResult via ``envelope``; raising ``TileError`` sets a
non-ok status. ``RESOLVERS`` is read by ``resolve.py``."""

from __future__ import annotations

import contextlib
import datetime
import uuid
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import func, select

from app.models.annotation import MeasurementAnnotation
from app.models.audit import ActorType
from app.models.family import FamilyMember
from app.models.journal import JournalEntry
from app.models.measurement import MetricType
from app.models.metric_range import MetricRange
from app.models.nutrition import NUTRIENTS
from app.models.schedule import CalendarEvent, EventStatus
from app.models.sleep import SleepEntry
from app.models.supplement import Supplement, SupplementIntake
from app.schemas import EventOut, FoodNutrientInterpretationOut, SupplementIntakeOut, SupplementOut
from app.schemas.hubs import (
    Band,
    ChartMarker,
    MoodPoint,
    SeriesData,
    StatData,
    TileDetail,
    TileResult,
)
from app.schemas.measurement_summary import ResolvedRangeOut, SeriesSummaryOut
from app.security.envelope import PRIVATE_UNREADABLE
from app.security.tno_metadata import (
    custom_metric_values_with_cipher,
    hydrate_custom_metric_with_cipher,
)
from app.services.hubs.context import ResolveContext, TileError, envelope
from app.services.hubs.grain import RAW_TIR_DAYS, SPARSE_READINGS, can_render_buckets
from app.services.hubs.metrics import (
    is_cumulative_metric,
    metric_label,
    modal_unit,
    require_single_unit,
)
from app.services.hubs.series import (
    _aware,
    counted_by_local_day,
    counted_in_buckets,
    coverage,
    load_measurement,
    load_points,
    measurement_spec,
    measurement_summary_for,
    raw_excluded,
    read_raw,
    series_payload,
    window_buckets,
)
from app.services.hubs.windows import Win, forward_window, previous_window
from app.services.measurement import MeasurementReadTooLarge, measurement_computation, read_series
from app.services.measurement_policy import (
    classify_component,
    classify_range,
    component_band_complete,
    component_reference_reason,
    resolve_measurement_policy,
)
from app.services.measurement_summary import load_policy_context
from app.services.measurement_window import inclusive_instant_successor
from app.services.schedule import public_event_filters
from app.services.supplement import list_supplements


async def resolve_note(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    # The text is in the layout itself; nothing to resolve.
    return envelope(tile, win, "ok")


RESOLVERS = {"note": resolve_note}


def resolved_band(range_: ResolvedRangeOut | None) -> Band | None:
    if range_ is None:
        return None
    primary = component_reference_reason(range_, field="value") is None
    secondary = component_reference_reason(range_, field="value2") is None
    band = Band(
        low=range_.low if primary else None,
        high=range_.high if primary else None,
        low2=range_.value2_low if secondary else None,
        high2=range_.value2_high if secondary else None,
        target=range_.target if range_.states.target == "available" else None,
    )
    return band if any(v is not None for v in band.model_dump().values()) else None


async def band_for(
    ctx: ResolveContext, metric: MetricType, custom: str | None, unit: str | None
) -> Band | None:
    # Chart availability depends only on policy, never on loading a full summary.
    key = ("measurement_policy_context", ctx.family_id, ctx.member_id, ctx.tz.key, ctx.mode)
    if key not in ctx.memo:
        ctx.memo[key] = await load_policy_context(
            ctx.session,
            family_id=ctx.family_id,
            member_id=ctx.member_id,
            cipher=ctx.cipher,
            as_of=ctx.now.astimezone(ctx.tz),
            charge=ctx.budget.charge,
        )
    stmt = select(MetricRange).where(
        MetricRange.family_id == ctx.family_id,
        MetricRange.member_id == ctx.member_id,
        MetricRange.metric_type == metric,
    )
    stmt = (
        stmt.where(MetricRange.custom_metric.is_(None))
        if custom is None
        else stmt.where(
            MetricRange.custom_metric.in_(custom_metric_values_with_cipher(ctx.cipher, custom))
        )
    )
    override = (await ctx.session.execute(stmt)).scalars().first()
    if override is not None:
        hydrate_custom_metric_with_cipher(ctx.cipher, override)
    policy = resolve_measurement_policy(metric, unit, override, ctx.memo[key], custom_metric=custom)
    return resolved_band(policy.resolved_range)


async def annotation_markers(
    ctx: ResolveContext, metric: MetricType, custom: str | None, win: Win
) -> list[ChartMarker]:
    stmt = select(MeasurementAnnotation).where(
        MeasurementAnnotation.family_id == ctx.family_id,
        MeasurementAnnotation.member_id == ctx.member_id,
        MeasurementAnnotation.metric_type == metric,
        MeasurementAnnotation.at >= win.start,
        MeasurementAnnotation.at <= win.end,
    )
    if custom is not None:
        stmt = stmt.where(
            MeasurementAnnotation.custom_metric.in_(
                custom_metric_values_with_cipher(ctx.cipher, custom)
            )
        )
    rows = list((await ctx.session.execute(stmt.order_by(MeasurementAnnotation.at))).scalars())
    ctx.budget.charge(len(rows))
    return [
        ChartMarker(
            kind="annotation",
            at=_aware(a.at),
            # A note is free text that can name a condition: egress keeps the marker, not the words.
            label=None
            if ctx.mode == "egress"
            else ctx.cipher.decrypt_str(
                a.note_ciphertext, context=a.aad_context("note_ciphertext")
            ),
        )
        for a in rows
    ]


async def regimen_rows(
    ctx: ResolveContext,
    win: Win,
    *,
    ids: list[uuid.UUID] | None = None,
    kind: str | None = None,
    include_inactive: bool = True,
    exclude_private: bool = False,
) -> tuple[list[SupplementOut], list[SupplementIntakeOut]]:
    """Supplements (+ intakes in the window) for regimen lanes and adherence. Egress mode
    drops every exclude_from_processing item at the SQL layer (invariant 1)."""
    exclude_private = exclude_private or ctx.mode == "egress"
    # Count before decrypting, including rows later narrowed by the named-id filter.
    filters = [Supplement.family_id == ctx.family_id, Supplement.member_id == ctx.member_id]
    if kind is not None:
        filters.append(Supplement.kind == kind)
    if not include_inactive:
        filters.append(Supplement.active.is_(True))
    if exclude_private:
        filters.append(Supplement.exclude_from_processing.is_(False))
    ctx.budget.charge(
        int(
            (
                await ctx.session.execute(
                    select(func.count()).select_from(Supplement).where(*filters)
                )
            ).scalar_one()
        )
    )
    supps = await list_supplements(
        ctx.session,
        ctx.family_id,
        ctx.member_id,
        include_inactive,
        ctx.principal,
        ctx.today,
        kind=kind,
        exclude_private=exclude_private,
        now=ctx.now,
        cipher=ctx.cipher,
        include_supply=False,  # no hub tile shows supply, so no mode ever reads the ledger
    )
    if ids:
        wanted = set(ids)
        supps = [s for s in supps if s.id in wanted]
    if ctx.mode == "egress":
        # Identity/dose fields allowed by report_share stay; source-record prose does not.
        supps = [
            s.model_copy(
                update={
                    "notes": None,
                    "storage": None,
                    "timing": None,
                    "source_url": None,
                    "unii_display": None,
                    "nutrients": {
                        key: value for key, value in s.nutrients.items() if key in NUTRIENTS
                    },
                }
            )
            for s in supps
        ]
    start_d, end_d = win.dates(ctx.tz)
    rows = []
    if supps:
        rows = list(
            (
                await ctx.session.execute(
                    select(SupplementIntake)
                    .where(
                        SupplementIntake.supplement_id.in_([s.id for s in supps]),
                        SupplementIntake.status == "taken",
                        SupplementIntake.taken_on >= start_d,
                        SupplementIntake.taken_on <= end_d,
                    )
                    .order_by(SupplementIntake.taken_on)
                )
            ).scalars()
        )
    ctx.budget.charge(len(rows))
    intakes: list[SupplementIntakeOut] = []
    for r in rows:
        out = SupplementIntakeOut.model_validate(r)
        out.dose = None
        if r.dose_ciphertext:
            with contextlib.suppress(*PRIVATE_UNREADABLE):
                out.dose = ctx.cipher.decrypt(
                    r.dose_ciphertext, context=r.aad_context("dose_ciphertext")
                ).decode()
        intakes.append(out)
    return supps, intakes


async def private_regimen_readable(ctx: ResolveContext) -> bool:
    """Twin: regimenOverlay.ts includePrivate — only self in-app, complete archives."""
    if ctx.mode == "archive":
        return True
    if ctx.mode != "app" or ctx.principal.actor_type != ActorType.user:
        return False
    member = await ctx.session.get(FamilyMember, ctx.member_id)
    return bool(
        member is not None
        and member.family_id == ctx.family_id
        and member.user_id is not None
        and str(member.user_id) == ctx.principal.actor_id
    )


async def resolve_chart(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    if tile.ref.domain != "measurement":
        raise TileError("unavailable", "reference_missing")
    ms = await load_measurement(ctx, tile.ref, win)
    used = ms.window or win
    payload = series_payload(ctx, ms, tile.ref)
    band = await band_for(ctx, ms.metric, ms.custom, ms.unit)
    markers = await annotation_markers(ctx, ms.metric, ms.custom, used) if tile.annotations else []
    extra: dict[str, Any] = {}
    if tile.regimen:
        include_private = await private_regimen_readable(ctx)
        supps, intakes = await regimen_rows(ctx, used, exclude_private=not include_private)
        extra = {"supplements": supps, "intakes": intakes}
    return envelope(
        tile,
        used,
        "ok" if payload.points else "empty",
        series=SeriesData(series=[payload], markers=markers, band=band),
        **extra,
    )


RESOLVERS["chart"] = resolve_chart


@dataclass
class Agg:
    n: int = 0
    total: float = 0.0
    lo: float | None = None
    hi: float | None = None

    def add(self, v: float) -> None:
        self.n += 1
        self.total += v
        self.lo = v if self.lo is None else min(self.lo, v)
        self.hi = v if self.hi is None else max(self.hi, v)

    @property
    def mean(self) -> float | None:
        return self.total / self.n if self.n else None


@dataclass
class StatValue:
    value: float | None = None
    value2: float | None = None
    unit: str | None = None
    n: int = 0
    latest_at: datetime.datetime | None = None
    band: Band | None = None
    in_range: str | None = None
    measurement_summary: SeriesSummaryOut | None = None
    status: str | None = None
    reason: str | None = None


def _pick(stat: str, agg: Agg) -> float | None:
    return {
        "mean": agg.mean,
        "min": agg.lo,
        "max": agg.hi,
        "count": float(agg.n) if agg.n else None,
    }[stat]


async def _measurement_stat(ctx: ResolveContext, ref: Any, stat: str, win: Win) -> StatValue:
    metric, custom = measurement_spec(ref.key)
    if win.span_days > RAW_TIR_DAYS and stat != "in_range_pct":
        return await _long_measurement_stat(ctx, ref, stat, win)
    summary = await measurement_summary_for(ctx, metric, custom, win)
    if summary is None:
        return StatValue()
    range_ = cast(ResolvedRangeOut, summary.resolved_range)
    second = ref.field == "value2"
    component = summary.value2 if second else summary
    daily = summary.daily_totals if not second else None
    if daily and not daily.days_logged:
        return StatValue()  # only readings another source replaces: no day has a total
    n = daily.days_logged if daily else component.n if component else 0
    latest = summary.latest
    result = StatValue(
        unit=summary.unit,
        n=n,
        latest_at=latest.measured_at if latest else None,
        band=resolved_band(summary.resolved_range),
        measurement_summary=summary,
    )
    if stat == "latest":
        if summary.latest_observation_excluded:
            result.status = "unavailable"
        elif second and (latest is None or latest.value2 is None):
            result.status, result.reason = "unavailable", "missing_pair"
        elif latest:
            result.value = daily.last if daily else latest.value2 if second else latest.value
            if daily:
                # The newest reading can be one another source replaces: date the total by a
                # reading it counts.
                day = datetime.timedelta(days=1)
                counted = await counted_by_local_day(
                    ctx, metric, custom, Win(max(win.start, latest.measured_at - day), win.end)
                )
                result.latest_at = counted[-1].at if counted else None
            result.value2 = latest.value2 if not second and not daily else None
    elif stat == "in_range_pct":
        result.unit = "%"
        shares = component.percentages if component else None
        counts = component.counts if component else None
        result.n = counts.denominator if counts else n
        if metric == MetricType.blood_pressure and not second and counts is None:
            result.n = summary.value2.n if summary.value2 else 0
        if shares is None:
            fields = (
                ("value2",)
                if second
                else ("value", "value2")
                if metric == MetricType.blood_pressure
                else ("value",)
            )
            unavailable = any(not component_band_complete(range_, field=field) for field in fields)
            result.status, result.reason = (
                ("unavailable", "no_reference_band")
                if unavailable
                else ("insufficient", "not_enough_readings")
            )
        else:
            result.value = shares.within
    else:
        result.value = float(n) if stat == "count" else getattr(daily or component, stat, None)
        if stat == "count":
            result.unit = None
    if summary.n == 0 and summary.excluded_unconvertible:
        result.status = "unavailable"
    if (
        result.value is not None
        and (stat == "latest" or (stat == "mean" and n >= SPARSE_READINGS))
        and not daily
        and (
            stat != "mean"
            or metric != MetricType.blood_pressure
            or second
            or (summary.value2 is not None and summary.value2.n >= SPARSE_READINGS)
        )
    ):
        category = (
            classify_component(result.value, range_, field="value2")
            if second
            else classify_range(
                result.value,
                latest.value2
                if stat == "latest" and latest
                else summary.value2.mean
                if summary.value2
                else None,
                range_,
                paired=metric == MetricType.blood_pressure,
            )
        )
        result.in_range = category
    return result


async def _long_measurement_stat(ctx: ResolveContext, ref: Any, stat: str, win: Win) -> StatValue:
    """Exact descriptive values only; never derive verdicts/shares from buckets."""
    metric, custom = measurement_spec(ref.key)
    second = ref.field == "value2"
    cumulative = is_cumulative_metric(metric, custom) and not second
    if stat == "latest" and not cumulative:
        try:
            rows = await read_series(
                ctx.session,
                family_id=ctx.family_id,
                member_id=ctx.member_id,
                metric_type=metric,
                custom_metric=custom,
                cipher=ctx.cipher,
                start=win.start,
                end=inclusive_instant_successor(win.end),
                limit=1,
                charge=ctx.budget.charge,
            )
        except MeasurementReadTooLarge as exc:
            raise TileError("unavailable", "too_much_data") from exc
        if rows.exploded_truncated:
            raise TileError("unavailable", "too_much_data")
        if not rows.items:
            return StatValue()
        row, reading = rows.items[-1]
        value = measurement_computation(row, reading)
        if value is None:
            raise TileError("unavailable", excluded=1)
        if second and value.value2 is None:
            raise TileError("unavailable", "missing_pair")
        return StatValue(
            value.value2 if second else value.value,
            None if second else value.value2,
            value.unit,
            1,
            _aware(row.measured_at),
        )

    agg = Agg()
    days: dict[datetime.date, float] = {}
    if can_render_buckets(await coverage(ctx)):
        # Hour buckets preserve local-day ownership; split midnight-straddling hours
        # with raw reads for fractional-offset zones. UTC totals use day buckets.
        grain = "hour" if cumulative and ctx.tz.key != "UTC" else "day"
        buckets, mixed = await window_buckets(ctx, metric, custom, grain, win)
        if mixed:
            raise TileError("unavailable")
        unit = modal_unit(b.unit for b in buckets)
        for b in buckets:
            n, total, low, high = (
                (b.count2, b.total2, b.lo2, b.hi2) if second else (b.count, b.total, b.lo, b.hi)
            )
            if not n or total is None:
                continue
            if cumulative:
                end = b.at + datetime.timedelta(hours=1) - datetime.timedelta(microseconds=1)
                if grain == "hour" and ctx.local_date(b.at) != ctx.local_date(end):
                    # Only a bucket that mixes sources needs its whole day read again.
                    read = read_raw if b.all_counted else counted_in_buckets
                    for r in await read(
                        ctx, metric, custom, max(win.start, b.at), min(win.end, end)
                    ):
                        day = ctx.local_date(r.at)
                        days[day] = days.get(day, 0) + r.value
                else:
                    day = ctx.local_date(b.at)
                    days[day] = days.get(day, 0) + total
            else:
                agg.n += n
                agg.total += total
                agg.lo = low if agg.lo is None else min(agg.lo, cast(float, low))
                agg.hi = high if agg.hi is None else max(agg.hi, cast(float, high))
    else:
        # A missing/rebuilding cache may use the complete bounded raw window, never
        # the chart loader's shortened fallback or a mean of plotted points.
        readings = await read_raw(ctx, metric, custom, win.start, win.end)
        require_single_unit(metric, (r.unit for r in readings))
        unit = modal_unit(r.unit for r in readings)
        if cumulative:
            readings = await counted_by_local_day(ctx, metric, custom, win)
        for r in readings:
            value = r.value2 if second else r.value
            if value is None:
                continue
            if cumulative:
                day = ctx.local_date(r.at)
                days[day] = days.get(day, 0) + value
            else:
                agg.add(value)
    if cumulative:
        for value in days.values():
            agg.add(value)
    value = (
        days[max(days)]
        if stat == "latest" and days
        else _pick(stat, agg)
        if stat != "latest"
        else None
    )
    return StatValue(value=value, unit=None if stat == "count" else unit, n=agg.n)


async def compute_stat(ctx: ResolveContext, ref: Any, stat: str, win: Win) -> StatValue:
    if ref.domain == "measurement":
        key = ("stat", ref.key, ref.field, stat, win.start, win.end)
        if key not in ctx.memo:
            ctx.memo[key] = await _measurement_stat(ctx, ref, stat, win)
        value = cast(StatValue, ctx.memo[key])
        if value.status is not None:
            raise TileError(
                value.status,
                value.reason,
                excluded=value.measurement_summary.excluded_unconvertible
                if value.measurement_summary
                else None,
            )
        return value
    if stat == "in_range_pct":
        raise TileError("unavailable", "no_reference_band")  # bands exist for measurements only
    ps = await load_points(ctx, ref, win)
    if not ps.points:
        return StatValue()
    if stat == "latest":
        at, v = ps.points[-1]
        return StatValue(v, None, ps.unit, len(ps.points), at)
    agg = Agg()
    for _at, v in ps.points:
        agg.add(v)
    return StatValue(
        _pick(stat, agg), None, ps.unit if stat != "count" else None, agg.n, ps.points[-1][0]
    )


async def stat_label(ctx: ResolveContext, ref: Any, win: Win) -> str:
    """The series' display label (StatData.label)."""
    if ref.domain == "measurement":
        metric, custom = measurement_spec(ref.key)
        return metric_label(metric, custom, field=ref.field)
    return (await load_points(ctx, ref, win)).label  # memoised: no second decrypt


async def stat_nutrient_interpretation(
    ctx: ResolveContext, ref: Any, win: Win
) -> FoodNutrientInterpretationOut | None:
    """A nutrition stat's daily food metadata; memoised load, no second decrypt."""
    if ref.domain != "nutrition":
        return None
    meta = (await load_points(ctx, ref, win)).interpretation
    return FoodNutrientInterpretationOut.model_validate(meta) if meta else None


def require_comparable_stats(ref: Any, first: StatValue, second: StatValue) -> None:
    if not first.n or not second.n:
        return
    if ref.domain == "measurement":
        metric, _ = measurement_spec(ref.key)
        require_single_unit(metric, (first.unit, second.unit))
    elif first.unit != second.unit:
        raise TileError("unavailable")


async def resolve_stat(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    cur = (
        await _measurement_stat(ctx, tile.ref, tile.stat, win)
        if tile.ref.domain == "measurement"
        else await compute_stat(ctx, tile.ref, tile.stat, win)
    )
    extra = {"measurement_summary": cur.measurement_summary}
    if cur.status is not None:
        return envelope(
            tile,
            win,
            cur.status,
            cur.reason,
            detail=TileDetail(excluded=cur.measurement_summary.excluded_unconvertible)
            if cur.measurement_summary and cur.measurement_summary.excluded_unconvertible
            else None,
            measurement_summary=cur.measurement_summary,
        )
    data = StatData(
        stat=tile.stat,
        label=await stat_label(ctx, tile.ref, win),
        value=cur.value,
        value2=cur.value2,
        unit=cur.unit,
        n=cur.n,
        in_range=cur.in_range,
        band=cur.band,
        latest_at=cur.latest_at,
        nutrient_interpretation=await stat_nutrient_interpretation(ctx, tile.ref, win),
    )
    excluded = 0
    if tile.ref.domain == "measurement":
        metric, custom = measurement_spec(tile.ref.key)
        excluded = ctx.memo.get(
            ("window_excluded", metric, custom, win.start, win.end),
            raw_excluded(ctx, metric, custom, win.start, win.end),
        )
    if cur.measurement_summary is not None:
        excluded = cur.measurement_summary.excluded_unconvertible
    detail = TileDetail(excluded=excluded) if excluded else None
    if excluded and (cur.n == 0 or cur.value is None):
        return envelope(tile, win, "unavailable", detail=detail, **extra)
    if cur.n == 0 or cur.value is None:
        return envelope(tile, win, "empty", stat=data, **extra)
    if tile.compare != "previous_period":
        return envelope(tile, win, "ok", detail=detail, stat=data, **extra)
    prev = (
        await _measurement_stat(ctx, tile.ref, tile.stat, previous_window(win, tz=ctx.tz))
        if tile.ref.domain == "measurement"
        else await compute_stat(ctx, tile.ref, tile.stat, previous_window(win, tz=ctx.tz))
    )
    if prev.status == "unavailable":
        return envelope(tile, win, prev.status, prev.reason, **extra)
    require_comparable_stats(tile.ref, prev, cur)
    data.previous, data.previous_value2, data.previous_n = prev.value, prev.value2, prev.n
    if cur.n < SPARSE_READINGS or prev.n < SPARSE_READINGS or prev.value is None:
        return envelope(
            tile,
            win,
            "insufficient",
            "not_enough_readings",
            TileDetail(have=min(cur.n, prev.n), need=SPARSE_READINGS, excluded=excluded or None),
            stat=data,
            **extra,
        )
    data.delta = cur.value - prev.value
    return envelope(tile, win, "ok", detail=detail, stat=data, **extra)


RESOLVERS["stat"] = resolve_stat


async def resolve_adherence(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    ids = list(tile.supplement_ids) or None
    supps, intakes = await regimen_rows(
        ctx, win, ids=ids, kind=tile.item_kind, include_inactive=ids is not None
    )
    if not supps:
        if ids and ctx.mode == "egress":
            raise TileError("forbidden", "private_item")  # every named item is private
        return envelope(tile, win, "empty", supplements=[], intakes=[])
    return envelope(tile, win, "ok", supplements=supps, intakes=intakes)


async def resolve_sleep(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    from app.api.sleep import _out as sleep_out
    from app.services.sleep import decrypt_sleep

    start_d, end_d = win.dates(ctx.tz)
    rows = list(
        (
            await ctx.session.execute(
                select(SleepEntry)
                .where(
                    SleepEntry.family_id == ctx.family_id,
                    SleepEntry.member_id == ctx.member_id,
                    SleepEntry.night_of >= start_d,
                    SleepEntry.night_of <= end_d,
                )
                .order_by(SleepEntry.night_of)
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))
    entries = [
        sleep_out(r, decrypt_sleep(ctx.cipher, r)).model_copy(
            update={"journal": None, "synced_night_of": None}
        )
        for r in rows
    ]
    if ctx.mode == "egress":
        # SleepStage's documented vocabulary; its open string field also accepts prose.
        entries = [
            entry.model_copy(
                update={
                    "stages": [
                        stage
                        for stage in entry.stages
                        if stage.stage in {"awake", "rem", "light", "deep", "out_of_bed"}
                    ]
                    if entry.stages is not None
                    else None,
                }
            )
            for entry in entries
        ]
    return envelope(tile, win, "ok" if entries else "empty", sleep_entries=entries)


async def resolve_mood(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    from app.services.journal import decrypt_journal
    from app.services.unreadable_day import unreadable_reason

    if not ctx.journal_readable:
        raise TileError("forbidden", "journal_private")
    start_d, end_d = win.dates(ctx.tz)
    rows = list(
        (
            await ctx.session.execute(
                select(JournalEntry)
                .where(
                    JournalEntry.family_id == ctx.family_id,
                    JournalEntry.member_id == ctx.member_id,
                    JournalEntry.entry_date >= start_d,
                    JournalEntry.entry_date <= end_d,
                )
                .order_by(JournalEntry.entry_date)
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))
    points = []
    for r in rows:
        try:
            p = decrypt_journal(ctx.cipher, r)  # text is read by the decrypt and dropped here
        except Exception as exc:
            if unreadable_reason(ctx.cipher, r.payload_ciphertext, exc) is None:
                raise
            continue  # the journal lists the day as one that can't be opened
        points.append(
            MoodPoint(entry_date=r.entry_date, mood=p.get("mood"), tags=list(p.get("tags") or []))
        )
    return envelope(tile, win, "ok" if points else "empty", mood_points=points)


# A shared visit row needs only its schedule and title. An ALLOWLIST, so a field added to
# EventOut later (or a user-set key such as custom_metric / questionnaire_key) never rides a
# share by default.
_EGRESS_EVENT_FIELDS = (
    "id",
    "member_id",
    "event_type",
    "scheduled_for",
    "scheduled_time",
    "status",
    "completed_on",
    "recurrence_interval",
    "recurrence_unit",
    "recurrence_weekdays",
    "recurrence_until",
    "recurrence_count",
    "reminder_days_before",
    "title",
    "created_at",
)


def egress_event(event: EventOut, title: str | None = None) -> EventOut:
    kept = {key: getattr(event, key) for key in _EGRESS_EVENT_FIELDS}
    if title is not None:
        kept["title"] = title
    return EventOut(record_id=None, notes=None, location=None, metric_type=None, **kept)


async def resolve_appointments(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    from app.api.schedule import _out as event_out
    from app.services.schedule import decrypt_event, reminder_event_sql

    fwd = forward_window(ctx.now, ctx.tz, tile.days_ahead)
    start_d, end_d = fwd.dates(ctx.tz)
    stmt = select(CalendarEvent).where(
        CalendarEvent.family_id == ctx.family_id,
        CalendarEvent.member_id == ctx.member_id,
        CalendarEvent.status == EventStatus.scheduled,
        CalendarEvent.scheduled_for >= start_d,
        CalendarEvent.scheduled_for <= end_d,
        ~reminder_event_sql(),
    )
    if ctx.mode == "egress":
        from app.services.private_egress import SourceRef, sources_eligible

        stmt = stmt.where(*public_event_filters())
        candidates = await ctx.session.scalars(
            stmt.with_only_columns(CalendarEvent.id).order_by(CalendarEvent.id)
        )
        permitted = []
        for event_id in candidates:
            if await sources_eligible(
                ctx.session,
                family_id=ctx.family_id,
                sources=(SourceRef("calendar_events", event_id, ctx.member_id),),
                member_ids=frozenset({ctx.member_id}),
            ):
                permitted.append(event_id)
        stmt = stmt.where(CalendarEvent.id.in_(permitted))
    rows = list(
        (
            await ctx.session.execute(
                stmt.order_by(
                    CalendarEvent.scheduled_for,
                    CalendarEvent.scheduled_time.asc().nulls_last(),
                    CalendarEvent.id,
                ).limit(20)
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))
    events = []
    for e in rows:
        with contextlib.suppress(*PRIVATE_UNREADABLE):
            events.append(event_out(e, decrypt_event(ctx.cipher, e), zone=ctx.tz.key))
    if ctx.mode == "egress":
        events = [egress_event(e) for e in events]
    return envelope(tile, fwd, "ok" if events else "empty", events=events)


RESOLVERS["adherence"] = resolve_adherence
RESOLVERS["sleep"] = resolve_sleep
RESOLVERS["mood"] = resolve_mood
RESOLVERS["appointments"] = resolve_appointments
