"""Verified identity from explicit installation profiles; no DNS/DB/Redis needed."""

from __future__ import annotations

import os
import re
from dataclasses import FrozenInstanceError
from ipaddress import ip_address
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr
from starlette.datastructures import State
from starlette.requests import Request
from starlette.responses import Response

from app.config import Settings
from app.services import ratelimit as rl
from scripts.limiter_policy import limiter_registry
from tests.edition import hosted_cases

_hosted = hosted_cases("client_ip_cases")


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith("DM_") and name not in {"DM_TEST_REDIS_URL", "DM_TEST_REAL_CADDY"}:
            monkeypatch.delenv(name)


def _request(headers: list[tuple[str, str]], peer: str | None = "172.18.0.9") -> Request:
    return Request(
        {
            "type": "http",
            "headers": [(name.lower().encode(), value.encode()) for name, value in headers],
            "client": (peer, 12345) if peer is not None else None,
            "state": {},
        }
    )


# The app_platform profile's own client-IP header (DM_CLIENT_IP_HEADER) in these tests.
EDGE_HEADER = "x-edge-client-ip"


def configure(monkeypatch, mode, peers=()):
    settings = Settings(
        _env_file=None,
        client_ip_mode=mode,
        trusted_proxy_peers=list(peers),
        client_ip_header=EDGE_HEADER if mode == "app_platform" else "",
        jwt_secret="test-signing-secret-1",
    )
    monkeypatch.setattr(rl, "get_settings", lambda: settings)
    return settings


def test_direct_ignores_all_assertions_and_memoizes(monkeypatch):
    configure(monkeypatch, "direct")
    request = _request(
        [
            ("X-Forwarded-For", "198.51.100.99"),
            (EDGE_HEADER, "198.51.100.98"),
            ("Forwarded", "for=198.51.100.97"),
            ("X-Real-IP", "198.51.100.96"),
        ],
        "203.0.113.7",
    )
    identity = rl.client_identity(request)
    assert identity == rl.ClientIdentity("203.0.113.7", "direct", True)
    assert rl.client_identity(Request(request.scope)) is identity
    assert rl.client_identity(request) is identity
    assert rl.client_ip(request) == identity.ip
    request.scope["client"] = ("203.0.113.8", 12345)
    assert rl.client_identity(request) is identity
    with pytest.raises(FrozenInstanceError):
        identity.ip = "203.0.113.8"


def test_identity_and_bucket_are_separate_when_requests_share_state(monkeypatch):
    configure(monkeypatch, "direct")
    first = _request([], "203.0.113.7")
    second = _request([], "203.0.113.8")
    second.scope["state"] = first.scope["state"]

    first_identity = rl.client_identity(first)
    second_identity = rl.client_identity(second)

    assert first_identity == rl.ClientIdentity("203.0.113.7", "direct", True)
    assert second_identity == rl.ClientIdentity("203.0.113.8", "direct", True)
    assert rl.network_bucket(first_identity) != rl.network_bucket(second_identity)
    assert rl.client_identity(first) is first_identity
    assert rl.client_identity(second) is second_identity


def test_identity_ignores_cached_identity_in_shallow_copied_lifespan_state(monkeypatch):
    configure(monkeypatch, "direct")
    lifespan_state = {"client_identity": rl.client_identity(_request([], "203.0.113.6"))}
    first = _request([], "203.0.113.7")
    second = _request([], "203.0.113.8")
    first.scope["state"] = lifespan_state.copy()
    second.scope["state"] = lifespan_state.copy()

    first_identity = rl.client_identity(first)
    second_identity = rl.client_identity(second)

    assert first_identity == rl.ClientIdentity("203.0.113.7", "direct", True)
    assert second_identity == rl.ClientIdentity("203.0.113.8", "direct", True)
    assert rl.network_bucket(first_identity) != rl.network_bucket(second_identity)
    assert rl.client_identity(first) is first_identity
    assert rl.client_identity(second) is second_identity


@pytest.mark.parametrize("render", [repr, str, lambda identity: f"{identity}"])
def test_identity_text_never_exposes_ip(render):
    sentinel_ip = "198.51.100.243"
    identity = rl.ClientIdentity(sentinel_ip, "direct", True)

    rendered = render(identity)

    assert sentinel_ip not in rendered
    assert "direct" in rendered
    assert "verified=True" in rendered


@pytest.mark.parametrize(
    "peer",
    [
        None,
        "",
        "visitor.example",
        "203.0.113.7:443",
        "[::1]",
        "fe80::1%eth0",
        "2001:db8:::1",
        "203.0.113.7,203.0.113.8",
    ],
)
def test_direct_invalid_or_missing_peer_is_unavailable(monkeypatch, peer):
    configure(monkeypatch, "direct")
    request = _request([("X-Forwarded-For", "203.0.113.7")], peer)
    assert rl.client_ip(request) is None
    assert rl.client_identity(request) == rl.ClientIdentity(None, "unavailable", False)


@pytest.mark.parametrize("mode", ["caddy", "app_platform"])
@pytest.mark.parametrize(
    "headers",
    [
        [],
        [("X-Forwarded-For", "")],
        [("X-Forwarded-For", "   ")],
        [("X-Forwarded-For", "198.51.100.1, 203.0.113.7")],
        [("X-Forwarded-For", "203.0.113.7"), ("x-forwarded-for", "203.0.113.7")],
        [("X-Forwarded-For", "203.0.113.7:443")],
        [("X-Forwarded-For", "[2001:db8::1]:443")],
        [("X-Forwarded-For", "fe80::1%eth0")],
        [("X-Forwarded-For", "2001:db8:::1")],
        [("X-Forwarded-For", "visitor.example")],
        [(EDGE_HEADER, "203.0.113.7")],
    ],
)
def test_bad_proxy_evidence_never_falls_back_to_edge(monkeypatch, mode, headers):
    configure(monkeypatch, mode, ["172.18.0.9/32"])
    identity = rl.client_identity(_request(headers))
    assert identity == rl.ClientIdentity(None, "unavailable", False)
    assert rl.network_bucket(identity) is None


@pytest.mark.parametrize(
    "edge_values",
    [
        [""],
        [" "],
        ["198.51.100.8"],
        ["203.0.113.7, 203.0.113.7"],
        ["203.0.113.7", "203.0.113.7"],
        ["203.0.113.7", "198.51.100.8"],
        ["203.0.113.7:443"],
        ["fe80::1%eth0"],
        ["visitor.example"],
    ],
)
def test_edge_header_can_only_invalidate_evidence(monkeypatch, edge_values):
    configure(monkeypatch, "app_platform", ["172.18.0.9/32"])
    headers = [("X-Forwarded-For", "203.0.113.7")]
    headers += [(EDGE_HEADER, value) for value in edge_values]
    assert rl.client_identity(_request(headers)).ip is None


@pytest.mark.parametrize("mode", ["caddy", "app_platform"])
@pytest.mark.parametrize(
    ("asserted", "expected"),
    [
        ("203.0.113.7", "203.0.113.7"),
        (" 2001:0DB8:1:2::7 ", "2001:db8:1:2::7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
    ],
)
def test_only_an_exact_trusted_peer_can_assert_xff(monkeypatch, mode, asserted, expected):
    configure(monkeypatch, mode, ["172.18.0.9/32"])
    headers = [("X-Forwarded-For", asserted)]
    assert rl.client_identity(_request(headers)) == rl.ClientIdentity(expected, mode, True)
    for peer in ("172.18.0.10", None, "edge", "fe80::1%eth0"):
        assert rl.client_identity(_request(headers, peer)).ip is None


@pytest.mark.parametrize(
    ("peer", "spec"),
    [
        ("fd00::9", "fd00::9/128"),
        ("::ffff:172.18.0.9", "172.18.0.9/32"),
        ("172.18.0.9", "::ffff:172.18.0.9/128"),
    ],
)
def test_ipv6_and_mapped_proxy_peers(monkeypatch, peer, spec):
    configure(monkeypatch, "caddy", [spec])
    headers = [("X-Forwarded-For", "203.0.113.7")]
    assert rl.client_identity(_request(headers, peer)).ip == "203.0.113.7"
    assert rl.client_identity(_request(headers, "fd00::10")).ip is None


@pytest.mark.parametrize(
    ("xff", "edge_ip", "expected"),
    [
        ("203.0.113.7", "::ffff:203.0.113.7", "203.0.113.7"),
        ("2001:db8::7", "2001:0DB8::7", "2001:db8::7"),
    ],
)
def test_edge_header_cross_check_normalizes(monkeypatch, xff, edge_ip, expected):
    configure(monkeypatch, "app_platform", ["172.18.0.9"])
    headers = [("X-Forwarded-For", xff), (EDGE_HEADER, edge_ip)]
    assert rl.client_identity(_request(headers)).ip == expected


@pytest.mark.parametrize("peer", [None, "172.18.0.9", "203.0.113.7"])
def test_unverified_relay_never_accepts_socket_or_forged_headers(monkeypatch, peer):
    configure(monkeypatch, "unverified_proxy")
    request = _request([("X-Forwarded-For", "203.0.113.7"), (EDGE_HEADER, "203.0.113.7")], peer)
    assert rl.client_identity(request) == rl.ClientIdentity(None, "unavailable", False)
    assert rl.network_bucket(rl.client_identity(request)) is None


@pytest.mark.parametrize(
    ("peer", "expected"),
    [
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("2001:0DB8::7", "2001:db8::7"),
    ],
)
def test_direct_normalizes_addresses(monkeypatch, peer, expected):
    configure(monkeypatch, "direct")
    assert rl.client_identity(_request([], peer)).ip == expected


def test_legacy_true_is_unverified_even_with_forged_xff(monkeypatch):
    settings = Settings(_env_file=None, trust_proxy_headers=True)
    monkeypatch.setattr(rl, "get_settings", lambda: settings)
    assert rl.client_ip(_request([("X-Forwarded-For", "203.0.113.7")])) is None


def test_network_grouping_and_key_rotation(monkeypatch):
    settings = configure(monkeypatch, "direct")

    def bucket(ip):
        return rl.network_bucket(rl.ClientIdentity(ip, "direct", True))

    first = bucket("2001:db8:1:2::1")
    assert first == "v1:107875b16ea09b8d7ea10232f355b482ed53aca84a7af4d177166380a352a29e"
    assert first == bucket("2001:db8:1:2:ffff::9")
    assert first != bucket("2001:db8:1:3::1")
    assert bucket("::ffff:203.0.113.7") == bucket("203.0.113.7")
    assert bucket("203.0.113.7") != bucket("203.0.113.8")
    assert re.fullmatch(r"v1:[0-9a-f]{64}", first)
    monkeypatch.setattr(
        rl,
        "get_settings",
        lambda: settings.model_copy(update={"jwt_secret": SecretStr("test-signing-secret-2")}),
    )
    assert first != bucket("2001:db8:1:2::1")


@pytest.mark.parametrize(
    ("ip", "verified"),
    [
        (None, False),
        ("203.0.113.7", False),
        (None, True),
        ("fe80::1%eth0", True),
        ("visitor.example", True),
    ],
)
def test_unavailable_or_invalid_identity_has_no_bucket(monkeypatch, ip, verified):
    configure(monkeypatch, "direct")
    assert rl.network_bucket(rl.ClientIdentity(ip, "unavailable", verified)) is None


async def test_named_peers_expire_for_new_requests_without_changing_a_memoized_one(monkeypatch):
    from app.services.proxy_peers import ProxyPeerSet

    configure(monkeypatch, "app_platform", ["service:edge"])
    now = [0.0]
    peers = ProxyPeerSet(
        ["service:edge"], resolve=AsyncMock(return_value={"172.18.0.9"}), clock=lambda: now[0]
    )
    headers = [("X-Forwarded-For", "203.0.113.7")]
    assert rl.client_ip(_request(headers)) is None  # no lifespan: never resolve on a request
    await peers.refresh()
    app = SimpleNamespace(state=State({"client_proxy_peers": peers}))
    request = _request(headers)
    request.scope["app"] = app
    identity = rl.client_identity(request)
    assert identity.source == "app_platform"
    assert peers.contains(ip_address("172.18.0.9"))
    now[0] = 60.0
    fresh = _request(headers)
    fresh.scope["app"] = app
    assert rl.client_identity(fresh) == rl.ClientIdentity(None, "unavailable", False)
    assert rl.client_identity(request) is identity


def _observations():
    """Synthetic header shapes; a real proxy's recorded shapes use the same schema."""
    return [
        dict(
            case=case,
            mode=mode,
            peer="172.18.0.9",
            xff=xff,
            edge_client_ip=edge,
            forwarded=[],
            x_real_ip=[],
            expected_ip=ip,
            expected_source=source,
        )
        for case, mode, xff, edge, ip, source in [
            (
                "edge-header-agrees",
                "app_platform",
                ["203.0.113.7"],
                ["203.0.113.7"],
                "203.0.113.7",
                "app_platform",
            ),
            ("edge-empty-forwarded-for", "app_platform", [""], [], None, "unavailable"),
            (
                "edge-header-repeated",
                "app_platform",
                ["203.0.113.7"],
                ["203.0.113.7", "198.51.100.99"],
                None,
                "unavailable",
            ),
            ("edge-no-headers", "app_platform", [], [], None, "unavailable"),
            ("unverified-no-headers", "unverified_proxy", [], [], None, "unavailable"),
            (
                "unverified-with-headers",
                "unverified_proxy",
                ["203.0.113.7"],
                ["203.0.113.7"],
                None,
                "unavailable",
            ),
            ("self-host-caddy", "caddy", ["203.0.113.7"], [], "203.0.113.7", "caddy"),
        ]
    ]


@pytest.mark.parametrize("observation", _observations(), ids=lambda item: item["case"])
def test_edge_header_shapes_reach_the_same_api_policy(monkeypatch, observation):
    peer = observation["peer"]
    configure(
        monkeypatch,
        observation["mode"],
        ["192.0.2.255" if "direct-origin" in observation["case"] else peer]
        if observation["mode"] in ("caddy", "app_platform")
        else [],
    )
    headers = [
        (name, value)
        for name, field in (
            ("X-Forwarded-For", "xff"),
            (EDGE_HEADER, "edge_client_ip"),
            ("Forwarded", "forwarded"),
            ("X-Real-IP", "x_real_ip"),
        )
        for value in observation[field]
    ]
    identity = rl.client_identity(_request(headers, peer))
    assert identity.ip == observation["expected_ip"]
    assert identity.source == observation["expected_source"]


@pytest.mark.parametrize(
    ("mode", "peer", "headers"),
    [
        ("unverified_proxy", "172.18.0.9", []),
        ("caddy", "172.18.0.10", [("X-Forwarded-For", "203.0.113.7")]),
        ("caddy", "172.18.0.9", [("X-Forwarded-For", "203.0.113.7, 203.0.113.8")]),
    ],
)
async def test_unavailable_has_no_network_counter(monkeypatch, caplog, mode, peer, headers):
    configure(monkeypatch, mode, ["172.18.0.9"] if mode == "caddy" else [])
    redis = AsyncMock()
    await rl.network_rate_limit(
        redis, _request(headers, peer), "login", limit=20, window_seconds=300
    )
    redis.incr.assert_not_awaited()
    assert "203.0.113.7" not in caplog.text


async def test_network_adapter_preserves_budget_and_opaque_namespace(monkeypatch, caplog):
    from fastapi import HTTPException

    configure(monkeypatch, "direct")
    request = _request([], "203.0.113.7")
    redis = AsyncMock()
    redis.incr.return_value = 1
    await rl.network_rate_limit(redis, request, "login", limit=20, window_seconds=300)
    key = redis.incr.call_args.args[0]
    assert re.fullmatch(r"rl:login:ip:v1:[0-9a-f]{64}:[0-9]+", key)
    redis.expire.assert_awaited_once_with(key, 300)
    redis.incr.return_value = 21
    with pytest.raises(HTTPException) as caught:
        await rl.network_rate_limit(redis, request, "login", limit=20, window_seconds=300)
    assert caught.value.status_code == 429
    redis.expire.assert_awaited_with(key, 300, nx=True)
    assert "203.0.113.7" not in caplog.text


@pytest.mark.parametrize(
    ("ip", "source", "verified", "expected"),
    [
        ("203.0.113.7", "direct", True, "IP 203.0.113.7"),
        ("2001:db8::7", "caddy", True, "IP 2001:db8::7"),
        ("203.0.113.8", "app_platform", True, "IP 203.0.113.8"),
        ("100.101.102.103", "tailnet", True, "Tailnet IP 100.101.102.103"),
        (None, "unavailable", False, "IP unavailable"),
        ("172.18.0.9", "direct", False, "IP unavailable"),
        ("172.18.0.9", "future-source", True, "IP unavailable"),
        ("", "direct", True, "IP unavailable"),
    ],
)
def test_signin_identity_copy(monkeypatch, ip, source, verified, expected):
    assert rl.identity_ip_line(rl.ClientIdentity(ip, source, verified)) == expected


@pytest.mark.network
@pytest.mark.foundation_redis
@pytest.mark.parametrize(
    "addresses",
    [
        ["2001:db8:7:9::1", "2001:db8:7:9::abcd", "2001:db8:7:a::1"],
        ["203.0.113.7", "::ffff:203.0.113.7", "203.0.113.8"],
    ],
)
async def test_real_redis_network_keys_hide_raw_ips_and_group_networks(
    monkeypatch, caplog, addresses
):
    import logging
    from uuid import uuid4

    from fastapi import HTTPException
    from redis.asyncio import Redis

    caplog.set_level(logging.DEBUG)
    configure(monkeypatch, "direct")
    prefix = "s03p02-" + uuid4().hex
    monkeypatch.setattr(rl, "time", SimpleNamespace(time=lambda: 1_800_000_120))
    # Required owner/CI gate: a missing URL fails, never silently skips.
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        try:
            await rl.network_rate_limit(
                redis, _request([], addresses[0]), prefix, limit=1, window_seconds=300
            )
            with pytest.raises(HTTPException) as caught:
                await rl.network_rate_limit(
                    redis, _request([], addresses[1]), prefix, limit=1, window_seconds=300
                )
            assert caught.value.status_code == 429
            await rl.network_rate_limit(
                redis, _request([], addresses[2]), prefix, limit=1, window_seconds=300
            )
            keys = [key async for key in redis.scan_iter(match=f"rl:{prefix}:*")]
            assert len(keys) == 2
            for address in addresses:
                assert all(address.encode() not in key for key in keys)
                assert address not in caplog.text
            assert "2001:db8:7:9::/64" not in caplog.text
            for key in keys:
                assert re.fullmatch(rb"rl:s03p02-[0-9a-f]+:ip:v1:[0-9a-f]{64}:[0-9]+", key)
                assert 0 < await redis.ttl(key) <= 300
        finally:
            keys = [key async for key in redis.scan_iter(match=f"rl:{prefix}:*")]
            if keys:
                await redis.delete(*keys)


@pytest.mark.parametrize(
    ("module", "function", "purpose", "limit", "window"),
    [
        ("auth", "country_availability_check", "country_availability", 120, 3600),
        ("auth", "register", "register", 10, 3600),
        ("auth", "register_and_accept", "register_accept", 10, 3600),
        ("auth", "register_and_graduate", "register_graduate", 10, 3600),
        ("auth", "demo_session", "demo", 30, 300),
        ("auth", "request_password_reset", "request_reset", 30, 3600),
        ("auth", "reset_password", "reset_password", 20, 3600),
        ("auth", "recover_account", "recover", 20, 3600),
        ("auth_email", "verify_signup", "signup_confirm", 20, 3600),
        # admin_login left this adapter: its closed ceremony budget is pinned by
        # tests/test_admin_issuer.py::test_ceremony_admission_precedes_lookup.
        # The hosted support handlers' cases load only with the extension.
        *(_hosted.NETWORK_CONSUMERS if _hosted else ()),
    ],
)
@pytest.mark.parametrize("mode", ["direct", "unverified_proxy"])
async def test_every_network_consumer_invokes_the_policy_adapter(
    monkeypatch, memory_auth_policy, module, function, purpose, limit, window, mode
):
    import importlib
    import inspect

    from fastapi import HTTPException

    from tests.account_acceptance import valid_acceptance
    from tests.test_cost_admission import ScriptClient

    settings = configure(monkeypatch, mode)
    # A dotted name is a module of the hosted extension, not one under app/api.
    api = importlib.import_module(module if "." in module else "app.api." + module)
    adapter = AsyncMock(side_effect=HTTPException(418, "adapter reached"))
    registry_admission = module in {"auth", "auth_email"}
    if registry_admission:
        # Keep real network admission; stop at the external global-work seam.
        monkeypatch.setattr(rl, "_admit_global", adapter)
        if function == "reset_password":
            # Reset checks cheap proof after global admission; invalid proof then
            # enters the ordinary network budget and returns its existing 400.
            adapter.side_effect = None
    else:
        monkeypatch.setattr(api, "network_rate_limit", adapter)
    if module == "auth_email":
        monkeypatch.setattr(api, "_require_enabled", lambda: None)
    if module == "inbound_senders":
        monkeypatch.setattr(api, "email_in_configured", lambda: True)
    if hasattr(api, "rate_limit"):
        monkeypatch.setattr(api, "rate_limit", AsyncMock())
    request = _request([], "203.0.113.7")
    req = SimpleNamespace(
        acceptance=SimpleNamespace(**valid_acceptance()),
        email="owner@example.com",
        token="synthetic",
        # Reset evidence: none presented.
        prior_mail_token=None,
        prior_signin_code=None,
    )
    values = dict(
        req=req,
        body=req,
        request=request,
        response=Response(),
        session=AsyncMock(),
        redis=ScriptClient(),
        token="synthetic",
        country="GB",
        pw=None,
        x_share_password=None,
        redis_degraded=False,
    )
    target = getattr(api, function)
    kwargs = {name: values[name] for name in inspect.signature(target).parameters if name in values}
    with pytest.raises(HTTPException) as stopped:
        await target(**kwargs)
    assert stopped.value.status_code == (400 if function == "reset_password" else 418)
    if registry_admission:
        policy = limiter_registry(settings)[f"auth.{purpose}.network"]
        assert (policy.ceiling, policy.window_seconds) == (limit, window)
        adapter.assert_awaited_once_with(kwargs["redis"])
        kwargs["session"].execute.assert_not_awaited()
        if mode == "unverified_proxy":
            assert not memory_auth_policy.counters
        else:
            opaque = rl.network_bucket(rl.ClientIdentity("203.0.113.7", "direct", True))
            assert opaque is not None
            key = f"auth:v1:network:{purpose}:{opaque}"
            assert memory_auth_policy.counters[key] == (1, window * 1000)
            memory_auth_policy.counters[key] = (limit, window * 1000)
            with pytest.raises(HTTPException) as refused:
                await target(**kwargs)
            assert refused.value.status_code == 429
            assert refused.value.headers["Retry-After"] == str(window)
            assert memory_auth_policy.counters[key] == (limit, window * 1000)
            assert adapter.await_count == (2 if function == "reset_password" else 1)
            kwargs["session"].execute.assert_not_awaited()
        return
    adapter.assert_awaited_once_with(
        kwargs["redis"], request, purpose, limit=limit, window_seconds=window
    )


@pytest.mark.network
@pytest.mark.foundation_redis
async def test_real_redis_login_keeps_two_clients_isolated(
    client, real_auth_redis, monkeypatch, caplog
):
    from uuid import uuid4

    from app.deps import get_redis
    from app.main import app
    from app.services.proxy_peers import ProxyPeerSet

    configure(monkeypatch, "caddy", ["127.0.0.1"])
    monkeypatch.setattr(app.state, "client_proxy_peers", ProxyPeerSet(["127.0.0.1"]), raising=False)
    app.dependency_overrides[get_redis] = lambda: real_auth_redis
    suffix = uuid4().int % (2**32)
    first, second = str(ip_address(suffix)), str(ip_address((suffix + 1) % (2**32)))

    async def login(address):
        bucket = rl.network_bucket(rl.ClientIdentity(address, "caddy", True))
        key = f"auth:v1:network:login:{bucket}"
        response = await client.post(
            "/auth/login",
            json={"email": f"s03-{uuid4().hex}@example.com", "password": "wrong"},
            headers={"X-Forwarded-For": address},
        )
        return response, key

    response, spent_key = await login(first)
    assert response.status_code == 401
    await real_auth_redis.set(spent_key, 60, ex=60)
    response, _ = await login(first)
    assert response.status_code == 429 and response.headers["Retry-After"]
    response, other_key = await login(second)
    assert response.status_code == 401
    assert spent_key != other_key
    assert await real_auth_redis.get(other_key) == b"1"
    assert first not in spent_key and second not in other_key
    assert first not in caplog.text and second not in caplog.text


def test_backend_workflow_requires_real_redis_with_pinned_service():
    from pathlib import Path

    import yaml

    # The real-Redis identity tests run in the hosted strict security lane (`foundation_redis`, which
    # refuses skips), not in backend.yml: that job is routed to the self-hosted runners, which have no
    # Docker socket for service containers.
    backend = yaml.safe_load(Path(".github/workflows/backend.yml").read_text())["jobs"]["backend"]
    assert "services" not in backend
    security = yaml.safe_load(Path(".github/workflows/backend-pg-security.yml").read_text())[
        "jobs"
    ]["shard"]
    assert security["runs-on"] == "ubuntu-latest"
    service = security["services"]["redis"]
    assert (
        service["image"]
        == "redis:7-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
    )
    assert "redis-cli ping" in service["options"] and "--health-retries" in service["options"]
    assert any("foundation_redis" in step.get("run", "") for step in security["steps"])
    for test in (
        test_real_redis_network_keys_hide_raw_ips_and_group_networks,
        test_real_redis_login_keeps_two_clients_isolated,
    ):
        marks = {mark.name for mark in getattr(test, "pytestmark", [])}
        assert {"foundation_redis", "network"} <= marks, test.__name__


@pytest.mark.parametrize(
    "module,function,purpose,limit,window",
    # admin_login's per-account budget moved to the operator ceremony admission
    # (tests/test_admin_issuer.py::test_ceremony_budget_keys_hold_no_identifier_and_fail_closed).
    # What is left is the hosted support contact form's, which loads only with the extension.
    list(_hosted.RETAINED_CONTROLS) if _hosted else [],
)
async def test_unavailable_network_retains_existing_account_and_token_controls(
    monkeypatch, module, function, purpose, limit, window
):
    import importlib
    import inspect

    from fastapi import HTTPException

    configure(monkeypatch, "unverified_proxy")
    # A dotted name is a module of the hosted extension, not one under app/api.
    api = importlib.import_module(module if "." in module else "app.api." + module)
    adapter = AsyncMock(wraps=rl.network_rate_limit)
    monkeypatch.setattr(api, "network_rate_limit", adapter)
    retained = AsyncMock(side_effect=HTTPException(418, "retained control reached"))
    monkeypatch.setattr(api, "rate_limit", retained)
    redis = AsyncMock()
    request = _request([("X-Forwarded-For", "203.0.113.7")])
    values = dict(
        req=SimpleNamespace(email="owner@example.com"),
        request=request,
        session=AsyncMock(),
        redis=redis,
        token="synthetic",
    )
    target = getattr(api, function)
    kwargs = {name: values[name] for name in inspect.signature(target).parameters if name in values}
    with pytest.raises(HTTPException) as stopped:
        await target(**kwargs)
    assert stopped.value.status_code == 418
    key_value = (
        api._email_rate_key("owner@example.com")
        if function == "submit_contact"
        else "owner@example.com"
    )
    retained.assert_awaited_once_with(
        redis, f"{purpose}:{key_value}", limit=limit, window_seconds=window
    )
    assert adapter.await_count == 1
    redis.incr.assert_not_awaited()


async def test_unverified_network_reset_recipient_suppression_precedes_lookup_and_send(
    client, monkeypatch, memory_auth_policy, mail
):
    from app.api import auth
    from app.deps import get_session
    from app.main import app
    from app.services import email_budgets

    configure(monkeypatch, "unverified_proxy")
    baseline = await client.post("/auth/request-reset", json={"email": "other@example.com"})
    assert baseline.status_code == 204
    clock = [86400]
    monkeypatch.setattr(email_budgets, "time", SimpleNamespace(time=lambda: clock[0]))
    for i in range(3):
        await email_budgets.reserve_email(
            email_budgets.MailIntent("access", "owner@example.com", f"reset-{i}")
        )
        clock[0] += 61  # Exhaust the hourly recipient cap, beyond mail coalescing.
    session = AsyncMock()
    app.dependency_overrides[get_session] = lambda: session
    send = AsyncMock()
    monkeypatch.setattr(auth, "send_email", send)

    for email in ("owner@example.com", "OWNER@EXAMPLE.COM"):
        response = await client.post("/auth/request-reset", json={"email": email})
        assert response.status_code == 204
        assert response.content == baseline.content == b""
    session.execute.assert_not_awaited()
    send.assert_not_called()
    await mail.flush()
    assert not mail.sent
    assert not any(key.startswith("auth:v1:network:") for key in memory_auth_policy.counters)


@pytest.mark.parametrize("known", [False, True], ids=["unknown-account", "known-account"])
async def test_unverified_network_recovery_account_cap_precedes_kdf_and_expires(
    client, monkeypatch, memory_auth_policy, known
):
    import hashlib
    import hmac

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.api import auth
    from tests.test_devices import PASSWORD, _register

    email = "recover-limit@example.com"
    if known:
        await _register(client, email)
    configure(monkeypatch, "unverified_proxy")
    unwrap = AsyncMock(side_effect=ValueError("wrong recovery phrase"))
    monkeypatch.setattr(auth.recovery_lib, "unwrap_dek_async", unwrap)
    body = {
        "email": email,
        "recovery_code": "abandon " * 23 + "art",
        "new_password": PASSWORD,
    }
    for i in range(8):
        body["email"] = email if i % 2 else email.upper()
        response = await client.post("/auth/recover-account", json=body)
        assert response.status_code == 400
        assert response.json() == {"detail": "email and recovery phrase don't match an account"}
    assert unwrap.await_count == 8  # Both account classes spend the existing unwrap work.
    digest = hmac.new(
        b"test-signing-secret-1",
        b"dossiermd/auth/v1/account\0recover-limit@example.com",
        hashlib.sha256,
    ).hexdigest()
    key = f"auth:v1:recipient:recover:{digest}"
    assert email not in key and "@" not in key
    unwrap.reset_mock()
    hash_password = AsyncMock()
    monkeypatch.setattr(auth, "hash_password_async", hash_password)
    # An exhausted target must be refused even before account lookup.
    with monkeypatch.context() as blocked:
        lookup = AsyncMock(side_effect=AssertionError("lookup after account exhaustion"))
        blocked.setattr(AsyncSession, "execute", lookup)
        for elapsed_ms, retry in ((0, 3600), (123001, 3477), (3476998, 1)):
            memory_auth_policy.now += elapsed_ms
            response = await client.post("/auth/recover-account", json=body)
            assert response.status_code == 429
            assert response.headers["Retry-After"] == str(retry)
            assert response.json()["detail"]["retry_after_seconds"] == retry
            assert memory_auth_policy.counters[key] == (8, 3600000)
        lookup.assert_not_awaited()
    unwrap.assert_not_awaited()
    hash_password.assert_not_awaited()
    memory_auth_policy.now += 1
    reopened = await client.post("/auth/recover-account", json=body)
    assert reopened.status_code == 400
    unwrap.assert_awaited_once()
    assert memory_auth_policy.counters[key] == (1, 7200000)
    assert not any(key.startswith("auth:v1:network:") for key in memory_auth_policy.counters)


async def test_unverified_network_signup_five_misses_refuse_even_the_correct_code(
    client, monkeypatch, memory_auth_policy, mail, verification_on
):
    from sqlalchemy import func, select

    import app.db as db
    from app.api import auth_email
    from app.models.email_challenge import EmailChallenge
    from app.models.user import User
    from app.services import email_verification as ev
    from tests.test_email_verification import PASSWORD, _body

    configure(monkeypatch, "unverified_proxy")
    email = "signup-limit@example.com"
    response = await client.post("/auth/register", json=_body(email))
    assert response.status_code == 202
    await mail.flush()
    correct = mail.last_code(email)
    wrong = "000000" if correct != "000000" else "111111"
    password_check = AsyncMock(wraps=auth_email.verify_password_async)
    monkeypatch.setattr(auth_email, "verify_password_async", password_check)
    async with db.SessionLocal() as session:
        challenge = (await session.scalars(select(EmailChallenge))).one()
        assert ev.is_live(challenge)
        assert challenge.attempts == 0
    for code in [wrong] * 5 + [correct]:
        response = await client.post(
            "/auth/register/verify", json={"email": email, "code": code, "password": PASSWORD}
        )
        assert response.status_code == 400
        assert response.json() == {
            "detail": {"code": "code_invalid", "message": "That code is wrong or has expired."}
        }
    async with db.SessionLocal() as session:
        challenge = (await session.scalars(select(EmailChallenge))).one()
        assert challenge.attempts == 5
        assert not ev.is_live(challenge)
        assert challenge.consumed_at is None
        assert await session.scalar(select(func.count()).select_from(User)) == 0
    assert password_check.await_count == 5  # The exhausted challenge spends no KDF.
    assert not any(key.startswith("auth:v1:network:") for key in memory_auth_policy.counters)


@pytest.mark.parametrize("function,purpose", [("login", "login"), ("twofa_verify", "factor")])
@pytest.mark.parametrize("mode", ["direct", "unverified_proxy"])
async def test_auth_network_consumers_invoke_closed_adapter(monkeypatch, function, purpose, mode):
    from fastapi import HTTPException

    from app.api import auth

    configure(monkeypatch, mode)
    adapter = AsyncMock(side_effect=HTTPException(418, "adapter reached"))
    monkeypatch.setattr(rl, "network_guess_admit", adapter)
    request = _request([], "203.0.113.7")
    # Strict sign-in: no owner grant or signed challenge is presented.
    kwargs = dict(
        req=SimpleNamespace(
            email="owner@example.com", attempt_grant=None, preauth_nonce=None, challenge="x"
        ),
        request=request,
        response=Response(),
        session=AsyncMock(),
        redis=AsyncMock(),
    )
    if function == "twofa_verify":
        kwargs["redis_degraded"] = False
    with pytest.raises(HTTPException) as stopped:
        await getattr(auth, function)(**kwargs)
    assert stopped.value.status_code == 418
    adapter.assert_awaited_once_with(
        kwargs["redis"], purpose=purpose, identity=rl.client_identity(request)
    )


async def test_unavailable_auth_network_keeps_global_and_account_progression(
    monkeypatch, memory_auth_policy
):
    from fastapi import HTTPException

    from app.api import auth

    configure(monkeypatch, "unverified_proxy")
    account = rl.auth_account_key("owner@example.com")
    memory_auth_policy.failures[account] = {"count": 5, "ready": 2000, "expires": 900000}
    session = AsyncMock()
    with pytest.raises(HTTPException) as stopped:
        await auth.login(
            SimpleNamespace(email="owner@example.com", attempt_grant=None, preauth_nonce=None),
            _request([]),
            Response(),
            session=session,
            redis=None,
        )
    assert stopped.value.status_code == 429
    assert memory_auth_policy.global_calls == 1
    assert not memory_auth_policy.counters
    session.execute.assert_not_awaited()


async def test_closed_network_admission_preserves_store_refusal(monkeypatch):
    from tests.test_cost_admission import ScriptClient

    configure(monkeypatch, "direct")
    for store in (None, ScriptClient(failure=ConnectionError("private store details"))):
        with pytest.raises(rl.HTTPException) as refused:
            await rl.network_rate_limit(
                store,
                _request([], "203.0.113.7"),
                "invitation",
                limit=60,
                window_seconds=60,
                fail_closed=True,
            )
        assert refused.value.status_code == 503
        assert refused.value.detail["code"] == "security_store_unavailable"
        assert refused.value.headers == {"Retry-After": "5"}


@pytest.mark.parametrize("mode", ["direct", "caddy", "app_platform"])
async def test_closed_network_admission_uses_verified_opaque_networks(monkeypatch, mode, caplog):
    from tests.test_auth_step_up import MemoryRedis

    configure(monkeypatch, mode, ["172.18.0.9"] if mode != "direct" else [])
    store = MemoryRedis()
    addresses = ["2001:db8:7:9::1", "2001:db8:7:9::abcd", "2001:db8:7:a::1"]

    async def admit(address):
        headers = [("X-Forwarded-For", address), (EDGE_HEADER, address)]
        request = _request(headers, address if mode == "direct" else "172.18.0.9")
        await rl.network_rate_limit(
            store, request, "invitation", limit=1, window_seconds=60, fail_closed=True
        )

    await admit(addresses[0])
    with pytest.raises(rl.HTTPException) as refused:
        await admit(addresses[1])
    assert refused.value.status_code == 429
    assert refused.value.detail["code"] == "invitation_limit"
    assert refused.value.headers == {"Retry-After": "60"}
    await admit(addresses[2])
    assert len(store.values) == 2
    assert all(re.fullmatch(r"rl:invitation:ip:v1:[0-9a-f]{64}", key) for key in store.values)
    for address in [*addresses, "172.18.0.9", "2001:db8:7:9::/64"]:
        assert all(address not in key for key in store.values)
        assert address not in caplog.text


@pytest.mark.parametrize(
    "mode,peer,headers",
    [
        ("unverified_proxy", "172.18.0.9", [("X-Forwarded-For", "203.0.113.7")]),
        ("caddy", "172.18.0.10", [("X-Forwarded-For", "203.0.113.7")]),
        ("caddy", "172.18.0.9", [("X-Forwarded-For", "203.0.113.7, 203.0.113.8")]),
        ("direct", None, []),
    ],
)
async def test_closed_network_admission_skips_unavailable_identity(
    monkeypatch, mode, peer, headers
):
    from tests.test_cost_admission import ScriptClient

    configure(monkeypatch, mode, ["172.18.0.9"] if mode == "caddy" else [])
    store = ScriptClient(failure=ConnectionError("network must not charge"))
    await rl.network_rate_limit(
        store, _request(headers, peer), "invitation", limit=60, window_seconds=60, fail_closed=True
    )
    assert store.calls == []


def test_the_edge_header_is_the_configured_one(monkeypatch):
    settings = configure(monkeypatch, "app_platform", ["172.18.0.9"])
    disagreeing = [("X-Forwarded-For", "203.0.113.7"), (EDGE_HEADER, "198.51.100.1")]
    assert rl.client_identity(_request(disagreeing, "172.18.0.9")).ip is None
    # Another header of the same kind is not the edge's: it neither confirms nor refutes.
    other = [("X-Forwarded-For", "203.0.113.7"), ("X-Other-Client-Ip", "198.51.100.1")]
    assert rl.client_identity(_request(other, "172.18.0.9")).ip == "203.0.113.7"
    # Without a configured header the profile relies on X-Forwarded-For alone.
    monkeypatch.setattr(settings, "client_ip_header", "")
    assert rl.client_identity(_request(disagreeing, "172.18.0.9")).ip == "203.0.113.7"


@pytest.mark.parametrize(
    ("mode", "header"), [("caddy", "x-edge-client-ip"), ("app_platform", "two words")]
)
def test_an_edge_header_needs_its_profile_and_a_header_name(mode, header):
    with pytest.raises(ValueError):
        Settings(
            _env_file=None,
            client_ip_mode=mode,
            trusted_proxy_peers=["172.18.0.9"],
            client_ip_header=header,
            jwt_secret="test-signing-secret-1",
        )
