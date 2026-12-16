"""The hub 14D window is fourteen whole account days, like the clients'
measurement windows, and its comparison predecessor is the preceding fourteen local dates.
Other presets and custom ranges keep their contracts."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from app.schemas.hubs import HubWindow
from app.services.hubs.windows import previous_window, resolve_window

_US = dt.timedelta(microseconds=1)


def _iso(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value)


def test_fourteen_day_hub_window_is_account_calendar_days():
    zone = ZoneInfo("Europe/London")
    now = _iso("2026-10-16T10:01:00+01:00")
    win = resolve_window(HubWindow(preset="14d"), zone, now)
    assert win.start == _iso("2026-10-02T23:00:00+00:00")
    assert win.end + _US == _iso("2026-10-16T23:00:00+00:00")
    prior = previous_window(win, tz=zone)
    assert prior.end + _US == win.start
    assert prior.start == _iso("2026-09-18T23:00:00+00:00")


@pytest.mark.parametrize(
    ("zone", "now"),
    [
        ("Europe/London", "2026-03-29T12:00:00+01:00"),  # spring forward inside the window
        ("Europe/London", "2026-10-25T12:00:00+00:00"),  # fall back inside the window
        ("Europe/London", "2026-04-05T09:00:00+01:00"),  # the prior window holds the 23-hour day
        ("Asia/Kathmandu", "2026-10-16T05:30:00+05:45"),
    ],
)
def test_fourteen_civil_dates_on_each_side_across_dst(zone: str, now: str):
    tz = ZoneInfo(zone)
    win = resolve_window(HubWindow(preset="14d"), tz, _iso(now))
    prior = previous_window(win, tz=tz)
    for w in (win, prior):
        first = w.start.astimezone(tz)
        last = w.end.astimezone(tz)
        assert first.time() == dt.time.min
        assert (last + _US).time() == dt.time.min
        assert (last.date() - first.date()).days + 1 == 14
    assert win.end.astimezone(tz).date() == _iso(now).astimezone(tz).date()
    assert prior.end + _US == win.start
    # A 25-hour day must not tip the window out of the raw grain.
    assert win.grain_days == prior.grain_days == 14


def test_other_presets_and_custom_ranges_keep_their_contracts():
    zone = ZoneInfo("Europe/London")
    now = _iso("2026-10-16T10:01:00+01:00")
    seven = resolve_window(HubWindow(preset="7d"), zone, now)
    assert (seven.start, seven.end) == (now - dt.timedelta(days=7), now)
    assert previous_window(seven, tz=zone).end == seven.start - _US
    assert previous_window(seven, tz=zone).start == seven.start - (seven.end - seven.start) - _US
    custom = resolve_window(
        HubWindow(start=dt.date(2026, 10, 1), end=dt.date(2026, 10, 7)), zone, now
    )
    assert custom.start == _iso("2026-09-30T23:00:00+00:00")
    assert custom.end + _US == _iso("2026-10-07T23:00:00+00:00")
    # Without a zone, even a 14d window keeps the instant-span predecessor.
    win = resolve_window(HubWindow(preset="14d"), zone, now)
    assert previous_window(win).end == win.start - _US
