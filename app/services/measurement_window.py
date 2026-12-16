"""Resolve measurement bounds once into an aware UTC half-open window."""

import datetime as dt
import re
from dataclasses import dataclass
from typing import cast
from zoneinfo import ZoneInfo

from app.localization import is_valid_timezone


class MeasurementWindowInvalid(ValueError):
    """A bound or zone cannot describe a measurement window."""


@dataclass(frozen=True)
class MeasurementWindow:
    start: dt.datetime | None
    end_exclusive: dt.datetime | None
    tz: str
    assumed_utc: bool


def parse_measurement_window(
    start: str | None, end: str | None, tz: str | None
) -> MeasurementWindow:
    zone_name = "UTC" if tz is None else tz
    try:
        if not is_valid_timezone(zone_name):
            raise MeasurementWindowInvalid
        zone = ZoneInfo(zone_name)

        def bound(value: str | None, *, inclusive_date: bool) -> dt.datetime | None:
            if value is None:
                return None
            if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                day = dt.date.fromisoformat(value)
                if inclusive_date:
                    day += dt.timedelta(days=1)
                return dt.datetime.combine(day, dt.time.min, tzinfo=zone).astimezone(dt.UTC)
            # A date must use the strict civil spelling above; other bounds need a clock.
            if "T" not in value and " " not in value:
                raise MeasurementWindowInvalid
            instant = dt.datetime.fromisoformat(value)
            if instant.utcoffset() is None:
                raise MeasurementWindowInvalid
            return instant.astimezone(dt.UTC)

        first = bound(start, inclusive_date=False)
        stop = bound(end, inclusive_date=True)
        if first is not None and stop is not None and first > stop:
            raise MeasurementWindowInvalid
        return MeasurementWindow(first, stop, zone_name, tz is None)
    except (ValueError, TypeError, OverflowError) as exc:
        raise MeasurementWindowInvalid from exc


def inclusive_instant_successor(end: dt.datetime) -> dt.datetime:
    """Adapt a closed internal instant interval to the shared reader's exclusive end."""
    try:
        if end.utcoffset() is None:
            raise MeasurementWindowInvalid
        return end.astimezone(dt.UTC) + dt.timedelta(microseconds=1)
    except (ValueError, OverflowError) as exc:
        raise MeasurementWindowInvalid from exc


def measurement_report_window(
    window_days: int | None, tz: str | None, as_of: dt.datetime
) -> MeasurementWindow:
    """Trailing account-calendar days, including today, capped at report generation."""
    try:
        if as_of.utcoffset() is None:
            raise MeasurementWindowInvalid
        as_of = as_of.astimezone(dt.UTC)
        zone = parse_measurement_window(None, None, tz)
        today = as_of.astimezone(ZoneInfo(zone.tz)).date()
        first = today - dt.timedelta(days=(window_days if window_days is not None else 90) - 1)
        window = parse_measurement_window(first.isoformat(), today.isoformat(), tz)
        return MeasurementWindow(
            window.start,
            min(cast(dt.datetime, window.end_exclusive), as_of),
            window.tz,
            window.assumed_utc,
        )
    except (ValueError, OverflowError) as exc:
        raise MeasurementWindowInvalid from exc
