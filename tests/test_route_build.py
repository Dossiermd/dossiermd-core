"""The first visitor after a start must not wait while FastAPI builds the routes."""

import fastapi.routing
import httpx
import pytest

from app.main import create_app
from app.route_freeze import build_routes, freeze_routes


@pytest.mark.asyncio
async def test_no_request_builds_a_route_after_startup(monkeypatch):
    app = create_app()
    freeze_routes(app)
    built = []
    build = fastapi.routing._populate_api_route_state

    def counted(*args, **kwargs):
        built.append(1)
        return build(*args, **kwargs)

    monkeypatch.setattr(fastapi.routing, "_populate_api_route_state", counted)
    build_routes(app)
    assert len(built) > 100
    built.clear()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/no-such-route")).status_code == 404
        assert (await client.get("/api/v1/no-such-route")).status_code == 404
    assert built == []


def test_startup_builds_the_routes_before_it_serves():
    import inspect

    from app.main import lifespan

    source = inspect.getsource(lifespan)
    assert source.index("freeze_routes(app)") < source.index("build_routes(app)")
    assert source.index("build_routes(app)") < source.index("yield")
