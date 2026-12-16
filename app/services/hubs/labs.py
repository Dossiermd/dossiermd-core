"""Lab series for hub tiles: values in the analyte's
canonical unit via ``app/services/lab_units.py``; an unconvertible point is EXCLUDED and
counted; flags come from ``resolve_flag`` (via ``result_out``), never re-derived."""

from __future__ import annotations

import datetime
from typing import Any, cast

from sqlalchemy import select

from app.models.lab import LabPanel, LabResult
from app.schemas.hubs import (
    SeriesData,
    SeriesPayload,
    SeriesPoint,
    SeriesRef,
    TileDetail,
    TileResult,
)
from app.services import lab_catalog
from app.services.history_pages import DerivedHistoryTooLarge, preflight_rows
from app.services.hubs.context import ResolveContext, TileError, envelope
from app.services.hubs.series import POINT_LOADERS, PointSeries, load_points
from app.services.hubs.windows import Win
from app.services.lab import decrypt_result, result_out
from app.services.lab_units import (
    LAB_UNIT_CONVERSIONS,
    canonical_unit,
    convert_lab_value,
    normalise_lab_unit,
)
from app.services.private_egress import EgressPurpose, source_predicate
from app.services.read_budgets import DERIVED_HISTORY_BYTE_CAP, DERIVED_HISTORY_ROW_CAP


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def analyte_label(analyte: str) -> str:
    entry = lab_catalog.CATALOG.get(analyte) or {}
    return str(entry.get("label") or analyte.replace("_", " ").capitalize())


async def lab_rows(
    ctx: ResolveContext, analyte: str, win: Win
) -> list[tuple[LabResult, dict[str, Any]]]:
    key = ("lab_rows", analyte, win.start, win.end)
    if key in ctx.memo:
        return cast(list[tuple[LabResult, dict[str, Any]]], ctx.memo[key])
    start_d, end_d = win.dates(ctx.tz)
    stmt = (
        select(LabResult)
        .join(LabPanel, LabResult.panel_id == LabPanel.id)
        .where(
            LabResult.family_id == ctx.family_id,
            LabResult.member_id == ctx.member_id,
            LabPanel.family_id == ctx.family_id,
            LabPanel.member_id == ctx.member_id,
            LabResult.analyte == analyte,
            LabResult.collected_on >= start_d,
            LabResult.collected_on <= end_d,
        )
        .order_by(LabResult.collected_on)
    )
    if ctx.mode == "egress":
        # The one private-egress rule: the panel's own flag AND its source document's privacy
        # and scan state (a panel can be public by column on a private file).
        stmt = stmt.where(
            source_predicate(
                "lab_results", family_id=ctx.family_id, purpose=EgressPurpose.PUBLIC_SHARE
            )
        )
    # Ids + ciphertext lengths first (≤ 10,000 rows / 8 MiB, tightened by what is
    # left of this request's budget); charged before any payload is fetched or decrypted.
    try:
        rows = await preflight_rows(
            ctx.session,
            stmt,
            model=LabResult,
            ciphertext=[LabResult.data_ciphertext],
            row_cap=min(DERIVED_HISTORY_ROW_CAP, ctx.budget.limit - ctx.budget.used),
            byte_cap=DERIVED_HISTORY_BYTE_CAP,
        )
    except DerivedHistoryTooLarge:
        raise TileError("unavailable", "too_much_data") from None
    ctx.budget.charge(len(rows))
    out = [(r, decrypt_result(ctx.cipher, r)) for r in rows]
    ctx.memo[key] = out
    return out


async def load_lab_points(ctx: ResolveContext, ref: SeriesRef, win: Win) -> PointSeries:
    rows = await lab_rows(ctx, ref.key, win)
    # TWIN: labTrendSeries in web/src/lib/labs.ts, Android/iOS LabsScreen.
    # Plain UUID text, then input analyte position within a panel; never result UUID order.
    ordered = sorted(
        enumerate(rows),
        key=lambda item: (item[1][0].collected_on, str(item[1][0].panel_id), item[0]),
    )
    numeric = [(r, d) for _, (r, d) in ordered if _num(d.get("value")) is not None]
    target = canonical_unit(ref.key, [d.get("unit") for _, d in numeric])
    mixed_unknown = (
        ref.key not in LAB_UNIT_CONVERSIONS
        and len({normalise_lab_unit(d.get("unit")) for _, d in numeric}) > 1
    )
    if mixed_unknown:
        target = numeric[-1][1].get("unit")  # no table + disagreeing units: the newest wins
    points: list[tuple[datetime.datetime, float]] = []
    excluded = 0
    for r, d in numeric:
        v = (
            None
            if mixed_unknown and normalise_lab_unit(d.get("unit")) != normalise_lab_unit(target)
            else convert_lab_value(
                ref.key, cast(float, _num(d.get("value"))), d.get("unit"), target
            )
        )
        if v is None:
            excluded += 1
        else:
            points.append((ctx.local_noon(r.collected_on), v))
    return PointSeries(
        label=analyte_label(ref.key),
        unit=target,
        cumulative=False,
        points=points,
        excluded=excluded,
    )


POINT_LOADERS["lab"] = load_lab_points


async def resolve_lab_trend(ctx: ResolveContext, tile: Any, win: Win) -> TileResult:
    ref = SeriesRef(domain="lab", key=tile.analyte)
    rows = await lab_rows(ctx, tile.analyte, win)
    ps = await load_points(ctx, ref, win)
    series = SeriesPayload(
        ref=ref,
        label=ps.label,
        unit=ps.unit,
        grain="raw",
        points=[SeriesPoint(t=at, v=v) for at, v in ps.points],
        total_count=len(rows),
        excluded=ps.excluded,
    )
    return envelope(
        tile,
        win,
        "ok" if rows else "empty",
        None,
        TileDetail(excluded=ps.excluded) if ps.excluded else None,
        lab_results=[
            # Egress strips source free text: a result's note and reference text.
            result_out(r, d).model_copy(update={"notes": None, "ref_text": None})
            if ctx.mode == "egress"
            else result_out(r, d)
            for r, d in rows
        ],
        series=SeriesData(series=[series]),
    )


RESOLVERS = {"lab_trend": resolve_lab_trend}
