"""Review regressions: local refusals preserve records, grants and mobile sessions."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

import app.db as db
from app.api import integrations as api
from app.models.family import Membership, Role
from app.models.integration import Integration
from app.services import oauth_health, profile_sync
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.test_measurements import _auth
from tests.test_profile_sync_permissions import measurement_count, mirror_case, track_opens

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("bulk", [False, True])
async def test_delete_leaves_an_unauthorized_dependent_mirror(
    client, monkeypatch, frozen_app_clock, bulk
):
    token, fid, mid, dst, uid = await mirror_case(client)
    created = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={"member_id": str(mid), "metric_type": "heart_rate", "unit": "bpm", "value": 61},
    )
    assert created.status_code == 201, created.text
    assert await measurement_count(dst) == 1
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == dst,
                Membership.user_id == uid,
            )
        )
        membership.role = Role.viewer
        await session.commit()
    opened = track_opens(monkeypatch)
    path = "measurements" if bulk else f"measurements/{created.json()['id']}"
    response = await client.delete(
        f"/families/{fid}/{path}",
        headers=_auth(token),
        params={"member_id": str(mid), "source": "manual"} if bulk else {},
    )
    assert response.status_code == 204, response.text
    assert (await measurement_count(fid), await measurement_count(dst)) == (0, 1)
    assert dst not in opened


@pytest.mark.parametrize("bulk", [False, True])
async def test_authorized_delete_removes_primary_and_mirror(client, frozen_app_clock, bulk):
    token, fid, mid, dst, _ = await mirror_case(client)
    created = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={"member_id": str(mid), "metric_type": "heart_rate", "unit": "bpm", "value": 61},
    )
    assert created.status_code == 201, created.text
    path = "measurements" if bulk else f"measurements/{created.json()['id']}"
    response = await client.delete(
        f"/families/{fid}/{path}",
        headers=_auth(token),
        params={"member_id": str(mid), "source": "manual"} if bulk else {},
    )
    assert response.status_code == 204, response.text
    assert await measurement_count(fid) == await measurement_count(dst) == 0


async def test_bulk_delete_authorizes_only_selected_source(client, frozen_app_clock):
    token, fid, mid, dst, uid = await mirror_case(client)
    created = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={"member_id": str(mid), "metric_type": "heart_rate", "unit": "bpm", "value": 61},
    )
    assert created.status_code == 201, created.text
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == dst,
                Membership.user_id == uid,
            )
        )
        membership.role = Role.viewer
        await session.commit()
    response = await client.delete(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        params={"member_id": str(mid), "source": "manual", "source_id": str(uuid.uuid4())},
    )
    assert response.status_code == 204, response.text
    assert await measurement_count(fid) == await measurement_count(dst) == 1


async def test_disconnect_rechecks_admin_after_family_lock(client, monkeypatch, frozen_app_clock):
    token, fid, mid, _, uid = await mirror_case(client)
    async with db.SessionLocal() as session:
        row = Integration(
            family_id=fid,
            member_id=mid,
            provider="oura",
            status="active",
            connected_by_user_id=uid,
            credentials_ciphertext=b"preserved",
        )
        session.add(row)
        await session.commit()
        iid = row.id
    lock = profile_sync.lock_profile_families

    async def demote_after_lock(session, **kwargs):
        result = await lock(session, **kwargs)
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == fid,
                Membership.user_id == uid,
            )
        )
        membership.role = Role.member
        await session.flush()
        return result

    monkeypatch.setattr(profile_sync, "lock_profile_families", demote_after_lock)
    response = await client.delete(f"/families/{fid}/integrations/{iid}", headers=_auth(token))
    assert response.status_code in (404, 409), response.text
    async with db.SessionLocal() as session:
        assert (await session.get(Integration, iid)).credentials_ciphertext == b"preserved"


@pytest.mark.parametrize("role", [Role.member, Role.viewer, None])
@pytest.mark.parametrize("action", ["sync", "disconnect"])
async def test_stale_connector_admin_gets_local_refusal(
    client,
    monkeypatch,
    frozen_app_clock,
    role,
    action,
):
    token, fid, mid, _, uid = await mirror_case(client)
    async with db.SessionLocal() as session:
        row = Integration(
            family_id=fid,
            member_id=mid,
            provider="oura",
            status="active",
            connected_by_user_id=uid,
            credentials_ciphertext=b"preserved",
        )
        session.add(row)
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == fid,
                Membership.user_id == uid,
            )
        )
        if role is None:
            await session.delete(membership)
        else:
            membership.role = role
        await session.commit()
        iid = row.id
    monkeypatch.setattr(
        api, "sync_integration", AsyncMock(side_effect=AssertionError("denied sync"))
    )
    monkeypatch.setattr(
        oauth_health, "_load_bundle", AsyncMock(side_effect=AssertionError("denied cipher"))
    )
    path = f"/families/{fid}/integrations/{iid}"
    response = await (
        client.post(path + "/sync", headers=_auth(token))
        if action == "sync"
        else client.delete(path, headers=_auth(token))
    )
    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "feature not available"}
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert row.status == "active" and row.credentials_ciphertext == b"preserved"
        assert row.connected_by_user_id == uid


async def test_connector_sync_keeps_authentication_failure(client):
    response = await client.post(f"/families/{uuid.uuid4()}/integrations/{uuid.uuid4()}/sync")
    assert response.status_code == 401


async def test_retirement_locks_family_before_row_and_cipher(client, monkeypatch, frozen_app_clock):
    from app.security import locks as crypto_locks
    from app.worker import main as worker
    from tests.test_oauth_sync import _make_integration

    _, fid, mid, _, uid = await mirror_case(client)
    iid = await _make_integration(
        str(fid),
        str(mid),
        {"access_token": "synthetic"},
        connected_by_user_id=uid,
        provider="strava",
    )
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    locked = set()
    lock, store = crypto_locks.acquire_family_crypto_lock, oauth_health.store_bundle

    async def family_lock(session, family_id, **kwargs):
        result = await lock(session, family_id, **kwargs)
        if result:
            locked.add(family_id)
        return result

    async def store_under_lock(session, row, *args, **kwargs):
        assert row.family_id in locked, "retirement opened cipher before family lock"
        return await store(session, row, *args, **kwargs)

    monkeypatch.setattr(crypto_locks, "acquire_family_crypto_lock", family_lock)
    monkeypatch.setattr(oauth_health, "store_bundle", store_under_lock)

    def row_lock_after_family(state):
        if getattr(state.statement, "_for_update_arg", None) is not None and "integrations" in str(
            state.statement
        ):
            assert fid in locked, "retirement locked row before family"

    event.listen(Session, "do_orm_execute", row_lock_after_family)
    try:
        assert await worker.retire_switched_off_integrations({}) == 1
    finally:
        event.remove(Session, "do_orm_execute", row_lock_after_family)
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert row.status == oauth_health.STATUS_DISCONTINUED
        assert await oauth_health._load_bundle(session, row, worker.Principal.worker("test")) == {}
    assert await worker.retire_switched_off_integrations({}) == 0
