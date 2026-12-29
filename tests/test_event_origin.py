"""A browser tab's own live-update echo carries the id its request sent, and nothing else."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.main import app as real_app
from app.realtime import EventOriginMiddleware, publish_change

FAMILY = uuid.UUID(int=1)
ORIGIN = "0f" * 16


class _Bus:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def publish(self, _channel: str, payload: str) -> None:
        self.sent.append(json.loads(payload))


@pytest.mark.parametrize(
    ("headers", "origin"),
    [
        ({"X-Event-Origin": ORIGIN}, ORIGIN),
        ({}, None),
        ({"X-Event-Origin": "Anna has diabetes"}, None),
        ({"X-Event-Origin": ORIGIN + "0"}, None),
    ],
)
async def test_a_write_publishes_its_tabs_id_and_no_other_text(headers, origin):
    bus = _Bus()
    app = FastAPI()
    app.add_middleware(EventOriginMiddleware)

    @app.post("/write")
    async def write() -> None:
        await publish_change(bus, FAMILY, "records")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/write", headers=headers)).status_code == 200
    expected = {"resource": "records", "family_id": str(FAMILY)}
    assert bus.sent == [expected | ({"origin": origin} if origin else {})]
    # Outside the request, as in the worker, the id is gone.
    await publish_change(bus, FAMILY, "records")
    assert bus.sent[-1] == expected


async def test_the_app_reads_the_header_and_cors_allows_it():
    assert EventOriginMiddleware in [m.cls for m in real_app.user_middleware]
    async with AsyncClient(transport=ASGITransport(app=real_app), base_url="http://test") as client:
        answer = await client.options(
            "/health",
            headers={
                "Origin": real_app._cors_origins[0],
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "x-event-origin",
            },
        )
    assert answer.status_code == 200
