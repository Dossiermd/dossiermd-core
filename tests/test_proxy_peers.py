"""Exact service-peer sets: deterministic DNS, monotonic expiry and bounded lifecycle."""

import asyncio
import logging
import socket
from ipaddress import ip_address
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import proxy_peers as pp
from app.services.proxy_peers import ProxyPeerSet


async def test_redeploy_replaces_peers_and_dns_failure_expires_at_60_seconds():
    now = [0.0]
    resolve = AsyncMock(return_value={"172.18.0.9", "fd00::9"})
    peers = ProxyPeerSet(["service:edge"], resolve=resolve, clock=lambda: now[0])
    await peers.refresh()
    assert peers.contains(ip_address("172.18.0.9"))
    now[0] = 30.0
    resolve.return_value = {"172.18.0.10"}
    await peers.refresh()
    assert not peers.contains(ip_address("172.18.0.9"))
    assert not peers.contains(ip_address("fd00::9"))
    assert peers.contains(ip_address("172.18.0.10"))
    resolve.side_effect = OSError("synthetic DNS failure")
    now[0] = 60.0
    await peers.refresh()
    now[0] = 89.999
    assert peers.contains(ip_address("172.18.0.10"))
    now[0] = 90.0
    assert not peers.contains(ip_address("172.18.0.10"))


@pytest.mark.parametrize("answer", [set(), OSError("private answer 172.18.0.9")])
async def test_initial_failure_or_empty_answer_never_trusts_a_peer(answer):
    resolve = (
        AsyncMock(side_effect=answer)
        if isinstance(answer, Exception)
        else AsyncMock(return_value=answer)
    )
    peers = ProxyPeerSet(["service:edge"], resolve=resolve)
    assert not peers.contains(ip_address("172.18.0.9"))
    await peers.refresh()
    assert not peers.contains(ip_address("172.18.0.9"))


async def test_partial_per_name_success_does_not_renew_failed_names():
    now = [0.0]
    answers = {"edge": {"172.18.0.9"}, "other.internal": {"fd00::9"}}

    async def resolve(name):
        answer = answers[name]
        if isinstance(answer, Exception):
            raise answer
        return answer

    peers = ProxyPeerSet(
        ["service:edge", "service:other.internal"], resolve=resolve, clock=lambda: now[0]
    )
    await peers.refresh()
    now[0] = 30.0
    answers["edge"] = OSError("failure")
    answers["other.internal"] = {"fd00::10"}
    await peers.refresh()
    assert peers.contains(ip_address("172.18.0.9"))
    assert not peers.contains(ip_address("fd00::9"))
    now[0] = 60.0
    assert not peers.contains(ip_address("172.18.0.9"))
    assert peers.contains(ip_address("fd00::10"))


async def test_literals_need_no_dns_and_survive_dns_failure():
    peers = ProxyPeerSet(
        ["172.18.0.0/24", "fd00::9/128", "::ffff:192.0.2.9/128", "service:edge"],
        resolve=AsyncMock(side_effect=OSError("failure")),
        clock=lambda: 1000,
    )
    assert peers.contains(ip_address("172.18.0.10"))
    assert peers.contains(ip_address("fd00::9"))
    assert peers.contains(ip_address("192.0.2.9"))
    assert peers.contains(ip_address("::ffff:172.18.0.10"))
    await peers.refresh()
    assert peers.contains(ip_address("172.18.0.10"))
    assert not peers.contains(ip_address("172.18.1.10"))
    assert not peers.contains(ip_address("fd00::10"))


async def test_dns_answers_are_exact_addresses_not_subnets():
    peers = ProxyPeerSet(
        ["service:edge"],
        resolve=AsyncMock(return_value={"172.18.0.9", "fd00::9", "::ffff:192.0.2.9"}),
    )
    await peers.refresh()
    for ip in ("172.18.0.9", "fd00::9", "192.0.2.9", "::ffff:192.0.2.9"):
        assert peers.contains(ip_address(ip))
    for ip in ("172.18.0.10", "fd00::10", "192.0.2.10"):
        assert not peers.contains(ip_address(ip))


async def test_empty_success_replaces_old_answers_immediately():
    resolve = AsyncMock(return_value={"172.18.0.9"})
    peers = ProxyPeerSet(["service:edge"], resolve=resolve)
    await peers.refresh()
    resolve.return_value = set()
    await peers.refresh()
    assert not peers.contains(ip_address("172.18.0.9"))


async def test_expiry_during_pending_refresh_does_not_wait_for_dns():
    now = [0.0]
    started = asyncio.Event()

    async def pending(name):
        started.set()
        await asyncio.Future()

    resolve = AsyncMock(return_value={"172.18.0.9"})
    peers = ProxyPeerSet(["service:edge"], resolve=resolve, clock=lambda: now[0])
    await peers.refresh()
    resolve.side_effect = pending
    now[0] = 30.0
    refresh = asyncio.create_task(peers.refresh())
    await started.wait()
    now[0] = 60.0
    assert not peers.contains(ip_address("172.18.0.9"))
    refresh.cancel()
    with pytest.raises(asyncio.CancelledError):
        await refresh


async def test_dns_timeout_is_bounded_to_three_seconds(monkeypatch):
    timeout = asyncio.timeout
    bounds = []

    def fast_timeout(delay):
        bounds.append(delay)
        return timeout(0)  # fake deadline: no real waiting

    async def pending(name):
        await asyncio.Future()

    monkeypatch.setattr(pp.asyncio, "timeout", fast_timeout)
    peers = ProxyPeerSet(["service:edge"], resolve=pending)
    await peers.refresh()
    assert bounds == [3.0]
    assert not peers.contains(ip_address("172.18.0.9"))


async def test_refresh_loop_waits_exactly_thirty_seconds_and_cancels(monkeypatch):
    now = [0.0]
    seen = []

    async def resolve(name):
        seen.append(now[0])
        return {f"172.18.0.{9 + len(seen)}"}

    peers = ProxyPeerSet(["service:edge"], resolve=resolve, clock=lambda: now[0])
    await peers.refresh()

    async def sleep(delay):
        assert delay == 30.0
        if now[0] == 60.0:
            raise asyncio.CancelledError
        now[0] += delay

    monkeypatch.setattr(pp.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await peers.run()
    assert seen == [0.0, 30.0, 60.0]
    assert peers.contains(ip_address("172.18.0.12"))
    assert not peers.contains(ip_address("172.18.0.11"))


async def test_dns_failures_log_only_fixed_status_and_class(caplog):
    caplog.set_level(logging.WARNING)
    peers = ProxyPeerSet(
        ["service:secret-edge"],
        resolve=AsyncMock(side_effect=OSError("172.18.0.9 credential=secret")),
    )
    await peers.refresh()
    assert "OSError" in caplog.text
    for value in ("secret-edge", "172.18.0.9", "credential=secret"):
        assert value not in caplog.text


async def test_default_resolver_uses_async_getaddrinfo_and_stream_sockets(monkeypatch):
    # Fake the event loop's DNS operation, never socket.getaddrinfo or real DNS.
    calls = []
    loop = asyncio.get_running_loop()

    async def getaddrinfo(host, port, **kwargs):
        calls.append((host, port, kwargs))
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.18.0.9", 0)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fd00::9", 0, 0, 0)),
        ]

    monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo)
    peers = ProxyPeerSet(["service:edge.internal"])
    await peers.refresh()
    assert calls == [("edge.internal", None, {"type": socket.SOCK_STREAM})]
    assert peers.contains(ip_address("172.18.0.9"))
    assert peers.contains(ip_address("fd00::9"))


async def test_lifespan_initializes_refreshes_and_cancels_peers(monkeypatch):
    from fastapi import FastAPI

    from app import main
    from app.config import Settings
    from app.services.erasure import ledger

    settings = Settings(
        _env_file=None,
        client_ip_mode="caddy",
        trusted_proxy_peers=["service:edge"],
        kms_backend="service",
        # Service mode needs its own independent readiness-probe credential.
        kms_probe_token="p" * 40,
        auto_create_schema=False,
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(ledger, "startup_guard", AsyncMock())
    # The lifespan also runs the authority and session guards, which read the
    # database; these tests boot without one.
    monkeypatch.setattr("app.services.authority_repair.startup_guard", AsyncMock())
    monkeypatch.setattr("app.services.sessions.startup_guard", AsyncMock())
    monkeypatch.setattr(main, "engine", SimpleNamespace(dispose=AsyncMock()))
    monkeypatch.setattr(
        main, "_open_redis", AsyncMock(return_value=SimpleNamespace(aclose=AsyncMock()))
    )
    monkeypatch.setattr(main, "_snapshot_loop", AsyncMock())
    monkeypatch.setattr(main, "run_queue_ready", AsyncMock())
    monkeypatch.setattr(main.realtime, "close_subscriber", AsyncMock())
    monkeypatch.setattr(main, "drain_spawned_emails", AsyncMock())
    peers = ProxyPeerSet(["service:edge"], resolve=AsyncMock(return_value={"172.18.0.9"}))
    stopped = asyncio.Event()
    started = asyncio.Event()

    async def run():
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    monkeypatch.setattr(peers, "run", run)
    specs_seen = []

    def make_peers(specs):
        specs_seen.append(specs)
        return peers

    monkeypatch.setattr(main, "ProxyPeerSet", make_peers)
    app = FastAPI()
    async with main.lifespan(app):
        assert specs_seen == [["service:edge"]]
        assert app.state.client_proxy_peers is peers
        assert peers.contains(ip_address("172.18.0.9"))
        await started.wait()
    assert stopped.is_set()
