"""Both plaintext hops use the same final-connection policy."""

from __future__ import annotations

import socket
import ssl

import pytest


@pytest.fixture
def transport():
    from app.services.record_explanations import transport

    return transport


def resolver(monkeypatch, answers):
    async def resolve(*args, **kwargs):
        if isinstance(answers, Exception):
            raise answers
        return [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
            for ip in answers
        ]

    import asyncio

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "addresses",
    [
        [],
        ["8.8.8.8"],
        ["10.0.0.2", "8.8.8.8"],
        ["169.254.169.254"],
        ["0.0.0.0"],  # noqa: S104 — rejection fixture, never a listener
        ["224.0.0.1"],
        ["100.64.0.1"],
        ["fe80::1"],
        ["::ffff:8.8.8.8"],
        OSError("secret resolver detail"),
    ],
)
async def test_rejects_unknown_public_mixed_and_special_destinations(
    transport, monkeypatch, addresses
):
    resolver(monkeypatch, addresses)
    with pytest.raises(transport.DestinationUnavailable, match="^provider_unavailable$"):
        await transport.resolve_destination("https://model.internal/v1", "https://model.internal")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url,origins",
    [
        ("http://model.internal/v1", ""),
        ("http://model.internal/v1", "http://other.internal"),
        ("http://u:p@model.internal/v1", "http://model.internal"),
        ("http://model.internal/v1?key=secret", "http://model.internal"),
        ("http://model.internal/v1#x", "http://model.internal"),
        ("http://model.internal:bad/v1", "http://model.internal"),
        ("file:///tmp/model", "file:///tmp/model"),
        ("http://model.internal/v1", "http://model.internal/v1"),
    ],
)
async def test_url_and_exact_origin_policy(transport, monkeypatch, url, origins):
    resolver(monkeypatch, ["10.0.0.2"])
    with pytest.raises(transport.DestinationUnavailable):
        await transport.resolve_destination(url, origins)


class Stream:
    def __init__(self, response):
        self.response = response
        self.writes = []
        self.tls = []

    async def read(self, max_bytes, timeout=None):
        value, self.response = self.response[:max_bytes], self.response[max_bytes:]
        return value

    async def write(self, buffer, timeout=None):
        self.writes.append(buffer)

    async def aclose(self):
        pass

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.tls.append((ssl_context, server_hostname))
        return self

    def get_extra_info(self, info):
        return None


@pytest.mark.asyncio
async def test_real_httpcore_connects_only_pinned_ip_preserving_host_and_tls(
    transport, monkeypatch
):
    resolver(monkeypatch, ["10.0.0.2"])
    target = await transport.resolve_destination(
        "https://model.internal/v1", "https://model.internal:443"
    )
    resolver(
        monkeypatch, ["8.8.8.8"]
    )  # DNS changes after policy; it must never be consulted again.
    stream = Stream(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
    connected = []

    async def connect(self, host, port, **kwargs):
        connected.append((host, port))
        return stream

    monkeypatch.setattr(transport.AnyIOBackend, "connect_tcp", connect)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://attacker.example:9999")
    result = await transport.post_json(target, "/chat/completions", {"selected": "evidence"}, {})
    assert result == {}
    assert connected == [("10.0.0.2", 443)]
    assert b"Host: model.internal\r\n" in b"".join(stream.writes)
    context, hostname = stream.tls[0]
    assert hostname == "model.internal"
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        b"HTTP/1.1 302 Found\r\nLocation: https://attacker.example\r\nContent-Length: 0\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 1048576\r\n\r\n" + b"x" * 1048576,
    ],
    ids=["redirect", "oversize"],
)
async def test_transport_rejects_redirect_and_oversize_without_second_connection(
    transport, monkeypatch, response
):
    resolver(monkeypatch, ["10.0.0.2"])
    target = await transport.resolve_destination("http://model.internal", "http://model.internal")
    connected = []

    async def connect(self, host, port, **kwargs):
        connected.append(host)
        return Stream(response)

    monkeypatch.setattr(transport.AnyIOBackend, "connect_tcp", connect)
    with pytest.raises(transport.DestinationUnavailable):
        await transport.post_json(target, "/operation", {}, {})
    assert connected == ["10.0.0.2"]
