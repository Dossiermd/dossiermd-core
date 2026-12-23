"""The api's pooled connections to the key service: dropped while still good, logged when lost."""

from __future__ import annotations

import asyncio
import base64
import inspect
import logging

import httpx
import pytest
import uvicorn
from fastapi import HTTPException

from app.security import khs_client, kms
from app.security.khs_client import KhsClient


@pytest.fixture
def service(monkeypatch):
    """A KhsClient in service mode, whatever this suite's own backend is."""
    client = KhsClient()
    monkeypatch.setattr(client, "_is_service", lambda: True)
    monkeypatch.setattr(client, "_base_url", lambda: "http://kms:8002")
    monkeypatch.setattr(client, "_headers", lambda: {"Authorization": "Bearer secret-token"})
    return client


def test_we_drop_an_idle_connection_well_before_the_key_service_does():
    """Both sides at 5 s failed a sign-up now and then: the request met the server's close."""
    server = inspect.signature(uvicorn.Config).parameters["timeout_keep_alive"].default
    assert server / 2 >= kms.KEY_SERVICE_IDLE_SECONDS


async def _connections_opened(client: httpx.AsyncClient, idle: float) -> int:
    """How many connections two requests ``idle`` seconds apart open."""
    opened = 0

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal opened
        opened += 1
        try:
            while await reader.readuntil(b"\r\n\r\n"):
                writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\n{}")
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with server, client:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
        await client.get(url)
        await asyncio.sleep(idle)
        await client.get(url)
    return opened


@pytest.mark.parametrize("backend", ["khs", "kms"])
async def test_an_idle_connection_is_replaced_and_a_fresh_one_reused(monkeypatch, backend):
    async def client() -> httpx.AsyncClient:
        if backend == "khs":
            return await KhsClient()._http()
        return kms.ServiceKMS(url="http://kms:8002", token="t")._async_client()

    assert await _connections_opened(await client(), idle=0) == 1
    monkeypatch.setattr(kms, "KEY_SERVICE_IDLE_SECONDS", 0.05)
    monkeypatch.setattr(khs_client, "KEY_SERVICE_IDLE_SECONDS", 0.05)
    assert await _connections_opened(await client(), idle=0.3) == 2


def test_the_blocking_client_follows_the_same_rule():
    pool = kms.ServiceKMS(url="http://kms:8002", token="t")._sync_client()._transport._pool
    assert pool._keepalive_expiry == kms.KEY_SERVICE_IDLE_SECONDS


@pytest.mark.parametrize(
    ("answer", "logged"),
    [
        (httpx.ReadError("read http://kms:8002 failed"), "error=ReadError status=None"),
        (httpx.Response(500, text="echoed-body"), "error=HTTPStatusError status=500"),
    ],
)
async def test_a_failed_call_is_a_503_that_logs_its_cause_and_nothing_else(
    service, caplog, answer, logged
):
    def respond(request: httpx.Request) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def http() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(respond))

    service._http = http
    blinded = b"\x02" * 33
    with caplog.at_level(logging.WARNING, logger="app.security.khs_client"):
        with pytest.raises(HTTPException) as refused:
            await service.evaluate_oprf(user_ref="user-ref", blinded_element=blinded)
    assert (refused.value.status_code, refused.value.detail) == (
        503,
        "key service temporarily unavailable",
    )
    [record] = [r for r in caplog.records if r.name == "app.security.khs_client"]
    assert record.getMessage() == f"key_service.failed path=/oprf/evaluate {logged}"
    assert record.exc_info is None
    for private in ("secret-token", "user-ref", base64.b64encode(blinded).decode(), "echoed-body"):
        assert private not in caplog.text
