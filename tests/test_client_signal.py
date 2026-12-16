"""Client version + capability signal and the minimum-version floor (ADR-0062).

The pure rules are pinned by ``tests/fixtures/client_signal_v1.json``, the same file the web,
Android and iOS twins read.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from app.config import Settings, get_settings
from app.services import client_signal as cs

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "client_signal_v1.json").read_text(encoding="utf-8")
)


def test_fixture_constants_match_the_server() -> None:
    assert FIXTURE["headers"] == {
        "kind": cs.CLIENT_KIND_HEADER,
        "version": cs.CLIENT_VERSION_HEADER,
        "capabilities": cs.CLIENT_CAPABILITIES_HEADER,
    }
    assert tuple(FIXTURE["kinds"]) == cs.CLIENT_KINDS
    assert FIXTURE["upgrade_status"] == cs.UPGRADE_STATUS
    assert FIXTURE["upgrade_code"] == cs.UPGRADE_CODE
    assert FIXTURE["policy_path"] == cs.POLICY_PATH
    assert FIXTURE["limits"] == {
        "version_max_chars": cs.VERSION_MAX_CHARS,
        "version_max_parts": cs.VERSION_MAX_PARTS,
        "version_part_max_digits": cs.VERSION_PART_MAX_DIGITS,
        "capability_max_chars": cs.CAPABILITY_MAX_CHARS,
        "capabilities_max_count": cs.CAPABILITIES_MAX_COUNT,
        "capabilities_header_max_chars": cs.CAPABILITIES_HEADER_MAX_CHARS,
    }


@pytest.mark.parametrize("case", FIXTURE["parse_version"], ids=lambda c: repr(c["input"]))
def test_parse_version(case) -> None:
    parsed = cs.parse_client_version(case["input"])
    assert (list(parsed) if parsed is not None else None) == case["parts"]


@pytest.mark.parametrize("case", FIXTURE["compare_versions"], ids=lambda c: f"{c['a']}~{c['b']}")
def test_compare_versions(case) -> None:
    a, b = cs.parse_client_version(case["a"]), cs.parse_client_version(case["b"])
    assert a is not None and b is not None
    assert cs.compare_client_versions(a, b) == case["result"]
    assert cs.compare_client_versions(b, a) == -case["result"]


@pytest.mark.parametrize("case", FIXTURE["parse_capabilities"], ids=lambda c: repr(c["input"]))
def test_parse_capabilities(case) -> None:
    assert list(cs.parse_client_capabilities(case["input"])) == case["result"]


def test_capabilities_are_capped_in_count_and_header_size() -> None:
    many = ",".join(f"c{i}" for i in range(100))
    assert len(cs.parse_client_capabilities(many)) == cs.CAPABILITIES_MAX_COUNT
    assert cs.parse_client_capabilities("a," * 300) == ()
    assert cs.parse_client_capabilities(None) == ()


@pytest.mark.parametrize(
    "case", FIXTURE["below_floor"], ids=lambda c: f"{c['kind']}-{c['version']}"
)
def test_below_floor(case) -> None:
    signal = cs.parse_client_signal({"X-Client": case["kind"], "X-Client-Version": case["version"]})
    floors = case["minimum_versions"]
    floors = (
        {k: v if isinstance(v, str) else None for k, v in floors.items()}
        if isinstance(floors, dict)
        else {}
    )
    assert (cs.below_floor(signal, floors) is not None) is case["result"]


def test_settings_refuse_a_floor_that_is_not_a_version() -> None:
    assert Settings(min_client_version_android=" v1.4.0 ").min_client_version_android == "v1.4.0"
    assert Settings(min_client_version_web="").min_client_version_web == ""
    for bad in ("soon", "1.4.0-rc1", "1.2.3.4.5", "1..2"):
        with pytest.raises(ValueError):
            Settings(min_client_version_ios=bad)


@pytest.fixture
def floors(monkeypatch):
    settings = get_settings()

    def set_floors(**values: str) -> None:
        for kind in cs.CLIENT_KINDS:
            monkeypatch.setattr(settings, f"min_client_version_{kind}", values.get(kind, ""))

    return set_floors


@pytest.mark.asyncio
async def test_client_policy_is_public_no_store_and_exact(client, floors) -> None:
    resp = await client.get("/client-policy")
    assert resp.status_code == 200
    assert resp.json() == {"minimum_versions": {"web": None, "android": None, "ios": None}}
    assert resp.headers["cache-control"] == "no-store"

    floors(android="1.4.0", web="0.2")
    resp = await client.get("/client-policy")
    assert resp.json() == {"minimum_versions": {"web": "0.2", "android": "1.4.0", "ios": None}}


@pytest.mark.asyncio
async def test_floor_refuses_any_request_from_an_old_client_with_one_code(client, floors) -> None:
    floors(android="1.4.0")
    old = {"X-Client": "android", "X-Client-Version": "1.3.9"}
    # Any route: public, authenticated-without-a-session, and one that does not exist.
    for method, path in (
        ("GET", "/instance-info"),
        ("GET", "/me"),
        ("POST", "/auth/refresh"),
        ("POST", "/auth/login"),
        ("GET", "/no/such/route"),
    ):
        resp = await client.request(method, path, headers=old)
        assert resp.status_code == 426, (method, path)
        assert resp.json() == {
            "detail": {
                "code": "client_upgrade_required",
                "message": cs.UPGRADE_MESSAGE,
                "minimum_version": "1.4.0",
            }
        }
        assert "no-store" in resp.headers["cache-control"]
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert "set-cookie" not in resp.headers


@pytest.mark.asyncio
async def test_floor_never_refuses_the_policy_or_the_probes(client, floors) -> None:
    floors(android="9", web="9", ios="9")
    for kind in cs.CLIENT_KINDS:
        old = {"X-Client": kind, "X-Client-Version": "1.0"}
        assert (await client.get("/client-policy", headers=old)).status_code == 200
        assert (await client.get("/healthz", headers=old)).status_code == 200
        assert (await client.get("/health", headers=old)).status_code == 200


@pytest.mark.asyncio
async def test_floor_is_lenient_about_what_it_cannot_read(client, floors) -> None:
    floors(android="1.4.0")
    for headers in (
        {},  # an API key, the Home Assistant plugin, curl
        {"X-Client": "android"},  # no version
        {"X-Client-Version": "1.0"},  # no kind
        {"X-Client": "android", "X-Client-Version": "banana"},
        {"X-Client": "desktop", "X-Client-Version": "0.1"},
        {"X-Client": "ios", "X-Client-Version": "0.1"},  # no floor for this kind
        {"X-Client": "web", "X-Client-Version": "0.1"},
        {"X-Client": "android", "X-Client-Version": "1.4.0"},
        {"X-Client": "Android", "X-Client-Version": "v2.0"},
        {"X-Client": "android", "X-Client-Version": "1.4", "X-Client-Capabilities": "x" * 5000},
    ):
        resp = await client.get("/instance-info", headers=headers)
        assert resp.status_code == 200, headers


@pytest.mark.asyncio
async def test_preflight_is_not_floored_and_allows_the_signal_headers(client, floors) -> None:
    floors(web="9")
    origin = get_settings().cors_origins[0]
    resp = await client.options(
        "/instance-info",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "x-client,x-client-version,x-client-capabilities",
            "X-Client": "web",
            "X-Client-Version": "0.1",
        },
    )
    assert resp.status_code == 200
    allowed = resp.headers["access-control-allow-headers"].lower()
    assert "x-client-version" in allowed and "x-client-capabilities" in allowed
    # The refusal itself is readable cross-origin (CORS wraps the whole stack).
    refused = await client.get(
        "/instance-info", headers={"Origin": origin, "X-Client": "web", "X-Client-Version": "0.1"}
    )
    assert refused.status_code == 426
    assert refused.headers["access-control-allow-origin"] == origin


@pytest.mark.asyncio
async def test_handlers_can_read_the_signal(floors) -> None:
    from fastapi import Depends, FastAPI
    from httpx import ASGITransport, AsyncClient

    app = FastAPI()
    app.add_middleware(cs.ClientSignalMiddleware)

    @app.get("/echo")
    async def echo(signal: cs.ClientSignal = Depends(cs.get_client_signal)) -> dict:
        return {
            "kind": signal.kind,
            "version": signal.version,
            "caps": sorted(signal.capabilities),
            "has": signal.has("vault_key_epoch"),
        }

    floors()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        seen = await http.get(
            "/echo",
            headers={
                "X-Client": "ios",
                "X-Client-Version": "v1.2",
                "X-Client-Capabilities": "upgrade_required, vault_key_epoch,NOPE",
            },
        )
        assert seen.json() == {
            "kind": "ios",
            "version": [1, 2, 0, 0],
            "caps": ["upgrade_required", "vault_key_epoch"],
            "has": True,
        }
        unknown = await http.get("/echo")
        assert unknown.json() == {"kind": None, "version": None, "caps": [], "has": False}


@pytest.mark.asyncio
async def test_the_signal_and_the_refusal_are_not_logged(client, floors, caplog) -> None:
    floors(android="1.4.0")
    marker = "zz_marker_capability"
    with caplog.at_level(logging.DEBUG):
        await client.get(
            "/instance-info",
            headers={
                "X-Client": "android",
                "X-Client-Version": "1.3.7",
                "X-Client-Capabilities": marker,
            },
        )
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert marker not in text and "1.3.7" not in text


def test_the_key_epoch_refusal_in_the_fixture_is_the_one_the_server_raises() -> None:
    import uuid

    from app.security.grant_context import vault_key_epoch_mismatch_exception

    family_id = uuid.uuid4()
    refusal = vault_key_epoch_mismatch_exception(
        family_id=family_id, expected_key_epoch=2, actual_key_epoch=1
    )
    table = FIXTURE["vault_key_epoch"]
    assert refusal.status_code == table["status"]
    assert refusal.detail["code"] == table["code"]
    assert refusal.detail["family_id"] == str(family_id)
    assert (refusal.detail["expected_key_epoch"], refusal.detail["actual_key_epoch"]) == (2, 1)
