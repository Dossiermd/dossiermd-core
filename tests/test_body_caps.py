"""Count received bytes using route caps, regardless of body headers."""

from __future__ import annotations

import asyncio
import json
import tracemalloc
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app import main
from app.config import get_settings
from app.security.tokens import create_token
from tests.test_inbound_foundation import register

_MIB = 1024 * 1024
_BEARER = (
    b"authorization",
    b"Bearer "
    + create_token("00000000-0000-0000-0000-000000000001", "access", token_version=0).encode(),
)


async def _probe(path, sizes, *, method="POST", headers=(), root_path=""):
    reads = []
    delivered = 0
    handled = False
    sent = []

    async def receive():
        index = len(reads)
        reads.append(index)
        return {
            "type": "http.request",
            "body": b"x" * sizes[index],
            "more_body": index < len(sizes) - 1,
        }

    async def inner(scope, receive, send):
        nonlocal delivered, handled
        while True:
            message = await receive()
            delivered += len(message.get("body", b""))
            if not message.get("more_body", False):
                break
        handled = True
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def send(message):
        sent.append(message)

    await main.PublicBodyCapMiddleware(inner)(
        {
            "type": "http",
            "method": method,
            "path": path,
            "root_path": root_path,
            "headers": list(headers),
        },
        receive,
        send,
    )
    return sent, reads, delivered, handled


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("content_type", [b"application/json", b"multipart/form-data; boundary=x"])
async def test_non_upload_stream_stops_at_json_cap(method, content_type):
    sent, reads, delivered, handled = await _probe(
        "/families/unit/records",
        [8 * _MIB, 1, 100],
        method=method,
        headers=[(b"content-type", content_type)],
    )
    assert sent[0]["status"] == 413
    assert (b"cache-control", b"no-store") in sent[0]["headers"]
    assert json.loads(sent[1]["body"]) == {"detail": "request body too large"}
    assert reads == [0, 1]
    assert delivered == 8 * _MIB
    assert not handled


@pytest.mark.parametrize("content_length", [b"1", b"invalid"])
async def test_received_bytes_override_an_understated_or_invalid_length(content_length):
    sent, reads, _, handled = await _probe(
        "/families/unit/records",
        [8 * _MIB, 1, 100],
        headers=[(b"content-length", content_length)],
    )
    assert sent[0]["status"] == 413
    assert reads == [0, 1]
    assert not handled


@pytest.mark.parametrize("content_type", [b"application/json", b"multipart/form-data; boundary=x"])
@pytest.mark.parametrize(
    "length",
    [b"8388609", b"9" * 5000, b"0" * 5000 + b"8388609"],
    ids=["over", "long", "zero-padded"],
)
async def test_non_upload_declared_length_rejects_without_reading(content_type, length):
    sent, reads, _, handled = await _probe(
        "/families/unit/records",
        [1],
        headers=[(b"content-type", content_type), (b"content-length", length)],
    )
    assert sent[0]["status"] == 413
    assert reads == []
    assert not handled


@pytest.mark.parametrize("size", [0, 20, 8 * _MIB])
async def test_small_and_exact_json_bodies_are_unaffected(size):
    sent, reads, delivered, handled = await _probe("/families/unit/records", [size])
    assert sent[0]["status"] == 204
    assert reads == [0]
    assert delivered == size
    assert handled


@pytest.mark.parametrize("path", ["/auth/logout", "/shared/contact"])
async def test_empty_body_messages_do_not_accumulate_memory(path):
    messages = 0
    retained_bytes = 0
    baseline = 0
    sent = []

    async def receive():
        nonlocal messages, retained_bytes, baseline
        messages += 1
        # Baseline after a warm-up: the first pass through each line allocates once (coverage's
        # tracer counts ~120 KB here under --cov, which once failed a CI shard); only growth
        # across the remaining ~99k empty messages is accumulation.
        if messages == 1000:
            baseline = tracemalloc.get_traced_memory()[0]
        if messages == 100002:
            retained_bytes = tracemalloc.get_traced_memory()[0] - baseline
            return {"type": "http.request", "body": b"after", "more_body": False}
        return {
            "type": "http.request",
            "body": b"before" if messages == 1 else b"",
            "more_body": True,
        }

    async def inner(scope, receive, send):
        message = await receive()
        assert message["body"] == b"beforeafter"
        assert not message["more_body"]
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def send(message):
        sent.append(message)

    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()
    try:
        await main.PublicBodyCapMiddleware(inner)(
            {"type": "http", "method": "POST", "path": path, "headers": []}, receive, send
        )
    finally:
        if not was_tracing:
            tracemalloc.stop()
    assert sent[0]["status"] == 204
    assert messages == 100002
    assert retained_bytes < 64 * 1024, f"empty messages retained {retained_bytes} bytes"


async def test_auth_body_deadline_also_bounds_immediately_buffered_messages(monkeypatch):
    loop = asyncio.get_running_loop()
    now = loop.time()
    reads = 0
    sent = []
    handled = False

    async def receive():
        nonlocal now, reads
        # Two reads overrun the absolute deadline (0.6 + 0.6 of it), whatever its length.
        now += main._AUTH_BODY_READ_TIMEOUT_SECONDS * 0.6
        reads += 1
        # Buffered ASGI messages need not suspend and let timeout callbacks run.
        return {"type": "http.request", "body": b"x", "more_body": reads < 3}

    async def inner(scope, receive, send):
        nonlocal handled
        handled = True
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def send(message):
        sent.append(message)

    with monkeypatch.context() as patch:
        patch.setattr(loop, "time", lambda: now)
        await main.PublicBodyCapMiddleware(inner)(
            {"type": "http", "method": "POST", "path": "/auth/logout", "headers": []},
            receive,
            send,
        )
    assert sent[0]["status"] == 408
    assert json.loads(sent[1]["body"])["detail"]["code"] == "request_timeout"
    assert (b"cache-control", b"no-store") in sent[0]["headers"]
    assert reads == 2
    assert not handled


@pytest.mark.parametrize(
    "path, cap",
    [
        ("/families/unit/documents", 2 * _MIB),
        ("/api/v1/documents", 2 * _MIB),
        pytest.param(
            "/families/unit/workout-sessions/import",
            2 * _MIB,
            marks=pytest.mark.security_foundation,
        ),
        pytest.param(
            "/families/unit/measurements/import", 2 * _MIB, marks=pytest.mark.security_foundation
        ),
        pytest.param(
            "/families/unit/measurements/import/preview",
            2 * _MIB,
            marks=pytest.mark.security_foundation,
        ),
        ("/families/unit/collections", 3 * _MIB),
        ("/families/unit/archive/import", 13 * _MIB),
        ("/families/unit/exports/import", 13 * _MIB),
        ("/families/unit/members/person/photo", 6 * _MIB),
        ("/families/unit/meal-photos", 6 * _MIB),
        ("/voice/transcribe", 9 * _MIB),
    ],
)
@pytest.mark.parametrize("content_type", [b"multipart/form-data; boundary=x", b"application/json"])
async def test_each_upload_route_uses_its_own_stream_cap(path, cap, content_type, monkeypatch):
    settings = get_settings().model_copy(
        update={
            "max_upload_mb": 1,
            "max_unpacked_mb": 2,
            "max_archive_mb": 1,
            "archive_import_enabled": True,
        }
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    headers = [(b"content-type", content_type), _BEARER]
    sent, _, delivered, handled = await _probe(path, [cap], headers=headers)
    assert sent[0]["status"] == 204
    assert delivered == cap and handled

    sent, reads, delivered, handled = await _probe(path, [cap, 1, 100], headers=headers)
    assert sent[0]["status"] == 413
    if path in (
        "/families/unit/workout-sessions/import",
        "/families/unit/measurements/import",
        "/families/unit/measurements/import/preview",
    ):
        assert json.loads(sent[1]["body"]) == {
            "detail": {
                "code": "input_limit_exceeded",
                "message": "We could not read this file safely. Try a supported format or a smaller file.",
            }
        }
    else:
        assert json.loads(sent[1]["body"]) == {"detail": "upload exceeds the size limit"}
    assert (b"cache-control", b"no-store") in sent[0]["headers"]
    assert reads == [0, 1]
    assert delivered == cap and not handled


async def test_a_background_import_over_the_database_limit_is_refused_before_it_is_read(
    monkeypatch,
):
    settings = get_settings().model_copy(
        update={"max_archive_mb": 1024, "archive_import_enabled": True}
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    headers = [
        (b"content-type", b"multipart/form-data; boundary=x"),
        (b"content-length", str(1536 * _MIB).encode()),
        _BEARER,
    ]
    sent, reads, _, handled = await _probe("/families/unit/exports/import", [100], headers=headers)
    assert sent[0]["status"] == 413
    assert reads == [] and not handled
    # A direct import is never stored whole, so its cap stays as it was.
    sent, _, _, handled = await _probe("/families/unit/archive/import", [100], headers=headers)
    assert sent[0]["status"] == 204 and handled


@pytest.mark.parametrize("path", ["/families/unit/archive/import", "/families/unit/exports/import"])
@pytest.mark.parametrize(
    "enabled, authorization",
    [
        (False, _BEARER[1]),
        (True, None),
        (True, b"Bearer not-a-token"),
        (
            True,
            b"Bearer "
            + create_token(
                "00000000-0000-0000-0000-000000000001", "refresh", token_version=0
            ).encode(),
        ),
    ],
    ids=["import-off", "anonymous", "forged", "refresh-token"],
)
async def test_archive_cap_needs_an_access_token_and_archive_import_on(
    path, enabled, authorization, monkeypatch
):
    """The multi-GiB archive cap would let anyone spool that much to disk before auth runs:
    without archive import on and a valid access token, the archive path gets the JSON cap,
    refused from the declared length before one byte is read."""
    settings = get_settings().model_copy(update={"archive_import_enabled": enabled})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    headers = [
        (b"content-type", b"multipart/form-data; boundary=x"),
        (b"content-length", str(12 * 1024 * _MIB).encode()),
    ]
    if authorization is not None:
        headers.append((b"authorization", authorization))
    sent, reads, delivered, handled = await _probe(path, [_MIB], headers=headers)
    assert sent[0]["status"] == 413
    assert json.loads(sent[1]["body"]) == {"detail": "request body too large"}
    assert reads == [] and delivered == 0 and not handled


@pytest.mark.parametrize(
    "path,root_path",
    [
        ("/families/unit/documents/", ""),
        ("/prefix/families/unit/documents", "/prefix"),
        ("/prefix/families/unit/documents/", "/prefix"),
        ("/families/unit/documents", "/prefix"),
    ],
)
@pytest.mark.parametrize("declared", [True, False], ids=["declared", "chunked"])
async def test_upload_path_variants_keep_upload_cap(path, root_path, declared):
    headers = [(b"content-type", b"multipart/form-data; boundary=x")]
    if declared:
        headers.append((b"content-length", str(9 * _MIB).encode()))
    sent, _, delivered, handled = await _probe(
        path, [9 * _MIB], root_path=root_path, headers=headers
    )
    assert sent[0]["status"] == 204
    assert delivered == 9 * _MIB and handled

    if declared:
        headers[-1] = (b"content-length", str(26 * _MIB + 1).encode())
    sent, reads, delivered, handled = await _probe(
        path, [26 * _MIB, 1, 100], root_path=root_path, headers=headers
    )
    assert sent[0]["status"] == 413
    assert json.loads(sent[1]["body"]) == {"detail": "upload exceeds the size limit"}
    assert reads == ([] if declared else [0, 1])
    assert delivered == (0 if declared else 26 * _MIB) and not handled


@pytest.mark.parametrize("suffix", ["documents-x", "documents/extra", "documents//"])
@pytest.mark.parametrize("root_path", ["", "/prefix"])
@pytest.mark.parametrize("declared", [True, False], ids=["declared", "chunked"])
async def test_adjacent_upload_paths_keep_json_cap(suffix, root_path, declared):
    headers = [(b"content-type", b"multipart/form-data; boundary=x")]
    if declared:
        headers.append((b"content-length", str(9 * _MIB).encode()))
    sent, reads, delivered, handled = await _probe(
        f"{root_path}/families/unit/{suffix}",
        [8 * _MIB, _MIB, 100],
        root_path=root_path,
        headers=headers,
    )
    assert sent[0]["status"] == 413
    assert json.loads(sent[1]["body"]) == {"detail": "request body too large"}
    assert reads == ([] if declared else [0, 1])
    assert delivered == (0 if declared else 8 * _MIB) and not handled


@pytest.mark.parametrize("root_path", ["", "/prefix"])
@pytest.mark.parametrize("slash", ["", "/"])
@pytest.mark.parametrize("declared", [True, False], ids=["declared", "chunked"])
async def test_real_upload_router_preserves_redirect_and_auth(root_path, slash, declared):
    head = b'--cap\r\nContent-Disposition: form-data; name="files"; filename="cap.txt"\r\nContent-Type: text/plain\r\n\r\n'
    tail = b"\r\n--cap--\r\n"
    body = head + b"x" * (9 * _MIB - len(head) - len(tail)) + tail

    async def chunks():
        yield body[: 4 * _MIB]
        yield body[4 * _MIB :]

    path = f"{root_path}/families/00000000-0000-0000-0000-000000000001/documents{slash}"
    transport = ASGITransport(app=main.app, root_path=root_path)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            path,
            content=body if declared else chunks(),
            headers={"content-type": "multipart/form-data; boundary=cap"},
        )
    assert response.status_code == (307 if slash else 401)
    if slash:
        assert response.headers["location"] == f"http://test{path[:-1]}"


# (The retired /inbound/confirm-sender is answered 410 unread by RetiredLinkMiddleware, outside
# this cap — tests/test_capability_retirement.py::test_retired_post_is_refused_without_reading_the_body.)
@pytest.mark.parametrize("path", ["/shared/contact", "/webhooks/billing"])
@pytest.mark.parametrize("root_path", ["", "/prefix"])
async def test_public_cap_still_buffers_and_stops_at_512_kib(path, root_path):
    sent, _, delivered, handled = await _probe(root_path + path, [512 * 1024], root_path=root_path)
    assert sent[0]["status"] == 204 and delivered == 512 * 1024 and handled
    sent, reads, delivered, handled = await _probe(
        root_path + path, [512 * 1024, 1, 100], root_path=root_path
    )
    assert sent[0]["status"] == 413
    assert json.loads(sent[1]["body"]) == {"detail": "submission too large"}
    assert reads == [0, 1] and delivered == 0 and not handled


@pytest.mark.parametrize("root_path", ["", "/prefix"])
async def test_only_exact_inbound_webhook_path_is_exempt(root_path):
    sent, _, delivered, handled = await _probe(
        root_path + "/webhooks/inbound-mail/postmark", [9 * _MIB], root_path=root_path
    )
    assert sent[0]["status"] == 204 and delivered == 9 * _MIB and handled
    for path in ("/webhooks/inbound-mail/postmark/", "/webhooks/inbound-mail/postmark/extra"):
        sent, _, delivered, handled = await _probe(
            root_path + path, [512 * 1024 + 1], root_path=root_path
        )
        assert sent[0]["status"] == 413 and delivered == 0 and not handled


@pytest.mark.parametrize("content_type", ["application/json", "multipart/form-data; boundary=x"])
async def test_chunked_login_rejected_before_password_verification(
    client, monkeypatch, content_type
):
    verify = AsyncMock(side_effect=AssertionError("login handler ran"))
    monkeypatch.setattr("app.api.auth.verify_password_async", verify)
    # The refusal names the cap in whole KiB, so the lowered cap is a whole KiB too.
    monkeypatch.setattr(main, "_AUTH_BODY_MAX_BYTES", 1024)
    chunks_read = []

    async def chunks():
        for index, body in enumerate(
            [b'{"email":"cap@example.com","password":"test"}' + b" " * 1024, b" "]
        ):
            chunks_read.append(index)
            yield body

    origin = get_settings().cors_origins[0]
    response = await client.post(
        "/auth/login", content=chunks(), headers={"content-type": content_type, "origin": origin}
    )
    assert response.status_code == 413
    assert response.json() == {
        "detail": {"code": "payload_too_large", "message": "Request body exceeds 1 KiB."}
    }
    assert response.headers["cache-control"] == "no-store, private"
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["x-content-type-options"] == "nosniff"
    assert chunks_read == [0]
    verify.assert_not_called()


async def test_authenticated_chunked_write_rejected_before_record_creation(client, monkeypatch):
    ctx = await register(client, "body-cap@example.com")
    headers = {"authorization": f"Bearer {ctx['token']}", "content-type": "application/json"}
    body = json.dumps(
        {"member_id": ctx["self_id"], "record_type": "note", "title": "Body cap", "body": "x" * 300}
    ).encode()
    create = AsyncMock(side_effect=AssertionError("record handler ran"))
    monkeypatch.setattr("app.api.records.records_service.create_record", create)
    monkeypatch.setattr(main, "_JSON_BODY_MAX_BYTES", 200)
    chunks_read = []

    async def chunks():
        for index, chunk in enumerate([body[:200], body[200:], b" "]):
            chunks_read.append(index)
            yield chunk

    response = await client.post(
        f"/families/{ctx['unit_id']}/records", content=chunks(), headers=headers
    )
    assert response.status_code == 413
    assert response.json() == {"detail": "request body too large"}
    assert response.headers["cache-control"] == "no-store"
    assert chunks_read == [0, 1]
    create.assert_not_called()


async def test_body_parser_cannot_replace_413_or_read_another_chunk(monkeypatch):
    monkeypatch.setattr(main, "_JSON_BODY_MAX_BYTES", 1)
    reads = 0
    sent = []

    async def receive():
        nonlocal reads
        reads += 1
        return {"type": "http.request", "body": b"xx", "more_body": True}

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        for _ in range(2):
            try:
                await receive()
            except Exception:  # noqa: S110 — simulate a parser replacing the receive error
                pass
        await send({"type": "http.response.start", "status": 400, "headers": []})
        await send({"type": "http.response.body", "body": b"parser error"})

    await main.PublicBodyCapMiddleware(inner)(
        {"type": "http", "method": "POST", "path": "/families/unit/records", "headers": []},
        receive,
        send,
    )
    assert reads == 1
    assert len(sent) == 2 and sent[0]["status"] == 413
    assert sent[1]["body"] == b'{"detail":"request body too large"}'


async def test_unrelated_application_error_is_not_swallowed():
    async def inner(scope, receive, send):
        raise RuntimeError("ordinary application failure")

    with pytest.raises(RuntimeError, match="ordinary application failure"):
        await main.PublicBodyCapMiddleware(inner)(
            {"type": "http", "method": "POST", "path": "/families/unit/records", "headers": []},
            AsyncMock(),
            AsyncMock(),
        )


@pytest.mark.parametrize("complete_response", [False, True])
async def test_late_body_read_never_starts_a_second_response(monkeypatch, complete_response):
    monkeypatch.setattr(main, "_JSON_BODY_MAX_BYTES", 1)
    reads = 0
    sent = []
    original = [{"type": "http.response.start", "status": 200, "headers": []}]
    if complete_response:
        original.append({"type": "http.response.body", "body": b"ok"})

    async def receive():
        nonlocal reads
        reads += 1
        return {"type": "http.request", "body": b"xx", "more_body": True}

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        for message in original:
            await send(message)
        for _ in range(2):
            with pytest.raises(main._BodyCapExceeded):
                await receive()

    await main.PublicBodyCapMiddleware(inner)(
        {"type": "http", "method": "POST", "path": "/families/unit/records", "headers": []},
        receive,
        send,
    )
    assert reads == 1
    assert sent == original


@pytest.mark.security_foundation
@pytest.mark.parametrize("declared", [None, b"1", b"forged"])
async def test_voice_body_budget_counts_received_bytes_before_json(declared):
    from parser_runner.contract import ParserCode, ParserFailure

    headers = [(b"content-type", b"application/json")]
    if declared is not None:
        headers.append((b"content-length", declared))
    sent, reads, delivered, handled = await _probe(
        "/families/unit/voice-intent", [main._JSON_BODY_MAX_BYTES, 1, 100], headers=headers
    )
    assert sent[0]["status"] == 413
    assert json.loads(sent[1]["body"]) == {
        "detail": ParserFailure(ParserCode.input_limit_exceeded).detail
    }
    assert reads == [0, 1] and not handled
