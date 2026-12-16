"""Resolve a HubWindow into concrete instants.

Presets mirror web lib/timeRange.ts ``rangeBounds``: ``now - days`` → ``now``. "all" has no
start on the client; server-side it is the last ``BUCKET_MAX_DAYS`` days — the same clamp the
clients apply before a bucket fetch (``bucketFetchWindow``). A custom range is whole LOCAL
days in the request's zone, inclusive.

``14d`` alone is fourteen whole ACCOUNT days — local midnight thirteen days before
today through the next local midnight minus one microsecond — matching the clients'
measurement windows, so a hub's 14-day figure and the app's agree across DST.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status

from app.schemas.hubs import WINDOW_PRESET_DAYS, HubWindow, ResolvedWindow
from app.services.hubs.grain import BUCKET_MAX_DAYS

_US = datetime.timedelta(microseconds=1)


@dataclass(frozen=True)
class Win:
    start: datetime.datetime
    end: datetime.datetime
    preset: str | None = None

    @property
    def span_days(self) -> float:
        return (self.end - self.start).total_seconds() / 86400

    @property
    def grain_days(self) -> float:
        """The span the grain routing reads: a 14D window is fourteen account DAYS even when a
        25-hour DST day makes it longer than 14 × 24 h (it must stay raw, like the clients)."""
        return 14.0 if self.preset == "14d" else self.span_days

    def resolved(self) -> ResolvedWindow:
        return ResolvedWindow(start=self.start, end=self.end, preset=self.preset)

    def dates(self, tz: ZoneInfo) -> tuple[datetime.date, datetime.date]:
        return self.start.astimezone(tz).date(), self.end.astimezone(tz).date()


def _local_midnight(day: datetime.date, tz: ZoneInfo) -> datetime.datetime:
    return datetime.datetime.combine(day, datetime.time.min, tzinfo=tz).astimezone(datetime.UTC)


def _account_days(last: datetime.date, days: int, tz: ZoneInfo, preset: str | None) -> Win:
    """``days`` whole local dates ending with ``last``, end inclusive to the microsecond."""
    start = _local_midnight(last - datetime.timedelta(days=days - 1), tz)
    end = _local_midnight(last + datetime.timedelta(days=1), tz) - _US
    return Win(start=start, end=end, preset=preset)


def resolve_window(window: HubWindow, tz: ZoneInfo, now: datetime.datetime) -> Win:
    if window.preset == "14d":
        return _account_days(now.astimezone(tz).date(), 14, tz, window.preset)
    if window.preset is not None:
        days = WINDOW_PRESET_DAYS[window.preset]
        span = BUCKET_MAX_DAYS if days is None else days
        return Win(start=now - datetime.timedelta(days=span), end=now, preset=window.preset)
    if window.start is None or window.end is None:  # validated by HubWindow
        raise ValueError("custom window requires both dates")
    first = max(
        window.start,
        window.end
        - datetime.timedelta(days=min(BUCKET_MAX_DAYS - 1, (window.end - datetime.date.min).days)),
    )
    try:
        start = datetime.datetime.combine(first, datetime.time.min, tzinfo=tz).astimezone(
            datetime.UTC
        )
        end = datetime.datetime.combine(window.end, datetime.time.max, tzinfo=tz).astimezone(
            datetime.UTC
        )
    except OverflowError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "window is outside the supported datetime range"
        ) from None
    earliest = datetime.datetime.min.replace(tzinfo=datetime.UTC)
    bounded_span = min(datetime.timedelta(days=BUCKET_MAX_DAYS), end - earliest)
    return Win(start=max(start, end - bounded_span), end=end)


def previous_window(w: Win, *, tz: ZoneInfo | None = None) -> Win:
    """The window immediately before ``w`` (compare: previous_period).

    A zoned ``14d`` window's predecessor is the preceding fourteen local dates (a 23- or
    25-hour day still counts once); every other window is the equally long instant span.
    """
    if w.preset == "14d" and tz is not None:
        last = w.start.astimezone(tz).date() - datetime.timedelta(days=1)
        return _account_days(last, 14, tz, w.preset)
    length = w.end - w.start
    return Win(start=w.start - length - _US, end=w.start - _US)


def clamp_days(w: Win, days: int) -> Win:
    """Keep ``w``'s END, at most ``days`` long (the bounded raw fallback)."""
    return Win(start=max(w.start, w.end - datetime.timedelta(days=days)), end=w.end)


def forward_window(now: datetime.datetime, tz: ZoneInfo, days: int) -> Win:
    """From now to the end of the local day ``days`` ahead (appointments)."""
    last = now.astimezone(tz).date() + datetime.timedelta(days=days)
    end = datetime.datetime.combine(last, datetime.time.max, tzinfo=tz)
    return Win(start=now, end=end.astimezone(datetime.UTC))
