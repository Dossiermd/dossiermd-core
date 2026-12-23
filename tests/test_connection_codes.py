"""Connection discovery parser, authority, lifecycle and closed admission regressions."""

import json
from pathlib import Path

import pytest

from app.services.connection_codes import connection_code_hash, parse_connection_code

FIXTURE = json.loads((Path(__file__).parent / "fixtures/connection_codes_v1.json").read_text())


@pytest.mark.parametrize("vector", FIXTURE["vectors"], ids=lambda v: v["name"])
def test_parser_vectors(vector):
    assert parse_connection_code(vector["input"]) == vector["expected"]


def test_hash_vector():
    assert connection_code_hash(FIXTURE["canonical"]) == FIXTURE["hash"]


def test_connection_code_is_transient_authority():
    from app.backup.archive import BACKUP_EXCLUDED_TABLES, BACKUP_TABLES
    from app.export.portable import _DATA_KEYS, ARCHIVE_EXCLUDED_TABLES, ARCHIVE_TABLES
    from app.models.connection_code import ConnectionCode
    from app.services.erasure.sweep import capability_tables, erase_tables

    assert "connection_codes" in BACKUP_EXCLUDED_TABLES
    assert "connection_codes" in ARCHIVE_EXCLUDED_TABLES
    assert "connection_codes" not in {m.__tablename__ for m, _, _ in BACKUP_TABLES}
    assert "connection_codes" not in ARCHIVE_TABLES
    assert "connection_codes" not in _DATA_KEYS
    assert "connection_codes" in {t.name for t in capability_tables()}
    assert "connection_codes" in {t.name for t in erase_tables()}
    assert set(ConnectionCode.__table__.columns.keys()) == {
        "id",
        "family_id",
        "token_hash",
        "created_by_user_id",
        "created_at",
        "expires_at",
        "revoked_at",
    }


async def test_race_counts_survive_observer_rollback(codes):
    from uuid import UUID

    from app import db
    from tests.connection_code_support import CodePair
    from tests.pg_races import PgRaceHarness
    from tests.test_connection_codes_pg import counts

    issued = await codes.mint()
    assert (await codes.request(issued["code"])).status_code == 201
    pair = CodePair(UUID(codes.source_id), UUID(codes.target_id), None, None, issued["code"])
    rows, notifications = await counts(PgRaceHarness(db.SessionLocal.kw["bind"]), pair)
    assert len(rows) == 1
    assert rows[0].status.value == "pending"
    assert notifications == 1


@pytest.mark.parametrize("target_first", [True, False])
async def test_code_request_locks_both_families_in_order(codes, target_first):
    if (codes.target_id < codes.source_id) != target_first:
        codes.source_id, codes.target_id = codes.target_id, codes.source_id
        codes.source_headers, codes.target_headers = codes.target_headers, codes.source_headers
    issued = await codes.mint()
    response = await codes.request(issued["code"])
    assert response.status_code == 201, response.text
    assert response.json()["other_family_id"] == codes.target_id
    incoming = await codes.client.get(
        f"/units/{codes.target_id}/connections", headers=codes.target_headers
    )
    assert incoming.status_code == 200
    assert [row["id"] for row in incoming.json()] == [response.json()["id"]]


async def test_code_request_rechecks_admin_after_lock(codes, monkeypatch):
    from uuid import UUID

    from sqlalchemy import update

    from app.api import connections
    from app.models.family import Membership, Role

    issued = await codes.mint()
    lock = connections.lock_connection_families

    async def demote_before_lock(session, family_ids):
        await session.execute(
            update(Membership)
            .where(Membership.family_id == UUID(codes.source_id))
            .values(role=Role.viewer)
        )
        await lock(session, family_ids)

    monkeypatch.setattr(connections, "lock_connection_families", demote_before_lock)
    response = await codes.request(issued["code"])
    assert response.status_code == 404, response.text


async def test_get_is_metadata_only_and_never_mints(codes):
    before = await codes.status()
    assert before.status_code == 200
    assert before.json() == {"exists": False, "expires_at": None, "revoked_at": None}
    issued = await codes.mint()
    assert set(issued) == {"code", "expires_at"}
    after = await codes.status()
    assert set(after.json()) == {"exists", "expires_at", "revoked_at"}
    assert after.json()["exists"] is True
    assert issued["code"] not in after.text
    assert "no-store" in after.headers["cache-control"]


async def test_stop_absent_is_idempotent_and_does_not_create(codes):
    assert (await codes.stop()).status_code == 204
    assert (await codes.stop()).status_code == 204
    assert (await codes.status()).json()["exists"] is False


async def test_mint_lifetime_rotation_and_hash_only_storage(codes):
    import datetime as dt
    from uuid import UUID

    from sqlalchemy import select

    import app.db as db
    from app.deps import CurrentUser
    from app.models.connection_code import ConnectionCode
    from app.models.family import Membership
    from app.models.user import User
    from app.security.principal import Principal
    from app.services.connection_codes import mint_connection_code, revoke_connection_code

    now = dt.datetime(2026, 10, 18, 12, tzinfo=dt.UTC)
    async with db.SessionLocal() as session:
        user_id = await session.scalar(
            select(Membership.user_id).where(Membership.family_id == UUID(codes.target_id))
        )
        current = CurrentUser(await session.get(User, user_id), Principal.user(str(user_id)))
        first = await mint_connection_code(
            session, family_id=UUID(codes.target_id), current=current, now=now
        )
        assert first.expires_at == dt.datetime(2026, 11, 17, 12, tzinfo=dt.UTC)
        row = await session.scalar(select(ConnectionCode))
        row_id = row.id
        assert row.token_hash == connection_code_hash(first.code)
        await revoke_connection_code(
            session, family_id=UUID(codes.target_id), current=current, now=now
        )
        second = await mint_connection_code(
            session,
            family_id=UUID(codes.target_id),
            current=current,
            now=now + dt.timedelta(hours=1),
        )
        assert second.code != first.code
        assert row.id == row_id
        assert row.revoked_at is None
        assert row.token_hash == connection_code_hash(second.code)
        assert row.created_by_user_id == user_id
        await session.commit()


@pytest.mark.parametrize("method", ["get", "post", "delete"])
@pytest.mark.parametrize("role", ["owner", "admin", "member", "viewer", "outsider"])
async def test_code_roles_use_explicit_path(codes, method, role, memory_auth_policy):
    from uuid import UUID

    from sqlalchemy import select

    import app.db as db
    from app.models.family import Membership, Role

    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(Membership.family_id == UUID(codes.target_id))
        )
        if role == "outsider":
            await session.delete(membership)
        else:
            membership.role = Role(role)
        await session.commit()
    response = await getattr(codes.client, method)(
        f"/units/{codes.target_id}/connection-code", headers=codes.target_headers
    )
    assert response.status_code == (
        {"get": 200, "post": 201, "delete": 204}[method] if role in ("owner", "admin") else 404
    )
    if role not in ("owner", "admin"):
        assert not any(k.startswith("auth:v1:connection:") for k in memory_auth_policy.counters)
    mismatch = await getattr(codes.client, method)(
        f"/units/{codes.target_id}/connection-code", headers=codes.source_headers
    )
    assert mismatch.status_code == 404
    assert mismatch.json() == {"detail": "connection not found"}
    assert "no-store" in mismatch.headers["cache-control"]


async def test_mint_budget_and_stop_are_independent(codes):
    for _ in range(5):
        await codes.mint()
    denied = await codes.client.post(
        f"/units/{codes.target_id}/connection-code", headers=codes.target_headers
    )
    assert denied.status_code == 429
    assert int(denied.headers["retry-after"]) > 0
    assert (await codes.stop()).status_code == 204


async def test_invalid_code_never_reaches_self_or_duplicate(codes):
    issued = await codes.mint()
    baseline = await codes.request("bad")
    assert baseline.status_code == 404
    assert baseline.json() == {
        "detail": {"code": "connection_code_invalid", "message": FIXTURE["copy"]["invalid"]}
    }
    made = await codes.request(issued["code"])
    assert made.status_code == 201
    assert (await codes.request(issued["code"])).status_code == 409
    assert (await codes.request(codes.target_id)).json() == baseline.json()
    assert (await codes.request(issued["code"] + "\n")).json() == baseline.json()
    assert (await codes.stop()).status_code == 204
    assert (await codes.request(issued["code"])).json() == baseline.json()
    assert "no-store" in baseline.headers["cache-control"]


async def test_rotation_and_revoke_preserve_accepted_connections(codes):
    first = await codes.mint()
    created = await codes.request(first["code"])
    assert created.status_code == 201
    connection_id = created.json()["id"]
    accepted = await codes.client.post(
        f"/connections/{connection_id}/accept", headers=codes.target_headers
    )
    assert accepted.status_code == 200
    replacement = await codes.mint()
    assert replacement["code"] != first["code"]
    assert (await codes.request(first["code"])).status_code == 404
    assert (await codes.stop()).status_code == 204
    response = await codes.client.get(
        f"/units/{codes.source_id}/connections", headers=codes.source_headers
    )
    assert [(row["id"], row["status"]) for row in response.json()] == [(connection_id, "accepted")]


async def test_mixed_selector_refuses_before_uuid_validation(codes):
    issued = await codes.mint()
    for legacy in (None, "malformed", codes.target_id):
        response = await codes.request(issued["code"], target_family_id=legacy)
        assert response.status_code == 410
        assert response.json() == {
            "detail": {"code": "connection_code_required", "message": FIXTURE["copy"]["upgrade"]}
        }
        assert issued["code"] not in response.text


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"connection_code": 42},
        {"connection_code": None},
        {"connection_code": {"secret": "CODE_SENTINEL"}},
    ],
)
async def test_validation_redacts_code(codes, body):
    response = await codes.client.post(
        f"/units/{codes.source_id}/connections", json=body, headers=codes.source_headers
    )
    assert response.status_code == 422
    assert "CODE_SENTINEL" not in response.text
    assert "no-store" in response.headers["cache-control"]


@pytest.mark.foundation_redis
async def test_connection_code_target_binding(real_codes, monkeypatch):
    from dataclasses import replace
    from uuid import UUID

    from app.api import connections as routes
    from tests.connection_code_support import mint_for
    from tests.test_connections import _auth, _register, _unit_id

    codes = real_codes
    third = await _register(codes.client, "code-unrelated@example.com")
    third_headers = _auth(third["access_token"])
    third_id = await _unit_id(codes.client, third["access_token"])
    await mint_for(codes.client, third_id, third_headers)
    issued = await codes.mint()
    refused = await codes.client.post(
        f"/units/{third_id}/connections",
        json={"connection_code": issued["code"]},
        headers=codes.source_headers,
    )
    assert refused.status_code == 404
    assert refused.json() == {"detail": "connection not found"}
    created = await codes.request(issued["code"])
    assert created.status_code == 201
    assert created.json()["other_family_id"] == codes.target_id
    assert created.json()["status"] == "pending"
    incoming = await codes.client.get(
        f"/units/{codes.target_id}/connections", headers=codes.target_headers
    )
    assert [row["id"] for row in incoming.json()] == [created.json()["id"]]
    uuid_only = await codes.request(codes.target_id)
    assert uuid_only.status_code == 404
    real_resolve = routes.resolve_connection_code

    async def substitute_candidate(*args, **kwargs):
        candidate = await real_resolve(*args, **kwargs)
        return replace(candidate, family_id=UUID(third_id))

    monkeypatch.setattr(routes, "resolve_connection_code", substitute_candidate)
    mismatched = await codes.request(issued["code"])
    assert mismatched.status_code == 404
    assert mismatched.json() == uuid_only.json()
    assert (
        await codes.client.get(f"/units/{third_id}/connections", headers=third_headers)
    ).json() == []
    notifications = await codes.client.get(
        f"/families/{third_id}/notifications", headers=third_headers
    )
    assert not any(row["kind"] == "connection_request" for row in notifications.json())


@pytest.mark.foundation_redis
async def test_real_redis_connection_route_enforcement(real_codes, real_auth_redis, monkeypatch):
    """Actual HTTP decisions for every reviewed discovery operation and budget."""
    import asyncio
    import time
    from uuid import UUID

    from sqlalchemy import func, select

    import app.db as db
    from app.api import connections as routes
    from app.deps import get_redis
    from app.main import app
    from app.models.connection import UnitConnection
    from app.models.connection_code import ConnectionCode
    from app.models.family import Membership
    from app.models.schedule import Notification
    from app.services import ratelimit as limits

    codes = real_codes
    redis = real_auth_redis
    async with db.SessionLocal() as session:
        source_user = await session.scalar(
            select(Membership.user_id).where(Membership.family_id == UUID(codes.source_id))
        )
        target_user = await session.scalar(
            select(Membership.user_id).where(Membership.family_id == UUID(codes.target_id))
        )

    def key(id, value):
        return "auth:v1:connection:" + limits.auth_key(id, str(value))

    # Metadata/revoke have independent windows; no denied request renews the TTL.
    for method, id in [
        ("get", "connections.code.read.user"),
        ("delete", "connections.code.revoke.user"),
    ]:
        for _ in range(120):
            response = await getattr(codes.client, method)(
                f"/units/{codes.target_id}/connection-code", headers=codes.target_headers
            )
            assert response.status_code in (200, 204)
        before = await redis.pttl(key(id, target_user))
        response = await getattr(codes.client, method)(
            f"/units/{codes.target_id}/connection-code", headers=codes.target_headers
        )
        assert response.status_code == 429
        assert 0 < await redis.pttl(key(id, target_user)) <= before
        await redis.pexpire(key(id, target_user), 1)
        # Expire the owned test key deterministically, without a window-length sleep.
        await redis.delete(key(id, target_user))
        assert (
            await getattr(codes.client, method)(
                f"/units/{codes.target_id}/connection-code", headers=codes.target_headers
            )
        ).status_code in (200, 204)

    for _ in range(5):
        issued = await codes.mint()
    mint_keys = [
        key("connections.code.mint.user", target_user),
        key("connections.code.mint.family", codes.target_id),
    ]
    before_counts = await redis.mget(mint_keys)
    denied = await codes.client.post(
        f"/units/{codes.target_id}/connection-code", headers=codes.target_headers
    )
    assert denied.status_code == 429
    assert await redis.mget(mint_keys) == before_counts
    assert (await codes.stop()).status_code == 204
    # A's legacy branch must execute all three request budgets too.
    legacy = await codes.client.post(
        f"/units/{codes.source_id}/connections",
        json={"target_family_id": codes.target_id},
        headers=codes.source_headers,
    )
    assert legacy.status_code == 201
    assert int(await redis.get(key("connections.resolve.user", source_user))) == 1
    assert int(await redis.get(key("connections.resolve.source", codes.source_id))) == 1
    assert int(await redis.get(key("connections.notify.target", codes.target_id))) == 1
    # Invalid guesses consume only source/user budgets, never a guessed-token bucket.
    await redis.delete(key("connections.resolve.user", source_user))
    for _ in range(10):
        assert (await codes.request("invalid")).status_code == 404
    real_resolve = routes.resolve_connection_code

    async def must_not_resolve(*args, **kwargs):
        raise AssertionError("denied request reached candidate SQL")

    monkeypatch.setattr(routes, "resolve_connection_code", must_not_resolve)
    assert (await codes.request(issued["code"])).status_code == 429
    monkeypatch.setattr(routes, "resolve_connection_code", real_resolve)
    assert int(await redis.get(key("connections.notify.target", codes.target_id))) == 1

    # Exercise each mint dimension independently, with no partial charge on denial.
    from uuid import uuid4

    from app.models.family import Family, Role
    from tests.connection_code_support import seed_admin

    async with db.SessionLocal() as session:
        _, other_admin, other_headers = await seed_admin(session, family_id=UUID(codes.target_id))
        other_family = uuid4()
        session.add(Family(id=other_family, name="Other administered family"))
        await session.flush()
        session.add(Membership(family_id=other_family, user_id=target_user, role=Role.owner))
        await session.commit()
    family_denied = await codes.client.post(
        f"/units/{codes.target_id}/connection-code", headers=other_headers
    )
    assert family_denied.status_code == 429
    assert await redis.get(key("connections.code.mint.user", other_admin)) is None
    user_denied = await codes.client.post(
        f"/units/{other_family}/connection-code", headers=codes.target_headers
    )
    assert user_denied.status_code == 429
    assert await redis.get(key("connections.code.mint.family", other_family)) is None
    assert await redis.mget(mint_keys) == before_counts

    # A separate target gets 30 notifications from distinct real source users/families.
    async with db.SessionLocal() as session:
        capped_target, capped_user, capped_headers = await seed_admin(session)
        sources = [await seed_admin(session) for _ in range(31)]
        await session.commit()
    response = await codes.client.post(
        f"/units/{capped_target}/connection-code", headers=capped_headers
    )
    assert response.status_code == 201
    target_code = response.json()["code"]
    for index, (source, _, headers) in enumerate(sources):
        response = await codes.client.post(
            f"/units/{source}/connections", json={"connection_code": target_code}, headers=headers
        )
        assert response.status_code == (201 if index < 30 else 429)
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(UnitConnection)
                .where(UnitConnection.addressee_family_id == capped_target)
            )
            == 30
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(Notification)
                .where(
                    Notification.family_id == capped_target,
                    Notification.kind == "connection_request",
                )
            )
            == 30
        )
    before_target_ttl = await redis.pttl(key("connections.notify.target", capped_target))
    invalid = await codes.client.post(
        f"/units/{sources[-1][0]}/connections",
        json={"connection_code": "invalid"},
        headers=sources[-1][2],
    )
    assert invalid.status_code == 404
    assert (
        0 < await redis.pttl(key("connections.notify.target", capped_target)) <= before_target_ttl
    )

    # Distinct admins of one source share its 30/hour attempt budget, before SQL.
    async with db.SessionLocal() as session:
        shared_source, _, _ = await seed_admin(session)
        shared_admins = [await seed_admin(session, family_id=shared_source) for _ in range(4)]
        await session.commit()
    for index in range(30):
        response = await codes.client.post(
            f"/units/{shared_source}/connections",
            json={"connection_code": "invalid"},
            headers=shared_admins[index // 10][2],
        )
        assert response.status_code == 404
    monkeypatch.setattr(routes, "resolve_connection_code", must_not_resolve)
    response = await codes.client.post(
        f"/units/{shared_source}/connections",
        json={"connection_code": target_code},
        headers=shared_admins[3][2],
    )
    assert response.status_code == 429
    monkeypatch.setattr(routes, "resolve_connection_code", real_resolve)
    assert await redis.get(key("connections.resolve.user", shared_admins[3][1])) is None

    # Independent Redis connections share the same atomic two-dimension mint window.
    import os

    from redis.asyncio import Redis

    concurrent_user, concurrent_family = uuid4(), uuid4()

    async def admit(store):
        try:
            await limits.connection_admit(
                store, purpose="mint", user_id=concurrent_user, family_id=concurrent_family
            )
            return 201
        except HTTPException as error:
            assert error.status_code == 429
            return 429

    from fastapi import HTTPException

    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as second:
        results = await asyncio.gather(
            *(admit(redis if index % 2 else type(redis)(second)) for index in range(12))
        )
    assert results.count(201) == 5
    assert results.count(429) == 7
    assert int(await redis.get(key("connections.code.mint.user", concurrent_user))) == 5
    assert int(await redis.get(key("connections.code.mint.family", concurrent_family))) == 5

    # Closed outages leave the hash, pending connection and notifications intact.
    async with db.SessionLocal() as session:
        old_hash = await session.scalar(
            select(ConnectionCode.token_hash).where(
                ConnectionCode.family_id == UUID(codes.target_id)
            )
        )
        old_connections = await session.scalar(select(func.count()).select_from(UnitConnection))
        old_notifications = await session.scalar(select(func.count()).select_from(Notification))

    class Broken:
        async def eval(self, *args):
            raise ConnectionError("synthetic outage")

    class StoreException:
        async def eval(self, *args):
            raise RuntimeError("synthetic exception")

    class BlackHole:
        async def eval(self, *args):
            await asyncio.Event().wait()

    for store in (None, Broken(), StoreException(), BlackHole()):
        app.dependency_overrides[get_redis] = lambda store=store: store
        for method in ("get", "post", "delete"):
            started = time.monotonic()
            response = await getattr(codes.client, method)(
                f"/units/{codes.target_id}/connection-code", headers=codes.target_headers
            )
            assert response.status_code == 503
            assert response.headers["retry-after"] == "5"
            assert time.monotonic() - started < 2
        assert (await codes.request(issued["code"])).status_code == 503
    app.dependency_overrides[get_redis] = lambda: redis
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(ConnectionCode.token_hash).where(
                    ConnectionCode.family_id == UUID(codes.target_id)
                )
            )
            == old_hash
        )
        assert (
            await session.scalar(select(func.count()).select_from(UnitConnection))
            == old_connections
        )
        assert (
            await session.scalar(select(func.count()).select_from(Notification))
            == old_notifications
        )
    # Opaque purpose-HMAC key material; observations never carry raw identifiers/codes.
    assert codes.target_id not in "".join(mint_keys)
    assert str(target_user) not in "".join(mint_keys)
    assert issued["code"] not in "".join(mint_keys)


async def test_code_management_is_audited_without_authority(codes):
    from sqlalchemy import select

    import app.db as db
    from app.audit.log import AUDIT_FIXED_REASON, AUDIT_FORMAT_VERSION
    from app.models.audit import AuditAction, AuditLog
    from app.models.connection_code import ConnectionCode

    first = await codes.mint()
    await codes.stop()
    async with db.SessionLocal() as session:
        code_id = await session.scalar(select(ConnectionCode.id))
        rows = (
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.unit_update,
                    AuditLog.resource == str(code_id),
                )
            )
        ).all()
        assert len(rows) == 2
        assert all(
            row.reason == AUDIT_FIXED_REASON and row.format_version == AUDIT_FORMAT_VERSION
            for row in rows
        )
        text = json.dumps([{"resource": row.resource, "reason": row.reason} for row in rows])
        assert first["code"] not in text
        assert connection_code_hash(first["code"]) not in text


@pytest.mark.parametrize("state", ["expired", "boundary", "erasing", "revoked", "deleted"])
async def test_unavailable_targets_share_one_404(codes, state):
    import datetime as dt
    from uuid import UUID

    from fastapi import HTTPException
    from sqlalchemy import delete, func, select

    import app.db as db
    from app.models.connection import UnitConnection
    from app.models.connection_code import ConnectionCode
    from app.models.family import Family
    from app.models.schedule import Notification
    from app.services.connection_codes import resolve_connection_code

    issued = await codes.mint()
    baseline = await codes.request("malformed")
    now = dt.datetime.now(dt.UTC)
    async with db.SessionLocal() as session:
        row = await session.scalar(select(ConnectionCode))
        if state in ("expired", "boundary"):
            row.expires_at = now - dt.timedelta(seconds=1 if state == "expired" else 0)
        elif state == "revoked":
            row.revoked_at = now
        elif state == "erasing":
            family = await session.get(Family, UUID(codes.target_id))
            family.erasure_requested_at = now
        else:
            await session.execute(delete(Family).where(Family.id == UUID(codes.target_id)))
        await session.commit()
        with pytest.raises(HTTPException) as caught:
            await resolve_connection_code(session, raw=issued["code"], now=now)
        assert caught.value.status_code == 404
    response = await codes.request(issued["code"])
    assert response.status_code == 404
    assert response.json() == baseline.json()
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(UnitConnection)) == 0
        assert (
            await session.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.kind == "connection_request")
            )
            == 0
        )


async def test_code_only_requests_preserve_consent_and_reconnect(codes):
    from tests.connection_code_support import mint_for

    issued = await codes.mint()
    created = await codes.request(issued["code"])
    assert created.status_code == 201
    for path in ("members", "records"):
        denied = await codes.client.get(
            f"/families/{codes.target_id}/{path}", headers=codes.source_headers
        )
        assert denied.status_code == 403
    rejected = await codes.client.post(
        f"/connections/{created.json()['id']}/reject", headers=codes.target_headers
    )
    assert rejected.status_code == 200
    again = await codes.request(issued["code"])
    assert again.status_code == 201
    own_code = await mint_for(codes.client, codes.source_id, codes.source_headers)
    assert (await codes.request(own_code)).status_code == 400
    reverse = await codes.client.post(
        f"/units/{codes.target_id}/connections",
        json={"connection_code": own_code},
        headers=codes.target_headers,
    )
    assert reverse.status_code == 409


async def test_closed_connection_store_outages_do_not_mutate(codes, monkeypatch):
    import asyncio
    import time

    from sqlalchemy import select

    import app.db as db
    from app.models.connection_code import ConnectionCode
    from app.services import ratelimit as limits

    issued = await codes.mint()
    real_eval = limits._auth_eval
    # The production 1 s store deadline: four blackholed requests must finish inside 5 s.
    monkeypatch.setattr(limits, "_REDIS_TIMEOUT_S", 1)
    for kind in ("missing", "disconnect", "exception", "blackhole"):

        async def unavailable(redis, script, keys, args, kind=kind):
            if kind == "blackhole":
                await asyncio.Event().wait()
            if kind == "disconnect":
                raise ConnectionError("synthetic disconnect")
            # The actual adapter turns None/other exceptions into this shared refusal.
            raise limits.security_store_unavailable()

        monkeypatch.setattr(limits, "_auth_eval", unavailable)
        started = time.monotonic()
        for method in ("get", "post", "delete"):
            response = await getattr(codes.client, method)(
                f"/units/{codes.target_id}/connection-code", headers=codes.target_headers
            )
            assert response.status_code == 503
            assert response.headers["retry-after"] == "5"
            assert "no-store" in response.headers["cache-control"]
        assert (await codes.request(issued["code"])).status_code == 503
        assert time.monotonic() - started < 5
    monkeypatch.setattr(limits, "_auth_eval", real_eval)
    async with db.SessionLocal() as session:
        row = await session.scalar(select(ConnectionCode))
        assert row.token_hash == connection_code_hash(issued["code"])
        assert row.revoked_at is None


def test_error_copy_matches_shared_fixture():
    from app.services.connection_codes import INVALID_MESSAGE, UPGRADE_MESSAGE

    assert INVALID_MESSAGE == FIXTURE["copy"]["invalid"]
    assert UPGRADE_MESSAGE == FIXTURE["copy"]["upgrade"]


async def test_supplied_code_never_uses_relationship_ids_as_fallback(codes):
    issued = await codes.mint()
    created = await codes.request(issued["code"])
    assert created.status_code == 201
    response = await codes.request("invalid", other_family_id=created.json()["other_family_id"])
    assert response.status_code == 404
    # The SQL column bound is enforced before a driver could truncate or reject it.
    too_long = await codes.request(issued["code"], relationship_label="x" * 101)
    assert too_long.status_code == 422


async def test_expired_metadata_remains_present_without_extension(codes):
    import datetime as dt

    from sqlalchemy import select

    import app.db as db
    from app.models.connection_code import ConnectionCode

    before = dt.datetime(2020, 1, 1, tzinfo=dt.UTC)
    await codes.mint()
    async with db.SessionLocal() as session:
        row = await session.scalar(select(ConnectionCode))
        row.expires_at = before
        await session.commit()
    response = await codes.status()
    assert response.status_code == 200
    assert response.json()["exists"] is True
    assert dt.datetime.fromisoformat(response.json()["expires_at"].replace("Z", "+00:00")) == before
    assert (await codes.status()).json() == response.json()


async def test_mint_and_resolution_budgets_are_atomic_before_discovery(
    codes, memory_auth_policy, monkeypatch
):

    from app.api import connections as routes
    from app.services.ratelimit import auth_key

    original_resolve = routes.resolve_connection_code
    for _ in range(10):
        assert (await codes.request("invalid")).status_code == 404
    before = dict(memory_auth_policy.counters)

    async def must_not_query(*args, **kwargs):
        raise AssertionError("source-denied request reached discovery SQL")

    monkeypatch.setattr(routes, "resolve_connection_code", must_not_query)
    response = await codes.request(FIXTURE["canonical"])
    assert response.status_code == 429
    assert memory_auth_policy.counters == before
    assert not any(
        key == "auth:v1:connection:" + auth_key("connections.notify.target", codes.target_id)
        for key in before
    )
    memory_auth_policy.advance(60)
    monkeypatch.setattr(routes, "resolve_connection_code", original_resolve)
    # Source budget survives three expired minute windows and refuses attempt 31.
    for _window in range(2):
        for _ in range(10):
            assert (await codes.request("invalid")).status_code == 404
        memory_auth_policy.advance(60)
    monkeypatch.setattr(routes, "resolve_connection_code", must_not_query)
    assert (await codes.request(FIXTURE["canonical"])).status_code == 429


def test_connection_admission_requires_exact_dimensions():
    import asyncio
    from uuid import uuid4

    from app.services.ratelimit import connection_admit

    with pytest.raises(ValueError, match="family"):
        asyncio.run(connection_admit(None, purpose="mint", user_id=uuid4()))


async def test_connection_admission_review_records_actual_http_decisions(codes, monkeypatch):
    from scripts.route_policy import OperationKey
    from tests.route_policy_evidence import AdmissionEvidence, regression_node

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    node = "tests/test_connection_codes.py::test_real_redis_connection_route_enforcement"
    token = regression_node.set(node)
    try:
        issued = await codes.mint()
        assert (await codes.status()).status_code == 200
        assert (await codes.request(issued["code"])).status_code == 201
        assert (await codes.stop()).status_code == 204
    finally:
        regression_node.reset(token)
    assert not evidence.violations
    assert {
        (limiter, operation)
        for service, limiter, operation in evidence.observations[node]
        if service == "api" and limiter.startswith("connections.")
    } == {
        ("connections.code.read.user", OperationKey("GET", "/units/{family_id}/connection-code")),
        ("connections.code.mint.user", OperationKey("POST", "/units/{family_id}/connection-code")),
        (
            "connections.code.mint.family",
            OperationKey("POST", "/units/{family_id}/connection-code"),
        ),
        (
            "connections.code.revoke.user",
            OperationKey("DELETE", "/units/{family_id}/connection-code"),
        ),
        ("connections.resolve.user", OperationKey("POST", "/units/{family_id}/connections")),
        ("connections.resolve.source", OperationKey("POST", "/units/{family_id}/connections")),
        ("connections.notify.target", OperationKey("POST", "/units/{family_id}/connections")),
    }
