"""Static checks on the Home Assistant plugin (`integrations/home-assistant/`).

Home Assistant itself is not a dependency of this repo, so these deliberately cover only
what can be checked without it: the metric map staying in step with the backend enum
(the drift that would silently mislabel a new vital), and the manifest/services/strings
assets staying consistent with the code that reads them.

The metric map is importable here precisely because `const.py` is kept free of
`homeassistant` imports — keep it that way.
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import json
import pathlib
import re
import sys

import pytest
import yaml

from app.models.measurement import MetricType

_HA_ROOT = pathlib.Path(__file__).resolve().parents[1] / "integrations" / "home-assistant"
_COMPONENT = _HA_ROOT / "custom_components" / "dossiermd"


@functools.cache
def _load_const():
    """Import the plugin's const.py standalone (it has no homeassistant imports)."""
    name = "dossiermd_ha_const"
    spec = importlib.util.spec_from_file_location(name, _COMPONENT / "const.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # `dataclasses` resolves this module's string annotations (the file uses
    # `from __future__ import annotations`) via sys.modules, so register before exec.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_every_backend_metric_type_has_a_home_assistant_mapping():
    """A metric added to `MetricType` must gain a label/unit/icon here, or it surfaces in
    Home Assistant as an unlabelled generic 'Reading'. `other` is excluded on purpose:
    custom metrics are named by the user and rendered generically."""
    const = _load_const()
    expected = {m.value for m in MetricType} - {"other"}
    missing = expected - set(const.METRIC_SPECS)
    assert not missing, (
        f"MetricType values with no Home Assistant sensor spec: {sorted(missing)} — "
        f"add them to METRIC_SPECS in {_COMPONENT / 'const.py'}"
    )


def test_metric_map_has_no_entries_the_backend_dropped():
    const = _load_const()
    stale = set(const.METRIC_SPECS) - {m.value for m in MetricType}
    assert not stale, f"METRIC_SPECS entries that are no longer MetricType values: {sorted(stale)}"


@pytest.mark.parametrize(
    ("entered", "expected"),
    [
        ("https://app.eu.example.org", "https://app.eu.example.org"),
        ("https://app.eu.example.org/", "https://app.eu.example.org"),
        ("  https://app.eu.example.org  ", "https://app.eu.example.org"),
        # Copy-pasted from the docs, already carrying the API prefix — must not end up
        # requesting /api/v1/api/v1/...
        ("https://app.eu.example.org/api/v1", "https://app.eu.example.org"),
        ("https://app.eu.example.org/api/v1/", "https://app.eu.example.org"),
        # A self-hoster behind a path prefix keeps it.
        ("http://nas.local:8000", "http://nas.local:8000"),
        ("http://nas.local:8000/dossiermd", "http://nas.local:8000/dossiermd"),
        # No scheme typed — assume https rather than failing.
        ("app.eu.example.org", "https://app.eu.example.org"),
    ],
)
def test_base_url_normalisation(entered: str, expected: str):
    assert _load_const().normalize_base_url(entered) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "ftp://example.com",
        "https://",
        "://x",
        # A query or fragment would swallow every request path; credentials never belong here.
        "https://dossiermd.example.com/?x=",
        "https://dossiermd.example.com/#frag",
        "https://dossiermd.example.com/api;x",
        "https://user:pass@dossiermd.example.com",
        "https://evil.example@dossiermd.example.com",
    ],
)
def test_base_url_rejects_non_http(bad: str):
    with pytest.raises(ValueError):
        _load_const().normalize_base_url(bad)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("C", "°C"),
        ("celsius", "°C"),
        ("°C", "°C"),
        ("mmol/l", "mmol/L"),
        ("MG/DL", "mg/dL"),
        ("kgs", "kg"),
        ("lbs", "lb"),
        # Unknown units pass through untouched — a custom metric can carry anything, and
        # the sensor then reports it verbatim with no device class.
        ("puffs", "puffs"),
        (None, None),
        ("   ", None),
        # "m" is metres (height/waist/hip), NOT minutes — aliasing it to "min" for
        # screen_time's sake would silently break every length series.
        ("m", "m"),
        ("minutes", "min"),
    ],
)
def test_unit_normalisation(raw: str | None, expected: str | None):
    assert _load_const().normalize_unit(raw) == expected


def test_no_unit_alias_maps_a_length_unit_onto_another_dimension():
    """Guards the trap above generally: the alias table must never rewrite a unit that a
    length/mass metric legitimately uses into some other dimension's unit."""
    const = _load_const()
    length_and_mass = const._LENGTH_UNITS | const._MASS_UNITS
    for raw, mapped in const._UNIT_ALIASES.items():
        if raw in length_and_mass:
            assert mapped in length_and_mass, (
                f"unit alias {raw!r} -> {mapped!r} rewrites a length/mass unit into another "
                "dimension; a reading in that unit would be mislabelled"
            )


def test_service_metric_selector_offers_exactly_the_writable_metrics():
    """The `log_measurement` selector is what a user picks from in the UI; if it drifts
    from the backend enum they either cannot log a metric or get a 422 for one that does
    not exist."""
    services = yaml.safe_load((_COMPONENT / "services.yaml").read_text())
    offered = set(services["log_measurement"]["fields"]["metric"]["selector"]["select"]["options"])
    assert offered == {m.value for m in MetricType}


def test_service_event_types_are_real_backend_event_types():
    from app.models.schedule import EventType

    services = yaml.safe_load((_COMPONENT / "services.yaml").read_text())
    offered = set(services["create_event"]["fields"]["event_type"]["selector"]["select"]["options"])
    assert offered <= {e.value for e in EventType}


@pytest.mark.parametrize("name", ["manifest.json", "strings.json", "translations/en.json"])
def test_json_assets_parse(name: str):
    json.loads((_COMPONENT / name).read_text())


def test_manifest_declares_what_home_assistant_needs():
    manifest = json.loads((_COMPONENT / "manifest.json").read_text())
    for key in ("domain", "name", "codeowners", "config_flow", "documentation", "version"):
        assert key in manifest, f"manifest.json is missing {key!r}"
    assert manifest["domain"] == _load_const().DOMAIN
    # No third-party requirements: the plugin rides Home Assistant's own aiohttp session,
    # so installing it can never drag a conflicting dependency into someone's HA.
    assert manifest.get("requirements") == []


def test_translations_match_strings():
    """Home Assistant serves `translations/en.json`; `strings.json` is the source. If they
    drift, the UI silently shows raw keys."""
    strings = json.loads((_COMPONENT / "strings.json").read_text())
    english = json.loads((_COMPONENT / "translations" / "en.json").read_text())
    assert strings == english


def test_every_service_is_described_and_registered():
    """A service defined in services.yaml but never registered (or vice versa) is a dead
    entry in the UI's action picker."""
    services = yaml.safe_load((_COMPONENT / "services.yaml").read_text())
    strings = json.loads((_COMPONENT / "strings.json").read_text())
    registered = set(
        re.findall(r'SERVICE_\w+\s*=\s*"([^"]+)"', (_COMPONENT / "const.py").read_text())
    )

    assert set(services) == registered, "services.yaml and const.py disagree on the service list"
    assert set(strings["services"]) == registered, "strings.json is missing a service description"

    for service_name, definition in services.items():
        described = strings["services"][service_name]["fields"]
        assert set(definition.get("fields") or {}) == set(described), (
            f"{service_name}: services.yaml fields and strings.json descriptions disagree"
        )


def test_config_flow_steps_and_errors_are_all_translated():
    flow_source = (_COMPONENT / "config_flow.py").read_text()
    strings = json.loads((_COMPONENT / "strings.json").read_text())

    steps = set(re.findall(r'step_id="(\w+)"', flow_source))
    assert steps <= set(strings["config"]["step"]) | set(strings["options"]["step"])

    errors = set(re.findall(r'errors\["base"\] = "(\w+)"', flow_source))
    assert errors <= set(strings["config"]["error"]), (
        "config_flow raises an error code with no message in strings.json"
    )


def test_coordinator_consumes_exactly_the_names_only_roster():
    # Execute the real pure snapshot class without importing Home Assistant itself.
    from dataclasses import dataclass, field
    from typing import Any

    path = _COMPONENT / "coordinator.py"
    tree = ast.parse(path.read_text())
    snapshot = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "DossierMDData"
    )
    namespace = {"dataclass": dataclass, "field": field, "Any": Any}
    exec(compile(ast.Module(body=[snapshot], type_ignores=[]), str(path), "exec"), namespace)  # noqa: S102 -- fixed repository source, no external code
    row = {"id": "person", "display_name": "Alex", "relationship_label": None}
    data = namespace["DossierMDData"](members={row["id"]: row})
    assert data.member_name("person") == "Alex"
    assert data.member_name("absent") == "Unknown"
    assert data.series_for_member("person") == []


def test_a_skipped_dose_is_no_longer_due():
    tree = ast.parse((_COMPONENT / "sensor.py").read_text())
    function = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "outstanding_doses"
    )
    namespace: dict = {"Any": object}
    exec(compile(ast.Module([function], []), "sensor.py", "exec"), namespace)  # noqa: S102
    due = namespace["outstanding_doses"]
    assert due({"target_per_day": 2, "doses_today": 0, "skipped_today": 1}) == 1
    assert due({"target_per_day": 2, "doses_today": 1, "skipped_today": 1}) == 0
    assert due({"target_per_day": None, "taken_today": False, "skipped_today": 1}) == 0
    assert due({"target_per_day": None, "taken_today": False, "skipped_today": 0}) == 1


def _load_api():
    """Load api.py as part of a stand-in package, with a minimal aiohttp stand-in."""
    import types

    aiohttp = types.ModuleType("aiohttp")
    aiohttp.ClientTimeout = lambda **kw: kw  # type: ignore[attr-defined]
    aiohttp.ClientError = type("ClientError", (Exception,), {})  # type: ignore[attr-defined]
    aiohttp.ClientSession = object  # type: ignore[attr-defined]
    package = types.ModuleType("dm_ha_pkg")
    package.__path__ = [str(_COMPONENT)]
    saved = {
        k: sys.modules.get(k) for k in ("aiohttp", "dm_ha_pkg", "dm_ha_pkg.const", "dm_ha_pkg.api")
    }
    sys.modules["aiohttp"] = aiohttp
    sys.modules["dm_ha_pkg"] = package
    try:
        for name in ("const", "api"):
            spec = importlib.util.spec_from_file_location(
                f"dm_ha_pkg.{name}", _COMPONENT / f"{name}.py"
            )
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            sys.modules[f"dm_ha_pkg.{name}"] = module
            spec.loader.exec_module(module)
        return sys.modules["dm_ha_pkg.api"]
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


class _Response:
    def __init__(self, status: int) -> None:
        self.status = status
        self.headers: dict[str, str] = {}
        self.content_type = "application/json"

    async def json(self):
        return {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self, status: int = 200) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.status = status

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return _Response(self.status)


def test_client_never_follows_a_redirect_with_the_api_key():
    import asyncio

    api = _load_api()
    session = _Session(status=302)
    client = api.DossierMDClient(session, "https://dossiermd.example.com", "dmk_x")
    with pytest.raises(api.DossierMDError):
        asyncio.run(client.whoami())
    assert session.calls[0][2]["allow_redirects"] is False


def test_supplement_id_stays_one_path_segment():
    import asyncio

    api = _load_api()
    session = _Session()
    client = api.DossierMDClient(session, "https://dossiermd.example.com", "dmk_x")
    asyncio.run(client.log_dose("a/../../members?x=1", {}))
    assert session.calls[0][1] == (
        "https://dossiermd.example.com/api/v1/supplements/a%2F..%2F..%2Fmembers%3Fx%3D1/log"
    )
    for bad in (".", ".."):
        with pytest.raises(api.DossierMDError):
            asyncio.run(client.log_dose(bad, {}))


def test_measurement_idempotency_key_matches_the_server_key_pattern():
    # The server keeps a durable receipt only for keys its own pattern accepts; a key with
    # `:` or `.` fell back to the 24-hour Redis layer alone, and to nothing while Redis was down.
    from app.services.idempotency import _KEY_RE

    key_for = _load_const().measurement_idempotency_key
    reading = {
        "member_id": "0b6f3c1e-2d4a-4f5b-9c8d-7e6f5a4b3c2d",
        "metric_type": "weight",
        "measured_at": "2026-12-21T08:30:00.123456+00:00",
        "value": 72.5,
    }
    key = key_for(reading)
    assert _KEY_RE.fullmatch(key)
    assert key_for(dict(reading)) == key
    assert key_for({**reading, "source": "device", "source_app": "Home Assistant"}) == key
    for change in ({"value": 72.6}, {"unit": "lb"}, {"notes": "after run"}, {"value2": 80}):
        assert key_for({**reading, **change}) != key, change
    assert key_for({**reading, "metric_type": "other", "custom_metric": "Grip"}) != key_for(
        {**reading, "metric_type": "other", "custom_metric": "Reach"}
    )
