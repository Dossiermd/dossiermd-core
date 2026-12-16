"""LibreView timestamp handling — must use the UTC FactoryTimestamp, not local Timestamp."""

from __future__ import annotations

import datetime

from app.services.libreview import _parse_ts, _reading_ts


def test_reading_ts_prefers_factory_timestamp_utc():
    # LibreView gives a device-local Timestamp + a UTC FactoryTimestamp. We must use the
    # UTC one, else BST readings land an hour in the future.
    item = {
        "Timestamp": "5/27/2025 10:46:00 AM",  # local (BST)
        "FactoryTimestamp": "5/27/2025 9:46:00 AM",  # UTC
    }
    ts = _reading_ts(item)
    assert ts == datetime.datetime(2025, 5, 27, 9, 46, tzinfo=datetime.UTC)


def test_reading_ts_falls_back_to_timestamp_when_no_factory():
    ts = _reading_ts({"Timestamp": "5/27/2025 9:46:00 AM"})
    assert ts == datetime.datetime(2025, 5, 27, 9, 46, tzinfo=datetime.UTC)


def test_parse_ts_handles_both_formats():
    assert _parse_ts("5/27/2025 9:46 AM") == datetime.datetime(
        2025, 5, 27, 9, 46, tzinfo=datetime.UTC
    )
    assert _parse_ts(None) is None
    assert _parse_ts("garbage") is None
