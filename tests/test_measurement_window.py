import datetime as dt
import json
from pathlib import Path

import pytest

from app.services import measurement_window
from app.services.measurement_window import (
    MeasurementWindowInvalid,
    inclusive_instant_successor,
    parse_measurement_window,
)

VECTORS = json.loads((Path(__file__).parent / "fixtures/measurement_windows_v1.json").read_text())


@pytest.mark.parametrize(
    "days,tz,as_of,start",
    [
        (7, "Europe/London", "2026-03-29T12:00:00Z", "2026-03-23T00:00:00Z"),
        (7, "Europe/London", "2026-10-25T12:00:00Z", "2026-10-18T23:00:00Z"),
        (7, "Asia/Kathmandu", "2026-10-16T10:00:00Z", "2026-10-09T18:15:00Z"),
        (7, "Pacific/Auckland", "2026-10-16T10:00:00Z", "2026-10-09T11:00:00Z"),
        (7, "Etc/GMT-12", "2026-10-16T12:00:00Z", "2026-10-10T12:00:00Z"),
        (None, "Europe/London", "2026-10-16T10:00:00Z", "2026-07-18T23:00:00Z"),
        (None, None, "2026-10-16T10:00:00Z", "2026-07-19T00:00:00Z"),
    ],
)
def test_report_account_days_include_today_and_cap_at_as_of(days, tz, as_of, start):
    window = measurement_window.measurement_report_window(
        days, tz, dt.datetime.fromisoformat(as_of)
    )
    assert window.start == dt.datetime.fromisoformat(start)
    assert window.end_exclusive == dt.datetime.fromisoformat(as_of)
    assert window.tz == (tz or "UTC")
    assert window.assumed_utc is (tz is None)


@pytest.mark.parametrize("zone", ["Not/AZone", ""])
def test_report_invalid_zone_is_typed(zone):
    with pytest.raises(MeasurementWindowInvalid):
        measurement_window.measurement_report_window(
            7, zone, dt.datetime(2026, 10, 16, tzinfo=dt.UTC)
        )


def test_report_requires_an_aware_as_of():
    with pytest.raises(MeasurementWindowInvalid):
        measurement_window.measurement_report_window(7, "UTC", dt.datetime(2026, 10, 16))


@pytest.mark.parametrize("v", VECTORS, ids=lambda v: v["tz"] + v["date"])
def test_account_day_literals(v):
    w = parse_measurement_window(v["date"], v["date"], v["tz"])
    assert w.start == dt.datetime.fromisoformat(v["start"])
    assert w.end_exclusive == dt.datetime.fromisoformat(v["end"])
    assert (w.end_exclusive - w.start).total_seconds() == v["hours"] * 3600
    assert not w.assumed_utc


def test_old_dates_use_utc_but_timestamp_end_is_not_a_date():
    w = parse_measurement_window("2026-10-16", "2026-10-16", None)
    assert w.tz == "UTC" and w.assumed_utc
    assert w.end_exclusive == dt.datetime(2026, 10, 17, tzinfo=dt.UTC)
    w = parse_measurement_window("2026-10-16", "2026-10-16T23:00:00+05:45", "Asia/Kathmandu")
    assert w.end_exclusive == dt.datetime(2026, 10, 16, 17, 15, tzinfo=dt.UTC)


@pytest.mark.parametrize(
    "start,end,tz",
    [
        ("2026-10-16T00:00:00", None, None),
        (None, "2026-10-16T23:59:59", "Europe/London"),
        ("2026-10-16", "2026-10-16", "Not/AZone"),
        ("2026-02-30", None, "UTC"),
        ("2026-10-17", "2026-10-15", "UTC"),
        (None, "9999-12-31", "UTC"),
    ],
)
def test_invalid_bounds_are_typed(start, end, tz):
    with pytest.raises(MeasurementWindowInvalid):
        parse_measurement_window(start, end, tz)


def test_equal_instants_and_future_dates_are_valid_windows():
    w = parse_measurement_window("2026-10-16T00:00:00Z", "2026-10-16T00:00:00Z", None)
    assert w.start == w.end_exclusive
    assert parse_measurement_window("2030-01-01", "2030-01-01", "UTC").end_exclusive.year == 2030


def test_both_london_autumn_0130_instants_are_inside_one_account_day():
    w = parse_measurement_window("2026-10-25", "2026-10-25", "Europe/London")
    repeats = [
        dt.datetime.fromisoformat(x).astimezone(dt.UTC)
        for x in ("2026-10-25T01:30:00+01:00", "2026-10-25T01:30:00+00:00")
    ]
    assert len(set(repeats)) == 2
    assert all(w.start <= at < w.end_exclusive for at in repeats)


@pytest.mark.parametrize(
    "start,end,tz,want_start,want_end",
    [
        ("2026-10-16", None, "Asia/Kathmandu", "2026-10-15T18:15:00Z", None),
        (None, "2026-10-16", "Asia/Kathmandu", None, "2026-10-16T18:15:00Z"),
        ("2026-10-16T00:00:00.123456+05:45", None, None, "2026-10-15T18:15:00.123456Z", None),
        ("2024-02-29", "2024-02-29", "UTC", "2024-02-29T00:00:00Z", "2024-03-01T00:00:00Z"),
        ("2026-12-31", "2026-12-31", "UTC", "2026-12-31T00:00:00Z", "2027-01-01T00:00:00Z"),
    ],
)
def test_partial_offset_and_calendar_rollovers(start, end, tz, want_start, want_end):
    w = parse_measurement_window(start, end, tz)
    assert w.start == (dt.datetime.fromisoformat(want_start) if want_start else None)
    assert w.end_exclusive == (dt.datetime.fromisoformat(want_end) if want_end else None)


@pytest.mark.parametrize(
    "start,end,tz",
    [
        (None, None, "Not/AZone"),
        ("", None, None),
        (None, "", None),
        (123, None, None),
        (None, 123, None),
        (None, None, ""),
        ("20261016", None, None),
        ("nonsense", None, None),
        ("0001-01-01", None, "Asia/Kathmandu"),
        (None, "9999-12-31T23:59:59-01:00", "UTC"),
    ],
)
def test_malformed_and_overflow_bounds(start, end, tz):
    with pytest.raises(MeasurementWindowInvalid):
        parse_measurement_window(start, end, tz)


def test_successor_adapts_a_closed_instant_in_utc():
    end = dt.datetime.fromisoformat("2026-10-16T23:59:59.999999+05:45")
    assert inclusive_instant_successor(end) == dt.datetime(2026, 10, 16, 18, 15, tzinfo=dt.UTC)


PLANS = json.loads(
    (Path(__file__).parent / "fixtures/measurement_bucket_plans_v1.json").read_text()
)


@pytest.mark.parametrize("vector", PLANS, ids=[v["name"] for v in PLANS])
def test_bucket_plan_vectors_use_the_server_window(vector):
    """The shared bucket-plan vectors plan the window THIS parser
    resolves, so client edge slices and server membership are one interval."""
    w = vector["window"]
    window = parse_measurement_window(w["startDate"], w["endDate"], vector["tz"])
    assert window.start == dt.datetime.fromisoformat(w["start"])
    assert window.end_exclusive == dt.datetime.fromisoformat(w["end"])
    edges = vector["plan"]["edges"]
    assert all(
        window.start
        <= dt.datetime.fromisoformat(e["start"])
        < dt.datetime.fromisoformat(e["end"])
        <= window.end_exclusive
        for e in edges
    )


@pytest.mark.parametrize("end", [dt.datetime(2026, 10, 16), dt.datetime.max.replace(tzinfo=dt.UTC)])
def test_successor_rejects_naive_or_overflow(end):
    with pytest.raises(MeasurementWindowInvalid):
        inclusive_instant_successor(end)
