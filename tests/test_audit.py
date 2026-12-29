"""The append-only audit log is readable and records user + system actions."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import subprocess
import sys
import uuid

import pytest

from app.audit.log import _redact
from app.models.audit import AuditAction
from tests.account_acceptance import valid_acceptance

_RECENT_RESOURCE = str(uuid.uuid5(uuid.NAMESPACE_URL, "audit-filter-filter"))
_RECENT_START = dt.datetime(2026, 10, 16, 9, tzinfo=dt.UTC)


@pytest.mark.parametrize("limit", [200, 500])
def test_audit_redactor_caps_before_scanning(limit):
    assert _redact(None, max_chars=limit) is None
    assert _redact("a" * limit, max_chars=limit) == "a" * limit
    assert _redact("a" * (limit + 1), max_chars=limit) == "[redacted]"
    for text in ("x@example.test", "Zoë+care@example.test", "x@broken", "a@@b", "a@x."):
        assert _redact(text, max_chars=limit) == "[email]"
    assert _redact("", max_chars=limit) == ""
    assert _redact("(a@b)\u00a0c@d!", max_chars=limit) == "([email])\u00a0[email]!"
    assert len(_redact("a@b " * (limit // 4), max_chars=limit)) <= limit


def test_redaction_has_isolated_cpu_and_wall_bound():
    code = """
import json
import math
import resource
import time
from app.audit.log import _redact
samples = ["a" * 4_000_000, "a." * 2_000_000, "a" * 4_000_000 + "@x."]
cpu_limit = math.ceil(time.process_time()) + 1
resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))
start = time.process_time()
lengths = [len(_redact(value)) for value in samples]
for _ in range(256):
    _redact("a." * 249 + "@")
spent = time.process_time() - start
print(json.dumps({"lengths": lengths, "cpu": spent}))
"""
    run = subprocess.run(  # noqa: S603 -- fixed isolated regression, no external input
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=5, check=False
    )
    assert run.returncode == 0
    result = json.loads(run.stdout)
    assert max(result["lengths"]) <= 500
    assert result["cpu"] < 0.25


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "Ada",
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _seed_recent_changes(client, *, session_factory=None, same_timestamp=False):
    from app import db
    from app.audit.log import record_audit
    from app.models.audit import ActorType

    if session_factory is None:
        session_factory = db.SessionLocal
    token, family_id, _ = await _ctx(client, f"audit-filter-{uuid.uuid4().hex}@example.com")
    _, other_family, _ = await _ctx(client, f"audit-filter-{uuid.uuid4().hex}@example.com")
    actions = (AuditAction.record_create, AuditAction.key_unwrap, AuditAction.record_read)
    expected = []
    async with session_factory() as session:
        for family in (family_id, other_family):
            for i in range(24):
                row = await record_audit(
                    session,
                    family_id=uuid.UUID(family),
                    actor_type=ActorType.system,
                    actor_id="test",
                    action=actions[i % 3],
                    resource=_RECENT_RESOURCE,
                    reason="Action recorded.",
                )
                row.id = uuid.uuid5(uuid.UUID(family), f"audit-filter-{i:02}")
                row.created_at = _RECENT_START + dt.timedelta(seconds=0 if same_timestamp else i)
                if family == family_id and i % 3 == 0:
                    expected.append(str(row.id))
        await session.commit()
    return token, family_id, sorted(expected, reverse=True) if same_timestamp else expected[::-1]


async def _assert_recent_pages(client, token, family_id, expected):
    pages = []
    params = {"view": "recent_changes", "q": _RECENT_RESOURCE, "limit": 6}
    for _ in range(2):
        response = await client.get(
            f"/families/{family_id}/audit", headers=_auth(token), params=params
        )
        assert response.status_code == 200, response.text
        pages.append(response.json())
        params["cursor"] = response.headers.get("x-next-cursor", "")
    assert params["cursor"] == ""
    assert [row["id"] for row in pages[0]] == expected[:6]
    assert [row["id"] for row in pages[1]] == expected[6:]
    assert len(pages[0]) == 6


@pytest.mark.asyncio
async def test_recent_changes_filters_before_pagination(client):
    await _assert_recent_pages(client, *await _seed_recent_changes(client))


@pytest.mark.pg
@pytest.mark.asyncio
async def test_recent_changes_postgresql_pagination(pg_client):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine(os.environ["DM_TEST_DATABASE_URL"])
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        await _assert_recent_pages(
            pg_client, *await _seed_recent_changes(pg_client, session_factory=factory)
        )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_audit_view_default_all_and_invalid_view(client):
    token, family_id, _ = await _seed_recent_changes(client)
    path, headers = f"/families/{family_id}/audit", _auth(token)
    default = await client.get(path, headers=headers)
    explicit = await client.get(path, headers=headers, params={"view": "all"})
    assert default.status_code == explicit.status_code == 200
    assert default.json() == explicit.json()
    assert {"key_unwrap", "record_read", "record_create"} <= {
        row["action"] for row in default.json()
    }
    for view in ("all", "recent_changes"):
        shown = await client.get(path, headers=headers, params={"view": view})
        assert shown.status_code == 200
        user_rows = [row for row in shown.json() if row["actor_type"] == "user"]
        assert user_rows and all(row["actor_label"] == "Ada" for row in user_rows)
        assert all(
            set(row)
            == {"id", "created_at", "actor_type", "actor_label", "action", "resource", "reason"}
            for row in shown.json()
        )
    for invalid in ("", "recent", "ALL"):
        response = await client.get(path, headers=headers, params={"view": invalid})
        assert response.status_code == 422


@pytest.mark.asyncio
async def test_recent_changes_combines_existing_filters(client):
    token, family_id, expected = await _seed_recent_changes(client)
    params = {
        "view": "recent_changes",
        "q": _RECENT_RESOURCE.upper(),
        "action": "record_create",
        "actor": "system",
        "start": "2026-10-16T09:00:06Z",
        "end": "2026-10-16T09:00:18Z",
        "limit": 2,
    }
    path, headers = f"/families/{family_id}/audit", _auth(token)
    first = await client.get(path, headers=headers, params=params)
    assert first.status_code == 200
    assert [row["id"] for row in first.json()] == expected[1:3]
    cursor = first.headers["x-next-cursor"]
    response = await client.get(path, headers=headers, params={**params, "cursor": cursor})
    assert response.status_code == 200
    assert [row["id"] for row in response.json()] == expected[3:5]
    for extra in (
        {"actor": "people"},
        {"action": "record_read"},
        {"action": "not_an_action"},
        {"q": "no-match"},
    ):
        response = await client.get(path, headers=headers, params={**params, **extra})
        assert response.status_code == 200 and response.json() == []


@pytest.mark.asyncio
async def test_recent_changes_does_not_cross_family(client):
    token, family_id, expected = await _seed_recent_changes(client)
    await _assert_recent_pages(client, token, family_id, expected)
    stranger, _, _ = await _ctx(client, "recent-stranger@example.com")
    path = f"/families/{family_id}/audit"
    for view in ("all", "recent_changes"):
        assert (await client.get(path, params={"view": view})).status_code == 401
        response = await client.get(path, headers=_auth(stranger), params={"view": view})
        assert response.status_code == 403


@pytest.mark.asyncio
async def test_a_log_past_500_entries_reads_to_its_end_once_each(client):
    from sqlalchemy import func, select

    from app import db
    from app.models.audit import ActorType, AuditLog

    token, family_id, _ = await _ctx(client, f"audit-long-{uuid.uuid4().hex}@example.com")
    async with db.SessionLocal() as session:
        session.add_all(
            AuditLog(
                family_id=uuid.UUID(family_id),
                actor_type=ActorType.system,
                actor_id="test",
                action=AuditAction.record_create,
                reason="Action recorded.",
                # Every ten rows share one timestamp, so pages break inside a tie.
                created_at=_RECENT_START + dt.timedelta(seconds=i // 10),
            )
            for i in range(620)
        )
        await session.commit()
        total = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.family_id == uuid.UUID(family_id),
                AuditLog.actor_type == ActorType.system,
            )
        )
    path, headers = f"/families/{family_id}/audit", _auth(token)
    params: dict[str, object] = {"actor": "system", "limit": 97}
    rows = []
    while True:
        page = await client.get(path, headers=headers, params=params)
        assert page.status_code == 200, page.text
        rows += page.json()
        if "x-next-cursor" not in page.headers:
            break
        params["cursor"] = page.headers["x-next-cursor"]
    assert len(rows) == len({row["id"] for row in rows}) == total >= 620
    assert {row["actor_type"] for row in rows} == {"system"}
    assert rows == sorted(rows, key=lambda r: (r["created_at"], r["id"]), reverse=True)


@pytest.mark.asyncio
async def test_a_cursor_works_only_with_its_own_family_and_filters(client):
    token, family_id, _ = await _seed_recent_changes(client)
    other_token, other_family, _ = await _seed_recent_changes(client)
    path = f"/families/{family_id}/audit"
    first = await client.get(path, headers=_auth(token), params={"limit": 2})
    cursor = first.headers["x-next-cursor"]
    changed = {"actor": "people"}, {"q": "x"}, {"action": "record_read"}, {"start": "2026-01-01"}
    for extra in (*changed, {"view": "recent_changes"}, {"cursor": "nonsense"}):
        response = await client.get(path, headers=_auth(token), params={"cursor": cursor, **extra})
        assert response.status_code == 422, extra
        assert response.json()["detail"]["code"] == "invalid_history_cursor"
    response = await client.get(
        f"/families/{other_family}/audit", headers=_auth(other_token), params={"cursor": cursor}
    )
    assert response.status_code == 422
    # A cursor never opens a family the caller is not in.
    response = await client.get(path, headers=_auth(other_token), params={"cursor": cursor})
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_recent_changes_read_does_not_write_or_publish(client, monkeypatch):
    from sqlalchemy import select

    from app import db
    from app.main import app
    from app.models.audit import AuditLog
    from tests.recording_bus import RecordingBus

    token, family_id, _ = await _seed_recent_changes(client)
    async with db.SessionLocal() as session:
        before = (await session.execute(select(AuditLog).order_by(AuditLog.id))).scalars().all()
        before = [(r.id, r.created_at, r.action, r.resource, r.reason) for r in before]
    bus = RecordingBus()
    monkeypatch.setattr(app.state, "redis", bus, raising=False)
    for view in ("all", "recent_changes"):
        response = await client.get(
            f"/families/{family_id}/audit", headers=_auth(token), params={"view": view}
        )
        assert response.status_code == 200
    async with db.SessionLocal() as session:
        after = (await session.execute(select(AuditLog).order_by(AuditLog.id))).scalars().all()
        assert [(r.id, r.created_at, r.action, r.resource, r.reason) for r in after] == before
    assert bus.events == []


@pytest.mark.asyncio
async def test_recent_changes_same_timestamp_pages_have_stable_id_order(client):
    await _assert_recent_pages(client, *await _seed_recent_changes(client, same_timestamp=True))


@pytest.mark.asyncio
async def test_recent_changes_matches_every_existing_action(client):
    from app import db
    from app.audit.log import record_audit
    from app.models.audit import ActorType

    token, family_id, _ = await _ctx(client, "recent-vocabulary@example.com")
    async with db.SessionLocal() as session:
        for action in AuditAction:
            row = await record_audit(
                session,
                family_id=uuid.UUID(family_id),
                actor_type=ActorType.system,
                actor_id="test",
                action=action,
                resource=_RECENT_RESOURCE,
                reason="Action recorded.",
            )
            row.id = uuid.uuid5(uuid.UUID(family_id), action.value)
            row.created_at = _RECENT_START
        await session.commit()
    response = await client.get(
        f"/families/{family_id}/audit",
        headers=_auth(token),
        params={"view": "recent_changes", "q": _RECENT_RESOURCE, "limit": 500},
    )
    assert response.status_code == 200
    assert {row["action"] for row in response.json()} == {
        action.value
        for action in AuditAction
        if not action.value.startswith("key_unwrap") and not action.value.endswith("_read")
    }


@pytest.mark.asyncio
async def test_recent_changes_sql_treats_underscores_literally(client, monkeypatch):
    from sqlalchemy import literal, select
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql import visitors

    from app import db
    from app.models.audit import AuditLog

    token, family_id, _ = await _seed_recent_changes(client)
    statements = []
    original = AsyncSession.execute

    async def capture(self, statement, *args, **kwargs):
        if getattr(statement, "is_select", False) and any(
            table is AuditLog.__table__ for table in statement.get_final_froms()
        ):
            statements.append(statement)
        return await original(self, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", capture)
    response = await client.get(
        f"/families/{family_id}/audit", headers=_auth(token), params={"view": "recent_changes"}
    )
    assert response.status_code == 200 and statements
    async with db.SessionLocal() as session:
        for action, expected in (
            ("bread", True),
            ("recordXread", True),
            ("record_read", False),
            ("keyXunwrap_extra", True),
            ("key_unwrap_extra", False),
            ("key_rewrap_recovery", True),
        ):

            def replace(column, action=action):
                if getattr(column, "table", None) is AuditLog.__table__:
                    if column.name == "action":
                        return literal(action)
                    if column.name == "family_id":
                        return literal(uuid.UUID(family_id))
                return None

            predicate = visitors.replacement_traverse(statements[0].whereclause, {}, replace)
            assert await session.scalar(select(predicate)) is expected, action


@pytest.mark.asyncio
async def test_audit_log_records_and_lists_actions(client):
    token, unit_id, self_id = await _ctx(client, "audit@example.com")
    await client.post(
        f"/families/{unit_id}/members", json={"display_name": "Mum"}, headers=_auth(token)
    )
    await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "condition", "title": "Asthma"},
        headers=_auth(token),
    )

    log = (await client.get(f"/families/{unit_id}/audit", headers=_auth(token))).json()
    actions = {e["action"] for e in log}
    # Unit creation, the new person, the record, and the key-unwrap behind it.
    assert {"unit_create", "member_create", "record_create"} <= actions
    assert "key_unwrap" in actions  # the crypto boundary is audited

    # User actions are attributed to a readable name, newest first.
    user_rows = [e for e in log if e["actor_type"] == "user"]
    assert all(e["actor_label"] == "Ada" for e in user_rows)
    times = [e["created_at"] for e in log]
    assert times == sorted(times, reverse=True)


@pytest.mark.asyncio
async def test_audit_action_filter_and_paging(client):
    token, unit_id, _ = await _ctx(client, "auditf@example.com")
    for n in ("A", "B", "C"):
        await client.post(
            f"/families/{unit_id}/members", json={"display_name": n}, headers=_auth(token)
        )
    only = (
        await client.get(
            f"/families/{unit_id}/audit", params={"action": "member_create"}, headers=_auth(token)
        )
    ).json()
    assert len(only) == 3
    assert all(e["action"] == "member_create" for e in only)

    page = (
        await client.get(f"/families/{unit_id}/audit", params={"limit": 2}, headers=_auth(token))
    ).json()
    assert len(page) == 2


@pytest.mark.asyncio
async def test_audit_actor_search_and_date_filters(client):
    """The dedicated Activity log page's filters: actor (people/system), free-text q, and a
    created_at date range."""
    token, unit_id, self_id = await _ctx(client, "auditx@example.com")
    await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "condition", "title": "Asthma"},
        headers=_auth(token),
    )

    # actor=people → only user-actor rows; actor=system → only worker/system (e.g. key_unwrap).
    people = (
        await client.get(
            f"/families/{unit_id}/audit", params={"actor": "people"}, headers=_auth(token)
        )
    ).json()
    assert people and all(e["actor_type"] == "user" for e in people)
    system = (
        await client.get(
            f"/families/{unit_id}/audit", params={"actor": "system"}, headers=_auth(token)
        )
    ).json()
    assert all(e["actor_type"] != "user" for e in system)

    # Free-text q matches the action string (case-insensitive).
    hits = (
        await client.get(
            f"/families/{unit_id}/audit", params={"q": "RECORD_CREATE"}, headers=_auth(token)
        )
    ).json()
    assert hits and all("record_create" in e["action"] for e in hits)

    # A future start bound excludes everything; a wide range includes the record.
    future = (
        await client.get(
            f"/families/{unit_id}/audit",
            params={"start": "2999-01-01T00:00:00"},
            headers=_auth(token),
        )
    ).json()
    assert future == []
    wide = (
        await client.get(
            f"/families/{unit_id}/audit",
            params={"start": "2000-01-01T00:00:00", "end": "2999-01-01T00:00:00"},
            headers=_auth(token),
        )
    ).json()
    assert any(e["action"] == "record_create" for e in wide)


@pytest.mark.asyncio
async def test_audit_same_timestamp_pages_have_stable_id_order(client):
    import datetime
    import uuid

    from app import db
    from app.models.audit import ActorType, AuditAction, AuditLog

    token, unit_id, _ = await _ctx(client, "audit-ties@example.com")
    ids = [uuid.UUID(int=n) for n in (3, 1, 5, 2, 4)]
    stamp = datetime.datetime(2025, 1, 2, 10, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        for row_id in ids:
            session.add(
                AuditLog(
                    id=row_id,
                    family_id=uuid.UUID(unit_id),
                    created_at=stamp,
                    actor_type=ActorType.system,
                    actor_id="test",
                    action=AuditAction.record_create,
                    resource="20000000-0000-0000-0000-000000000002",
                )
            )
        await session.commit()
    combined = []
    params = {"q": "20000000-0000-0000-0000-000000000002", "limit": 2}
    for _ in range(3):
        result = await client.get(f"/families/{unit_id}/audit", headers=_auth(token), params=params)
        assert result.status_code == 200, result.text
        params["cursor"] = result.headers.get("x-next-cursor", "")
        combined.extend(row["id"] for row in result.json())
    assert combined == [str(row_id) for row_id in sorted(ids, reverse=True)]
    assert len(set(combined)) == len(ids)


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["resource", "reason"])
async def test_family_audit_search_cannot_probe_hidden_legacy_text(client, field, *, mail):
    import uuid

    from app import db
    from app.models.audit import ActorType, AuditLog
    from tests.test_roles import _add_co_member

    owner, family_id, _ = await _ctx(client, "audit-search-owner@example.com")
    viewer = await _add_co_member(
        client, owner, family_id, "audit-search-viewer@example.com", "viewer", mail=mail
    )
    async with db.SessionLocal() as session:
        for version in (0, 1):
            session.add(
                AuditLog(
                    family_id=uuid.UUID(family_id),
                    actor_type=ActorType.system,
                    actor_id="test",
                    action=AuditAction.document_read,
                    format_version=version,
                    **{field: "HIDDEN-PHI-SENTINEL thyroid.pdf"},
                )
            )
        await session.commit()
    path = f"/families/{family_id}/audit"
    responses = [
        await client.get(path, headers=_auth(viewer), params={"q": query, "limit": 1})
        for query in ("HIDDEN-PHI-SENTINEL", "unrelated-query")
    ]
    assert all(response.status_code == 200 for response in responses)
    assert all("x-next-cursor" not in response.headers for response in responses)
    assert [response.json() for response in responses] == [[], []]
    for fixed_reason in ("Legacy audit detail removed.", "Action recorded."):
        response = await client.get(
            path,
            headers=_auth(viewer),
            params={"q": fixed_reason, "action": "document_read"},
        )
        assert response.status_code == 200
        assert len(response.json()) == 1
        assert response.json()[0]["reason"] == fixed_reason


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_audit_search_uses_projected_uuid_before_pagination(client):
    import datetime
    import uuid

    from app import db
    from app.models.audit import ActorType, AuditLog

    token, family_id, _ = await _ctx(client, "audit-search-uuid@example.com")
    resource_id = "abcdef00-0000-0000-0000-000000000002"
    resources = [
        resource_id,
        f"device:{resource_id}",
        f"user:{resource_id.upper()}",
        f"erasure:{resource_id}",
        f"erasure-side-effect:{resource_id}",
        f"hidden-{resource_id}.pdf",
        f"{resource_id}0",
        f"DEVICE:{resource_id}",
    ]
    stamp = datetime.datetime(2026, 10, 18, 12, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        for number, resource in enumerate(resources, start=1):
            session.add(
                AuditLog(
                    id=uuid.UUID(int=number),
                    family_id=uuid.UUID(family_id),
                    created_at=stamp,
                    actor_type=ActorType.system,
                    actor_id="test",
                    action=AuditAction.document_read,
                    resource=resource,
                )
            )
        await session.commit()
    combined = []
    params = {"q": resource_id.upper(), "limit": 2}
    for _ in range(3):
        response = await client.get(
            f"/families/{family_id}/audit", headers=_auth(token), params=params
        )
        assert response.status_code == 200
        params["cursor"] = response.headers.get("x-next-cursor", "")
        page = response.json()
        assert all(row["resource"] == resource_id for row in page)
        combined.extend(row["id"] for row in page)
    assert combined == [str(uuid.UUID(int=number)) for number in (5, 4, 3, 2, 1)]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", list(AuditAction))
async def test_every_action_stores_only_fixed_text_and_uuid_evidence(db_session, action):
    import uuid

    from sqlalchemy import select

    from app.audit.log import record_audit
    from app.models.audit import ActorType, AuditLog, retention_class_for

    actor = uuid.UUID("10000000-0000-0000-0000-000000000001")
    resource = uuid.UUID("20000000-0000-0000-0000-000000000002")
    related = uuid.UUID("30000000-0000-0000-0000-000000000003")
    await record_audit(
        db_session,
        actor_type=ActorType.user,
        actor_id=str(actor),
        action=action,
        resource=str(resource),
        reason=f"PATIENT_SENTINEL thyroid review Zoë@example.test.pdf link={related}",
    )
    await db_session.flush()
    row = (await db_session.execute(select(AuditLog))).scalar_one()
    assert row.action == action and row.actor_id == str(actor)
    assert row.retention_class == retention_class_for(action)
    assert row.resource == str(resource)
    assert row.reason == "Action recorded."
    assert row.evidence_ids == [str(resource), str(related)]
    assert row.format_version == 1
    assert len(row.resource) <= 200 and len(row.reason) <= 500


def test_audit_policy_uuid_boundaries_caps_and_templates():
    import uuid

    from app.audit.log import AuditDetails, sanitize_audit_fields
    from app.models.audit import AuditAction, retention_class_for

    first = "20000000-0000-0000-0000-000000000002"
    second = "30000000-0000-0000-0000-000000000003"
    for wrapper in ("", "device:", "user:", "erasure:", "erasure-side-effect:"):
        fields = sanitize_audit_fields(AuditAction.document_create, wrapper + first.upper(), second)
        assert fields.resource == first
        assert fields.evidence_ids == (first, second)
    for resource in ("all", "assistant", "filename-" + first + ".pdf", "x" * 201, None):
        assert sanitize_audit_fields(AuditAction.document_create, resource, None).resource is None
    for text in ("a" + first, first + "a", "-" + first, first + "-", "x" * 501 + second):
        assert sanitize_audit_fields(AuditAction.document_create, None, text).evidence_ids == ()
    fields = sanitize_audit_fields(
        AuditAction.document_create,
        first,
        f"({second}) ({first})",
        details=AuditDetails(related_ids=(uuid.UUID(second),)),
    )
    assert fields.evidence_ids == (first, second)
    for text in ("1 key unwrap", "2 key unwraps", "9223372036854775807 key unwraps"):
        assert sanitize_audit_fields(AuditAction.key_unwrap, None, text, legacy=True).reason == text
    for text in (
        "01 key unwraps",
        "1 key unwraps",
        "2 key unwraps suffix",
        "9223372036854775808 key unwraps",
        "9" * 400,
    ):
        assert (
            sanitize_audit_fields(AuditAction.key_unwrap, None, text, legacy=True).reason
            == "Legacy audit detail removed."
        )
    for action in (AuditAction.audit_prune_request, AuditAction.audit_prune_result):
        assert retention_class_for(action) == "security"
    assert (
        sanitize_audit_fields(AuditAction.record_read, None, "Action recorded.", legacy=True).reason
        == "Action recorded."
    )


@pytest.mark.parametrize(
    ("action", "reason"),
    [
        (AuditAction.membership_role_change, "auto-promoted on owner closure"),
        (AuditAction.membership_role_change, "auto-promoted on owner erasure replay"),
        (AuditAction.membership_role_change, "auto-promoted on owner leave"),
        (AuditAction.membership_role_change, "auto-promoted on owner person erasure"),
        (AuditAction.membership_role_change, "owner"),
        (AuditAction.membership_role_change, "owner assigned by operator"),
        (AuditAction.trusted_sender_confirmed, "verified_login_email"),
        (AuditAction.trusted_sender_confirmed, "own"),
        (AuditAction.trusted_sender_confirmed, "accepted"),
        (AuditAction.key_unwrap, "backfill measurement rollups"),
    ],
)
def test_security_path_templates_survive_write_repair_and_read(action, reason):
    from app.audit.log import audit_entry_fields, sanitize_audit_fields
    from app.models.audit import ActorType, AuditLog

    for legacy in (False, True):
        fields = sanitize_audit_fields(action, None, reason, legacy=legacy)
        assert fields.reason == reason
        row = AuditLog(
            actor_type=ActorType.user,
            actor_id="test",
            action=action,
            reason=reason,
            format_version=0 if legacy else 1,
        )
        assert audit_entry_fields(row).reason == reason
        for altered in (reason + " PHI_SENTINEL", " " + reason, reason.upper()):
            row.reason = altered
            expected = "Legacy audit detail removed." if legacy else "Action recorded."
            assert audit_entry_fields(row).reason == expected
            assert sanitize_audit_fields(action, None, altered, legacy=legacy).reason == expected
        assert sanitize_audit_fields(AuditAction.record_read, None, reason).reason == (
            "Action recorded."
        )


@pytest.mark.parametrize(
    ("action", "reason"),
    [
        (AuditAction.api_token_revoke, "revoked all {count} API tokens"),
        (AuditAction.measurement_create, "bulk create {count} measurements"),
    ],
)
@pytest.mark.parametrize("count", [0, 1, 2, 5, 2**63 - 1])
def test_operation_counts_survive_write_repair_and_read(action, reason, count):
    from app.audit.log import AuditDetails, audit_entry_fields, sanitize_audit_fields
    from app.models.audit import ActorType, AuditLog

    expected = reason.format(count=count)
    fields = sanitize_audit_fields(action, None, "PHI_SENTINEL", details=AuditDetails(count=count))
    assert fields.reason == expected
    for legacy in (False, True):
        assert sanitize_audit_fields(action, None, expected, legacy=legacy).reason == expected
        row = AuditLog(
            actor_type=ActorType.user,
            actor_id="test",
            action=action,
            reason=expected,
            format_version=0 if legacy else 1,
        )
        assert audit_entry_fields(row).reason == expected
        for invalid in ("-1", "01", "1.0", "True", str(2**63), "9" * 400):
            row.reason = reason.format(count=invalid)
            assert audit_entry_fields(row).reason == (
                "Legacy audit detail removed." if legacy else "Action recorded."
            )
        row.reason = expected + " PHI_SENTINEL"
        assert audit_entry_fields(row).reason == (
            "Legacy audit detail removed." if legacy else "Action recorded."
        )
    assert sanitize_audit_fields(AuditAction.record_read, None, expected).reason == (
        "Action recorded."
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"count": -1},
        {"count": 2**63},
        {"count": True},
        {"related_ids": ("PHI_SENTINEL",)},
        {"phase": "PHI_SENTINEL"},
        {"cutoffs": (None,)},
    ],
)
def test_audit_details_rejects_invalid_input_without_echo(kwargs, caplog):
    from app.audit.log import AuditDetails

    with pytest.raises(ValueError) as error:
        AuditDetails(**kwargs)
    assert str(error.value) == "Invalid audit details."
    assert "SENTINEL" not in caplog.text


@pytest.mark.parametrize("driver", [False, True], ids=["local-subclass", "asyncpg"])
def test_audit_details_canonicalizes_uuid_subclasses(driver):
    import uuid

    from app.audit.log import AuditDetails, sanitize_audit_fields

    class LoadedUUID(uuid.UUID):
        pass

    uuid_type = pytest.importorskip("asyncpg.pgproto.pgproto").UUID if driver else LoadedUUID
    loaded = uuid_type("20000000-0000-0000-0000-000000000002")
    details = AuditDetails(related_ids=(loaded,))
    assert details.related_ids == (uuid.UUID(int=loaded.int),)
    assert type(details.related_ids[0]) is uuid.UUID
    assert sanitize_audit_fields(
        AuditAction.report_schedule_create, None, None, details=details
    ).evidence_ids == ("20000000-0000-0000-0000-000000000002",)


def test_audit_details_accepts_datetime_subclasses():
    import datetime as dt

    from app.audit.log import AuditDetails

    class LoadedDatetime(dt.datetime):
        pass

    cutoff = LoadedDatetime(2026, 10, 18, 12, tzinfo=dt.UTC)
    assert AuditDetails(cutoffs=(cutoff, None, None)).cutoffs[0] == cutoff


def test_audit_policy_accepts_database_text_subclasses():
    from app.audit.log import sanitize_audit_fields

    class LoadedText(str):
        pass

    fields = sanitize_audit_fields(
        AuditAction.key_unwrap,
        LoadedText("20000000-0000-0000-0000-000000000002"),
        LoadedText("2 key unwraps"),
        legacy=True,
    )
    assert fields.resource == "20000000-0000-0000-0000-000000000002"
    assert type(fields.resource) is str
    assert fields.reason == "2 key unwraps"


@pytest.mark.parametrize("tokens", [1, 19, 20, 40])
def test_audit_read_projection_never_collects_legacy_evidence(tokens):
    import uuid

    from app.audit.log import audit_entry_fields
    from app.models.audit import AuditLog

    row = AuditLog(
        action=AuditAction.document_read,
        resource=str(uuid.UUID(int=1)),
        reason=" ".join(str(uuid.UUID(int=i)) for i in range(2, tokens + 2)),
        evidence_ids=[str(uuid.UUID(int=i)) for i in range(50, 90)],
        format_version=0,
    )
    fields = audit_entry_fields(row)
    assert fields.resource == "00000000-0000-0000-0000-000000000001"
    assert fields.reason == "Legacy audit detail removed."
    assert fields.evidence_ids == ()


def test_audit_policy_evidence_limit_and_invalid_cutoffs():
    import datetime as dt
    import uuid

    from app.audit.log import AuditDetails, sanitize_audit_fields
    from app.models.audit import AuditAction

    for cutoff in (
        dt.datetime(2026, 10, 18),
        dt.datetime(2026, 10, 18, tzinfo=dt.timezone(dt.timedelta(hours=1))),
    ):
        with pytest.raises(ValueError, match="^Invalid audit details.$"):
            AuditDetails(cutoffs=(cutoff, None, None))
    ids = tuple(uuid.UUID(int=i) for i in range(20))
    with pytest.raises(ValueError, match="^Too many audit evidence IDs.$"):
        sanitize_audit_fields(
            AuditAction.record_create, str(ids[0]), None, details=AuditDetails(related_ids=ids[1:])
        )
    assert (
        len(
            sanitize_audit_fields(
                AuditAction.record_create, None, None, details=AuditDetails(related_ids=ids[1:])
            ).evidence_ids
        )
        == 19
    )


@pytest.mark.asyncio
async def test_unwrap_aggregation_is_scoped_and_savepoint_rollback_restarts(db_session):
    import uuid

    from sqlalchemy import select

    from app.audit.log import activate_key_unwrap_aggregation, record_audit
    from app.models.audit import ActorType, AuditAction, AuditLog

    activate_key_unwrap_aggregation(db_session)

    async def unwrap(actor="worker", family=None):
        await record_audit(
            db_session,
            actor_type=ActorType.worker,
            actor_id=actor,
            action=AuditAction.key_unwrap,
            family_id=family,
            reason="PRIVATE_PURPOSE_SENTINEL",
        )

    async with db_session.begin_nested() as savepoint:
        await unwrap()
        await db_session.flush()
        await savepoint.rollback()
    await unwrap()
    await db_session.flush()
    # The savepoint took the first row back, never the fact that the key was opened.
    assert (await db_session.execute(select(AuditLog))).scalar_one().reason == "2 key unwraps"
    await unwrap()
    await unwrap(actor="other")
    await unwrap(family=uuid.UUID(int=1))
    await db_session.flush()
    rows = (await db_session.execute(select(AuditLog))).scalars().all()
    assert sorted(r.reason for r in rows) == ["1 key unwrap", "1 key unwrap", "3 key unwraps"]
    assert all(r.format_version == 1 and r.evidence_ids == [] for r in rows)


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_family_audit_safe_projection_and_family_authority(client, caplog, monkeypatch):
    import uuid

    from sqlalchemy import select

    import app.db as appdb
    from app.audit.log import record_audit
    from app.models.audit import ActorType, AuditAction, AuditLog
    from app.models.user import User

    token, family_id, member_id = await _ctx(client, "strict-audit@example.com")
    stranger, _, _ = await _ctx(client, "strict-audit-stranger@example.com")
    private = await client.post(
        f"/families/{family_id}/records",
        headers=_auth(token),
        json={
            "member_id": member_id,
            "record_type": "condition",
            "title": "PRIVATE_RECORD_SENTINEL",
            "tier": 2,
            "exclude_from_processing": True,
        },
    )
    assert private.status_code == 201
    async with appdb.SessionLocal() as session:
        actor_id = await session.scalar(
            select(User.id).where(User.email == "strict-audit@example.com")
        )
        assert actor_id is not None
        row = AuditLog(
            family_id=uuid.UUID(family_id),
            actor_type=ActorType.user,
            actor_id=str(actor_id),
            action=AuditAction.document_create,
            resource="PATIENT_RESOURCE_SENTINEL thyroid.pdf",
            reason="CLINICAL_REASON_SENTINEL",
        )
        session.add(row)
        await record_audit(
            session,
            family_id=uuid.UUID(family_id),
            actor_type=ActorType.user,
            actor_id=str(actor_id),
            action=AuditAction.record_read,
            resource=private.json()["id"],
            reason="PRIVATE_RECORD_SENTINEL",
        )
        await session.commit()
        row_id = str(row.id)
    path = f"/families/{family_id}/audit"
    response = await client.get(path, headers=_auth(token))
    assert response.status_code == 200
    shown = next(value for value in response.json() if value["id"] == row_id)
    assert shown["actor_label"] == "Ada"
    assert shown["reason"] == "Legacy audit detail removed."
    assert shown["resource"] is None
    assert "SENTINEL" not in response.text
    assert any(
        value["resource"] == private.json()["id"] and value["reason"] == "Action recorded."
        for value in response.json()
    )
    assert (await client.get(path, headers=_auth(stranger))).status_code == 403
    assert (await client.get(path)).status_code == 401
    from app.api import audit as audit_api

    def projection_failure(_row):
        raise RuntimeError("audit_projection_failed")

    monkeypatch.setattr(audit_api, "audit_entry_fields", projection_failure)
    failed = await client.get(path, headers=_auth(token))
    assert failed.status_code == 500
    assert "SENTINEL" not in failed.text
    assert "SENTINEL" not in caplog.text


def test_read_projection_never_trusts_version_or_mutates_row():
    from app.audit.log import audit_entry_fields
    from app.models.audit import ActorType, AuditAction, AuditLog

    for version, expected in ((0, "Legacy audit detail removed."), (1, "Action recorded.")):
        row = AuditLog(
            actor_type=ActorType.system,
            actor_id="system",
            action=AuditAction.record_read,
            resource="RESOURCE_SENTINEL",
            reason="REASON_SENTINEL",
            format_version=version,
        )
        fields = audit_entry_fields(row)
        assert fields.resource is None and fields.reason == expected
        assert row.reason.endswith("SENTINEL") and row.format_version == version
    row.action = AuditAction.key_unwrap
    row.reason = "2 key unwraps"
    assert audit_entry_fields(row).reason == "2 key unwraps"


def test_prune_read_projection_accepts_only_exact_typed_templates():
    from app.audit.log import audit_entry_fields
    from app.models.audit import ActorType, AuditAction, AuditLog

    reason = (
        "Prune batch completed. deleted=2 routine_cutoff=2026-07-20T12:00:00+00:00 "
        "standard_cutoff=none security_cutoff=none"
    )
    row = AuditLog(
        actor_type=ActorType.worker,
        actor_id="worker",
        action=AuditAction.audit_prune_result,
        reason=reason,
        format_version=1,
    )
    assert audit_entry_fields(row).reason == reason
    for altered in (
        reason + " SENTINEL",
        reason.replace("deleted=2", "deleted=-1"),
        reason.replace("+00:00", "+01:00"),
        reason.replace("deleted=2", "deleted=02"),
    ):
        row.reason = altered
        assert audit_entry_fields(row).reason == "Action recorded."


@pytest.mark.asyncio
async def test_new_unit_keeps_clinical_name_out_of_audit(client):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.audit import AuditAction, AuditLog

    response = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "unit-audit@example.com",
            "password": "correct horse battery staple",
            "display_name": "Ada",
            "family_name": "CLINICAL_UNIT_SENTINEL",
            "country": "GB",
        },
    )
    assert response.status_code == 201
    me = (await client.get("/me", headers=_auth(response.json()["access_token"]))).json()
    family = me["units"][0]
    assert family["name"] == "CLINICAL_UNIT_SENTINEL"
    async with db.SessionLocal() as session:
        row = (
            await session.execute(
                select(AuditLog).where(
                    AuditLog.family_id == uuid.UUID(family["id"]),
                    AuditLog.action == AuditAction.unit_create,
                )
            )
        ).scalar_one()
        assert row.resource == family["id"] and row.reason == "Action recorded."


def test_audit_input_never_coerces_objects_or_scans_over_cap():
    from app.audit.log import bounded_audit_input, sanitize_audit_fields

    class Untrusted:
        def __str__(self):
            raise AssertionError("must not coerce audit input")

        def __len__(self):
            raise AssertionError("must not inspect an arbitrary object")

    assert bounded_audit_input(Untrusted(), max_chars=200) == "[redacted]"
    for value in ("a" * 4_000_000, "a." * 2_000_000, "a" * 4_000_000 + "@x."):
        fields = sanitize_audit_fields(AuditAction.document_create, value, value)
        assert fields.resource is None and fields.reason == "Action recorded."
        assert fields.evidence_ids == ()


@pytest.mark.asyncio
async def test_a_committed_unwrap_row_never_changes(db_session):
    from sqlalchemy import select

    from app.audit.log import activate_key_unwrap_aggregation, record_audit
    from app.models.audit import ActorType, AuditAction, AuditLog

    activate_key_unwrap_aggregation(db_session)

    async def unwrap():
        await record_audit(
            db_session,
            actor_type=ActorType.user,
            actor_id="someone",
            action=AuditAction.key_unwrap,
        )

    async def reasons():
        rows = (await db_session.scalars(select(AuditLog))).all()
        return sorted(row.reason for row in rows)

    await unwrap()
    async with db_session.begin_nested():  # a savepoint is not a commit
        await unwrap()
    await unwrap()
    await db_session.commit()
    assert await reasons() == ["3 key unwraps"]
    await unwrap()
    await unwrap()
    await db_session.commit()
    assert await reasons() == ["2 key unwraps", "3 key unwraps"]


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["fails", "never commits", "savepoint", "commits", "rolls back"])
async def test_a_job_keeps_one_log_row_per_key_it_opened(db_session, end):
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.audit.log import record_audit
    from app.db import RestoreGuardedSession
    from app.models.audit import ActorType, AuditAction, AuditLog

    jobs = async_sessionmaker(db_session.bind, sync_session_class=RestoreGuardedSession)

    async def write(session, action):
        await record_audit(session, actor_type=ActorType.worker, actor_id="job", action=action)

    async def job():
        async with jobs() as session:
            await write(session, AuditAction.key_unwrap)
            await write(session, AuditAction.document_create)
            async with session.begin_nested():  # released, but not committed
                await write(session, AuditAction.key_unwrap)
            if end == "commits":
                await session.commit()
            elif end == "rolls back":
                await session.rollback()
                await write(session, AuditAction.document_delete)
                await session.commit()
            elif end == "savepoint":
                with contextlib.suppress(ValueError):
                    async with session.begin_nested():
                        await write(session, AuditAction.key_unwrap)
                        await session.flush()
                        raise ValueError
                await session.commit()
            elif end == "fails":
                raise ValueError("job failed")

    if end == "fails":
        with pytest.raises(ValueError, match="job failed"):
            await job()
    else:
        await job()
    actions = [row.action for row in (await db_session.scalars(select(AuditLog))).all()]
    kept = {
        "commits": [AuditAction.document_create],
        "savepoint": [AuditAction.document_create, AuditAction.key_unwrap],
        "rolls back": [AuditAction.document_delete],
    }.get(end, [])
    assert sorted(actions) == sorted([AuditAction.key_unwrap] * 2 + kept)


@pytest.mark.asyncio
async def test_a_job_keeps_its_own_error_when_its_key_log_cannot_be_saved(db_session, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.audit.log import record_audit
    from app.db import RestoreGuardedSession
    from app.models.audit import ActorType, AuditAction

    jobs = async_sessionmaker(db_session.bind, sync_session_class=RestoreGuardedSession)
    with pytest.raises(ValueError, match="job failed"):
        async with jobs() as session:
            await record_audit(
                session,
                actor_type=ActorType.worker,
                actor_id="job",
                action=AuditAction.key_unwrap,
            )

            def refuse():
                raise RuntimeError("database is gone")

            monkeypatch.setattr(session.sync_session, "commit", refuse)
            raise ValueError("job failed")
    assert not session.in_transaction()


@pytest.mark.asyncio
async def test_a_job_logs_when_it_opened_the_key_not_when_it_failed(db_session):
    import asyncio
    from datetime import UTC, datetime

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.audit.log import record_audit
    from app.db import RestoreGuardedSession
    from app.models.audit import ActorType, AuditAction, AuditLog

    jobs = async_sessionmaker(db_session.bind, sync_session_class=RestoreGuardedSession)
    with pytest.raises(ValueError, match="job failed"):
        async with jobs() as session:
            await record_audit(
                session,
                actor_type=ActorType.worker,
                actor_id="job",
                action=AuditAction.key_unwrap,
            )
            opened_by = datetime.now(UTC).replace(tzinfo=None)
            await asyncio.sleep(1.1)  # SQLite's own default counts whole seconds
            raise ValueError("job failed")
    async with jobs() as session:
        saved = (await session.execute(select(AuditLog.created_at))).scalar_one()
    assert saved.replace(tzinfo=None) <= opened_by


@pytest.mark.asyncio
async def test_a_cancelled_log_save_still_closes_the_job_session(db_session, monkeypatch):
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.audit.log import record_audit
    from app.db import RestoreGuardedSession
    from app.models.audit import ActorType, AuditAction

    session = async_sessionmaker(db_session.bind, sync_session_class=RestoreGuardedSession)()
    await record_audit(
        session, actor_type=ActorType.worker, actor_id="job", action=AuditAction.key_unwrap
    )

    def cancelled():
        session.sync_session.flush()
        raise asyncio.CancelledError

    monkeypatch.setattr(session.sync_session, "commit", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await session.close()
    assert not session.in_transaction()


@pytest.mark.asyncio
async def test_what_a_job_read_stays_readable_after_its_key_log_is_saved(db_session):
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.audit.log import record_audit
    from app.db import RestoreGuardedSession
    from app.models.audit import ActorType, AuditAction, AuditLog

    jobs = async_sessionmaker(
        db_session.bind, sync_session_class=RestoreGuardedSession, expire_on_commit=False
    )

    async def write(session, action):
        return await record_audit(
            session, actor_type=ActorType.worker, actor_id="job", action=action
        )

    async with jobs() as session:
        await write(session, AuditAction.login)
        await session.commit()
    async with jobs() as session:
        read = (await session.execute(select(AuditLog))).scalar_one()
        await write(session, AuditAction.key_unwrap)
        await session.flush()
    assert read.action is AuditAction.login
    async with jobs() as session:
        saved = (await session.execute(select(AuditLog.action))).scalars().all()
    assert sorted(a.value for a in saved) == ["key_unwrap", "login"]


@pytest.mark.asyncio
@pytest.mark.parametrize("handler_rolls_back", [False, True])
async def test_a_refused_request_keeps_its_key_use_log(db_session, monkeypatch, handler_rolls_back):
    from fastapi import HTTPException
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    import app.db as appdb
    from app.audit.log import record_audit
    from app.models.audit import ActorType, AuditAction, AuditLog

    monkeypatch.setattr(appdb, "SessionLocal", async_sessionmaker(db_session.bind))

    async def write(session, action):
        await record_audit(session, actor_type=ActorType.user, actor_id="someone", action=action)

    with pytest.raises(HTTPException) as refused:
        async with appdb.request_session() as session:
            await write(session, AuditAction.key_unwrap)
            await write(session, AuditAction.key_unwrap)
            await write(session, AuditAction.document_create)
            await session.flush()
            if handler_rolls_back:
                await session.rollback()
                await write(session, AuditAction.key_unwrap)
            raise HTTPException(409, "refused")
    assert refused.value.detail == "refused"
    rows = (await db_session.scalars(select(AuditLog))).all()
    assert [(row.action, row.reason) for row in rows] == [
        (AuditAction.key_unwrap, f"{3 if handler_rolls_back else 2} key unwraps")
    ]


@pytest.mark.asyncio
async def test_a_stuck_cleanup_never_holds_the_request(db_session, monkeypatch, caplog):
    import asyncio

    from fastapi import HTTPException
    from sqlalchemy.ext.asyncio import async_sessionmaker

    import app.audit.log as audit_log
    import app.db as appdb

    async def stuck(session):
        await asyncio.Event().wait()

    monkeypatch.setattr(appdb, "SessionLocal", async_sessionmaker(db_session.bind))
    monkeypatch.setattr(appdb, "_CLEANUP_SECONDS", 0.05)
    monkeypatch.setattr(audit_log, "save_lost_key_unwraps", stuck)
    with pytest.raises(HTTPException, match="refused"):
        async with asyncio.timeout(30), appdb.request_session():
            raise HTTPException(409, "refused")
    assert "ran out of time" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled_by", ["task", "middleware"])
async def test_a_cancelled_request_keeps_its_key_use_log(db_session, monkeypatch, cancelled_by):
    import asyncio

    import anyio
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    import app.db as appdb
    from app.audit.log import record_audit
    from app.models.audit import ActorType, AuditAction, AuditLog

    monkeypatch.setattr(appdb, "SessionLocal", async_sessionmaker(db_session.bind))
    opened = asyncio.Event()

    async def request():
        async with appdb.request_session() as session:
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id="someone",
                action=AuditAction.key_unwrap,
            )
            await session.flush()
            opened.set()
            await asyncio.Event().wait()

    if cancelled_by == "task":
        task = asyncio.create_task(request())
        await opened.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        async with anyio.create_task_group() as group:
            group.start_soon(request)
            await opened.wait()
            group.cancel_scope.cancel()
    assert (await db_session.execute(select(AuditLog))).scalar_one().reason == "1 key unwrap"


@pytest.mark.asyncio
async def test_a_request_cancelled_after_its_commit_keeps_its_key_use_log(db_session, monkeypatch):
    import anyio
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    import app.db as appdb
    from app.audit.log import record_audit
    from app.models.audit import ActorType, AuditAction, AuditLog

    monkeypatch.setattr(appdb, "SessionLocal", async_sessionmaker(db_session.bind))

    async def request(scope):
        async with appdb.request_session() as session:
            savepoint = await session.begin_nested()
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id="someone",
                action=AuditAction.key_unwrap,
            )
            await session.flush()
            await savepoint.rollback()
            commit = session.commit

            async def commit_then_cancel():
                await commit()
                scope.cancel()

            monkeypatch.setattr(session, "commit", commit_then_cancel)

    async with anyio.create_task_group() as group:
        group.start_soon(request, group.cancel_scope)
    assert (await db_session.execute(select(AuditLog))).scalar_one().reason == "1 key unwrap"


@pytest.mark.asyncio
async def test_a_failed_write_in_a_savepoint_keeps_the_count_of_an_earlier_entry(db_session):
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    from app.audit.log import activate_key_unwrap_aggregation, record_audit
    from app.models.audit import ActorType, AuditAction, AuditLog

    activate_key_unwrap_aggregation(db_session)

    async def unwrap():
        await record_audit(
            db_session,
            actor_type=ActorType.user,
            actor_id="someone",
            action=AuditAction.key_unwrap,
        )
        await db_session.flush()

    await unwrap()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await unwrap()
            db_session.add(AuditLog(actor_type=ActorType.user, actor_id=None))
            await db_session.flush()
    await db_session.commit()
    row = (await db_session.execute(select(AuditLog))).scalar_one()
    await db_session.refresh(row)
    assert row.reason == "2 key unwraps"


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_a_savepoint_rollback_keeps_the_count_of_an_earlier_entry(db_session, outcome):
    from sqlalchemy import select

    from app.audit.log import (
        activate_key_unwrap_aggregation,
        record_audit,
        save_lost_key_unwraps,
    )
    from app.models.audit import ActorType, AuditAction, AuditLog

    activate_key_unwrap_aggregation(db_session)
    person = str(uuid.uuid4())

    async def unwrap(resource=None):
        await record_audit(
            db_session,
            actor_type=ActorType.user,
            actor_id="someone",
            action=AuditAction.key_unwrap,
            resource=resource,
        )
        await db_session.flush()

    await unwrap()
    outer = await db_session.begin_nested()
    await unwrap()
    inner = await db_session.begin_nested()
    await unwrap(person)
    await inner.rollback()
    await outer.rollback()
    await getattr(db_session, outcome)()
    await save_lost_key_unwraps(db_session)
    row = (await db_session.execute(select(AuditLog))).scalar_one()
    await db_session.refresh(row)
    assert row.reason == "3 key unwraps"
    if outcome == "commit":
        assert row.evidence_ids == [person]


@pytest.mark.asyncio
async def test_saving_the_key_use_log_never_replaces_the_answer(db_session, monkeypatch, caplog):
    from fastapi import HTTPException
    from sqlalchemy.ext.asyncio import async_sessionmaker

    import app.audit.log as audit_log
    import app.db as appdb

    async def broken(session):
        raise RuntimeError("PRIVATE_DETAIL_SENTINEL")

    monkeypatch.setattr(appdb, "SessionLocal", async_sessionmaker(db_session.bind))
    monkeypatch.setattr(audit_log, "save_lost_key_unwraps", broken)
    with pytest.raises(HTTPException, match="refused"):
        async with appdb.request_session():
            raise HTTPException(409, "refused")
    assert "could not save the key_unwrap log of a request (RuntimeError)" in caplog.text
    assert "PRIVATE_DETAIL_SENTINEL" not in caplog.text


@pytest.mark.asyncio
async def test_saving_the_key_use_log_starts_no_transaction_when_nothing_was_lost(db_session):
    from app.audit.log import (
        activate_key_unwrap_aggregation,
        record_audit,
        save_lost_key_unwraps,
    )
    from app.models.audit import ActorType, AuditAction

    activate_key_unwrap_aggregation(db_session)
    await record_audit(
        db_session, actor_type=ActorType.user, actor_id="someone", action=AuditAction.key_unwrap
    )
    await db_session.commit()
    await save_lost_key_unwraps(db_session)
    assert not db_session.in_transaction()


@pytest.mark.asyncio
async def test_typed_unwrap_counts_survive_aggregation_and_overflow_is_atomic(db_session):
    from sqlalchemy import select

    from app.audit.log import AuditDetails, activate_key_unwrap_aggregation, record_audit
    from app.models.audit import ActorType, AuditLog

    activate_key_unwrap_aggregation(db_session)

    async def write(count):
        await record_audit(
            db_session,
            actor_type=ActorType.worker,
            actor_id="worker",
            action=AuditAction.key_unwrap,
            details=AuditDetails(count=count),
        )

    await write(3)
    await write(2)
    await db_session.flush()
    row = (await db_session.execute(select(AuditLog))).scalar_one()
    assert row.reason == "5 key unwraps"
    with pytest.raises(ValueError, match="^Invalid audit details.$"):
        await write(2**63 - 1)
    assert row.reason == "5 key unwraps"


@pytest.mark.asyncio
@pytest.mark.parametrize("work", ["archive", "search index", "move-out copy"])
@pytest.mark.parametrize("ends_by", ["failing", "being cancelled"])
async def test_work_in_a_session_of_its_own_keeps_its_key_use_log(
    client, monkeypatch, work, ends_by
):
    import asyncio

    from sqlalchemy import select

    from app import db
    from app.export import portable
    from app.models.audit import AuditAction, AuditLog
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.services import moveout, search_index
    from app.services.feature_flags import PolicyActor
    from tests.test_journal_visibility import _ctx

    _, unit, member = await _ctx(client, "own-session-key-log@example.com")
    family_id, principal = uuid.UUID(unit), Principal.worker("own-session")
    opened = asyncio.Event()

    async def open_then_end(session, *_args, **_kwargs):
        async with open_family_cipher(
            session,
            family_id,
            principal,
            reason="own session",
            for_write=work != "search index",
        ):
            pass
        await session.flush()
        opened.set()
        if ends_by == "failing":
            raise RuntimeError("the work failed")
        await asyncio.Event().wait()

    async def run():
        async with db.SessionLocal() as session:
            if work == "archive":
                monkeypatch.setattr(portable, "_collect", open_then_end)
                await portable.build_portable_archive(
                    session,
                    family_id,
                    principal,
                    export_actor=PolicyActor(None, export_mode="operator"),
                )
            elif work == "search index":
                monkeypatch.setattr(search_index, "_build", open_then_end)
                await search_index.get_family_index(session, family_id, principal)
            else:
                monkeypatch.setattr(moveout, "fold_pending_batches_for_read", open_then_end)
                async with moveout.prepare_move_out(
                    session,
                    family_id=family_id,
                    member_id=uuid.UUID(member),
                    principal=principal,
                    lock_families=None,
                ):
                    pass

    async def key_uses() -> list[str]:
        async with db.SessionLocal() as session:
            rows = await session.scalars(
                select(AuditLog.reason).where(
                    AuditLog.family_id == family_id,
                    AuditLog.action == AuditAction.key_unwrap,
                    AuditLog.actor_id == principal.actor_id,
                )
            )
            return list(rows)

    assert await key_uses() == []
    task = asyncio.create_task(run())
    reached = asyncio.create_task(opened.wait())
    await asyncio.wait({task, reached}, return_when=asyncio.FIRST_COMPLETED)
    if not opened.is_set():
        await task
    if ends_by == "being cancelled":
        task.cancel()
    with pytest.raises(RuntimeError if ends_by == "failing" else asyncio.CancelledError):
        await task
    assert await key_uses() == ["1 key unwrap"]
