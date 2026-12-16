"""Device observation races on disposable PostgreSQL schemas."""

from __future__ import annotations

import datetime as dt
import os
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models.device import UserDevice
from app.models.user import User
from app.services.ratelimit import ClientIdentity
from app.services.security_alerts import resolve_device, touch_device_on_refresh

pytestmark = pytest.mark.pg
_STAMP = dt.datetime(2025, 1, 2, 3, 4, 5, tzinfo=dt.UTC)


@pytest_asyncio.fixture
async def device_pg_schema():
    url = os.environ.get("DM_TEST_DATABASE_URL", "")
    if "postgresql" not in url:
        pytest.skip("no Postgres (DM_TEST_DATABASE_URL) — device pg lane skipped")
    engine = create_async_engine(url)
    schema = "device_ip_" + uuid4().hex
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        yield engine, schema
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()


async def _use_schema(connection, schema):
    await connection.execute(text(f'SET search_path TO "{schema}"'))
    await connection.commit()


def _seed_devices(connection):
    connection.execute(text("CREATE TABLE users (id UUID PRIMARY KEY)"))
    UserDevice.__table__.create(connection, checkfirst=False)
    user_id, legacy_id, verified_id = uuid4(), uuid4(), uuid4()
    connection.execute(text("INSERT INTO users (id) VALUES (:id)"), {"id": user_id})
    for device_id, install in ((legacy_id, "legacy-device"), (verified_id, "verified-device")):
        connection.execute(
            text("""INSERT INTO user_devices
                (id, user_id, client_device_id, label, platform, created_at, updated_at,
                 last_seen_at, last_ip, revoked_at)
                VALUES (:id, :user_id, :install, 'Test', 'web', :stamp, :stamp,
                        :stamp, :ip, :stamp)"""),
            {
                "id": device_id,
                "user_id": user_id,
                "install": install,
                "stamp": _STAMP,
                "ip": "172.18.0.9" if device_id == legacy_id else "203.0.113.7",
            },
        )
    connection.execute(
        text("UPDATE user_devices SET ip_source = 'direct' WHERE id = :id"),
        {"id": verified_id},
    )
    return user_id, legacy_id, verified_id


@pytest.mark.parametrize("action", ["resolve", "refresh"])
async def test_last_device_stamp_replaces_the_pair_from_two_stale_sessions(
    device_pg_schema, action
):
    engine, schema = device_pg_schema
    async with engine.connect() as connection:
        await _use_schema(connection, schema)
        user_id, device_id, _ = await connection.run_sync(_seed_devices)
        await connection.execute(
            text("""UPDATE user_devices SET last_ip = NULL, ip_source = 'unavailable',
                    revoked_at = NULL WHERE id = :id"""),
            {"id": device_id},
        )
        await connection.commit()
    async with engine.connect() as connection_a, engine.connect() as connection_b:
        await _use_schema(connection_a, schema)
        await _use_schema(connection_b, schema)
        async with (
            AsyncSession(connection_a, expire_on_commit=False) as session_a,
            AsyncSession(connection_b, expire_on_commit=False) as session_b,
        ):
            row_a = await session_a.get(UserDevice, device_id)
            row_b = await session_b.get(UserDevice, device_id)
            assert row_a is not row_b
            assert (row_a.last_ip, row_a.ip_source) == (None, "unavailable")
            assert (row_b.last_ip, row_b.ip_source) == (None, "unavailable")

            async def stamp(session, identity):
                if action == "resolve":
                    row, _ = await resolve_device(
                        session, User(id=user_id), device_id="legacy-device", identity=identity
                    )
                    return row
                return await touch_device_on_refresh(session, device_id, identity=identity)

            verified = await stamp(session_a, ClientIdentity("203.0.113.7", "direct", True))
            await session_a.commit()
            assert (verified.last_ip, verified.ip_source) == ("203.0.113.7", "direct")
            # B still has the originally loaded unavailable pair after A commits.
            assert (row_b.last_ip, row_b.ip_source) == (None, "unavailable")
            unavailable = await stamp(session_b, ClientIdentity(None, "unavailable", False))
            await session_b.commit()
            assert (unavailable.last_ip, unavailable.ip_source) == (None, "unavailable")
        stored = (
            await connection_b.execute(
                text("SELECT last_ip, ip_source, last_seen_at FROM user_devices WHERE id = :id"),
                {"id": device_id},
            )
        ).one()
        assert (stored.last_ip, stored.ip_source) == (None, "unavailable")
        assert stored.last_seen_at == unavailable.last_seen_at
