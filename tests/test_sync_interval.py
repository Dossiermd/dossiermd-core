"""Per-provider background sync interval.

Polar's AccessLink limits grow by 100 requests per registered user per day, but a Polar sync
costs about 6 requests, so a 15-minute sweep would spend ~576 per user per day and a
deployment would hit the app-wide limit at about 10 users. Polar is now swept every 2 hours
(~72 per user per day); every other provider keeps 15 minutes. The sweep stamps
`Integration.last_attempt_at` when it dispatches a row, so a failing sync waits too.
"""

from __future__ import annotations

import datetime
import uuid
from unittest.mock import AsyncMock

import pytest

from app.models.integration import Integration
from app.services.integration_registry import INTEGRATIONS, get_integration, sync_interval
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.test_integrations_api import _ctx
from tests.test_oauth_sync import _creator_user_id


@pytest.fixture(autouse=True)
def configured_providers(monkeypatch):
    from app.worker import main as worker

    monkeypatch.setattr(worker, "provider_enabled", lambda provider: True)


@pytest.fixture
async def polar_enabled(client):
    from sqlalchemy import select

    import app.db as app_db
    from app.models.feature_flag import FeatureFlag

    async with app_db.SessionLocal() as session:
        flag = await session.scalar(
            select(FeatureFlag).where(FeatureFlag.key == "integration_polar")
        )
        if flag is None:
            flag = FeatureFlag(key="integration_polar")
            session.add(flag)
        flag.default_enabled, flag.rules = True, {}
        await session.commit()


def test_polar_syncs_every_two_hours_and_everything_else_every_fifteen_minutes():
    assert sync_interval("polar") == datetime.timedelta(hours=2)
    for defn in INTEGRATIONS:
        if defn.key != "polar":
            assert sync_interval(defn.key) == datetime.timedelta(minutes=15), defn.key
    assert sync_interval("not-a-provider") == datetime.timedelta(minutes=15)
    polar = get_integration("polar")
    assert polar is not None and polar.sync_interval_minutes == 120


def _ago(minutes: float) -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=minutes)


@pytest.mark.parametrize(
    "provider,last_attempt_minutes_ago,dispatched",
    [
        ("polar", None, True),  # never swept
        ("polar", 30, False),
        ("polar", 100, False),
        (
            "polar",
            118,
            True,
        ),  # a sweep a few minutes early still counts: the cron is quarter-hourly
        ("polar", 200, True),
        ("withings", None, True),
        ("withings", 14, True),
        ("withings", 5, False),
    ],
)
async def test_the_sweep_waits_for_each_providers_interval(
    client, monkeypatch, provider, last_attempt_minutes_ago, dispatched
):
    import app.db as app_db
    from app.worker import main as worker

    _, unit, member = await _ctx(client, f"interval-{uuid.uuid4()}@example.com")
    stamp = None if last_attempt_minutes_ago is None else _ago(last_attempt_minutes_ago)
    async with app_db.SessionLocal() as session:
        row = Integration(
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            provider=provider,
            status="active",
            last_attempt_at=stamp,
            credentials_ciphertext=b"interval-test-fixture",
        )
        session.add(row)
        await session.commit()
        row_id = row.id
    monkeypatch.setattr(worker, "SessionLocal", app_db.SessionLocal)
    redis = AsyncMock()
    before = datetime.datetime.now(datetime.UTC)

    assert await worker.integrations_sync({"redis": redis}) == (1 if dispatched else 0)

    async with app_db.SessionLocal() as session:
        stored = await session.get(Integration, row_id)
        assert stored is not None
        last = stored.last_attempt_at
    if dispatched:
        # Stamped at dispatch, so a sync that then fails still waits a full interval.
        assert last is not None
        assert last.replace(tzinfo=datetime.UTC) >= before - datetime.timedelta(seconds=1)
    else:
        redis.enqueue_job.assert_not_awaited()
        assert last is not None
        assert abs((last.replace(tzinfo=datetime.UTC) - stamp).total_seconds()) < 1


async def test_a_manual_sync_is_never_held_back(client, monkeypatch, polar_enabled):
    from sqlalchemy import event, select

    import app.db as app_db
    from app.security.principal import Principal
    from app.services import oauth_health as oh

    token, unit, member = await _ctx(client, "interval-manual@example.com")
    async with app_db.SessionLocal() as session:
        row = Integration(
            id=uuid.uuid4(),
            connected_by_user_id=await _creator_user_id(unit, session=session),
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            provider="polar",
            status="active",
            last_attempt_at=_ago(1),
            credentials_ciphertext=b"interval-test-fixture",
        )
        session.add(row)
        await oh.store_bundle(
            session,
            row,
            {"access_token": "AT", "x_user_id": 1, "polar_registered_user_id": 1},
            Principal.worker("sync-interval-fixture"),
        )
        await session.commit()
        row_id = row.id
        engine = session.bind.sync_engine
    writes = []

    def record_write(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE integrations"):
            writes.append(statement)

    async def pull(*args, **kwargs):
        # The real credentials read has committed before vendor work.
        async with app_db.SessionLocal() as observer:
            await observer.scalar(select(Integration.id).where(Integration.id == row_id))
        assert writes == []
        return oh.FetchResult([], [])

    fetch = AsyncMock(side_effect=pull)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    event.listen(engine, "before_cursor_execute", record_write)
    try:
        response = await client.post(
            f"/families/{unit}/integrations/{row_id}/sync",
            headers={"Authorization": f"Bearer {token}"},
        )
    finally:
        event.remove(engine, "before_cursor_execute", record_write)
    assert response.status_code == 200, response.text
    assert fetch.await_count == 1
    async with app_db.SessionLocal() as session:
        assert (await session.get(Integration, row_id)).last_attempt_at.replace(
            tzinfo=datetime.UTC
        ) > _ago(0.5)
    from app.worker import main as worker

    monkeypatch.setattr(worker, "SessionLocal", app_db.SessionLocal)
    redis = AsyncMock()
    assert await worker.integrations_sync({"redis": redis}) == 0
    redis.enqueue_job.assert_not_awaited()


async def test_connect_stamps_attempt_and_the_next_sweep_waits(client, monkeypatch, polar_enabled):
    import app.db as app_db
    from app.api import integrations as api
    from app.services import oauth_health as oh
    from app.worker import main as worker

    token, unit, member = await _ctx(client, "interval-connect@example.com")
    monkeypatch.setattr(oh, "is_enabled", lambda provider: True)
    monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))
    monkeypatch.setattr(
        oh,
        "exchange_code",
        AsyncMock(
            return_value={"access_token": "AT", "x_user_id": 1, "polar_registered_user_id": 1}
        ),
    )
    monkeypatch.setattr(oh, "fetch_readings", AsyncMock(return_value=oh.FetchResult([], [])))
    state = oh.sign_state("polar", uuid.UUID(unit), uuid.UUID(member))
    response = await client.post(
        f"/families/{unit}/integrations/oauth/polar/complete",
        headers={"Authorization": f"Bearer {token}"},
        json={"code": "code", "state": state, "member_id": member},
    )
    assert response.status_code == 201, response.text
    async with app_db.SessionLocal() as session:
        row = await session.get(Integration, uuid.UUID(response.json()["id"]))
        assert row.last_attempt_at is not None
    monkeypatch.setattr(worker, "SessionLocal", app_db.SessionLocal)
    assert await worker.integrations_sync({"redis": AsyncMock()}) == 0


async def test_libreview_connect_stamps_attempt(client, monkeypatch):
    import app.db as app_db
    from app.api import integrations as api
    from app.config import get_settings
    from app.services import libreview

    token, unit, member = await _ctx(client, "interval-libre@example.com")
    monkeypatch.setattr(get_settings(), "libreview_enabled", True)
    monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))
    monkeypatch.setattr(libreview, "fetch_glucose", AsyncMock(return_value=([], "eu", "pat-1")))
    response = await client.post(
        f"/families/{unit}/integrations/libreview",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "email": "fixture@example.com",
            "password": "fixture",
            "member_id": member,
            "region": "eu",
        },
    )
    assert response.status_code == 201, response.text
    async with app_db.SessionLocal() as session:
        assert (
            await session.get(Integration, uuid.UUID(response.json()["id"]))
        ).last_attempt_at is not None


async def test_inline_failure_does_not_abort_the_sweep(client, monkeypatch, caplog):
    """A failing inline sync waits its interval and later rows still run."""
    import app.db as app_db
    from app.worker import main as worker

    _, unit, member = await _ctx(client, "interval-interrupted@example.com")
    async with app_db.SessionLocal() as session:
        rows = [
            Integration(
                connected_by_user_id=await _creator_user_id(uuid.UUID(unit), session=session),
                family_id=uuid.UUID(unit),
                member_id=uuid.UUID(member),
                provider="polar",
                status="active",
                credentials_ciphertext=b"interval-test-fixture",
            )
            for _ in range(2)
        ]
        session.add_all(rows)
        await session.commit()
        ids = [row.id for row in rows]
    monkeypatch.setattr(worker, "SessionLocal", app_db.SessionLocal)
    calls: list[str] = []

    async def boom(ctx, integration_id):
        calls.append(integration_id)
        if len(calls) == 1:
            raise RuntimeError("secret fixture must not be logged")
        return 0

    monkeypatch.setattr(worker, "sync_one_integration", boom)
    assert await worker.integrations_sync({}) == 2  # no redis: syncs inline

    async with app_db.SessionLocal() as session:
        stamped = {
            row_id: (await session.get(Integration, row_id)).last_attempt_at for row_id in ids
        }
    assert set(calls) == {str(iid) for iid in ids}
    assert all(stamped.values())
    assert "RuntimeError" in caplog.text
    assert "secret fixture" not in caplog.text


async def test_sweep_commits_bounded_stamps_before_dispatch(client, monkeypatch):
    from sqlalchemy import event

    import app.db as app_db
    from app.worker import main as worker

    _, unit, member = await _ctx(client, "interval-chunks@example.com")
    async with app_db.SessionLocal() as session:
        rows = [
            Integration(
                family_id=uuid.UUID(unit),
                member_id=uuid.UUID(member),
                provider="polar",
                status="active",
                credentials_ciphertext=b"fixture",
            )
            for _ in range(5)
        ]
        session.add_all(rows)
        await session.commit()
        ids = {str(row.id) for row in rows}
        engine = session.bind.sync_engine
    monkeypatch.setattr(worker, "SessionLocal", app_db.SessionLocal)
    monkeypatch.setattr(worker, "_SYNC_STAMP_CHUNK_SIZE", 2, raising=False)
    updates = []

    def inspect_statement(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE integrations SET last_attempt_at"):
            updates.append(len(parameters) - 1)  # stamp + bounded ids

    async def enqueue(job, iid, **kwargs):
        async with app_db.SessionLocal() as session:
            assert (await session.get(Integration, uuid.UUID(iid))).last_attempt_at is not None

    event.listen(engine, "before_cursor_execute", inspect_statement)
    redis = AsyncMock()
    redis.enqueue_job.side_effect = enqueue
    try:
        assert await worker.integrations_sync({"redis": redis}) == 5
    finally:
        event.remove(engine, "before_cursor_execute", inspect_statement)
    assert {call.args[1] for call in redis.enqueue_job.await_args_list} == ids
    assert sorted(updates) == [1, 2, 2]


async def test_sweep_skips_unconfigured_and_switched_off_but_retires_fitbit(client, monkeypatch):
    import app.db as app_db
    from app.worker import main as worker

    _, unit, member = await _ctx(client, "interval-filter@example.com")
    async with app_db.SessionLocal() as session:
        rows = [
            Integration(
                family_id=uuid.UUID(unit),
                member_id=uuid.UUID(member),
                provider=provider,
                status="active",
                credentials_ciphertext=b"fixture",
            )
            for provider in ("strava", "polar", "fitbit")
        ]
        session.add_all(rows)
        await session.commit()
        ids = {row.provider: row.id for row in rows}
    monkeypatch.setattr(worker, "SessionLocal", app_db.SessionLocal)
    monkeypatch.setattr(worker, "provider_enabled", lambda provider: provider == "strava")
    monkeypatch.setattr(worker, "fitbit_connect_retired", lambda: True)
    redis = AsyncMock()
    assert await worker.integrations_sync({"redis": redis}) == 1
    assert redis.enqueue_job.await_args.args[1] == str(ids["fitbit"])
    async with app_db.SessionLocal() as session:
        for provider, iid in ids.items():
            assert ((await session.get(Integration, iid)).last_attempt_at is not None) == (
                provider == "fitbit"
            )


@pytest.mark.pg
async def test_sweep_skips_a_locked_row(pg_client, monkeypatch):
    import asyncio

    from sqlalchemy import select

    import app.db as app_db
    from app.worker import main as worker

    _, unit, member = await _ctx(pg_client, f"interval-lock-{uuid.uuid4()}@example.com")
    async with app_db.SessionLocal() as session:
        row = Integration(
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            provider="polar",
            status="active",
            credentials_ciphertext=b"fixture",
        )
        session.add(row)
        await session.commit()
        iid = row.id
    monkeypatch.setattr(worker, "SessionLocal", app_db.SessionLocal)
    redis = AsyncMock()
    async with app_db.SessionLocal() as locked:
        await locked.scalar(select(Integration).where(Integration.id == iid).with_for_update())
        await asyncio.wait_for(worker.integrations_sync({"redis": redis}), timeout=5)
        assert str(iid) not in {call.args[1] for call in redis.enqueue_job.await_args_list}
        assert (await locked.get(Integration, iid)).last_attempt_at is None
