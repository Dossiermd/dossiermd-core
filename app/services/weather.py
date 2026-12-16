"""Weather ingestion + the pressure-delta feature the trigger engine reads.

Coarse location cells only (``User.location_cell``, a rounded lat/lon grid) — never a precise
home coordinate. The fetched weather is non-PHI, shared per cell (``WeatherObservation``).
Fetches go through the SSRF guard with redirects disabled; the provider (Open-Meteo) needs no
API key. All outbound weather traffic is the cron below, gated by ``DM_WEATHER_SYNC_ENABLED``.
"""

from __future__ import annotations

import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.weather import WeatherObservation

# Grid resolution for the coarse cell: 0.5° ≈ 55 km — enough for weather, too coarse to
# pinpoint a home. Keep in sync with any client-side cell computation.
_CELL_DEG = 0.5


def make_cell(lat: float, lon: float) -> str:
    """Round a coordinate to the coarse grid cell string used as a stable key."""
    rl = round(round(lat / _CELL_DEG) * _CELL_DEG, 2)
    ro = round(round(lon / _CELL_DEG) * _CELL_DEG, 2)
    return f"{rl},{ro}"


def parse_cell(cell: str) -> tuple[float, float] | None:
    """Inverse of :func:`make_cell`: the cell's representative lat/lon, or None if malformed."""
    try:
        lat_s, lon_s = cell.split(",", 1)
        return float(lat_s), float(lon_s)
    except (ValueError, AttributeError):
        return None


def _daily_from_hourly(times: list[str], values: list[float | None]) -> dict[datetime.date, float]:
    """Aggregate an Open-Meteo hourly series (ISO timestamps + values) to a daily mean."""
    buckets: dict[datetime.date, list[float]] = {}
    for t, v in zip(times, values, strict=False):
        if v is None:
            continue
        day = datetime.date.fromisoformat(t[:10])
        buckets.setdefault(day, []).append(float(v))
    return {d: sum(vs) / len(vs) for d, vs in buckets.items() if vs}


def observations_from_open_meteo(cell: str, payload: dict) -> list[dict]:
    """Turn an Open-Meteo ``/forecast`` response into per-day observation dicts for ``cell``.

    Pure (no I/O) so it's unit-testable. Expects ``hourly`` with ``time`` +
    ``surface_pressure`` / ``relative_humidity_2m`` / ``temperature_2m``."""
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    pressure = _daily_from_hourly(times, hourly.get("surface_pressure") or [])
    humidity = _daily_from_hourly(times, hourly.get("relative_humidity_2m") or [])
    temp = _daily_from_hourly(times, hourly.get("temperature_2m") or [])
    days = sorted(set(pressure) | set(humidity) | set(temp))
    return [
        {
            "location_cell": cell,
            "observed_on": day,
            "pressure_hpa": pressure.get(day),
            "humidity_pct": humidity.get(day),
            "temp_c": temp.get(day),
        }
        for day in days
    ]


async def upsert_observations(session: AsyncSession, rows: list[dict]) -> int:
    """Insert/update weather rows keyed by (location_cell, observed_on). Returns rows written."""
    written = 0
    for r in rows:
        existing = (
            await session.execute(
                select(WeatherObservation).where(
                    WeatherObservation.location_cell == r["location_cell"],
                    WeatherObservation.observed_on == r["observed_on"],
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            session.add(WeatherObservation(**r))
        else:
            existing.pressure_hpa = r["pressure_hpa"]
            existing.humidity_pct = r["humidity_pct"]
            existing.temp_c = r["temp_c"]
        written += 1
    return written


def pressure_delta_series(
    observations: list[WeatherObservation], lag_days: int = 2
) -> dict[datetime.date, float]:
    """The 24–48h barometric-pressure change per day: ``pressure[D] − pressure[D − lag]``.
    A large negative value = a sharp *drop* (the migraine-relevant exposure). Pure so the
    engine + tests share one definition."""
    by_day = {o.observed_on: o.pressure_hpa for o in observations if o.pressure_hpa is not None}
    out: dict[datetime.date, float] = {}
    for day, p in by_day.items():
        prev = by_day.get(day - datetime.timedelta(days=lag_days))
        if prev is not None:
            out[day] = p - prev
    return out


async def weather_feature_series(
    session: AsyncSession,
    location_cell: str,
    start: datetime.date,
    end: datetime.date,
) -> dict[str, dict[datetime.date, float]]:
    """Weather-derived daily feature series for a cell over ``[start, end]`` — currently the
    ``pressure_delta_48h`` series the trigger engine's ``SRC_WEATHER`` features read. Empty
    when the cell has no observations (the engine then skips those features)."""
    rows = list(
        (
            await session.execute(
                select(WeatherObservation).where(
                    WeatherObservation.location_cell == location_cell,
                    WeatherObservation.observed_on >= start - datetime.timedelta(days=2),
                    WeatherObservation.observed_on <= end,
                )
            )
        ).scalars()
    )
    if not rows:
        return {}
    return {"pressure_delta_48h": pressure_delta_series(rows)}
