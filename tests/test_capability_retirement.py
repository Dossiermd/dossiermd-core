"""Every retired capability-link format answers one fixed 410 and does no work.

The refusal must not tell a valid old link from an unknown, expired, revoked or used one,
must not depend on a session, a feature flag or a store, and must neither redirect nor
echo the old token. "No work" is measured, not assumed: SQL statements, Redis access and
the domain sinks are counted around each request.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections import Counter

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.engine import Engine

from tests.capability_helpers import HandleStore, auth, link_token, open_handle, register
from tests.capability_retirement_cases import (
    P05_COMPOUND_OPEN_REQUESTS,
    RETIRED_BODY,
    RETIRED_BODY_BRANCHES,
    RETIRED_REQUESTS,
    SENTINEL,
    retired_requests,
)
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)

pytestmark = pytest.mark.security_foundation


class _CountingRedis:
    """Counts every attribute access: a retired route may not touch a store at all."""

    def __init__(self, counts: Counter) -> None:
        self._counts = counts

    def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
        self._counts["redis"] += 1
        raise ConnectionError("store unavailable")


@pytest.fixture
def no_authority_work(client, monkeypatch):
    """SQL, Redis and the mail/audit/KDF/decrypt sinks, counted after fixture seeding."""
    from app.deps import get_redis
    from app.main import app

    counts: Counter = Counter(sql=0, redis=0, mail=0, audit=0, kdf=0, decrypt=0)

    def on_sql(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        counts["sql"] += 1

    def counted(name: str, original):  # type: ignore[no-untyped-def]
        def wrapper(*args, **kwargs):  # type: ignore[no-untyped-def]
            counts[name] += 1
            return original(*args, **kwargs)

        return wrapper

    import app.audit.log as audit_log
    import app.security.boundary as boundary
    import app.security.passwords as passwords
    import app.services.email as email

    monkeypatch.setattr(email, "spawn_email", counted("mail", email.spawn_email))
    monkeypatch.setattr(audit_log, "record_audit", counted("audit", audit_log.record_audit))
    monkeypatch.setattr(passwords, "verify_password", counted("kdf", passwords.verify_password))
    monkeypatch.setattr(
        boundary, "open_family_cipher", counted("decrypt", boundary.open_family_cipher)
    )
    store = _CountingRedis(counts)
    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: store
    monkeypatch.setattr(app.state, "redis", store, raising=False)
    event.listen(Engine, "before_cursor_execute", on_sql)

    class Work:
        def zero(self) -> bool:
            return all(value == 0 for value in counts.values())

        def __repr__(self) -> str:
            return repr(dict(counts))

    try:
        yield Work()
    finally:
        event.remove(Engine, "before_cursor_execute", on_sql)
        if previous is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous


def _assert_retired(response) -> None:  # type: ignore[no-untyped-def]
    assert response.status_code == 410, (response.status_code, response.text)
    assert response.json() == RETIRED_BODY
    assert "no-store" in {d.strip() for d in response.headers["cache-control"].split(",")}
    assert response.headers["referrer-policy"] == "no-referrer"
    for header in ("location", "www-authenticate", "retry-after", "set-cookie"):
        assert header not in response.headers, header
    assert SENTINEL not in response.text


async def _send(client, case, headers=None):  # type: ignore[no-untyped-def]
    return await client.request(
        case.method,
        case.path,
        json=case.body,
        headers={**case.headers, **(headers or {})},
        follow_redirects=False,
    )


@pytest.mark.parametrize("case", RETIRED_REQUESTS, ids=lambda row: row.id)
async def test_retired_formats_have_no_authority(client, case, no_authority_work):
    _assert_retired(await _send(client, case))
    assert no_authority_work.zero(), no_authority_work


async def test_refusal_ignores_session_feature_and_body_shape(client):
    """A signed-in caller, a malformed DTO, an oversized query and an unavailable store all
    get the same bytes: nothing about the account, the link or the deployment leaks."""
    token, unit, _ = await register(client, f"ret-{uuid.uuid4().hex[:8]}@example.com")
    expected = None
    for case in retired_requests(family=unit):
        for headers, body in (
            ({}, case.body),
            (auth(token), case.body),
            (auth("not-a-jwt"), {"token": None, "unexpected": [1, 2, 3]}),
            ({}, {"token": "", "password": 7}),
        ):
            response = await client.request(
                case.method, case.path, json=body, headers=headers, follow_redirects=False
            )
            _assert_retired(response)
            shape = (response.content, sorted(k for k in response.headers if k != "x-request-id"))
            expected = expected or shape
            assert shape == expected, case.id


@pytest.mark.usefixtures("enforced_mode")  # The mint is reviewed
async def test_a_live_old_link_is_refused_and_left_untouched(client, monkeypatch):
    """A still-valid report link through its retired URL: same 410, no audit or access
    record, and the fragment flow keeps working afterwards."""
    import app.db as db
    from app.deps import get_redis
    from app.main import app
    from app.models.audit import AuditLog

    owner, unit, me = await register(client, f"live-{uuid.uuid4().hex[:8]}@example.com")
    created = await mint_report_link(client, unit, me, {"password_protect": False}, auth(owner))
    assert created.status_code == 201, created.text
    live = link_token(created.json()["url"])
    async with db.SessionLocal() as session:
        audits = await session.scalar(select(func.count()).select_from(AuditLog))
    for case in retired_requests(token=live, family=unit):
        _assert_retired(await _send(client, case, headers=auth(owner)))
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(AuditLog)) == audits
    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    handle = await open_handle(client, "report", live)
    meta = await client.post(
        "/capabilities/report/meta", json={}, headers={"X-Capability-Handle": handle}
    )
    assert meta.status_code == 200, meta.text


async def test_retired_slash_forms_never_redirect(client):
    """Starlette would 307 a missing trailing slash to the slash-less path, copying the old
    token into Location; explicit aliases answer the refusal instead."""
    for case in RETIRED_REQUESTS:
        response = await _send(client, case)
        assert response.status_code == 410, case.id
        assert "location" not in response.headers


@pytest.mark.parametrize(("path", "key"), RETIRED_BODY_BRANCHES)
@pytest.mark.parametrize("value", [SENTINEL, None, "", 7, {"nested": SENTINEL}])
async def test_retired_body_branch_precedes_auth_and_validation(
    client, path, key, value, no_authority_work
):
    response = await client.post(
        path,
        json={key: value},
        headers={"X-Capability-Handle": SENTINEL, "Authorization": "Bearer " + SENTINEL},
        follow_redirects=False,
    )
    _assert_retired(response)
    assert no_authority_work.zero(), no_authority_work


@pytest.mark.parametrize("path", sorted({path for path, _ in RETIRED_BODY_BRANCHES}))
async def test_shared_routes_without_a_retired_key_are_not_retired(client, path):
    """A missing or malformed modern request keeps its own refusal: absence of a handle is
    not evidence of the old transport."""
    for body in ({}, {"code": "123456"}):
        response = await client.post(path, json=body, follow_redirects=False)
        assert response.status_code != 410, (path, response.text)
    response = await client.post(
        path, content=b'{"token": ', headers={"content-type": "application/json"}
    )
    assert response.status_code != 410
    assert "token" not in response.text or response.status_code == 422


@pytest.mark.parametrize("body", P05_COMPOUND_OPEN_REQUESTS, ids=["no-mode", "create", "existing"])
@pytest.mark.parametrize("purpose", ["invite", "report"])
async def test_retired_compound_open_is_fixed_410(client, body, purpose, no_authority_work):
    response = await client.post(
        "/capabilities/open", json={**body, "purpose": purpose}, follow_redirects=False
    )
    _assert_retired(response)
    assert no_authority_work.zero(), no_authority_work


async def test_modern_scalar_open_survives_retirement(client):
    """A real offer opens; a scalar token that merely starts with ``{`` is not an envelope
    and keeps the ordinary uniform refusal, not the retirement."""
    from app.deps import get_redis
    from app.main import app

    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    owner, unit, _ = await register(client, f"open-{uuid.uuid4().hex[:8]}@example.com")
    invited = await client.post(
        f"/units/{unit}/invitations",
        json={"email": f"invitee-{uuid.uuid4().hex[:8]}@example.com"},
        headers=auth(owner),
    )
    assert invited.status_code == 201, invited.text
    handle = await open_handle(client, "invite", invited.json()["token"])
    assert handle
    for token in ("{not json", json.dumps({"invite_token": SENTINEL}), "{}"):
        response = await client.post(
            "/capabilities/open", json={"purpose": "invite", "token": token}
        )
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": {"code": "capability_unavailable"}}


async def test_retired_url_logs_only_registered_template(client, caplog):
    logger = logging.getLogger("dossiermd.access")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.INFO):
            for case in RETIRED_REQUESTS:
                assert (await _send(client, case)).status_code == 410
    finally:
        logger.removeHandler(caplog.handler)
    assert SENTINEL not in caplog.text
    events = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "dossiermd.access"
    ]
    assert events
    # Registered templates only (the guard's answers are "<unmatched>"); the query is
    # reduced to a fixed shape, never echoed.
    assert all(e["status"] == 410 for e in events)
    templates = {e["route_template"] for e in events}
    assert {"/shared/report/{token}", "/shared/{token}/meta", "<unmatched>"} <= templates
    assert all("{" in t or t == "<unmatched>" or "?" not in t for t in templates)


def test_guard_operations_are_exactly_the_terminal_policy_rows():
    """The routing guard and the route policy describe the same retired operations."""
    from app.api.legacy_capabilities import RETIRED_OPERATIONS
    from scripts.generate_route_policy import reviewed_policies

    terminal = {
        (key.method, key.path)
        for key, policy in reviewed_policies().items()
        if policy.terminal_refusal is not None
    }
    # An extension's retired operations join only with the extension that registers them.
    retired = set(RETIRED_OPERATIONS)
    assert {(m, p) for m, p in terminal if not p.endswith("/")} == retired
    assert {(m, p + "/") for m, p in retired} == {(m, p) for m, p in terminal if p.endswith("/")}


@pytest.mark.parametrize(
    ("method", "path", "retired"),
    [
        ("GET", "/shared/TOK", False),  # canonical: the router's tombstone answers
        ("HEAD", "/shared/TOK/meta", True),  # FastAPI has no HEAD route: answer the 410, not 405
        ("POST", "/inbound/confirm-sender\n", True),  # Starlette's $ matches before a final newline
        ("GET", "/shared/TOK\n", True),
        ("GET", "/shared/TOK//", True),
        ("GET", "/shared//report/TOK", True),
        ("GET", "/shared/report/TOK/./", True),
        ("GET", "/shared/x/../TOK/meta/", True),
        ("GET", "/Shared/TOK", True),
        ("PUT", "/shared/TOK", True),
        ("POST", "/inbound/confirm-sender", True),  # retired POSTs never reach the body cap
        ("GET", "/invitations/lookup///", True),
        ("POST", "/invitations/accept/start", False),
        ("POST", "/capabilities/open", False),
        ("GET", "/shared/TOK/meta/extra", False),
        ("POST", "/families/F/members", False),
    ],
)
def test_retired_operation_matching(method, path, retired):
    from app.api.legacy_capabilities import retired_operation

    assert retired_operation(method, path) is retired


async def test_retired_post_is_refused_without_reading_the_body():
    """A raw ASGI POST with an oversized declared body: 410 and ``receive`` never called."""
    from app.main import app

    sent = []

    async def receive():
        raise AssertionError("the retired route read its body")

    async def send(message):
        sent.append(message)

    for path in ("/inbound/confirm-sender", "/shared/intake/TOK", "/invitations/accept//"):
        sent.clear()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"content-type", b"application/json"), (b"content-length", b"9999999")],
            "client": ("127.0.0.1", 1),
            "server": ("test", 80),
        }
        await app(scope, receive, send)
        start = next(m for m in sent if m["type"] == "http.response.start")
        assert start["status"] == 410, path
        assert b"location" not in {k.lower() for k, _ in start["headers"]}


@pytest.mark.parametrize("root_path", ["", "/api"])
@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
@pytest.mark.parametrize(
    "path",
    [
        "/shared/SECRETTOK",
        "/shared/SECRETTOK/",
        "/shared/SECRETTOK//",
        "/Shared/SECRETTOK",
        "/shared/SECRETTOK/meta//",
        "/invitations/lookup//",
    ],
)
async def test_retired_paths_are_refused_under_a_root_path(client, root_path, method, path):
    """Behind a proxy prefix (root_path="/api") the guard matches the ROUTED path, as the router
    does: a retired slash form is the fixed 410, never a 307 carrying the old token."""
    from app.main import app

    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": root_path + path,
        "raw_path": (root_path + path).encode(),
        "query_string": b"",
        "root_path": root_path,
        "headers": [],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }
    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    headers = {k.lower(): v for k, v in start["headers"]}
    assert b"location" not in headers, (root_path, method, path, start["status"])
    assert b"SECRETTOK" not in b"".join(v for _, v in start["headers"])
    if method == "GET":
        assert start["status"] == 410, (root_path, path)


@pytest.mark.usefixtures("enforced_mode")  # The mint is reviewed
async def test_default_client_honours_denied_capability_admission(client, memory_auth_policy):
    """The functional doubles admit by default; denied, a capability route refuses before
    any lookup, handle allocation or work: the global gate (memory policy) for the open, and
    the handle store's fixed-window counters (``FunctionalHandleStore.deny``) for the content
    route's per-link gate."""
    from fastapi import HTTPException

    from tests.conftest import _functional_stores

    owner, unit, me = await register(client, f"deny-{uuid.uuid4().hex[:8]}@example.com")
    created = await mint_report_link(client, unit, me, {"password_protect": False}, auth(owner))
    assert created.status_code == 201, created.text
    token = link_token(created.json()["url"])
    store = _functional_stores["capability"]
    handle = await open_handle(client, "report", token)
    before = set(store.handle_keys())

    async def busy():
        raise HTTPException(503, {"code": "resource_busy"}, headers={"Retry-After": "1"})

    real_global = memory_auth_policy.admit_global
    memory_auth_policy.admit_global = busy
    try:
        refused = await client.post(
            "/capabilities/open", json={"purpose": "report", "token": token}
        )
        assert refused.status_code in (429, 503), refused.text
        assert set(store.handle_keys()) == before
    finally:
        memory_auth_policy.admit_global = real_global
    store.deny = True
    try:
        content = await client.post(
            "/capabilities/report/content", json={}, headers={"X-Capability-Handle": handle}
        )
        assert content.status_code in (429, 503), content.text
        assert "retry-after" in content.headers
    finally:
        store.deny = False
    content = await client.post(
        "/capabilities/report/content", json={}, headers={"X-Capability-Handle": handle}
    )
    assert content.status_code == 200, content.text
