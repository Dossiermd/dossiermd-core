"""Series loading for hub tiles.

Everything decrypts through the REQUEST's cipher (``ctx.cipher``) and charges
``ctx.budget`` BEFORE decrypting (Tier-0 counts first). Nothing here is cached beyond the
request (``ctx.memo``).
"""

from __future__ import annotations

import datetime
import json
import math
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, cast

from sqlalchemy import func, select

from app.config import get_settings
from app.models.assessment import Assessment
from app.models.checkin import DailyCheckin
from app.models.dose import DoseLog
from app.models.episode import Episode
from app.models.exercise import WorkoutSession
from app.models.journal import JournalEntry
from app.models.measurement import (
    GRAIN_HOUR,
    Measurement,
    MeasurementChunk,
    MeasurementDailyRollup,
    MetricType,
)
from app.models.nutrition import FoodEntry
from app.models.sleep import SleepEntry
from app.models.supplement import Supplement, SupplementIntake
from app.schemas.hubs import SeriesPayload, SeriesPoint, SeriesRef
from app.schemas.measurement_summary import SeriesSummaryOut
from app.security.envelope import PRIVATE_UNREADABLE
from app.security.tno_metadata import custom_metric_values_with_cipher, index_values_with_cipher
from app.services.checkin import decrypt_checkin
from app.services.day_total_sources import counted_in_day_total
from app.services.hubs import grain as grain_mod
from app.services.hubs.context import ResolveContext, TileError
from app.services.hubs.metrics import (
    is_cumulative_metric,
    metric_label,
    modal_unit,
    require_single_unit,
)
from app.services.hubs.windows import Win, clamp_days
from app.services.journal import decrypt_journal
from app.services.measurement import (
    MeasurementReadTooLarge,
    _minmax_decimate,
    _rollup_payload_usable,
    chunks_available,
    listed_once,
    measurement_computation,
    read_series,
    rollup_coverage,
    rollup_stats,
)
from app.services.measurement_policy import SUMMARY_POLICY_VERSION
from app.services.measurement_summary import (
    MeasurementSummaryTooLarge,
    summarise_with_cipher,
    summary_for_egress,
)
from app.services.measurement_units import canonical_unit
from app.services.measurement_window import MeasurementWindow, inclusive_instant_successor
from app.services.nutrient_interpretation import food_interpretation
from app.services.nutrition import decrypt_food
from app.services.sleep import (
    decrypt_sleep,
    eligible_asleep_minutes,
    in_bed_minutes,
    sleep_payload_for_read,
)
from app.services.supplement import decrypt_payload as decrypt_supplement
from app.services.triggers import _measurement_spec
from app.services.unreadable_day import unreadable_reason


def _aware(dt: datetime.datetime) -> datetime.datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=datetime.UTC)


@dataclass
class Reading:
    at: datetime.datetime
    value: float
    value2: float | None = None
    unit: str | None = None
    source: str = "manual"
    source_app: str | None = None


@dataclass
class Bucket:
    at: datetime.datetime
    count: int
    total: float | None  # None: another source supplies this day's total
    lo: float
    hi: float
    mean: float
    count2: int
    total2: float | None
    lo2: float | None
    hi2: float | None
    mean2: float | None
    unit: str | None
    all_counted: bool = False  # ``total`` counts every reading in the bucket


@dataclass
class MeasurementSeries:
    metric: MetricType
    custom: str | None
    label: str
    unit: str | None
    cumulative: bool
    grain: str  # raw | hour | day
    readings: list[Reading] = field(default_factory=list)
    buckets: list[Bucket] = field(default_factory=list)
    total_count: int = 0
    excluded: int = 0
    fallback_reason: str | None = None
    window: Win | None = None


def measurement_spec(key: str) -> tuple[MetricType, str | None]:
    try:
        metric, custom = _measurement_spec(key)
    except ValueError:
        raise TileError("unavailable", "reference_missing") from None
    if metric == MetricType.other and not custom:
        raise TileError("unavailable", "reference_missing")
    return metric, custom


async def measurement_summary_for(
    ctx: ResolveContext, metric: MetricType, custom: str | None, win: Win
) -> SeriesSummaryOut | None:
    """Interpret the requested interval exactly; memoise only within this scope."""
    if win.span_days > grain_mod.RAW_TIR_DAYS:
        raise TileError("unavailable", "window_too_long")
    end = inclusive_instant_successor(win.end)
    key = (
        "measurement_summary",
        ctx.family_id,
        ctx.member_id,
        metric,
        custom,
        canonical_unit(metric),
        win.start,
        end,
        ctx.tz.key,
        SUMMARY_POLICY_VERSION,
        ctx.mode,
    )
    if key not in ctx.memo:
        try:
            batch = await summarise_with_cipher(
                ctx.session,
                family_id=ctx.family_id,
                member_id=ctx.member_id,
                metric_type=metric,
                custom_metric=custom,
                cipher=ctx.cipher,
                window=MeasurementWindow(win.start, end, ctx.tz.key, False),
                generated_at=ctx.now,
                agp_slots=48 if metric == MetricType.blood_glucose else 0,
                charge=ctx.budget.charge,
            )
        except MeasurementSummaryTooLarge as exc:
            raise TileError("unavailable", "too_much_data") from exc
        if len(batch.summaries) > 1:
            # Exact custom units are separate series, never an arbitrary chosen mean.
            raise TileError("unavailable")
        ctx.memo[key] = batch.summaries[0] if batch.summaries else None
    summary = cast(SeriesSummaryOut | None, ctx.memo[key])
    ctx.memo[("window_excluded", metric, custom, win.start, win.end)] = (
        summary.excluded_unconvertible if summary else 0
    )
    return summary_for_egress(summary) if summary is not None and ctx.mode != "app" else summary


async def count_raw(
    ctx: ResolveContext,
    metric: MetricType,
    custom: str | None,
    start: datetime.datetime,
    end: datetime.datetime,
) -> int:
    stmt = (
        select(func.count())
        .select_from(Measurement)
        .where(
            Measurement.family_id == ctx.family_id,
            Measurement.member_id == ctx.member_id,
            Measurement.metric_type == metric,
            Measurement.measured_at >= start,
            Measurement.measured_at <= end,
            listed_once(),
        )
    )
    if custom is not None:
        stmt = stmt.where(
            Measurement.custom_metric.in_(custom_metric_values_with_cipher(ctx.cipher, custom))
        )
    n = int((await ctx.session.execute(stmt)).scalar_one())
    if await chunks_available(ctx.session):
        cstmt = select(func.coalesce(func.sum(MeasurementChunk.count), 0)).where(
            MeasurementChunk.family_id == ctx.family_id,
            MeasurementChunk.member_id == ctx.member_id,
            MeasurementChunk.metric_type == metric,
            MeasurementChunk.end_at >= start,
            MeasurementChunk.start_at <= end,
        )
        if custom is not None:
            cstmt = cstmt.where(
                MeasurementChunk.custom_metric.in_(
                    custom_metric_values_with_cipher(ctx.cipher, custom)
                )
            )
        n += int((await ctx.session.execute(cstmt)).scalar_one())
    return n


class RawWindowRefused(TileError):
    """The raw window holds more than ``RAW_READING_CAP`` candidate readings (the reader's
    ``raw_window_too_large``). Still the ``too_much_data`` tile outcome for every caller that
    cannot answer from buckets; ``load_measurement`` answers a raw-grain chart from buckets."""

    def __init__(self) -> None:
        super().__init__("unavailable", "too_much_data")


async def read_raw(
    ctx: ResolveContext,
    metric: MetricType,
    custom: str | None,
    start: datetime.datetime,
    end: datetime.datetime,
) -> list[Reading]:
    key = ("raw", metric, custom)
    cached = cast(
        list[tuple[datetime.datetime, datetime.datetime, list[Reading]]],
        ctx.memo.setdefault(key, []),
    )
    missing = [(start, end)]
    us = datetime.timedelta(microseconds=1)
    for left, right, _ in cached:
        gaps = []
        for a, b in missing:
            if right < a or left > b:
                gaps.append((a, b))
            else:
                if a < left:
                    gaps.append((a, left - us))
                if right < b:
                    gaps.append((right + us, b))
        missing = gaps
    # Count EVERY missing gap first and refuse on their total BEFORE charging or reading any:
    # a refused window decrypts nothing, so the bucket answer that replaces it must not find
    # the budget spent (or a first gap's payload read) by a window that was going to refuse.
    counts = [await count_raw(ctx, metric, custom, a, b) for a, b in missing]
    if grain_mod.raw_refused(sum(counts)):
        raise RawWindowRefused()
    for (a, b), candidates in zip(missing, counts, strict=True):
        ctx.budget.charge(candidates)
        try:
            result = await read_series(
                ctx.session,
                family_id=ctx.family_id,
                cipher=ctx.cipher,
                member_id=ctx.member_id,
                metric_type=metric,
                custom_metric=custom,
                start=a,
                end=inclusive_instant_successor(b),
            )
        except MeasurementReadTooLarge as exc:
            raise RawWindowRefused() from exc
        if result.exploded_truncated:
            raise TileError("unavailable", "too_much_data")
        ctx.memo.setdefault(("excluded", metric, custom), []).extend(
            _aware(m.measured_at) for m, v in result.items if measurement_computation(m, v) is None
        )
        cached.append(
            (
                a,
                b,
                [
                    Reading(
                        at=_aware(m.measured_at),
                        value=p.value,
                        value2=p.value2,
                        unit=p.unit,
                        source=m.source.value,
                        source_app=m.source_app,
                    )
                    for m, v in result.items
                    if (p := measurement_computation(m, v)) is not None
                ],
            )
        )
    readings: list[Reading] = []
    cursor = start
    for left, right, rows in sorted(cached, key=lambda item: item[0]):
        if right < cursor or left > end:
            continue
        readings.extend(r for r in rows if cursor <= r.at <= end)
        cursor = right + us
        if cursor > end:
            break
    return sorted(readings, key=lambda r: r.at)


async def counted_by_local_day(
    ctx: ResolveContext, metric: MetricType, custom: str | None, win: Win
) -> list[Reading]:
    """A cumulative series' readings in the window without those another source replaces that
    local day. A preset starts and ends partway through a day, so it reads the whole of both."""
    first, last = ctx.local_date(win.start), ctx.local_date(win.end)
    midnight = datetime.time.min
    whole = await read_raw(
        ctx,
        metric,
        custom,
        datetime.datetime.combine(first, midnight, ctx.tz).astimezone(datetime.UTC),
        datetime.datetime.combine(last + datetime.timedelta(days=1), midnight, ctx.tz).astimezone(
            datetime.UTC
        )
        - datetime.timedelta(microseconds=1),
    )
    counted = counted_in_day_total(whole, lambda r: (ctx.local_date(r.at), r.unit))
    return [r for r in counted if win.start <= r.at <= win.end]


async def counted_in_buckets(
    ctx: ResolveContext,
    metric: MetricType,
    custom: str | None,
    start: datetime.datetime,
    end: datetime.datetime,
) -> list[Reading]:
    """The part of a stored bucket inside ``start``..``end`` that its total counts. Buckets
    choose one source per WHOLE UTC day, so a slice reads the days around it to agree."""
    utc = datetime.UTC
    whole = await read_raw(
        ctx,
        metric,
        custom,
        datetime.datetime.combine(start.astimezone(utc).date(), datetime.time.min, tzinfo=utc),
        datetime.datetime.combine(end.astimezone(utc).date(), datetime.time.max, tzinfo=utc),
    )
    counted = counted_in_day_total(whole, lambda r: (r.at.astimezone(utc).date(), r.unit))
    return [r for r in counted if start <= r.at <= end]


def raw_excluded(
    ctx: ResolveContext,
    metric: MetricType,
    custom: str | None,
    start: datetime.datetime,
    end: datetime.datetime,
) -> int:
    return sum(start <= at <= end for at in ctx.memo.get(("excluded", metric, custom), []))


def _bucket(row: MeasurementDailyRollup, payload: dict[str, Any]) -> Bucket:
    stats = rollup_stats(payload)
    v2 = payload.get("value2") or {}
    if row.grain == GRAIN_HOUR and row.hour >= 0:
        at = datetime.datetime.combine(row.day, datetime.time(row.hour), tzinfo=datetime.UTC)
    else:
        at = datetime.datetime.combine(row.day, datetime.time(12), tzinfo=datetime.UTC)
    return Bucket(
        at=at,
        count=int(payload["count"]),
        total=payload["total"],
        lo=float(payload["min"]),
        hi=float(payload["max"]),
        mean=float(stats["mean"]),
        count2=int(v2.get("count") or 0),
        total2=v2.get("sum"),
        lo2=v2.get("min"),
        hi2=v2.get("max"),
        mean2=stats.get("value2_mean"),
        unit=stats.get("unit"),
        all_counted=payload["total"] == payload["sum"],
    )


async def read_buckets(
    ctx: ResolveContext,
    metric: MetricType,
    custom: str | None,
    grain: str,
    start_day: datetime.date,
    end_day: datetime.date,
    *,
    window: Win | None = None,
) -> tuple[list[Bucket], bool]:
    """Decrypted single-unit buckets (ascending) + whether the days mix units."""
    key = ("buckets", metric, custom, grain) + ((window,) if window is not None else ())
    cache = cast(dict[datetime.date, tuple[list[Bucket], set[str]]], ctx.memo.setdefault(key, {}))
    days = [start_day + datetime.timedelta(days=i) for i in range((end_day - start_day).days + 1)]
    missing = [day for day in days if day not in cache]
    if not missing:
        units = set().union(*(cache[day][1] for day in days))
        return [b for day in days for b in cache[day][0]], len(units) > 1
    where = [
        MeasurementDailyRollup.family_id == ctx.family_id,
        MeasurementDailyRollup.member_id == ctx.member_id,
        MeasurementDailyRollup.metric_type == metric,
        MeasurementDailyRollup.grain == grain,
        MeasurementDailyRollup.day.in_(missing),
    ]
    if custom is not None:
        where.append(
            MeasurementDailyRollup.custom_metric.in_(
                custom_metric_values_with_cipher(ctx.cipher, custom)
            )
        )
    n = int(
        (
            await ctx.session.execute(
                select(func.count()).select_from(MeasurementDailyRollup).where(*where)
            )
        ).scalar_one()
    )
    if n > get_settings().rollup_max_rows:
        raise TileError("unavailable", "too_much_data")
    ctx.budget.charge(n)
    rows = (
        await ctx.session.execute(
            select(MeasurementDailyRollup)
            .where(*where)
            .order_by(MeasurementDailyRollup.day, MeasurementDailyRollup.hour)
        )
    ).scalars()
    buckets: list[Bucket] = []
    units_by_day: dict[datetime.date, set[str]] = defaultdict(set)
    for r in rows:
        if window is not None:
            at = datetime.datetime.combine(
                r.day, datetime.time(r.hour if grain == "hour" else 0), tzinfo=datetime.UTC
            )
            step = datetime.timedelta(hours=1) if grain == "hour" else datetime.timedelta(days=1)
            if at < window.start or at + step - datetime.timedelta(microseconds=1) > window.end:
                continue  # partial edges are replaced canonically; outside buckets never decrypt
        payload = json.loads(
            ctx.cipher.decrypt_str(
                r.payload_ciphertext, context=r.aad_context("payload_ciphertext")
            )
        )
        if not _rollup_payload_usable(payload):
            raise TileError("unavailable", "internal_error")
        ctx.memo.setdefault(("bucket_excluded", metric, custom, grain), {})[r.day, r.hour] = (
            payload.get("excluded_unconvertible", 0)
        )
        units_by_day[r.day].update(payload.get("units") or {})
        if payload.get("unavailable_reason") == "mixed_custom_units":
            # Keep the scales separate until window_buckets trims the raw boundaries.
            for unit, part in payload["custom_subseries"].items():
                buckets.append(_bucket(r, {**part, "units": {unit: part["count"]}}))
            continue
        if payload.get("unavailable_reason"):
            raise TileError("unavailable", excluded=payload.get("excluded_unconvertible", 0))
        if not payload["count"]:
            continue
        buckets.append(_bucket(r, payload))
    for day in missing:
        cache[day] = ([b for b in buckets if b.at.date() == day], units_by_day[day])
    units = set().union(*(cache[day][1] for day in days))
    return [b for day in days for b in cache[day][0]], len(units) > 1


async def window_buckets(
    ctx: ResolveContext, metric: MetricType, custom: str | None, grain: str, win: Win
) -> tuple[list[Bucket], bool]:
    """Full interior buckets plus canonical boundary slices inside the requested instants."""
    buckets, _ = await read_buckets(
        ctx, metric, custom, grain, win.start.date(), win.end.date(), window=win
    )
    mixed = False
    step = datetime.timedelta(hours=1) if grain == "hour" else datetime.timedelta(days=1)

    def floor(at: datetime.datetime) -> datetime.datetime:
        return at.replace(minute=0, second=0, microsecond=0, hour=at.hour if grain == "hour" else 0)

    buckets = [b for b in buckets if floor(win.start) <= floor(b.at) <= floor(win.end)]
    edges = {floor(win.start), floor(win.end)}
    us = datetime.timedelta(microseconds=1)
    excluded = 0
    for edge in sorted(edges):
        if edge >= win.start and edge + step - us <= win.end:
            continue
        at = edge if grain == "hour" else edge.replace(hour=12)
        buckets = [b for b in buckets if b.at != at]
        left, right = max(edge, win.start), min(edge + step - us, win.end)
        rows = await read_raw(ctx, metric, custom, left, right)
        excluded += raw_excluded(ctx, metric, custom, left, right)
        if not rows:
            continue
        values = [r.value for r in rows]
        counted = (
            [r.value for r in await counted_in_buckets(ctx, metric, custom, left, right)]
            if is_cumulative_metric(metric, custom)
            else values
        )
        second = [r.value2 for r in rows if r.value2 is not None]
        units = {r.unit for r in rows}
        mixed = mixed or len(units) > 1
        buckets.append(
            Bucket(
                at,
                len(values),
                sum(counted) if counted else None,
                min(values),
                max(values),
                sum(values) / len(values),
                len(second),
                sum(second) if second else None,
                min(second) if second else None,
                max(second) if second else None,
                sum(second) / len(second) if second else None,
                modal_unit(r.unit for r in rows),
                len(counted) == len(values),
            )
        )
    for (day, hour), count in ctx.memo.get(("bucket_excluded", metric, custom, grain), {}).items():
        left = datetime.datetime.combine(
            day, datetime.time(hour if grain == "hour" else 0), tzinfo=datetime.UTC
        )
        if left >= win.start and left + step - us <= win.end:
            excluded += count
    ctx.memo[("window_excluded", metric, custom, win.start, win.end)] = excluded
    mixed = mixed or len({b.unit or "" for b in buckets}) > 1
    return sorted(buckets, key=lambda b: b.at), mixed


async def coverage(ctx: ResolveContext) -> dict[str, Any]:
    if "coverage" not in ctx.memo:
        ctx.memo["coverage"] = await rollup_coverage(ctx.session, ctx.family_id)
    return cast(dict[str, Any], ctx.memo["coverage"])


async def load_measurement(ctx: ResolveContext, ref: SeriesRef, win: Win) -> MeasurementSeries:
    key = ("measurement", ref.key, win.start, win.end)
    if key in ctx.memo:
        return cast(MeasurementSeries, ctx.memo[key])
    metric, custom = measurement_spec(ref.key)
    base: dict[str, Any] = {
        "metric": metric,
        "custom": custom,
        "label": metric_label(metric, custom),
        "cumulative": is_cumulative_metric(metric, custom),
    }
    grain = "day" if win.preset == "all" else grain_mod.grain_for_span(win.grain_days)
    ms: MeasurementSeries
    refused = False
    if grain == "raw":
        try:
            readings = await read_raw(ctx, metric, custom, win.start, win.end)
        except RawWindowRefused:
            # Too many readings to chart individually: answer from buckets (rollup.ts twin).
            refused = True
            grain = grain_mod.grain_after_raw_refusal(win.grain_days)
        else:
            ms = MeasurementSeries(
                **base,
                unit=modal_unit(r.unit for r in readings),
                grain="raw",
                readings=readings,
                total_count=len(readings),
                window=win,
            )
    if grain != "raw":
        reason = grain_mod.fallback_reason(await coverage(ctx), is_error=False, mixed_units=False)
        buckets: list[Bucket] = []
        if reason is None:
            buckets, mixed = await window_buckets(ctx, metric, custom, grain, win)
            if mixed:
                reason = "mixed-units"
        if reason is not None and refused:
            # No usable buckets, and the raw window was refused: the bounded raw fallback is no
            # narrower than the refused window, so there is nothing honest to chart.
            raise RawWindowRefused()
        if reason is None:
            counts = [b.count for b in buckets]
            if not refused and grain_mod.should_promote_to_raw(counts):
                readings = await read_raw(ctx, metric, custom, win.start, win.end)
                ms = MeasurementSeries(
                    **base,
                    unit=modal_unit(r.unit for r in readings),
                    grain="raw",
                    readings=readings,
                    total_count=len(readings),
                    window=win,
                )
            else:
                ms = MeasurementSeries(
                    **base,
                    unit=modal_unit(b.unit for b in buckets),
                    grain=grain,
                    buckets=buckets,
                    total_count=sum(counts),
                    fallback_reason=grain_mod.RAW_REFUSED if refused else None,
                    window=win,
                )
        else:
            fb = clamp_days(win, grain_mod.RAW_ANALYTICS_DAYS)
            readings = await read_raw(ctx, metric, custom, fb.start, fb.end)
            ms = MeasurementSeries(
                **base,
                unit=modal_unit(r.unit for r in readings),
                grain="raw",
                readings=readings,
                total_count=len(readings),
                fallback_reason=reason,
                window=fb,
            )
    if ms.grain == "raw":
        require_single_unit(metric, (r.unit for r in ms.readings))
        ms.excluded = raw_excluded(ctx, metric, custom, ms.window.start, ms.window.end)
        if ms.cumulative:
            ms.readings = await counted_by_local_day(ctx, metric, custom, ms.window)
    else:
        ms.excluded = ctx.memo.get(("window_excluded", metric, custom, win.start, win.end), 0)
    if ms.total_count == 0 and ms.excluded:
        raise TileError("unavailable", excluded=ms.excluded)
    ctx.memo[key] = ms
    return ms


def decimate(readings: list[Reading], threshold: int) -> list[Reading]:
    """Min/max decimation (keeps every bucket's extremes) — the chart path's own decimator."""
    # The canonical decimator only reads .value/.value2; Reading implements that interface.
    kept = cast(Any, _minmax_decimate)([(r, r) for r in readings], threshold)
    return [r for r, _ in cast(list[tuple[Reading, Reading]], kept)]


def series_payload(
    ctx: ResolveContext, ms: MeasurementSeries, ref: SeriesRef, axis: str = "left"
) -> SeriesPayload:
    def bucket_at(b: Bucket) -> datetime.datetime:
        # A day is drawn at the account's noon, like the day series and the regimen markers. A
        # partial day at either end of the window stays inside it. A total keeps its own day, or
        # the clients would add two into one; only what the last day already holds of the next UTC
        # day joins it (web `bucketToPoint`).
        if ms.grain != "day" or ms.window is None:
            return b.at
        if ms.cumulative:
            return ctx.local_noon(min(b.at.date(), ctx.local_date(ms.window.end)))
        return min(max(ctx.local_noon(b.at.date()), ms.window.start), ms.window.end)

    second = ref.field == "value2"
    points: list[SeriesPoint] = []
    if ms.grain == "raw":
        pts = ms.readings
        if second:
            pts = [Reading(r.at, r.value2, None, r.unit) for r in pts if r.value2 is not None]
        if len(pts) > grain_mod.RAW_PROMOTE_MAX_READINGS:
            pts = decimate(pts, grain_mod.RAW_PROMOTE_MAX_READINGS)
        points = [SeriesPoint(t=r.at, v=r.value, v2=r.value2) for r in pts]
    else:
        for b in ms.buckets:
            if second:
                if b.mean2 is not None:
                    points.append(
                        SeriesPoint(t=bucket_at(b), v=b.mean2, lo=b.lo2, hi=b.hi2, n=b.count2)
                    )
            elif ms.cumulative:
                if b.total is None:
                    continue
                at = bucket_at(b)
                if points and points[-1].t == at:  # one point per day: an overlay adds nothing up
                    joined = points.pop()
                    points.append(
                        SeriesPoint(t=at, v=(joined.v or 0) + b.total, n=(joined.n or 0) + b.count)
                    )
                else:
                    points.append(SeriesPoint(t=at, v=b.total, n=b.count))
            else:
                points.append(
                    SeriesPoint(t=bucket_at(b), v=b.mean, v2=b.mean2, lo=b.lo, hi=b.hi, n=b.count)
                )
    return SeriesPayload(
        ref=ref,
        label=metric_label(ms.metric, ms.custom, field=ref.field),
        unit=ms.unit,
        axis=axis,
        grain=ms.grain,
        cumulative=ms.cumulative,
        points=points,
        total_count=ms.total_count,
        excluded=ms.excluded,
        fallback_reason=ms.fallback_reason,
    )


@dataclass
class DaySeries:
    label: str
    unit: str | None
    cumulative: bool
    values: dict[datetime.date, float]
    rows: int = 0
    # A nutrition series' food-only reference metadata (nutrient_interpretation dict).
    interpretation: dict[str, Any] | None = None


@dataclass
class PointSeries:
    label: str
    unit: str | None
    cumulative: bool
    points: list[tuple[datetime.datetime, float]]
    excluded: int = 0
    interpretation: dict[str, Any] | None = None


DayLoader = Callable[[ResolveContext, SeriesRef, Win], Awaitable[DaySeries]]


def _days(a: datetime.date, b: datetime.date) -> list[datetime.date]:
    return [a + datetime.timedelta(days=i) for i in range((b - a).days + 1)]


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def nutrient_unit(key: str) -> str | None:
    if key == "calories":
        return "kcal"
    for suffix, unit in (("_mg", "mg"), ("_ug", "µg"), ("_mcg", "µg"), ("_iu", "IU"), ("_g", "g")):
        if key.endswith(suffix):
            return unit
    return None


def timed_efficiency(p: dict[str, Any]) -> float | None:
    """TWIN: web sleep.ts ↔ Android/iOS SleepScreen: independent device total only."""
    if p.get("duration_basis") != "device":
        return None
    asleep, in_bed = eligible_asleep_minutes(p), in_bed_minutes(p)
    return asleep / in_bed * 100 if asleep is not None and in_bed is not None else None


async def _supplement(ctx: ResolveContext, ref: SeriesRef, win: Win) -> DaySeries:
    try:
        sid = uuid.UUID(ref.key)
    except ValueError:
        raise TileError("unavailable", "reference_missing") from None
    supp = await ctx.session.get(Supplement, sid)
    if supp is None or supp.family_id != ctx.family_id or supp.member_id != ctx.member_id:
        raise TileError("unavailable", "reference_missing")
    if ctx.mode == "egress" and supp.exclude_from_processing:
        raise TileError("forbidden", "private_item")
    start_d, end_d = win.dates(ctx.tz)
    counts = dict(
        (
            await ctx.session.execute(
                select(SupplementIntake.taken_on, func.count())
                .where(
                    SupplementIntake.supplement_id == sid,
                    SupplementIntake.status == "taken",
                    SupplementIntake.taken_on >= start_d,
                    SupplementIntake.taken_on <= end_d,
                )
                .group_by(SupplementIntake.taken_on)
            )
        ).all()
    )
    ctx.budget.charge(1)
    try:
        name = decrypt_supplement(ctx.cipher, supp).get("name") or "Supplement"
    except PRIVATE_UNREADABLE:
        raise TileError("forbidden", "private_item") from None
    # Zero-fill from when the item was being taken: its start (else creation) date, or the
    # earliest logged intake if that is older (back-filled history) — never before the window.
    anchor = supp.started_on or ctx.local_date(_aware(supp.created_at))
    if counts:
        anchor = min(anchor, min(counts))
    first = max(start_d, anchor)
    values = {d: 0.0 for d in _days(first, end_d)} if first <= end_d else {}
    for d, n in counts.items():
        values[d] = float(n)
    return DaySeries(
        label=name, unit="doses", cumulative=True, values=values, rows=sum(counts.values())
    )


async def _dose(ctx: ResolveContext, ref: SeriesRef, win: Win) -> DaySeries:
    rows = list(
        (
            await ctx.session.execute(
                select(DoseLog).where(
                    DoseLog.family_id == ctx.family_id,
                    DoseLog.member_id == ctx.member_id,
                    DoseLog.kind == ref.key,
                    DoseLog.taken_at >= win.start,
                    DoseLog.taken_at <= win.end,
                )
            )
        ).scalars()
    )
    values: dict[datetime.date, float] = defaultdict(float)
    units: list[str | None] = []
    if ref.field == "count":
        for r in rows:
            values[ctx.local_date(r.taken_at)] += 1
        return DaySeries(f"{ref.key.capitalize()} doses", "doses", True, dict(values), len(rows))
    ctx.budget.charge(len(rows))
    for r in rows:
        p = json.loads(
            ctx.cipher.decrypt_str(
                r.payload_ciphertext, context=r.aad_context("payload_ciphertext")
            )
        )
        amount = _num(p.get("amount"))
        if amount is not None:
            values[ctx.local_date(r.taken_at)] += amount
            units.append(p.get("unit"))
    return DaySeries(
        f"{ref.key.capitalize()} amount", modal_unit(units), True, dict(values), len(rows)
    )


_SLEEP_UNITS = {"duration": "min", "quality": "/5", "efficiency": "%"}


async def _sleep(ctx: ResolveContext, ref: SeriesRef, win: Win) -> DaySeries:
    start_d, end_d = win.dates(ctx.tz)
    rows = list(
        (
            await ctx.session.execute(
                select(SleepEntry).where(
                    SleepEntry.family_id == ctx.family_id,
                    SleepEntry.member_id == ctx.member_id,
                    SleepEntry.night_of >= start_d,
                    SleepEntry.night_of <= end_d,
                )
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))
    values: dict[datetime.date, float] = {}
    for r in rows:
        p = sleep_payload_for_read(decrypt_sleep(ctx.cipher, r))
        if ref.field == "efficiency":
            v = timed_efficiency(p)
        elif ref.field == "quality":
            v = _num(p.get("quality"))
        else:
            v = eligible_asleep_minutes(p)
        if v is not None:
            values[r.night_of] = v
    label = {
        "duration": "Sleep duration",
        "quality": "Sleep quality",
        "efficiency": "Sleep efficiency",
    }
    return DaySeries(
        label[ref.field or "duration"],
        _SLEEP_UNITS[ref.field or "duration"],
        False,
        values,
        len(rows),
    )


async def _mood(ctx: ResolveContext, ref: SeriesRef, win: Win) -> DaySeries:
    if not ctx.journal_readable:
        raise TileError("forbidden", "journal_private")
    start_d, end_d = win.dates(ctx.tz)
    rows = list(
        (
            await ctx.session.execute(
                select(JournalEntry).where(
                    JournalEntry.family_id == ctx.family_id,
                    JournalEntry.member_id == ctx.member_id,
                    JournalEntry.entry_date >= start_d,
                    JournalEntry.entry_date <= end_d,
                )
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))
    values: dict[datetime.date, float] = {}
    for r in rows:
        try:
            mood = _num(decrypt_journal(ctx.cipher, r).get("mood"))  # text is never kept
        except Exception as exc:
            if unreadable_reason(ctx.cipher, r.payload_ciphertext, exc) is None:
                raise
            continue  # the journal lists the day as one that can't be opened
        if mood is not None:
            values[r.entry_date] = mood
    return DaySeries("Mood", None, False, values, len(rows))


async def _nutrition(ctx: ResolveContext, ref: SeriesRef, win: Win) -> DaySeries:
    start_d, end_d = win.dates(ctx.tz)
    rows = list(
        (
            await ctx.session.execute(
                select(FoodEntry).where(
                    FoodEntry.family_id == ctx.family_id,
                    FoodEntry.member_id == ctx.member_id,
                    FoodEntry.logged_on >= start_d,
                    FoodEntry.logged_on <= end_d,
                )
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))
    values: dict[datetime.date, float] = defaultdict(float)
    # The report's per-value guard: a present, non-zero amount that is not a finite
    # positive number — a bool, a non-number, NaN/inf or a negative — is left out of the sum and
    # makes the metadata incomplete, so a bad row can neither lower a day's total nor pass as a
    # complete one.
    complete = True
    for r in rows:
        raw = (decrypt_food(ctx.cipher, r).get("nutrients") or {}).get(ref.key)
        if raw is None:
            continue
        if (
            isinstance(raw, bool)
            or not isinstance(raw, int | float)
            or not math.isfinite(raw)
            or raw < 0
        ):
            complete = False
            continue
        values[r.logged_on] += float(raw)
    label = ref.key.replace("_", " ").removesuffix(" g").removesuffix(" mg").capitalize()
    # The requested key's daily FOOD totals before any chart decimation, with their
    # reference metadata — never assessed from a window mean or a sampled point.
    interpretation = food_interpretation(
        {d: {ref.key: v} for d, v in values.items()}, keys=[ref.key], complete=complete
    )
    return DaySeries(
        label, nutrient_unit(ref.key), True, dict(values), len(rows), interpretation=interpretation
    )


async def _exercise(ctx: ResolveContext, ref: SeriesRef, win: Win) -> DaySeries:
    start_d, end_d = win.dates(ctx.tz)
    rows = list(
        (
            await ctx.session.execute(
                select(WorkoutSession).where(
                    WorkoutSession.family_id == ctx.family_id,
                    WorkoutSession.member_id == ctx.member_id,
                    WorkoutSession.status == "completed",
                    WorkoutSession.performed_on >= start_d,
                    WorkoutSession.performed_on <= end_d,
                )
            )
        ).scalars()
    )
    values: dict[datetime.date, float] = defaultdict(float)
    if ref.field == "sessions":
        for r in rows:
            values[r.performed_on] += 1
        return DaySeries("Workouts", "sessions", True, dict(values), len(rows))
    ctx.budget.charge(len(rows))
    for r in rows:
        meta = json.loads(
            ctx.cipher.decrypt_str(
                r.payload_ciphertext, context=r.aad_context("payload_ciphertext")
            )
        )
        logged = _num(meta.get("duration_min"))
        # Current sessionDurationMinutes twin: Strava's moving duration wins elapsed time.
        if r.source == "strava" and logged is not None and logged >= 0:
            minutes = logged
        else:
            minutes = 0.0
            if r.started_at and r.ended_at:
                minutes = (_aware(r.ended_at) - _aware(r.started_at)).total_seconds() / 60
            if minutes <= 0:
                minutes = max(0.0, logged or 0.0)
        values[r.performed_on] += math.floor(minutes + 0.5)
    return DaySeries("Active minutes", "min", True, dict(values), len(rows))


async def _episode(ctx: ResolveContext, ref: SeriesRef, win: Win) -> DaySeries:
    rows = list(
        (
            await ctx.session.execute(
                select(Episode).where(
                    Episode.family_id == ctx.family_id,
                    Episode.member_id == ctx.member_id,
                    Episode.started_at >= win.start,
                    Episode.started_at <= win.end,
                )
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))  # the kind is Tier-1: every episode must be decrypted
    start_d, end_d = win.dates(ctx.tz)
    values = {d: 0.0 for d in _days(start_d, end_d)}
    for r in rows:
        data = json.loads(
            ctx.cipher.decrypt_str(
                r.payload_ciphertext, context=r.aad_context("payload_ciphertext")
            )
        )
        if data.get("kind") == ref.key:
            values[ctx.local_date(r.started_at)] = values.get(ctx.local_date(r.started_at), 0.0) + 1
    return DaySeries(ref.key.replace("_", " ").capitalize(), "episodes", True, values, len(rows))


async def _checkin(ctx: ResolveContext, ref: SeriesRef, win: Win) -> DaySeries:
    start_d, end_d = win.dates(ctx.tz)
    rows = list(
        (
            await ctx.session.execute(
                select(DailyCheckin).where(
                    DailyCheckin.family_id == ctx.family_id,
                    DailyCheckin.member_id == ctx.member_id,
                    DailyCheckin.logged_on >= start_d,
                    DailyCheckin.logged_on <= end_d,
                )
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))
    values: dict[datetime.date, float] = {}
    for r in rows:
        p = decrypt_checkin(ctx.cipher, r)
        if ref.key == "stress":
            v = _num(p.get("stress"))
            if v is not None:
                values[r.logged_on] = v
        else:  # a toggle: only true toggles are stored, so a logged day without it is 0
            values[r.logged_on] = 1.0 if (p.get("toggles") or {}).get(ref.key) else 0.0
    return DaySeries(ref.key.replace("_", " ").capitalize(), None, False, values, len(rows))


async def _assessment(ctx: ResolveContext, ref: SeriesRef, win: Win) -> DaySeries:
    start_d, end_d = win.dates(ctx.tz)
    rows = list(
        (
            await ctx.session.execute(
                select(Assessment)
                .where(
                    Assessment.family_id == ctx.family_id,
                    Assessment.member_id == ctx.member_id,
                    Assessment.questionnaire_key.in_(
                        index_values_with_cipher(ctx.cipher, "questionnaire_key", ref.key)
                    ),
                    Assessment.taken_on >= start_d,
                    Assessment.taken_on <= end_d,
                )
                .order_by(Assessment.taken_on, Assessment.created_at)
            )
        ).scalars()
    )
    ctx.budget.charge(len(rows))
    values: dict[datetime.date, float] = {}
    for r in rows:
        score = _num(
            json.loads(
                ctx.cipher.decrypt_str(
                    r.payload_ciphertext, context=r.aad_context("payload_ciphertext")
                )
            ).get("score")
        )
        if score is not None:
            values[r.taken_on] = score  # the day's last take wins
    return DaySeries(ref.key.upper(), None, False, values, len(rows))


DAY_LOADERS: dict[str, DayLoader] = {
    "supplement": _supplement,
    "dose": _dose,
    "sleep": _sleep,
    "mood": _mood,
    "nutrition": _nutrition,
    "exercise": _exercise,
    "episode": _episode,
    "checkin": _checkin,
    "assessment": _assessment,
}

# Reading-grain, non-measurement domains: "lab" (with unit conversion).
POINT_LOADERS: dict[str, Callable[[ResolveContext, SeriesRef, Win], Awaitable[PointSeries]]] = {}


async def load_points(ctx: ResolveContext, ref: SeriesRef, win: Win) -> PointSeries:
    key = ("points", ref.domain, ref.key, ref.field, win.start, win.end)
    if key in ctx.memo:
        return cast(PointSeries, ctx.memo[key])
    if ref.domain in POINT_LOADERS:
        ps = await POINT_LOADERS[ref.domain](ctx, ref, win)
    else:
        loader = DAY_LOADERS.get(ref.domain)
        if loader is None:
            raise TileError("unavailable")
        ds = await loader(ctx, ref, win)
        ps = PointSeries(
            label=ds.label,
            unit=ds.unit,
            cumulative=ds.cumulative,
            points=[(ctx.local_noon(d), v) for d, v in sorted(ds.values.items())],
            interpretation=ds.interpretation,
        )
    ctx.memo[key] = ps
    return ps
