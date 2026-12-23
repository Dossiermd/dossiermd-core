"""Proxy-aware client IP + lab critical flags."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.requests import Request

from app.config import get_settings
from app.services.ratelimit import ClientIdentity, client_identity, network_bucket
from scripts.limiter_policy import limiter_registry
from tests.account_acceptance import valid_acceptance
from tests.window_counter import CountsInWindow


def _request(host, xff=None):
    return Request(
        {
            "type": "http",
            "client": (host, 1234) if host else None,
            "headers": [(b"x-forwarded-for", xff.encode())] if xff else [],
        }
    )


def test_client_ip_default_ignores_forwarded_header(monkeypatch):
    monkeypatch.setattr(get_settings(), "client_ip_mode", "direct")
    request = _request("10.0.0.9", "1.2.3.4, 9.9.9.9")
    assert client_identity(request).ip == "10.0.0.9"
    assert client_identity(Request(request.scope)) is client_identity(request)


def test_client_ip_requires_a_single_assertion_from_an_exact_peer(monkeypatch):
    monkeypatch.setattr(get_settings(), "client_ip_mode", "caddy")
    monkeypatch.setattr(get_settings(), "trusted_proxy_peers", ["172.18.0.2"])
    assert client_identity(_request("172.18.0.2", "203.0.113.7")).ip == "203.0.113.7"
    assert client_identity(_request("172.18.0.2", "1.2.3.4, 203.0.113.7")).ip is None
    assert client_identity(_request("172.18.0.2")).ip is None
    assert client_identity(_request("172.18.0.3", "203.0.113.7")).ip is None


# --- 429 carries Retry-After; trusted-proxy clients keep separate buckets -----------


class _StubRedis(CountsInWindow):
    """The incr/expire surface rate_limit uses — proves the 429 path without a real Redis."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.expiries: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key: str, ttl: int, *, nx: bool = False) -> bool:
        if key not in self.counts or (nx and key in self.expiries):
            return False
        self.expiries[key] = ttl
        return True


# 120 s into a 300 s window — a pinned clock so the bucket cannot roll mid-test and the
# Retry-After value is exact.
_PINNED_NOW = 300 * 5_000_000 + 120


@pytest.mark.asyncio
async def test_rate_limit_429_says_when_the_window_reopens(monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.services import ratelimit

    monkeypatch.setattr(ratelimit, "time", SimpleNamespace(time=lambda: _PINNED_NOW + 0.4))
    redis = _StubRedis()
    await ratelimit.rate_limit(redis, "k", limit=1, window_seconds=300)
    with pytest.raises(HTTPException) as caught:
        await ratelimit.rate_limit(redis, "k", limit=1, window_seconds=300)
    assert caught.value.status_code == 429
    # Without it every client guesses, and the retry lands in the same spent bucket.
    assert caught.value.headers == {"Retry-After": "180"}


@pytest.mark.asyncio
async def test_trusted_proxy_login_buckets_are_per_client_and_429_has_retry_after(
    client, monkeypatch, memory_auth_policy
):
    from app.main import app

    monkeypatch.setattr(get_settings(), "client_ip_mode", "caddy")
    monkeypatch.setattr(get_settings(), "trusted_proxy_peers", ["127.0.0.1"])
    from app.services.proxy_peers import ProxyPeerSet

    monkeypatch.setattr(app.state, "client_proxy_peers", ProxyPeerSet(["127.0.0.1"]), raising=False)
    policy = limiter_registry(get_settings())["auth.login.network"]
    assert (policy.ceiling, policy.window_seconds) == (60, 60)
    # Both requests share the exact trusted edge peer; each has one asserted address.
    # DO overwrite attestation remains a staging release gate.
    a = {"X-Forwarded-For": "203.0.113.7"}
    b = {"X-Forwarded-For": "203.0.113.8"}
    body = {"email": "nobody@example.com", "password": "wrong password here"}

    first = await client.post("/auth/login", json=body, headers=a)
    assert first.status_code == 401, first.text
    opaque = network_bucket(ClientIdentity("203.0.113.7", "caddy", True))
    assert opaque is not None
    bucket = f"auth:v1:network:login:{opaque}"
    assert memory_auth_policy.counters[bucket] == (1, 60_000)
    memory_auth_policy.counters[bucket] = (60, 60_000)  # A has spent its 60/min.
    memory_auth_policy.advance(12)
    limited = await client.post("/auth/login", json=body, headers=a)
    assert limited.status_code == 429
    assert limited.headers["retry-after"] == "48"
    # …but client B, behind the same edge, is untouched.
    other = await client.post(
        "/auth/login", json={**body, "email": "someone@example.com"}, headers=b
    )
    assert other.status_code == 401, other.text
    other_bucket = network_bucket(ClientIdentity("203.0.113.8", "caddy", True))
    assert other_bucket is not None and other_bucket != opaque
    assert memory_auth_policy.counters[f"auth:v1:network:login:{other_bucket}"] == (1, 72_000)
    assert memory_auth_policy.counters[bucket] == (60, 60_000)
    memory_auth_policy.advance(48)
    assert (await client.post("/auth/login", json=body, headers=a)).status_code == 401
    assert memory_auth_policy.counters[bucket] == (1, 120_000)


# --- The platform proxy edge hands the api the real client IP ---------------------------

_REPO = Path(__file__).resolve().parents[1]


# --- lab critical flags -------------------------------------------------------------------


def _auth(t: str) -> dict:
    return {"Authorization": f"Bearer {t}"}


async def _register(client, email="alice@example.com"):
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "Alice",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_lab_panel_auto_flags_critical(client):
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{fid}/members", headers=_auth(token))).json()
    member_id = next(m["id"] for m in members if m["is_self"])

    # A dangerously high potassium the REPORT marks critical: the person records the report's
    # own flag, and it is what every surface shows. Our catalogue no longer decides "critical".
    resp = await client.post(
        f"/families/{fid}/lab-panels",
        json={
            "member_id": member_id,
            "panel_type": "metabolic",
            "panel_name": "Metabolic panel",
            "collected_on": "2026-07-11",
            "results": [
                {
                    "analyte": "potassium",
                    "value": 6.9,
                    "unit": "mmol/L",
                    "ref_low": 3.5,
                    "ref_high": 5.1,
                    "flag": "critical_high",
                }
            ],
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    panels = (await client.get(f"/families/{fid}/lab-panels", headers=_auth(token))).json()
    assert panels[0]["results"][0]["flag"] == "critical_high"
    assert panels[0]["results"][0]["report_flag"] == "critical_high"


def test_non_request_compose_workers_select_unverified_profiles():
    import yaml

    from app.config import Settings

    worker = yaml.safe_load((_REPO / "docker-compose.yml").read_text())["services"]["worker"]
    env = worker["environment"]
    profile = Settings(
        _env_file=None,
        client_ip_mode=env["DM_CLIENT_IP_MODE"],
        trusted_proxy_peers=env["DM_TRUSTED_PROXY_PEERS"],
    )
    assert profile.effective_client_ip_mode == "unverified_proxy"
    assert profile.trusted_proxy_peers == []
