"""pinned_client connects only to the address net_guard checked, never to a fresh DNS answer."""

from __future__ import annotations

import asyncio

import pytest

from app.services.pinned_http import pinned_client


@pytest.fixture
async def server():
    seen: list[bytes] = []

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        seen.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(
            b"HTTP/1.1 302 Found\r\nLocation: http://169.254.169.254/\r\n"
            b"Content-Length: 0\r\nConnection: close\r\n\r\n"
        )
        await writer.drain()
        writer.close()

    listener = await asyncio.start_server(answer, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    yield port, seen
    listener.close()
    await listener.wait_closed()


async def test_it_connects_to_the_checked_address_under_the_original_host(server):
    port, seen = server
    # "rebind.invalid" resolves nowhere: the connection can only come from the pin.
    url = f"http://rebind.invalid:{port}/hook"
    async with pinned_client(url, ("127.0.0.1",), timeout=5) as client:
        response = await client.get(url)
    assert response.status_code == 302  # redirects stay off
    assert f"host: rebind.invalid:{port}".encode() in seen[0].lower()


async def test_it_refuses_any_other_destination(server):
    port, seen = server
    url = f"http://rebind.invalid:{port}/hook"
    async with pinned_client(url, ("127.0.0.1",), timeout=5) as client:
        with pytest.raises(ValueError, match="unexpected destination"):
            await client.get(f"http://other.invalid:{port}/hook")
    assert seen == []
