"""The committed policy and one fixed fixture are shared by every patient renderer."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections import Counter
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from app.country_formats import country_format
from app.localization import ISO_COUNTRY_CODES

ROOT = Path(__file__).resolve().parents[1]
POLICY = "app/data/country_formats.v1.json"
GENERATOR = "scripts/generate_country_formats.mjs"
MAPS = (
    "web/src/lib/countryFormats.ts",
    "android/app/src/main/java/com/dossiermd/ui/CountryFormats.kt",
    "ios/DossierMD/UI/CountryFormats.swift",
)
REQUIRED_EDGE_IDS = {
    "gb-auto-date",
    "gb-auto-clock",
    "gb-auto-instant",
    "us-auto-date",
    "us-auto-clock",
    "us-auto-instant",
    "gb-mdy-date",
    "gb-mdy-clock",
    "us-dmy-date",
    "us-dmy-clock",
    "gb-h12-date",
    "gb-h12-clock",
    "us-ymd-h24-date",
    "us-ymd-h24-clock",
    "us-long-date",
    "us-long-clock",
    "no-country-us-date",
    "no-country-us-clock",
    "no-country-gb-date",
    "no-country-gb-clock",
    "invalid-runtime",
    "h12-midnight",
    "h12-noon",
    "h12-morning",
    "h12-evening",
    "civil-leap-la",
    "wall-clock-la",
    "london-spring-before",
    "london-spring-after",
    "london-autumn-first",
    "london-autumn-second",
    "london-autumn-offset",
    "kathmandu",
    "auckland-previous-year",
    "auckland-current-year",
    "auckland-today",
    "mdy-previous-year",
    "mdy-same-year",
    "ymd-previous-year",
    "ymd-same-year",
    "corrupt-country-date",
    "corrupt-country-clock",
    "invalid-nonleap",
    "invalid-month",
    "invalid-date",
    "invalid-unzoned-instant",
    "invalid-clock-hour",
    "invalid-clock-minute",
    "invalid-clock",
    "invalid-clock-suffix",
    "null-date",
    "empty-date",
    "null-clock",
    "empty-clock",
}


def _policy() -> dict[str, Any]:
    policy: dict[str, Any] = json.loads(
        resources.files("app").joinpath("data/country_formats.v1.json").read_text()
    )
    return policy


def test_country_policy_is_complete_and_has_normative_defaults() -> None:
    policy = _policy()
    assert policy["version"] == 1
    assert set(policy["countries"]) == ISO_COUNTRY_CODES
    assert list(policy["countries"]) == sorted(ISO_COUNTRY_CODES)
    assert len(policy["countries"]) == 249
    assert country_format("GB") == ("dmy", "h24")
    assert country_format("US") == ("mdy", "h12")
    assert policy["toolchain"] == {"node": "24.18.1", "icu": "78.3", "cldr": "48.0"}
    for code, row in policy["countries"].items():
        assert row["date_order"] in {"dmy", "mdy", "ymd"}
        assert row["hour_cycle"] in {"h12", "h24"}
        assert row["date_order_source"] in {"english_region", "region_language", "default"}
        if row["date_order_source"] == "default":
            assert row["resolved_locale"] is None
        else:
            assert row["resolved_locale"]
        assert country_format(code) == (row["date_order"], row["hour_cycle"])


@pytest.mark.parametrize(
    ("country", "order", "cycle", "source"),
    [
        ("CN", "ymd", "h24", "region_language"),
        ("BR", "dmy", "h24", "region_language"),
        ("RU", "dmy", "h24", "region_language"),
        ("MX", "dmy", "h12", "region_language"),
        ("KR", "ymd", "h12", "region_language"),
        ("TW", "ymd", "h12", "region_language"),
        ("IR", "ymd", "h24", "region_language"),
        ("SA", "dmy", "h12", "region_language"),
        ("GB", "dmy", "h24", "english_region"),
        ("US", "mdy", "h12", "english_region"),
    ],
)
def test_country_automatic_order_and_clock_follow_the_region(
    country: str, order: str, cycle: str, source: str
) -> None:
    assert country_format(country) == (order, cycle)
    assert _policy()["countries"][country]["date_order_source"] == source


@pytest.mark.parametrize("country", ["KG", "PY"])
def test_country_without_usable_regional_date_data_defaults_to_dmy(country: str) -> None:
    row = _policy()["countries"][country]
    assert country_format(country)[0] == "dmy"
    assert row["date_order_source"] == "default"
    assert row["resolved_locale"] is None


def test_country_date_order_source_counts_match_the_pinned_regional_data() -> None:
    rows = _policy()["countries"].values()
    assert Counter(row.get("date_order_source") for row in rows) == {
        "english_region": 121,
        "region_language": 121,
        "default": 7,
    }
    assert Counter((row["date_order_source"], row["date_order"]) for row in rows) == {
        ("english_region", "dmy"): 107,
        ("english_region", "mdy"): 10,
        ("english_region", "ymd"): 4,
        ("region_language", "dmy"): 107,
        ("region_language", "ymd"): 14,
        ("default", "dmy"): 7,
    }


@pytest.mark.parametrize("country", ["ZZ", "", "us", "constructor", "__proto__"])
def test_unknown_country_uses_normative_gb_fallback(country: str) -> None:
    assert country_format(country) == ("dmy", "h24")


def test_generated_maps_equal_every_committed_entry() -> None:
    expected = {
        code: (row["date_order"], row["hour_cycle"]) for code, row in _policy()["countries"].items()
    }
    patterns = (
        r'"([A-Z]{2})": \["(dmy|mdy|ymd)", "(h12|h24)"\]',
        r'"([A-Z]{2})" to \("(dmy|mdy|ymd)" to "(h12|h24)"\)',
        r'"([A-Z]{2})": \("(dmy|mdy|ymd)", "(h12|h24)"\)',
    )
    for path, pattern in zip(MAPS, patterns, strict=True):
        rows = re.findall(pattern, (ROOT / path).read_text())
        assert len(rows) == 249, path
        assert {code: (order, cycle) for code, order, cycle in rows} == expected, path


def test_shared_fixture_has_all_policies_fixed_clocks_and_edge_rows() -> None:
    fixture = json.loads((ROOT / "tests/fixtures/account_format_v1.json").read_text())
    assert fixture["version"] == 1
    rows = fixture["rows"]
    ids = [row["id"] for row in rows]
    assert len(ids) == len(set(ids))
    assert REQUIRED_EDGE_IDS <= set(ids)
    # Long is explicitly D Mon YYYY, including for a month-first account.
    for row in rows:
        if row["preferences"]["date_style"] == "long":
            assert row["date_order"] == "dmy", row["id"]
    for kind in ("date", "clock"):
        policy_rows = [row for row in rows if row["id"].startswith(f"country-{kind}-")]
        assert len(policy_rows) == 249
        assert {row["preferences"]["country"] for row in policy_rows} == ISO_COUNTRY_CODES
    for row in rows:
        assert set(row) == {
            "id",
            "preferences",
            "runtime",
            "value",
            "kind",
            "now",
            "expected",
            "date_order",
            "hour_cycle",
        }
        assert set(row["preferences"]) == {"country", "date_style", "time_style", "timezone"}
        assert set(row["runtime"]) == {"locale", "timezone"}
        assert row["kind"] in {"date", "dateTime", "clock", "shortDay", "today"}
        assert re.fullmatch(r"2026-\d\d-\d\dT\d\d:\d\d:\d\dZ", row["now"])
        prefs = row["preferences"]
        # Only missing country allows runtime locale fallback; corrupt country uses GB.
        order, cycle = country_format(
            prefs["country"]
            if prefs["country"] is not None
            else {"en-US": "US", "en-GB": "GB"}.get(row["runtime"]["locale"], "GB")
        )
        if prefs["date_style"] == "long":
            order = "dmy"
        if prefs["date_style"] in {"dmy", "mdy", "ymd"}:
            order = prefs["date_style"]
        if prefs["time_style"] in {"h12", "h24"}:
            cycle = prefs["time_style"]
        assert (row["date_order"], row["hour_cycle"]) == (order, cycle), row["id"]
        assert not any(char in row["expected"] for char in ("\u00a0", "\u202f"))


@pytest.fixture
def node() -> str:
    executable = shutil.which("node")
    if not executable:
        if os.environ.get("DM_TEST_REQUIRE_NODE") == "1":
            pytest.fail(
                "required country-policy generator gate needs Node (DM_TEST_REQUIRE_NODE=1)"
            )
        pytest.skip(
            "Node unavailable; country-policy generator CI gate sets DM_TEST_REQUIRE_NODE=1"
        )
    return executable


@pytest.fixture
def generator_tree(tmp_path: Path) -> Path:
    paths = (
        GENERATOR,
        POLICY,
        *MAPS,
        "app/localization.py",
        "web/src/lib/countries.ts",
        "android/app/src/main/java/com/dossiermd/ui/Countries.kt",
        "ios/DossierMD/UI/Countries.swift",
    )
    for path in paths:
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, target)
    return tmp_path


def _check(node: str, root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 — trusted local generator and temporary test inputs
        [node, str(root / GENERATOR), *args], capture_output=True, text=True, check=False
    )


def test_real_generator_checks_committed_copies_without_refresh(
    node: str, generator_tree: Path
) -> None:
    for args in ((), ("--check",)):
        result = _check(node, generator_tree, *args)
        assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("mutation", ["kotlin", "missing", "duplicate", "metadata"])
def test_real_generator_rejects_drift(node: str, generator_tree: Path, mutation: str) -> None:
    path = generator_tree / POLICY
    policy = json.loads(path.read_text())
    if mutation == "kotlin":
        path = generator_tree / MAPS[1]
        path.write_text(
            path.read_text().replace('"GB" to ("dmy" to "h24")', '"GB" to ("mdy" to "h24")')
        )
    elif mutation == "missing":
        del policy["countries"]["AD"]
        path.write_text(json.dumps(policy, indent=2) + "\n")
    elif mutation == "duplicate":
        text = path.read_text()
        entry = '    "GB": ' + json.dumps(policy["countries"]["GB"]) + ","
        path.write_text(text.replace('  "countries": {', '  "countries": {\n' + entry))
    else:
        policy["toolchain"]["icu"] = "wrong"
        path.write_text(json.dumps(policy, indent=2) + "\n")
    result = _check(node, generator_tree, "--check")
    assert result.returncode != 0, mutation
    assert result.stderr


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        ("missing_source", "GB: row fields"),
        ("unknown_source", "GB: date order source"),
        ("default_locale", "GB: resolved locale"),
    ],
)
def test_real_generator_rejects_invalid_date_order_provenance(
    node: str, generator_tree: Path, mutation: str, error: str
) -> None:
    path = generator_tree / POLICY
    policy = json.loads(path.read_text())
    row = policy["countries"]["GB"]
    if mutation == "missing_source":
        row.pop("date_order_source", None)
    elif mutation == "unknown_source":
        row["date_order_source"] = "unknown"
    else:
        row["date_order_source"] = "default"
    path.write_text(json.dumps(policy, indent=2) + "\n")
    result = _check(node, generator_tree, "--check")
    assert result.returncode != 0, mutation
    assert error in result.stderr


def test_check_never_consults_runtime_locale_data(node: str, generator_tree: Path) -> None:
    runner = generator_tree / "no-runtime-locale.mjs"
    runner.write_text(
        'Intl.DateTimeFormat = Intl.Locale = function () { throw new Error("runtime locale lookup"); };\n'
        'Object.defineProperty(process.versions, "node", { value: "24.0.0" });\n'
        'await import("./scripts/generate_country_formats.mjs");\n'
    )
    result = subprocess.run(  # noqa: S603 — trusted temporary test runner, no shell
        [node, str(runner)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("component", ["node", "icu", "cldr"])
def test_refresh_refuses_unpinned_toolchain_without_writing(
    node: str, generator_tree: Path, component: str
) -> None:
    before = {path: (generator_tree / path).read_bytes() for path in (POLICY, *MAPS)}
    # Every other component reads as pinned, so only the one under test is wrong whatever
    # Node runs this (a hosted runner's own Node failed the node check first).
    pinned = json.loads((generator_tree / POLICY).read_text())["toolchain"]
    pins = {**pinned, component: "wrong"}
    runner = generator_tree / "wrong-toolchain.mjs"
    runner.write_text(
        "".join(
            f'Object.defineProperty(process.versions, "{name}", {{ value: "{value}" }});\n'
            for name, value in pins.items()
        )
        + 'process.argv = [process.argv[0], "scripts/generate_country_formats.mjs", "--refresh"];\n'
        'await import("./scripts/generate_country_formats.mjs");\n'
    )
    result = subprocess.run(  # noqa: S603 — trusted temporary test runner, no shell
        [node, str(runner)], capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert f"--refresh requires {component}" in result.stderr
    assert {path: (generator_tree / path).read_bytes() for path in before} == before
