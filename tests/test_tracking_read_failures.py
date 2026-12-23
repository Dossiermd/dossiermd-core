"""Synthetic correlation plumbing, not reproductions of the two original causes."""

import datetime
import json
import logging
from uuid import UUID

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.observability.middleware import AccessLogMiddleware
from tests.test_schedule import _auth, _ctx

pytestmark = [pytest.mark.asyncio, pytest.mark.security_foundation]
SENTINEL = "W2C-FICTIONAL-NOTE-token-cookie-do-not-log"


@pytest.fixture
def access_capture(caplog):
    logger = logging.getLogger("dossiermd.access")
    logger.addHandler(caplog.handler)
    with caplog.at_level(logging.INFO):
        yield caplog
    logger.removeHandler(caplog.handler)


def assert_correlated(response, caplog, template, *, error=True):
    references = response.headers.get_list("x-request-id")
    assert len(references) == 1
    reference = references[0]
    assert UUID(reference).version == 4
    assert str(UUID(reference)) == reference
    events = [json.loads(r.getMessage()) for r in caplog.records if r.name == "dossiermd.access"]
    errors = [r for r in caplog.records if r.name == "dossiermd.errors"]
    assert len(events) == 1
    assert events[0]["request_id"] == reference
    assert events[0]["route_template"] == template
    assert len(errors) == int(error)
    if error:
        assert reference in errors[0].getMessage()
        assert "ValueError" in errors[0].getMessage()
        assert errors[0].exc_info is None
    assert SENTINEL not in caplog.text
    return events[0]


async def test_one_server_id_joins_500_and_both_logs_without_body(access_capture):
    application = create_app()
    application._cors_origins = ["https://read-client.invalid"]

    @application.post("/__boom/{item}")
    async def explode(item: str):
        raise ValueError(SENTINEL)

    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://t") as client:
        response = await client.post(
            f"/__boom/{SENTINEL}",
            content=SENTINEL,
            params={"q": SENTINEL, "token": SENTINEL, "max_points": "1000"},
            headers={
                name: SENTINEL for name in ("Authorization", "Cookie", "X-Request-ID", "Referer")
            }
            | {"Origin": application._cors_origins[0]},
        )
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal Server Error"}
    assert "no-store" in response.headers["cache-control"]
    assert response.headers["access-control-allow-origin"] == application._cors_origins[0]
    assert "x-request-id" in response.headers["access-control-expose-headers"].lower()
    event = assert_correlated(response, access_capture, "/__boom/{item}")
    assert "explode" in access_capture.text
    assert "body" not in event
    assert SENTINEL not in str(dict(response.headers))


@pytest.mark.parametrize(
    "path,status,template",
    [
        ("/__boom/ok", 200, "/__boom/ok"),
        ("/__boom/denied", 404, "/__boom/denied"),
        ("/__boom/number/no", 422, "/__boom/number/{number}"),
        ("/unmatched/private", 404, "<unmatched>"),
        ("/api/v1/whoami", 401, "/api/v1/whoami"),
    ],
)
async def test_every_response_gets_one_fresh_server_id(access_capture, path, status, template):
    application = create_app()

    @application.get("/__boom/ok")
    async def ok():
        from fastapi.responses import JSONResponse

        return JSONResponse({"ok": True}, headers={"X-Request-ID": SENTINEL})

    @application.get("/__boom/denied")
    async def denied():
        raise HTTPException(404)

    @application.get("/__boom/number/{number}")
    async def number(number: int):
        return number

    ids = []
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://t") as client:
        for _ in range(2):
            access_capture.clear()
            response = await client.get(
                path, headers=[("x-request-id", SENTINEL), ("x-request-id", "x" * 10000)]
            )
            assert response.status_code == status
            assert_correlated(response, access_capture, template, error=False)
            ids.append(response.headers["x-request-id"])
    assert ids[0] != ids[1]


@pytest.mark.parametrize("streaming", [False, True])
async def test_boundary_does_not_read_body_or_restart_stream(access_capture, streaming):
    messages = []
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/private",
        "headers": [],
        "state": {"other": 7, "request_id": SENTINEL},
    }

    async def receive():
        pytest.fail("correlation must not read the request body")

    async def send(message):
        messages.append(message)

    async def inner(scope, receive, send):
        if streaming:
            await send(
                {
                    "type": "http.response.start",
                    "status": 202,
                    "headers": [(b"x-request-id", b"inner"), (b"content-type", b"text/html")],
                }
            )
            await send({"type": "http.response.body", "body": b"part", "more_body": True})
        raise ValueError(SENTINEL)

    await AccessLogMiddleware(inner)(scope, receive, send)
    starts = [m for m in messages if m["type"] == "http.response.start"]
    assert len(starts) == 1
    assert starts[0]["status"] == (202 if streaming else 500)
    reference = dict(starts[0]["headers"])[b"x-request-id"].decode()
    assert UUID(reference).version == 4
    assert scope["state"].pop("started_at").tzinfo is not None
    assert scope["state"] == {"other": 7, "request_id": reference}
    assert reference in access_capture.text
    assert SENTINEL not in access_capture.text


@pytest.mark.parametrize(
    "media,expected_type",
    [
        (b"application/json; charset=utf-8", "json"),
        (b"TEXT/HTML; charset=utf-8", "html"),
        (b"application/octet-stream", "other"),
        (None, "missing"),
    ],
)
@pytest.mark.parametrize(
    "query,points",
    [
        (b"", "absent"),
        (b"max_points=1000", "1000"),
        (b"max_points=1000&max_points=1000", "other"),
        (b"max_points=01000", "other"),
        (b"max_points=no", "other"),
        (b"max_points=" + b"9" * 10000, "other"),
    ],
)
async def test_query_shape_and_wall_clock_are_allowlisted(
    access_capture, monkeypatch, query, points, media, expected_type
):
    from app.observability import middleware

    stamps = iter(
        [
            datetime.datetime(2026, 10, 16, 12, 0, 0, 123000, tzinfo=datetime.UTC),
            datetime.datetime(2026, 10, 16, 12, 0, 0, 456000, tzinfo=datetime.UTC),
        ]
    )
    monkeypatch.setattr(middleware, "_utc_now", lambda: next(stamps), raising=False)

    async def inner(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", media)] if media else [],
            }
        )
        await send({"type": "http.response.body", "body": b"{}"})

    async def unused():
        pytest.fail("no receive")

    async def discard(message):
        pass

    await AccessLogMiddleware(inner)(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [],
            "query_string": query + b"&member_id=PRIVATE&start=PRIVATE&end=PRIVATE&token=PRIVATE",
        },
        unused,
        discard,
    )
    event = json.loads(
        next(r.getMessage() for r in access_capture.records if r.name == "dossiermd.access")
    )
    assert event["query_shape"] == {
        "has_member_id": True,
        "has_start": True,
        "has_end": True,
        "max_points": points,
    }
    assert event["started_at_utc"] == "2026-10-16T12:00:00.123Z"
    assert event["finished_at_utc"] == "2026-10-16T12:00:00.456Z"
    assert event["content_type"] == expected_type
    assert "PRIVATE" not in access_capture.text


@pytest.mark.parametrize("endpoint", ["measurements", "notifications"])
async def test_real_tracking_routes_keep_generic_correlated_failure(
    client, monkeypatch, caplog, endpoint
):
    token, family, member = await _ctx(client, f"{endpoint}@example.com")
    if endpoint == "measurements":

        async def explode(*args, **kwargs):
            raise ValueError(SENTINEL)

        monkeypatch.setattr("app.api.measurement.list_measurements", explode)
        suffix = f"?member_id={member}&max_points=1000"
    else:

        def explode():
            raise ValueError(SENTINEL)

        monkeypatch.setattr("app.api.schedule._today", explode)
        suffix = ""
    logger = logging.getLogger("dossiermd.access")
    logger.addHandler(caplog.handler)
    caplog.clear()
    try:
        with caplog.at_level(logging.INFO):
            response = await client.get(
                f"/families/{family}/{endpoint}{suffix}", headers=_auth(token)
            )
        assert response.status_code == 500
        assert response.json() == {"detail": "Internal Server Error"}
        assert_correlated(response, caplog, f"/families/{{family_id}}/{endpoint}")
        assert family not in caplog.text
        assert member not in caplog.text
    finally:
        logger.removeHandler(caplog.handler)


async def test_real_empty_and_one_reading_histories_are_successes(client, monkeypatch):
    monkeypatch.setattr("app.api.schedule._today", lambda: datetime.date(2026, 10, 16))
    token, family, member = await _ctx(client, "history@example.com")
    headers = _auth(token)
    # Fixed characterization window; the fault-injection test above preserves the exact
    # audited max_points=1000 request without these explicit bounds.
    path = (
        f"/families/{family}/measurements?member_id={member}&max_points=1000"
        "&start=2026-10-16T00:00:00Z&end=2026-10-16T23:59:59Z"
    )
    response = await client.get(path, headers=headers)
    assert response.status_code == 200
    assert response.json() == []
    response = await client.post(
        f"/families/{family}/measurements",
        headers=headers,
        json={
            "member_id": member,
            "metric_type": "weight",
            "value": 70,
            "unit": "kg",
            "measured_at": "2026-10-16T12:00:00Z",
        },
    )
    assert response.status_code == 201, response.text
    response = await client.get(path, headers=headers)
    assert response.status_code == 200
    assert len(response.json()) == 1
    assert (
        await client.get(f"/families/{family}/notifications", headers=headers)
    ).status_code == 200
