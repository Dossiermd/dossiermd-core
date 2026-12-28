# ruff: noqa: F811 -- pytest discovers the explicitly imported fixtures.
"""Audit evidence: who, from where, and the failures that used to leave no row.

Real routes on SQLite. Rows are read from a fresh session, so a row that
only survived in the request's own transaction fails here.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import event, func, select
from sqlalchemy.exc import OperationalError

from app import db
from app.api import opaque_auth
from app.audit.context import (
    AuditContextMiddleware,
    AuditRequestContext,
    audit_request_context,
    set_audit_request_context,
)
from app.audit.log import audit_subject_key, record_audit
from app.main import app
from app.models.audit import ActorType, AuditAction, AuditLog
from app.schemas import AuditEntryOut
from app.services.erasure.login import erase_login
from tests.account_takeover_support import (
    PASSWORD,
    _auth,
    _register,
    account,
    add_passkey,
    assertions_verify,
    ceremony_store,  # noqa: F401
    enable_totp,
    enforced_mode,  # noqa: F401  # noqa: F401
    password_login,
)
from tests.test_api_v1 import _ctx, _mint

EMAIL = "evidence@example.com"
DEVICE = "evidence-dev-01"
CHROME = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36 private-marker-77"
)


async def rows(action: AuditAction) -> list[AuditLog]:
    async with db.SessionLocal() as session:
        return list(
            await session.scalars(
                select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.created_at)
            )
        )


def _shape(reply) -> tuple[int, dict, str | None]:
    return reply.status_code, reply.json(), reply.headers.get("retry-after")


async def test_a_request_row_carries_ip_and_a_bounded_client_label(client, enforced_mode):
    await _register(client, EMAIL, DEVICE)
    reply = await client.post(
        "/auth/login",
        json={"email": EMAIL, "password": PASSWORD},
        headers={"X-Device-Id": DEVICE, "User-Agent": CHROME},
    )
    assert reply.status_code == 200, reply.text
    row = (await rows(AuditAction.login))[-1]
    assert row.ip == "127.0.0.1"
    assert row.client == "Chrome on Windows"
    assert row.subject_key is None


@pytest.mark.parametrize(
    "header,expected",
    [({"X-Client": "android"}, "Android device"), ({"X-Client": "ios"}, "iPhone or iPad")],
)
async def test_a_native_client_has_a_label_without_a_browser_agent(client, header, expected):
    await _register(client, EMAIL, DEVICE)
    await client.post(
        "/auth/login",
        json={"email": EMAIL, "password": PASSWORD},
        headers={"X-Device-Id": DEVICE, "User-Agent": "okhttp/4.12", **header},
    )
    assert (await rows(AuditAction.login))[-1].client == expected


async def test_an_unrecognised_client_stores_nothing_rather_than_its_agent(client):
    await _register(client, EMAIL, DEVICE)
    await client.post(
        "/auth/login",
        json={"email": EMAIL, "password": PASSWORD},
        headers={"X-Device-Id": DEVICE, "User-Agent": "private-marker-77", "X-Client": "toaster"},
    )
    assert (await rows(AuditAction.login))[-1].client is None


async def test_no_user_agent_text_reaches_any_audit_column(client):
    await _register(client, EMAIL, DEVICE)
    await client.post(
        "/auth/login",
        json={"email": EMAIL, "password": PASSWORD},
        headers={"X-Device-Id": DEVICE, "User-Agent": CHROME},
    )
    for row in await rows(AuditAction.login):
        values = [getattr(row, column.key) for column in AuditLog.__table__.columns]
        assert not any("private-marker-77" in str(value) for value in values)


async def test_a_row_written_outside_a_request_has_no_ip_or_client(db_session):
    row = await record_audit(
        db_session, actor_type=ActorType.worker, actor_id="job", action=AuditAction.rag_index
    )
    assert row.ip is None and row.client is None


async def test_an_aggregated_key_unwrap_row_carries_the_request_evidence(db_session):
    from app.audit.log import activate_key_unwrap_aggregation

    activate_key_unwrap_aggregation(db_session)
    token = set_audit_request_context(AuditRequestContext(ip="203.0.113.9", client="Web browser"))
    row = await record_audit(
        db_session, actor_type=ActorType.user, actor_id="u", action=AuditAction.key_unwrap
    )
    assert (row.ip, row.client) == ("203.0.113.9", "Web browser")
    # Reset by hand: this test is the middleware's stand-in.
    from app.audit import context

    context._context.reset(token)
    assert audit_request_context() == AuditRequestContext()


async def test_the_middleware_resets_its_context_even_when_the_app_fails():
    seen = []

    async def inner(scope, receive, send):
        seen.append(audit_request_context())
        raise RuntimeError("boom")

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(b"user-agent", CHROME.encode())],
        "client": ("198.51.100.7", 1234),
        "query_string": b"",
    }
    with pytest.raises(RuntimeError):
        await AuditContextMiddleware(inner)(scope, None, None)
    assert seen == [AuditRequestContext(ip="198.51.100.7", client="Chrome on Windows")]
    assert audit_request_context() == AuditRequestContext()


async def test_the_middleware_leaves_non_http_scopes_alone():
    seen = []

    async def inner(scope, receive, send):
        seen.append(audit_request_context())

    await AuditContextMiddleware(inner)({"type": "lifespan"}, None, None)
    assert seen == [AuditRequestContext()]


async def test_the_public_api_sub_app_rows_carry_the_same_evidence(client):
    token, _, member_id = await _ctx(client, "evidence-v1@example.com")
    pat = await _mint(client, token, ["measurements:write"])
    reply = await client.post(
        "/api/v1/measurements",
        json={"member_id": member_id, "metric_type": "weight", "value": 70.0, "unit": "kg"},
        headers={"Authorization": f"Bearer {pat}", "User-Agent": CHROME},
    )
    assert reply.status_code == 201, reply.text
    row = (await rows(AuditAction.measurement_create))[-1]
    assert (row.ip, row.client) == ("127.0.0.1", "Chrome on Windows")


async def test_a_wrong_password_and_an_unknown_address_answer_identically(client, enforced_mode):
    await _register(client, EMAIL, DEVICE)
    wrong = await password_login(client, EMAIL, "not the password at all", device=DEVICE)
    unknown = await password_login(client, "nobody@example.com", "whatever else", device=DEVICE)

    assert wrong.status_code == 401
    assert _shape(wrong) == _shape(unknown)
    assert dict(wrong.headers).keys() == dict(unknown.headers).keys()

    known, anonymous = await rows(AuditAction.login_failed)
    user = await account(EMAIL)
    assert (known.actor_type, known.actor_id) == (ActorType.user, str(user.id))
    assert (anonymous.actor_type, anonymous.actor_id) == (ActorType.system, "anonymous")
    assert known.ip == "127.0.0.1" and anonymous.ip == "127.0.0.1"
    assert known.retention_class == "security" and known.family_id is None


async def test_both_failure_branches_take_the_same_database_work(client):
    await _register(client, EMAIL, DEVICE)

    async def statements(email: str) -> list[str]:
        seen: list[str] = []

        def record(conn, cursor, statement, *_):
            seen.append(statement.split()[0])

        engine = db.engine.sync_engine
        event.listen(engine, "before_cursor_execute", record)
        try:
            reply = await password_login(client, email, "not the password at all", device=DEVICE)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert reply.status_code == 401
        return seen

    assert await statements(EMAIL) == await statements("nobody@example.com")


async def test_subject_key_is_stable_per_address_and_never_the_address(client):
    await _register(client, EMAIL, DEVICE)
    for email in (EMAIL, EMAIL, "other@example.com"):
        await password_login(client, email, "not the password at all", device=DEVICE)
    first, second, other = await rows(AuditAction.login_failed)

    assert first.subject_key == second.subject_key == audit_subject_key(EMAIL)
    assert other.subject_key == audit_subject_key("other@example.com")
    assert other.subject_key != first.subject_key
    assert len(first.subject_key) == 32
    for row in (first, other):
        values = [getattr(row, column.key) for column in AuditLog.__table__.columns]
        assert not any("@" in str(value) for value in values)


async def test_subject_key_is_written_only_on_login_failed(db_session):
    row = await record_audit(
        db_session,
        actor_type=ActorType.system,
        actor_id="anonymous",
        action=AuditAction.password_reset_requested,
        subject_key="f" * 32,
    )
    assert row.subject_key is None


async def test_an_attempt_refused_by_admission_writes_nothing(client, monkeypatch):
    await _register(client, EMAIL, DEVICE)

    async def refused(*_, **__):
        raise HTTPException(429, "slow down")

    monkeypatch.setattr("app.api.opaque_auth.auth_admit", refused)
    reply = await password_login(client, EMAIL, "not the password at all", device=DEVICE)
    assert reply.status_code == 429
    assert await rows(AuditAction.login_failed) == []


async def test_a_failed_audit_write_leaves_the_refusal_a_401(client, monkeypatch):
    await _register(client, EMAIL, DEVICE)

    async def broken(*_, **__):
        raise OperationalError("insert", {}, Exception("database gone"))

    monkeypatch.setattr("app.api.auth.record_audit", broken)
    reply = await password_login(client, EMAIL, "not the password at all", device=DEVICE)
    assert reply.status_code == 401
    assert reply.json()["detail"] == "invalid credentials"


async def test_a_ledger_outage_still_leaves_the_row(client, monkeypatch):
    await _register(client, EMAIL, DEVICE)

    real, calls = opaque_auth.auth_finish, []

    async def unfinished(*args, **kwargs):
        calls.append(kwargs)  # the start's own charge is stored; the finish's is not
        return await real(*args, **kwargs) if len(calls) == 1 else False

    monkeypatch.setattr("app.api.opaque_auth.auth_finish", unfinished)
    reply = await password_login(client, EMAIL, "not the password at all", device=DEVICE)
    assert reply.status_code == 503
    assert len(await rows(AuditAction.login_failed)) == 1


async def test_a_correct_password_writes_no_failure(client, enforced_mode):
    await _register(client, EMAIL, DEVICE)
    assert (await password_login(client, EMAIL, device=DEVICE)).status_code == 200
    assert await rows(AuditAction.login_failed) == []


async def test_a_wrong_totp_code_is_counted_once_as_a_factor_failure(client, enforced_mode):
    await _register(client, EMAIL, DEVICE)
    await enable_totp(EMAIL, age_hours=48)
    challenge = (await password_login(client, EMAIL, device=DEVICE)).json()["challenge"]
    reply = await client.post("/auth/2fa/verify", json={"challenge": challenge, "code": "000000"})
    assert reply.status_code == 400
    assert await rows(AuditAction.login_failed) == []
    assert len(await rows(AuditAction.twofa_verify_failed)) == 1


async def test_a_failed_passkey_factor_is_a_factor_failure_not_a_login_failure(
    client, ceremony_store, monkeypatch
):
    await _register(client, EMAIL, DEVICE)
    credential = await add_passkey(EMAIL, age_hours=48)
    challenge = (await password_login(client, EMAIL, device=DEVICE)).json()["challenge"]
    begin = await client.post("/auth/passkey-factor/begin", json={"challenge": challenge})
    assertions_verify(monkeypatch, ok=False)
    reply = await client.post(
        "/auth/passkey-factor/complete",
        json={
            "challenge": challenge,
            "handle": begin.json()["handle"],
            "credential": {"id": credential},
        },
        headers={"X-Device-Id": DEVICE},
    )
    assert reply.status_code == 400
    assert await rows(AuditAction.login_failed) == []
    assert len(await rows(AuditAction.twofa_verify_failed)) == 1


async def test_a_reset_request_writes_one_row_with_either_account_shape(
    client, enforced_mode, mail
):
    await _register(client, EMAIL, DEVICE)
    known = await client.post("/auth/request-reset", json={"email": EMAIL})
    await mail.flush()  # SQLite takes one writer; the spawned mail writes too
    unknown = await client.post("/auth/request-reset", json={"email": "nobody@example.com"})

    assert (
        (known.status_code, known.content) == (unknown.status_code, unknown.content) == (204, b"")
    )
    first, second = await rows(AuditAction.password_reset_requested)
    user = await account(EMAIL)
    assert (first.actor_type, first.actor_id) == (ActorType.user, str(user.id))
    assert (second.actor_type, second.actor_id) == (ActorType.system, "anonymous")
    assert first.subject_key is None and second.subject_key is None
    assert first.ip == "127.0.0.1"
    await mail.flush()
    assert len(mail.to(EMAIL)) == 1
    assert mail.to("nobody@example.com") == []


async def test_a_reset_request_past_its_mail_budget_is_still_evidence(client, monkeypatch, mail):
    await _register(client, EMAIL, DEVICE)

    async def spent(*_, **__):
        raise HTTPException(429, "mail budget")

    monkeypatch.setattr("app.api.auth.reserve_auth_email", spent)
    assert (await client.post("/auth/request-reset", json={"email": EMAIL})).status_code == 204
    row = (await rows(AuditAction.password_reset_requested))[-1]
    assert row.actor_id == str((await account(EMAIL)).id)
    await mail.flush()
    assert mail.to(EMAIL) == []


async def test_a_reset_request_refused_by_admission_writes_nothing(client, monkeypatch):
    async def refused(*_, **__):
        raise HTTPException(429, "slow down")

    monkeypatch.setattr("app.api.auth.admit_request", refused)
    reply = await client.post("/auth/request-reset", json={"email": EMAIL})
    assert reply.status_code == 429
    assert await rows(AuditAction.password_reset_requested) == []


async def test_a_failed_audit_write_leaves_the_reset_response_alone(client, monkeypatch, mail):
    await _register(client, EMAIL, DEVICE)

    async def broken(*_, **__):
        raise OperationalError("insert", {}, Exception("database gone"))

    monkeypatch.setattr("app.api.auth.record_audit", broken)
    assert (await client.post("/auth/request-reset", json={"email": EMAIL})).status_code == 204


async def test_the_family_feed_does_not_expose_request_evidence(client):
    token, family_id, _ = await _ctx(client, "evidence-feed@example.com")
    reply = await client.get(f"/families/{family_id}/audit", headers=_auth(token))
    assert reply.status_code == 200 and reply.json()
    async with db.SessionLocal() as session:
        stamped = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.family_id == uuid.UUID(family_id), AuditLog.ip.is_not(None))
        )
    assert stamped  # the rows the feed reads do hold an address
    for entry in reply.json():
        assert not {"ip", "client", "subject_key", "sink_pending"} & entry.keys()


def test_the_shared_read_projection_has_no_evidence_fields():
    assert not {"ip", "client", "subject_key", "sink_pending"} & AuditEntryOut.model_fields.keys()


async def test_erasure_treats_request_evidence_like_the_actor_id(client):
    """Audit rows outlive a deleted login until their retention window; `audit_logs` is un-swept
    by design, and ``actor_id`` is the precedent. The evidence stays with it."""
    from app.models.user import User

    token, _, _ = await _ctx(client, "evidence-gone@example.com")
    await password_login(client, "evidence-gone@example.com", "not the password at all")
    user = await account("evidence-gone@example.com")
    async with db.SessionLocal() as session:
        target = await session.get(User, user.id)
        await erase_login(session, target, via="operator", actor_id="operator", reason="test")
        await session.commit()
    row = (await rows(AuditAction.login_failed))[-1]
    assert row.actor_id == str(user.id)
    assert row.ip == "127.0.0.1"
    assert row.subject_key == audit_subject_key("evidence-gone@example.com")


def test_the_context_module_is_mounted_on_the_app():
    assert any(entry.cls is AuditContextMiddleware for entry in app.user_middleware)
