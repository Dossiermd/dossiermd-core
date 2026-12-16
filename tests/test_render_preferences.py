"""Output snapshots keep independent account presentation policy."""

import json
from importlib import resources
from itertools import product
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.localization import ISO_COUNTRY_CODES
from app.models.user import User
from app.schemas import RenderPreferencesOut
from app.services.render_preferences import (
    DisplayFallback,
    render_clock,
    render_preferences_for_user,
    resolve_render_preferences,
    validate_display_fallback,
)

FIXTURES = Path(__file__).parent / "fixtures"
REPORT = json.loads((FIXTURES / "report_format_v1.json").read_text())
ACCOUNT = json.loads((FIXTURES / "account_format_v1.json").read_text())
DEFAULT = {
    "version": 1,
    "country": None,
    "date_style": "auto",
    "time_style": "auto",
    "date_order": "dmy",
    "hour_cycle": "h24",
    "timezone": "UTC",
}


@pytest.mark.parametrize("row", REPORT["cases"], ids=lambda row: row["id"])
def test_report_snapshot_vectors(row):
    got = resolve_render_preferences(
        **row["preferences"], fallback=validate_display_fallback(**row["fallback"])
    )
    assert got.model_dump() == row["snapshot"]
    if row["kind"] == "clock":
        assert render_clock(row["value"], got) == row["expected"]


@pytest.mark.parametrize("row", ACCOUNT["rows"], ids=lambda row: row["id"])
def test_unchanged_account_vectors(row):
    # The runtime validator tolerates corrupt runtime state; supplied headers do not.
    fallback = DisplayFallback(**row["runtime"])
    got = resolve_render_preferences(**row["preferences"], fallback=fallback)
    assert got.date_order == row["date_order"]
    assert got.hour_cycle == row["hour_cycle"]
    if row["kind"] == "clock":
        assert render_clock(row["value"], got) == row["expected"]


def test_fixture_covers_all_policies_zones_and_style_combinations():
    cases = REPORT["cases"]
    assert REPORT["version"] == 1
    assert cases and len({row["id"] for row in cases}) == len(cases)
    assert {row["preferences"]["country"] for row in cases if row["group"] == "country"} == (
        ISO_COUNTRY_CODES
    )
    zones = set(resources.files("tzdata").joinpath("zones").read_text().splitlines())
    assert {row["snapshot"]["timezone"] for row in cases if row["group"] == "zone"} == zones
    assert {
        (
            row["preferences"]["date_style"],
            row["preferences"]["time_style"],
            row["snapshot"]["timezone"],
        )
        for row in cases
        if row["group"] == "matrix"
    } == set(
        product(
            ["auto", "dmy", "mdy", "ymd", "long"],
            ["auto", "h12", "h24"],
            ["UTC", "Europe/London", "Asia/Kathmandu", "America/Los_Angeles"],
        )
    )
    for row in cases:
        assert row["member_name"] == "Sam Rivera"
        assert row["generated_at"] == "2026-10-16T09:01:00Z"
        assert row["expires_at"] == "2026-10-30T09:01:00Z"
        assert set(row["outputs"]) == {
            "ordinary",
            "condition",
            "hub",
            "authenticated",
            "scheduled",
            "public",
            "print",
            "archive",
        }
        assert "expected" in row


def test_explicit_date_does_not_change_country_clock():
    got = resolve_render_preferences(
        country="GB",
        date_style="mdy",
        time_style=None,
        timezone="Europe/London",
        fallback=validate_display_fallback("en-US", "Asia/Kathmandu"),
    )
    assert got.model_dump() == {
        "version": 1,
        "country": "GB",
        "date_style": "mdy",
        "time_style": "auto",
        "date_order": "mdy",
        "hour_cycle": "h24",
        "timezone": "Europe/London",
    }
    assert render_clock("08:05", got) == "08:05"


@pytest.mark.parametrize(
    "locale",
    [
        "en_US",
        "x" * 36,
        "en-US\r\nX:1",
        "en-u-hc-h12-u-ca-gregory",
        "",
        "e",
        "en-",
        "en--US",
        "en-GB-abc",
        "en-GB-a",
        "en-GB-x",
        "sl-rozaj-ROZAJ",
        "en-a-foo-A-bar",
        "en-GB-u-hc-h12!",
        "én-US",
    ],
)
def test_invalid_hints_are_rejected_without_values_in_errors(locale):
    with pytest.raises(ValueError) as error:
        validate_display_fallback(locale, "UTC")
    assert str(error.value) == "Invalid display preferences"


@pytest.mark.parametrize("zone", ["", "Not/AZone", "UTC\n", "x" * 65, "../UTC"])
def test_invalid_zone_hint_is_rejected_even_when_account_has_a_zone(zone):
    with pytest.raises(ValueError, match="^Invalid display preferences$"):
        validate_display_fallback("en-GB", zone)


@pytest.mark.parametrize(
    "locale,order,cycle",
    [
        ("en-US", "mdy", "h12"),
        ("en-GB", "dmy", "h24"),
        ("fr-FR", "dmy", "h24"),
        ("zh-Hant-TW", "ymd", "h12"),
        ("sl-rozaj-biske", "dmy", "h24"),
        ("en", "dmy", "h24"),
        ("en-ZZ", "dmy", "h24"),
        ("en-001", "dmy", "h24"),
        ("x-private", "dmy", "h24"),
        ("en-US-x-hc-h24", "mdy", "h12"),
        ("en-US-u-hc-h11", "mdy", "h12"),
        ("en-US-u-hc-h23", "mdy", "h24"),
        ("en-US-u-ca-gregory-hc-h24", "mdy", "h24"),
        ("en-US-u-hc-unknown", "mdy", "h12"),
        ("EN-latn-us-U-HC-H24", "mdy", "h24"),
        *[
            (f"en-{region}-u-hc-{cycle}", order, cycle)
            for region, order in [("GB", "dmy"), ("US", "mdy"), ("SE", "ymd")]
            for cycle in ("h12", "h24")
        ],
    ],
)
def test_bounded_bcp47_hints(locale, order, cycle):
    got = resolve_render_preferences(
        country=None,
        date_style=None,
        time_style=None,
        timezone=None,
        fallback=validate_display_fallback(locale, None),
    )
    assert got.country is None
    assert (got.date_order, got.hour_cycle, got.timezone) == (order, cycle, "UTC")


def test_absent_creator_and_projection_use_only_presentation_fields():
    assert render_preferences_for_user(None).model_dump() == DEFAULT
    user = User(country="US", date_style="long", time_style=None, timezone="Asia/Kathmandu")
    got = render_preferences_for_user(user)
    assert got.model_dump() == {
        **DEFAULT,
        "country": "US",
        "date_style": "long",
        "hour_cycle": "h12",
        "timezone": "Asia/Kathmandu",
    }
    assert render_clock("08:05", got) == "8:05 AM"


def test_absent_creator_cannot_inherit_supplied_fallback():
    fallback = validate_display_fallback("en-US", "Asia/Kathmandu")
    assert render_preferences_for_user(None, fallback=fallback).model_dump() == DEFAULT
    assert render_preferences_for_user(User(), fallback=fallback).model_dump() == {
        **DEFAULT,
        "date_order": "mdy",
        "hour_cycle": "h12",
        "timezone": "Asia/Kathmandu",
    }


def test_corrupt_stored_fields_use_deterministic_fallback():
    got = resolve_render_preferences(
        country="ZZ",
        date_style="broken",
        time_style="12h",
        timezone="Not/AZone",
        fallback=DisplayFallback("en-US", "Asia/Kathmandu"),
    )
    # As elsewhere, a nonempty corrupt account country uses GB, not the device's policy.
    assert got.model_dump() == {**DEFAULT, "country": "ZZ", "timezone": "Asia/Kathmandu"}
    got = resolve_render_preferences(
        country=None,
        date_style=None,
        time_style=None,
        timezone=None,
        fallback=DisplayFallback("not_a_locale", "Not/AZone"),
    )
    assert got.model_dump() == DEFAULT


@pytest.mark.parametrize(
    "value", ["8:05", "08:5", "24:00", "12:60", "08:05:00", " 08:05", "٠٨:٠٥", "08:05\n"]
)
def test_invalid_wall_clock_is_never_echoed(value):
    assert render_clock(value, render_preferences_for_user(None)) == "Time unavailable"


@pytest.mark.parametrize(
    "field", ["country", "date_style", "time_style", "date_order", "hour_cycle", "timezone"]
)
def test_snapshot_resolved_fields_are_required(field):
    data = {key: value for key, value in DEFAULT.items() if key != field}
    with pytest.raises(ValidationError):
        RenderPreferencesOut.model_validate(data)


def test_unknown_snapshot_version_is_not_accepted():
    with pytest.raises(ValidationError):
        RenderPreferencesOut.model_validate({**DEFAULT, "version": 2})
