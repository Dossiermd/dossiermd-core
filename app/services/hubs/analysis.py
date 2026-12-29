"""Exploration tiles: correlation, overlay, compare.

The statistics are pure and dependency-free. Wording on every client is fixed and
non-causal ("An association, not a cause." — the T3 twin); nothing here labels a result
as a cause or a diagnosis.
"""

from __future__ import annotations

import datetime
import json
import math
import uuid
from dataclasses import dataclass
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select

from app.models.episode import Episode
from app.models.supplement import Supplement, SupplementSpan
from app.schemas import FoodNutrientInterpretationOut
from app.schemas.hubs import (
    MIN_CORRELATION_DAYS,
    ChartMarker,
    CompareData,
    CompareRow,
    CorrelationData,
    CorrelationPoint,
    HubWindow,
    OmittedSeries,
    SeriesData,
    SeriesPayload,
    SeriesPoint,
    SeriesRef,
    StatTileConfig,
    TileDetail,
    TileResult,
)
from app.security.envelope import PRIVATE_UNREADABLE
from app.services.hubs.context import ResolveContext, TileError, envelope
from app.services.hubs.glance import (
    StatValue,
    annotation_markers,
    compute_stat,
    private_regimen_readable,
    require_comparable_stats,
    stat_label,
)
from app.services.hubs.grain import (
    RAW_MAX_DAYS,
    RAW_PROMOTE_MAX_READINGS,
    SPARSE_READINGS,
    can_render_buckets,
)
from app.services.hubs.labs import analyte_label, lab_rows
from app.services.hubs.metrics import (
    is_cumulative_metric,
    metric_label,
    modal_unit,
    require_single_unit,
)
from app.services.hubs.series import (
    POINT_LOADERS,
    Reading,
    counted_by_local_day,
    coverage,
    decimate,
    load_measurement,
    load_points,
    measurement_spec,
    raw_excluded,
    read_raw,
    series_payload,
    window_buckets,
)
from app.services.hubs.validate import tile_ref_errors
from app.services.hubs.windows import Win, previous_window, resolve_window
from app.services.supplement import decrypt_payload as decrypt_supplement

Z_975 = 1.959963984540054


def strength_of(r: float | None) -> str:
    if r is None:
        return "none"
    a = abs(r)
    if a < 0.1:
        return "none"
    if a < 0.3:
        return "weak"
    if a < 0.5:
        return "moderate"
    return "strong"


def correlation_stats(xs: list[float], ys: list[float]) -> dict[str, Any]:
    """Pearson r, 95 % Fisher-z CI, strength/direction and the least-squares line."""
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((a - mx) ** 2 for a in xs)
    syy = sum((b - my) ** 2 for b in ys)
    sxy = sum((a - mx) * (b - my) for a, b in zip(xs, ys, strict=True))
    slope = sxy / sxx if sxx > 0 else None
    intercept = my - slope * mx if slope is not None else None
    if sxx == 0 or syy == 0:
        return {
            "r": None,
            "ci_low": None,
            "ci_high": None,
            "likely_chance": True,
            "strength": "none",
            "direction": "none",
            "slope": slope,
            "intercept": intercept,
        }
    r = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
    if abs(r) == 1.0 or n <= 3:
        lo = hi = r
    else:
        z = math.atanh(r)
        se = 1 / math.sqrt(n - 3)
        lo, hi = math.tanh(z - Z_975 * se), math.tanh(z + Z_975 * se)
    strength = strength_of(r)
    return {
        "r": r,
        "ci_low": lo,
        "ci_high": hi,
        "likely_chance": lo <= 0 <= hi,
        "strength": strength,
        "direction": "none" if strength == "none" else ("positive" if r > 0 else "negative"),
        "slope": slope,
        "intercept": intercept,
    }


def align_days(
    x: dict[datetime.date, float], y: dict[datetime.date, float], lag: int
) -> list[tuple[datetime.date, float, float]]:
    """Pairs (d, x[d], y[d + lag]) for every day both sides have, ascending by d."""
    out = []
    for d in sorted(x):
        yv = y.get(d + datetime.timedelta(days=lag))
        if yv is not None:
            out.append((d, x[d], yv))
    return out


MAX_CORRELATION_POINTS = 1000


@dataclass
class DayValues:
    label: str
    unit: str | None
    values: dict[datetime.date, float]
    basis: Literal["local", "utc"]
    excluded: int = 0


def observed_window(ctx: ResolveContext, win: Win) -> Win | None:
    """A future day cannot be an observed zero; None keeps wholly future ranges valid."""
    if win.start > ctx.now:
        return None
    return Win(win.start, min(win.end, ctx.now), win.preset)


def whole_hour_offsets(tz: ZoneInfo, win: Win) -> bool:
    """True when ``tz`` sits on a whole-hour UTC offset at every day of the window (DST
    changes allowed) — only then does every UTC hour bucket fall inside ONE local day."""
    at = win.start
    step = datetime.timedelta(days=1)
    while True:
        off = at.astimezone(tz).utcoffset()
        if off is None or off.total_seconds() % 3600 != 0:
            return False
        if at >= win.end:
            return True
        at = min(at + step, win.end)


def _fold(
    pairs: list[tuple[datetime.date, float, int]], cumulative: bool
) -> dict[datetime.date, float]:
    totals: dict[datetime.date, list[float]] = {}
    for d, total, count in pairs:
        cur = totals.setdefault(d, [0.0, 0])
        cur[0] += total
        cur[1] += count
    return {d: (t if cumulative else t / c) for d, (t, c) in totals.items() if c}


async def _measurement_days(ctx: ResolveContext, ref: SeriesRef, win: Win) -> DayValues:
    metric, custom = measurement_spec(ref.key)
    second = ref.field == "value2"
    cumulative = is_cumulative_metric(metric, custom) and not second
    label = metric_label(metric, custom, field=ref.field)
    usable = can_render_buckets(await coverage(ctx))
    if win.grain_days <= RAW_MAX_DAYS or not usable:
        readings = await read_raw(ctx, metric, custom, win.start, win.end)
        require_single_unit(metric, (r.unit for r in readings))
        counted = await counted_by_local_day(ctx, metric, custom, win) if cumulative else readings
        pairs = [
            (ctx.local_date(r.at), cast(float, r.value2 if second else r.value), 1)
            for r in counted
            if (r.value2 if second else r.value) is not None
        ]
        return DayValues(
            label,
            modal_unit(r.unit for r in readings),
            _fold(pairs, cumulative),
            "local",
            raw_excluded(ctx, metric, custom, win.start, win.end),
        )
    local = whole_hour_offsets(ctx.tz, win)
    grain = "hour" if local else "day"
    buckets, mixed = await window_buckets(ctx, metric, custom, grain, win)
    if mixed:
        raise TileError("unavailable")
    pairs = []
    for b in buckets:
        total, count = (b.total2, b.count2) if second else (b.total, b.count)
        if not count or total is None:
            continue
        day = ctx.local_date(b.at) if local else b.at.date()
        pairs.append((day, total, count))
    return DayValues(
        label,
        modal_unit(b.unit for b in buckets),
        _fold(pairs, cumulative),
        "local" if local else "utc",
        ctx.memo.get(("window_excluded", metric, custom, win.start, win.end), 0),
    )


async def day_values(ctx: ResolveContext, ref: SeriesRef, win: Win) -> DayValues:
    if ref.domain == "measurement":
        return await _measurement_days(ctx, ref, win)
    ps = await load_points(ctx, ref, win)
    values: dict[datetime.date, float] = {}
    for at, v in ps.points:  # ascending: a lab day keeps its LAST value
        values[ctx.local_date(at)] = v
    return DayValues(ps.label, ps.unit, values, "local")


async def resolve_correlation(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    used = observed_window(ctx, win)
    # A wholly future request still resolves authorized labels, but has no paired days.
    load_window = used or Win(ctx.now, ctx.now)
    x = await day_values(ctx, tile.x, load_window)
    y = await day_values(ctx, tile.y, load_window)
    pairs = align_days(x.values, y.values, tile.lag_days) if used is not None else []
    win = used or win
    n = len(pairs)
    data = CorrelationData(
        x_label=x.label,
        y_label=y.label,
        x_unit=x.unit,
        y_unit=y.unit,
        points=[],
        n=n,
        day_basis="utc" if "utc" in (x.basis, y.basis) else "local",
        lag_days=tile.lag_days,
    )
    if n < MIN_CORRELATION_DAYS:
        return envelope(
            tile,
            win,
            "insufficient",
            "not_enough_days",
            TileDetail(
                have=n, need=MIN_CORRELATION_DAYS, excluded=(x.excluded + y.excluded) or None
            ),
            correlation=data,
        )
    stats = correlation_stats([p[1] for p in pairs], [p[2] for p in pairs])
    data = data.model_copy(
        update={
            **stats,
            "points": [
                CorrelationPoint(day=d, x=xv, y=yv) for d, xv, yv in pairs[-MAX_CORRELATION_POINTS:]
            ],
        }
    )
    return envelope(
        tile,
        win,
        "ok",
        detail=TileDetail(excluded=x.excluded + y.excluded) if x.excluded + y.excluded else None,
        correlation=data,
    )


RESOLVERS = {"correlation": resolve_correlation}


async def validate_series_ref(ctx: ResolveContext, ref: SeriesRef) -> None:
    # Reuse the write validator per series so one stale/foreign reference can be omitted.
    probe = StatTileConfig(id="ref", kind="stat", ref=ref)
    if await tile_ref_errors(ctx.session, ctx.family_id, ctx.member_id, [probe], ctx.cipher):
        raise TileError("unavailable", "reference_missing")


async def overlay_series(ctx: ResolveContext, ref: SeriesRef, axis: str, win: Win) -> SeriesPayload:
    await validate_series_ref(ctx, ref)
    if ref.domain == "measurement":
        ms = await load_measurement(ctx, ref, win)
        if ms.grain == "raw":
            require_single_unit(ms.metric, (r.unit for r in ms.readings))
        return series_payload(ctx, ms, ref, axis)
    ps = await load_points(ctx, ref, win)
    points = [Reading(at, v) for at, v in ps.points]
    if len(points) > RAW_PROMOTE_MAX_READINGS:
        points = decimate(points, RAW_PROMOTE_MAX_READINGS)
    return SeriesPayload(
        ref=ref,
        label=ps.label,
        unit=ps.unit,
        axis=axis,
        grain="raw" if ref.domain in POINT_LOADERS else "day",
        cumulative=ps.cumulative,
        points=[SeriesPoint(t=p.at, v=p.value) for p in points],
        total_count=len(await lab_rows(ctx, ref.key, win))
        if ref.domain == "lab"
        else len(ps.points),
        excluded=ps.excluded,
        nutrient_interpretation=FoodNutrientInterpretationOut.model_validate(ps.interpretation)
        if ps.interpretation
        else None,
    )


async def overlay_markers(ctx: ResolveContext, tile: Any, win: Win) -> list[ChartMarker]:
    markers: list[ChartMarker] = []
    if "episodes" in tile.markers:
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
        ctx.budget.charge(len(rows))
        for e in rows:
            label = None
            if ctx.mode != "egress":
                label = json.loads(
                    ctx.cipher.decrypt_str(
                        e.payload_ciphertext, context=e.aad_context("payload_ciphertext")
                    )
                ).get("kind")
            at = e.started_at if e.started_at.tzinfo else e.started_at.replace(tzinfo=datetime.UTC)
            markers.append(ChartMarker(kind="episode", at=at, label=label))
    if "regimen_changes" in tile.markers:
        start_d, end_d = win.dates(ctx.tz)
        stmt = (
            select(SupplementSpan, Supplement)
            .join(Supplement, SupplementSpan.supplement_id == Supplement.id)
            .where(
                SupplementSpan.family_id == ctx.family_id,
                SupplementSpan.member_id == ctx.member_id,
                Supplement.family_id == ctx.family_id,
                Supplement.member_id == ctx.member_id,
                or_(
                    SupplementSpan.started_on.between(start_d, end_d),
                    SupplementSpan.ended_on.between(start_d, end_d),
                ),
            )
        )
        if not await private_regimen_readable(ctx):
            stmt = stmt.where(Supplement.exclude_from_processing.is_(False))
        span_rows = (await ctx.session.execute(stmt)).all()
        ctx.budget.charge(len(span_rows))
        for span, supp in span_rows:
            try:
                name = decrypt_supplement(ctx.cipher, supp).get("name")
            except PRIVATE_UNREADABLE:
                continue
            if start_d <= span.started_on <= end_d:
                markers.append(
                    ChartMarker(
                        kind="regimen_start", at=ctx.local_noon(span.started_on), label=name
                    )
                )
            if span.ended_on is not None and start_d <= span.ended_on <= end_d:
                markers.append(
                    ChartMarker(kind="regimen_stop", at=ctx.local_noon(span.ended_on), label=name)
                )
    if "annotations" in tile.markers:
        for s in tile.series:
            if s.ref.domain == "measurement":
                metric, custom = measurement_spec(s.ref.key)
                markers.extend(await annotation_markers(ctx, metric, custom, win))
    return sorted(markers, key=lambda m: m.at)


def fallback_label(ref: SeriesRef) -> str:
    """A label for a series that could NOT be loaded (it can't come from its data)."""
    if ref.domain == "mood":
        return "Mood"
    if ref.domain == "measurement":
        try:
            metric, custom = measurement_spec(ref.key)
        except TileError:
            return ref.key
        return metric_label(metric, custom, field=ref.field)
    if ref.domain == "lab":
        return analyte_label(ref.key)
    if ref.domain == "sleep":
        return {"quality": "Sleep quality", "efficiency": "Sleep efficiency"}.get(
            ref.field or "", "Sleep duration"
        )
    if ref.domain == "supplement":
        return "Supplement"
    return ref.key.replace("_", " ").capitalize()


def omit(ctx: ResolveContext, ref: SeriesRef, err: TileError, omitted: list[OmittedSeries]) -> None:
    """In-app, list a series left out (e.g. a journal the caller can't read);
    in egress NEVER — a clinician must not learn that a private item exists."""
    if ctx.mode != "egress":
        omitted.append(
            OmittedSeries(label=fallback_label(ref), reason=err.reason or "internal_error")
        )


async def resolve_overlay(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    payloads: list[SeriesPayload] = []
    omitted: list[OmittedSeries] = []
    errors: list[TileError] = []
    for s in tile.series:
        try:
            payloads.append(await overlay_series(ctx, s.ref, s.axis, win))
        except TileError as e:  # this series only — the others still draw
            errors.append(e)
            omit(ctx, s.ref, e, omitted)
    if not payloads:
        raise errors[0]
    markers = await overlay_markers(ctx, tile, win)
    status = "ok" if any(p.points for p in payloads) else "empty"
    return envelope(
        tile, win, status, series=SeriesData(series=payloads, markers=markers, omitted=omitted)
    )


RESOLVERS["overlay"] = resolve_overlay


async def series_label(ctx: ResolveContext, ref: SeriesRef, win: Win) -> tuple[str, str | None]:
    """(label, unit) — the label is the same `stat_label` StatData carries."""
    unit = None if ref.domain == "measurement" else (await load_points(ctx, ref, win)).unit
    return await stat_label(ctx, ref, win), unit


def date_window(ctx: ResolveContext, first: datetime.date, last: datetime.date) -> Win:
    return resolve_window(HubWindow(start=first, end=last), ctx.tz, ctx.now)


async def regimen_anchor(
    ctx: ResolveContext, supplement_id: uuid.UUID, edge: str
) -> datetime.date | None:
    supp = await ctx.session.get(Supplement, supplement_id)
    if supp is None or supp.family_id != ctx.family_id or supp.member_id != ctx.member_id:
        raise TileError("unavailable", "reference_missing")
    if ctx.mode == "egress" and supp.exclude_from_processing:
        raise TileError("forbidden", "private_item")
    spans = list(
        (
            await ctx.session.execute(
                select(SupplementSpan).where(
                    SupplementSpan.supplement_id == supplement_id,
                    SupplementSpan.family_id == ctx.family_id,
                    SupplementSpan.member_id == ctx.member_id,
                )
            )
        ).scalars()
    )
    if edge == "start":
        dates = [s.started_on for s in spans] or ([supp.started_on] if supp.started_on else [])
    else:
        dates = [s.ended_on for s in spans if s.ended_on] or (
            [supp.ended_on] if supp.ended_on else []
        )
    past = [d for d in dates if d <= ctx.today]
    return max(past) if past else None


async def resolve_compare(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    if tile.mode == "previous_period":
        a, b = previous_window(win, tz=ctx.tz), win
        if any(ref.domain != "measurement" for ref in tile.refs):
            # Native days cannot be split across rolling instant windows. Give every
            # row the same disjoint calendar periods and report those actual windows.
            b = date_window(ctx, *win.dates(ctx.tz))
            first, last = b.dates(ctx.tz)
            days = datetime.timedelta(days=(last - first).days + 1)
            a = date_window(ctx, first - days, first - datetime.timedelta(days=1))
    elif tile.mode == "custom":
        a = resolve_window(tile.a, ctx.tz, ctx.now)
        b = resolve_window(tile.b, ctx.tz, ctx.now)
    else:
        anchor = await regimen_anchor(ctx, tile.supplement_id, tile.edge)
        if anchor is None:
            return envelope(tile, win, "empty")
        span = datetime.timedelta(days=tile.days)
        a = date_window(ctx, anchor - span, anchor - datetime.timedelta(days=1))
        b = date_window(ctx, anchor, anchor + span - datetime.timedelta(days=1))
    # Future native days are not observations. Keep wholly future requested windows
    # valid for display, but return no statistic for them below.
    a = observed_window(ctx, a) or a
    b = observed_window(ctx, b) or b
    rows: list[CompareRow] = []
    excluded = 0
    omitted: list[OmittedSeries] = []
    errors: list[TileError] = []
    for ref in tile.refs:
        try:
            await validate_series_ref(ctx, ref)
            label, unit = await series_label(ctx, ref, b)
            sa = await compute_stat(ctx, ref, tile.stat, a) if a.start <= ctx.now else StatValue()
            sb = await compute_stat(ctx, ref, tile.stat, b) if b.start <= ctx.now else StatValue()
            if ref.domain == "measurement":
                metric, custom = measurement_spec(ref.key)
                for interval in (a, b):
                    excluded += ctx.memo.get(
                        ("window_excluded", metric, custom, interval.start, interval.end),
                        raw_excluded(ctx, metric, custom, interval.start, interval.end),
                    )
            require_comparable_stats(ref, sa, sb)
        except TileError as e:  # this series only
            errors.append(e)
            omit(ctx, ref, e, omitted)
            continue
        withheld = (
            sa.n < SPARSE_READINGS or sb.n < SPARSE_READINGS or sa.value is None or sb.value is None
        )
        rows.append(
            CompareRow(
                ref=ref,
                label=label,
                unit=None if tile.stat == "count" else sb.unit or sa.unit or unit,
                a=sa.value,
                a_n=sa.n,
                b=sb.value,
                b_n=sb.n,
                delta=None if withheld else cast(float, sb.value) - cast(float, sa.value),
                withheld=withheld,
            )
        )
    if not rows:
        raise errors[0]
    status = "empty" if all(r.a_n == 0 and r.b_n == 0 for r in rows) else "ok"
    if status == "empty" and excluded:
        raise TileError("unavailable", excluded=excluded)
    used = Win(start=min(a.start, b.start), end=max(a.end, b.end))
    return envelope(
        tile,
        used,
        status,
        detail=TileDetail(excluded=excluded) if excluded else None,
        compare=CompareData(
            stat=tile.stat,
            window_a=a.resolved(),
            window_b=b.resolved(),
            rows=rows,
            omitted=omitted,
        ),
    )


RESOLVERS["compare"] = resolve_compare
