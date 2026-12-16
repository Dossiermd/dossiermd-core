"""Optional prefix lookup is private, bounded, and never bypasses local policy."""

import asyncio
import hashlib
import logging
import socket
import ssl
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.config import Settings, get_settings
from app.observability.metrics import Metrics
from app.services import net_guard
from app.services import password_hibp as hibp
from app.services import password_screening as screening


@pytest.fixture
def opt_in(monkeypatch):
    monkeypatch.setattr(get_settings(), "password_hibp_enabled", True)
    monkeypatch.setattr(get_settings(), "deployment_kind", "self_hosted")


async def test_off_means_zero_external_work(monkeypatch):
    monkeypatch.setattr(get_settings(), "password_hibp_enabled", False)
    lookup = AsyncMock(side_effect=AssertionError("unexpected HTTP"))
    monkeypatch.setattr(screening, "lookup_pwned_password", lookup)
    await screening.screen_new_password(
        "velvet kites over seven islands",
        email="user@fiction.example",
        display_name="User",
        field="new_password",
    )
    lookup.assert_not_awaited()


@pytest.mark.parametrize(
    "candidate,code,message",
    [
        (
            "DossierMD2026!!!",
            "password_contains_context",
            "Choose a less predictable password. Avoid common passwords, your name, your email address and DossierMD.",
        ),
        ("short", "password_length", "Use 12 to 256 characters."),
    ],
)
async def test_local_refusal_precedes_opt_in_lookup(monkeypatch, opt_in, candidate, code, message):
    lookup = AsyncMock()
    monkeypatch.setattr(screening, "lookup_pwned_password", lookup)
    with pytest.raises(HTTPException) as exc:
        await screening.screen_new_password(
            candidate, email="user@fiction.example", display_name="User", field="new_password"
        )
    assert exc.value.status_code == 422
    assert exc.value.detail == {"code": code, "field": "new_password", "message": message}
    lookup.assert_not_awaited()


async def test_range_uses_original_prefix_and_ignores_padding(monkeypatch):
    candidate = "  E\u0301toiles drift under velvet  "
    digest = hashlib.sha1(candidate.encode(), usedforsecurity=False).hexdigest().upper()
    fetch = AsyncMock(return_value=(digest[5:] + ":1\r\n" + "0" * 35 + ":0\r\n").encode())
    monkeypatch.setattr(hibp, "_request_range", fetch)
    assert await hibp.lookup_pwned_password(candidate) is True
    fetch.assert_awaited_once_with(digest[:5])
    fetch.reset_mock()
    fetch.return_value = (digest[5:] + ":0\r\n").encode()
    assert await hibp.lookup_pwned_password(candidate) is False


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not-a-row\n",
        b"f" * 35 + b":1\n",
        b"A" * 35 + b":-1\n",
        b"A" * 35 + b":1:2\n",
        b"\xff:1\n",
    ],
)
async def test_malformed_body_is_unavailable(monkeypatch, body):
    monkeypatch.setattr(hibp, "_request_range", AsyncMock(return_value=body))
    assert await hibp.lookup_pwned_password("a synthetic independent phrase") is None


async def test_outage_has_only_a_fixed_metric(monkeypatch, opt_in):
    metrics = Metrics()
    monkeypatch.setattr(screening, "METRICS", metrics)
    monkeypatch.setattr(screening, "lookup_pwned_password", AsyncMock(return_value=None))
    await screening.screen_new_password(
        "velvet kites over seven islands",
        email="user@fiction.example",
        display_name="User",
        field="new_password",
    )
    assert metrics.counters == {"password_hibp_unavailable": 1}


async def test_remote_hit_maps_to_fixed_policy_refusal(monkeypatch, opt_in):
    monkeypatch.setattr(screening, "lookup_pwned_password", AsyncMock(return_value=True))
    with pytest.raises(HTTPException) as exc:
        await screening.screen_new_password(
            "velvet kites over seven islands",
            email="user@fiction.example",
            display_name="User",
            field="password",
        )
    assert exc.value.status_code == 422
    assert exc.value.detail["code"] == "password_too_common"
    assert exc.value.detail["field"] == "password"


def test_config_defaults_and_hosted_guard_before_development_return():
    assert Settings(_env_file=None).password_hibp_enabled is False
    with pytest.raises(ValueError, match="DM_PASSWORD_HIBP_ENABLED"):
        Settings(
            _env_file=None,
            deployment_kind="hosted",
            password_hibp_enabled=True,
            environment="development",
        ).validate_for_production()


async def test_bypassed_hosted_config_never_reaches_dns(monkeypatch, opt_in):
    monkeypatch.setattr(get_settings(), "deployment_kind", "hosted")
    resolver = AsyncMock(side_effect=AssertionError("unexpected DNS"))
    monkeypatch.setattr(hibp, "resolve_public_url", resolver)
    await screening.screen_new_password(
        "velvet kites over seven islands",
        email="user@fiction.example",
        display_name="User",
        field="password",
    )
    assert await hibp.lookup_pwned_password("velvet kites over seven islands") is None
    resolver.assert_not_awaited()


class WireStream:
    def __init__(self, body, *, status=200, extra_headers=b"", slow=False):
        self.response = (
            b"HTTP/1.1 "
            + str(status).encode()
            + b" response\r\nContent-Length: "
            + str(len(body)).encode()
            + b"\r\n"
            + extra_headers
            + b"\r\n"
            + body
        )
        self.writes = []
        self.tls = []
        self.slow = slow
        self.closed = False

    async def read(self, max_bytes, timeout=None):
        if self.slow:
            if b"\r\n\r\n" in self.response:
                head, self.response = self.response.split(b"\r\n\r\n", 1)
                return head + b"\r\n\r\n"
            await asyncio.Event().wait()
        chunk, self.response = self.response[:max_bytes], self.response[max_bytes:]
        return chunk

    async def write(self, buffer, timeout=None):
        self.writes.append(buffer)

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.tls.append((ssl_context, server_hostname))
        return self

    async def aclose(self):
        self.closed = True

    def get_extra_info(self, info):
        return None


@pytest.fixture
def wire(monkeypatch, opt_in):
    connections = []
    stream = WireStream(b"A" * 35 + b":0\r\n")

    class Backend:
        async def connect_tcp(self, host, port, **kwargs):
            connections.append((host, port))
            return stream

    monkeypatch.setattr(hibp, "AnyIOBackend", Backend)
    monkeypatch.setattr(hibp, "resolve_public_url", AsyncMock(return_value=("93.184.216.34",)))
    return stream, connections


async def test_actual_transport_pins_one_address_and_verifies_original_tls_host(
    wire, caplog, monkeypatch
):
    monkeypatch.setenv("HTTPS_PROXY", "http://untrusted-proxy.invalid:3128")
    stream, connections = wire
    caplog.set_level(logging.DEBUG)
    candidate = "a synthetic transport sentinel phrase"
    digest = hashlib.sha1(candidate.encode(), usedforsecurity=False).hexdigest().upper()
    assert await hibp.lookup_pwned_password(candidate) is False
    assert connections == [("93.184.216.34", 443)]
    request = b"".join(stream.writes)
    assert request.startswith(f"GET /range/{digest[:5]} HTTP/1.1\r\n".encode())
    assert b"Host: api.pwnedpasswords.com\r\n" in request
    assert b"Add-Padding: true\r\n" in request
    assert b"Accept-Encoding: identity\r\n" in request
    context, hostname = stream.tls[0]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert hostname == "api.pwnedpasswords.com"
    for secret in (candidate, digest, digest[5:], "user@fiction.example", "PrivateName"):
        assert secret not in request.decode() and secret not in caplog.text
    assert stream.closed


@pytest.mark.parametrize(
    "status,headers,body",
    [
        (302, b"Location: https://elsewhere.invalid/\r\n", b""),
        (500, b"", b""),
        (200, b"Content-Encoding: gzip\r\n", b"fake gzip"),
        (200, b"", b"X" * (1024 * 1024 + 1)),
    ],
)
async def test_transport_rejects_redirect_error_encoding_and_size(wire, status, headers, body):
    stream, connections = wire
    stream.response = WireStream(body, status=status, extra_headers=headers).response
    assert await hibp.lookup_pwned_password("a synthetic transport sentinel phrase") is None
    assert len(connections) == 1


@pytest.mark.parametrize(
    "answers",
    [
        [],
        ["127.0.0.1"],
        ["93.184.216.34", "10.0.0.1"],
        ["::ffff:127.0.0.1"],
        ["100.64.0.1"],
        ["fec0::1"],
    ],
)
async def test_unsafe_dns_never_connects(monkeypatch, wire, answers):
    _, connections = wire
    monkeypatch.setattr(hibp, "resolve_public_url", net_guard.resolve_public_url)
    resolver = AsyncMock(
        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in answers]
    )
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolver)
    assert await hibp.lookup_pwned_password("a synthetic transport sentinel phrase") is None
    assert connections == []


@pytest.mark.parametrize("blocked", ["dns", "body"])
async def test_total_deadline_includes_dns_and_stream(monkeypatch, wire, blocked):
    stream, _ = wire

    async def never(*args, **kwargs):
        await asyncio.Event().wait()

    if blocked == "dns":
        monkeypatch.setattr(hibp, "resolve_public_url", never)
    else:
        stream.slow = True
    started = asyncio.get_running_loop().time()
    assert await hibp.lookup_pwned_password("a synthetic transport sentinel phrase") is None
    assert asyncio.get_running_loop().time() - started < 2.5


async def test_cancellation_is_not_an_outage(monkeypatch, opt_in):
    monkeypatch.setattr(hibp, "_request_range", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await hibp.lookup_pwned_password("a synthetic transport sentinel phrase")


async def test_invalid_range_prefix_never_reaches_dns(monkeypatch):
    resolver = AsyncMock(side_effect=AssertionError("invalid prefix reached DNS"))
    monkeypatch.setattr(hibp, "resolve_public_url", resolver)
    for prefix in ("abcde", "ABCDE/extra", "ABCDE?secret=value", "ABCDEF"):
        with pytest.raises(ValueError):
            await hibp._request_range(prefix)
    resolver.assert_not_awaited()


async def test_connection_failure_does_not_retry_other_dns_answers(monkeypatch, opt_in):
    connects = []

    class Backend:
        async def connect_tcp(self, host, port, **kwargs):
            connects.append((host, port))
            raise OSError("synthetic connection failure")

    monkeypatch.setattr(hibp, "AnyIOBackend", Backend)
    monkeypatch.setattr(
        hibp, "resolve_public_url", AsyncMock(return_value=("93.184.216.34", "93.184.216.35"))
    )
    assert await hibp.lookup_pwned_password("a synthetic independent phrase") is None
    assert connects == [("93.184.216.34", 443)]


async def test_chunked_body_without_length_is_bounded(wire):
    stream, _ = wire
    body = b"A" * (1024 * 1024 + 1)
    stream.response = (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        + f"{len(body):x}\r\n".encode()
        + body
        + b"\r\n0\r\n\r\n"
    )
    assert await hibp.lookup_pwned_password("a synthetic independent phrase") is None
    assert stream.closed


@pytest.mark.parametrize("separator", [b"\v", b"\f", b"\x1c"])
async def test_non_protocol_row_delimiters_are_unavailable(monkeypatch, separator):
    body = b"A" * 35 + b":0" + separator + b"B" * 35 + b":0\r\n"
    monkeypatch.setattr(hibp, "_request_range", AsyncMock(return_value=body))
    assert await hibp.lookup_pwned_password("a synthetic independent phrase") is None
