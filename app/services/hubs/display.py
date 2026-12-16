"""Which unit a hub SHOWS a measurement in (fixed 2026-12-05).

The resolver computes in canonical units (one definition of every statistic and verdict). On
the way out, a tile's measurement-domain numbers are expressed ONCE in the unit the account
that views the hub reads that metric in on its Measurements page — the same
`measurement_display_unit` rule (fixture `measurement_display_unit_v1.json`) the clients apply
to raw readings — so a US account's hub says 136.6 mg/dL where its Measurements page does.

Whose account: in-app the signed-in reader, in the archive the EXPORTER (the offline viewer's
Measurements section reads the same snapshot). Egress (a share link and web print, which show
exactly what a link carries) stays canonical, like the physician report it rides in: a
clinician's page has no account to read a preference from.

Only the STAT / SERIES / COMPARE / CORRELATION payloads are converted; each carries its own
``unit`` so every client renders it as given. A ``SeriesSummaryOut`` (``glucose_summary``,
``measurement_summary``) stays canonical as it is everywhere in the API: the clients project it
with their own ``summaryForDisplay``. A conversion that fails leaves that payload canonical and
labelled with its canonical unit — never half-converted.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit import ActorType
from app.models.measurement import MetricType
from app.models.user import User
from app.schemas.hubs import Band, SeriesRef, TileResult
from app.security.principal import Principal
from app.services.hubs.series import measurement_spec
from app.services.measurement_units import (
    convert_metric_value,
    measurement_display_unit,
    normalise_unit,
)


@dataclass(frozen=True)
class DisplayPrefs:
    unit_system: str | None = None
    country: str | None = None
    temperature_unit: str | None = None

    def unit_for(self, metric: MetricType) -> str | None:
        return measurement_display_unit(
            metric.value, self.unit_system, self.country, self.temperature_unit
        )


async def user_display_prefs(session: AsyncSession, user_id: uuid.UUID | None) -> DisplayPrefs:
    user = await session.get(User, user_id) if user_id is not None else None
    if user is None:
        return DisplayPrefs()
    return DisplayPrefs(user.unit_system, user.country, user.temperature_unit)


async def principal_display_prefs(session: AsyncSession, principal: Principal) -> DisplayPrefs:
    """The exporter's prefs; CLI / worker / move-out transports have none (canonical)."""
    if principal.actor_type != ActorType.user:
        return DisplayPrefs()
    try:
        return await user_display_prefs(session, uuid.UUID(principal.actor_id))
    except ValueError:
        return DisplayPrefs()


Conv = Callable[[float | None, str], float | None]


class _Failed(Exception):
    pass


def _converter(
    ref: SeriesRef | None, unit: str | None, prefs: DisplayPrefs
) -> tuple[Conv, str] | None:
    """(convert, display unit) for one measurement payload, or None when nothing changes."""
    if ref is None or ref.domain != "measurement" or unit is None:
        return None
    try:
        metric, _custom = measurement_spec(ref.key)
    except Exception:
        return None
    if metric == MetricType.other:
        return None  # a custom series' own unit is its scale
    target = prefs.unit_for(metric)
    if target is None or normalise_unit(metric, unit) == normalise_unit(metric, target):
        return None

    def conv(v: float | None, kind: str = "value") -> float | None:
        if v is None:
            return None
        out = convert_metric_value(metric, v, unit, target, kind=kind)
        if out.status != "ok" or out.value is None:
            raise _Failed
        return out.value

    return conv, target


def series_unit_for_display(ref: SeriesRef, unit: str | None, prefs: DisplayPrefs) -> str | None:
    """The unit the series picker names a measurement series by — the one its tiles show."""
    found = _converter(ref, unit, prefs)
    return found[1] if found else unit


def _band(band: Band | None, conv: Conv) -> Band | None:
    if band is None:
        return None
    return band.model_copy(
        update={
            "low": conv(band.low, "value"),
            "high": conv(band.high, "value"),
            "low2": conv(band.low2, "value"),
            "high2": conv(band.high2, "value"),
            "target": conv(band.target, "value"),
        }
    )


def _stat(result: TileResult, tile: Any, prefs: DisplayPrefs) -> dict[str, Any]:
    s = result.stat
    if s is None or s.stat in ("count", "in_range_pct"):
        return {}
    found = _converter(getattr(tile, "ref", None), s.unit, prefs)
    if found is None:
        return {}
    conv, target = found
    return {
        "stat": s.model_copy(
            update={
                "value": conv(s.value, "value"),
                "value2": conv(s.value2, "value"),
                "previous": conv(s.previous, "value"),
                "previous_value2": conv(s.previous_value2, "value"),
                "delta": conv(s.delta, "spread"),
                "band": _band(s.band, conv),
                "unit": target,
            }
        )
    }


def _series(result: TileResult, prefs: DisplayPrefs) -> dict[str, Any]:
    data = result.series
    if data is None:
        return {}
    payloads = []
    band = data.band
    changed = False
    for i, p in enumerate(data.series):
        found = _converter(p.ref, p.unit, prefs)
        if found is None:
            payloads.append(p)
            continue
        conv, target = found
        try:
            points = [
                pt.model_copy(
                    update={
                        "v": conv(pt.v, "value"),
                        "v2": conv(pt.v2, "value"),
                        "lo": conv(pt.lo, "value"),
                        "hi": conv(pt.hi, "value"),
                    }
                )
                for pt in p.points
            ]
            # A chart's band belongs to its one series (resolve_chart); convert it with it.
            new_band = _band(band, conv) if i == 0 and len(data.series) == 1 else band
        except _Failed:
            payloads.append(p)
            continue
        payloads.append(p.model_copy(update={"points": points, "unit": target}))
        band = new_band
        changed = True
    if not changed:
        return {}
    return {"series": data.model_copy(update={"series": payloads, "band": band})}


def _compare(result: TileResult, prefs: DisplayPrefs) -> dict[str, Any]:
    data = result.compare
    if data is None or data.stat in ("count", "in_range_pct"):
        return {}
    rows = []
    changed = False
    for r in data.rows:
        found = _converter(r.ref, r.unit, prefs)
        if found is None:
            rows.append(r)
            continue
        conv, target = found
        try:
            rows.append(
                r.model_copy(
                    update={
                        "a": conv(r.a, "value"),
                        "b": conv(r.b, "value"),
                        "delta": conv(r.delta, "spread"),
                        "unit": target,
                    }
                )
            )
            changed = True
        except _Failed:
            rows.append(r)
    return {"compare": data.model_copy(update={"rows": rows})} if changed else {}


def _affine(conv: Conv) -> tuple[float, float]:
    """(scale, offset) of a unit conversion, read off two points."""
    zero = conv(0.0, "value")
    one = conv(1.0, "value")
    if zero is None or one is None:
        raise _Failed
    return one - zero, zero


def _correlation(result: TileResult, tile: Any, prefs: DisplayPrefs) -> dict[str, Any]:
    c = result.correlation
    if c is None:
        return {}
    fx = _converter(getattr(tile, "x", None), c.x_unit, prefs)
    fy = _converter(getattr(tile, "y", None), c.y_unit, prefs)
    if fx is None and fy is None:
        return {}
    ax, bx = _affine(fx[0]) if fx else (1.0, 0.0)
    ay, by = _affine(fy[0]) if fy else (1.0, 0.0)
    # y = s·x + i  ⇒  y' = (ay·s/ax)·x' + ay·i + by − (ay·s/ax)·bx. r and its CI are unit-free.
    slope = intercept = None
    if c.slope is not None and c.intercept is not None:
        slope = ay * c.slope / ax
        intercept = ay * c.intercept + by - slope * bx
    return {
        "correlation": c.model_copy(
            update={
                "points": [
                    p.model_copy(update={"x": ax * p.x + bx, "y": ay * p.y + by}) for p in c.points
                ],
                "slope": slope if c.slope is not None else None,
                "intercept": intercept if c.intercept is not None else None,
                "x_unit": fx[1] if fx else c.x_unit,
                "y_unit": fy[1] if fy else c.y_unit,
            }
        )
    }


def result_for_display(result: TileResult, tile: Any, prefs: DisplayPrefs) -> TileResult:
    """``result`` with its measurement numbers in the account's display unit (see module doc).
    Returns a copy; the memoised canonical values other tiles share are never touched."""
    update: dict[str, Any] = {}
    parts: tuple[Callable[[TileResult, Any, DisplayPrefs], dict[str, Any]], ...] = (
        _stat,
        lambda r, _t, p: _series(r, p),
        lambda r, _t, p: _compare(r, p),
        _correlation,
    )
    for part in parts:
        try:
            update.update(part(result, tile, prefs))
        except _Failed:
            continue  # this payload stays canonical, still labelled with its canonical unit
    return result.model_copy(update=update) if update else result
