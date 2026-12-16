"""Connector actor denials precede credential access, provider work and persistence."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

import app.db as db
from app.models.family import Membership, Role
from app.models.integration import Integration
from app.security.principal import Principal
from app.services import libreview, oauth_health
from app.services.integrations import sync_integration
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.test_profile_sync_permissions import measurement_count, mirror_case


@dataclass(frozen=True)
class ConnectorActorCase:
    integration_id: uuid.UUID
    source_family_id: uuid.UUID
    destination_family_id: uuid.UUID
    creator_user_id: uuid.UUID


async def connector_actor_case(
    client, *, actor_state: str, provider: str = "oura"
) -> ConnectorActorCase:
    _, fid, mid, dst, uid = await mirror_case(client)
    async with db.SessionLocal() as session:
        row = Integration(
            family_id=fid,
            member_id=mid,
            provider=provider,
            status="active",
            connected_by_user_id=None if actor_state == "unknown" else uid,
            credentials_ciphertext=b"unopened",
        )
        session.add(row)
        await session.flush()
        membership = await session.scalar(
            select(Membership).where(Membership.family_id == fid, Membership.user_id == uid)
        )
        if actor_state == "departed":
            await session.delete(membership)
        elif actor_state == "viewer":
            membership.role = Role.viewer
        elif actor_state in ("inactive", "deleted"):
            from app.models.user import User

            user = await session.get(User, uid)
            if actor_state == "inactive":
                user.is_active = False
            else:
                await session.delete(user)
        elif actor_state == "closing":
            import datetime

            from app.models.erasure import ErasureRequest

            now = datetime.datetime(2026, 11, 1, 12, tzinfo=datetime.UTC)
            session.add(
                ErasureRequest(
                    scope="login",
                    target_user_id=uid,
                    requested_via="self",
                    accepted_at=now,
                    next_attempt_at=now,
                )
            )
        await session.commit()
        return ConnectorActorCase(row.id, fid, dst, uid)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["dispatcher", "provider", "queue"])
@pytest.mark.parametrize("provider", ["oura", "libreview"])
@pytest.mark.parametrize(
    "actor_state", ["unknown", "deleted", "departed", "viewer", "inactive", "closing"]
)
async def test_connector_actor_denial_precedes_credentials_and_vendor(
    client, monkeypatch, frozen_app_clock, provider, actor_state, entry
):
    case = await connector_actor_case(client, actor_state=actor_state, provider=provider)
    load = AsyncMock(side_effect=AssertionError("denied credential open"))
    fetch = AsyncMock(side_effect=AssertionError("denied vendor call"))
    monkeypatch.setattr(oauth_health, "_load_bundle", load)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    monkeypatch.setattr(libreview, "fetch_glucose", fetch)

    @asynccontextmanager
    async def denied(*args, **kwargs):
        raise AssertionError("denied credential open")
        yield

    monkeypatch.setattr(libreview, "open_family_cipher", denied)
    if entry == "queue":
        from app.worker import main as worker

        monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
        monkeypatch.setattr(worker, "provider_enabled", lambda _: True)
        assert await worker.sync_one_integration({}, str(case.integration_id)) == 0
    else:
        async with db.SessionLocal() as session:
            row = await session.get(Integration, case.integration_id)
            sync = (
                sync_integration
                if entry == "dispatcher"
                else (
                    libreview.sync_integration
                    if provider == "libreview"
                    else oauth_health.sync_oauth_integration
                )
            )
            assert await sync(session, row, Principal.worker("integrations")) == 0
            await session.commit()
    async with db.SessionLocal() as session:
        assert (await session.get(Integration, case.integration_id)).status == "disabled"
    load.assert_not_awaited()
    fetch.assert_not_awaited()
    assert await measurement_count(case.destination_family_id) == 0


@pytest.mark.asyncio
async def test_manual_sync_cannot_adopt_clicking_admin(client, frozen_app_clock):
    from app.models.user import User
    from tests.test_measurements import _auth, _ctx

    case = await connector_actor_case(client, actor_state="unknown")
    token, _, _ = await _ctx(client, "click-admin@example.com")
    async with db.SessionLocal() as session:
        admin = await session.scalar(select(User).where(User.email == "click-admin@example.com"))
        session.add(Membership(user_id=admin.id, family_id=case.source_family_id, role=Role.owner))
        await session.commit()
    result = await client.post(
        f"/families/{case.source_family_id}/integrations/{case.integration_id}/sync",
        headers=_auth(token),
    )
    assert result.status_code == 404, result.text
    async with db.SessionLocal() as session:
        assert (await session.get(Integration, case.integration_id)).connected_by_user_id is None


@pytest.mark.asyncio
async def test_actor_repair_checkpoint_survives_restart_and_earlier_candidate(
    client, monkeypatch, frozen_app_clock
):
    from app.models.instance_setting import InstanceSetting
    from app.services.authority_repair import (
        assert_authority_repairs_complete,
        repair_authority,
        repair_authority_batch,
    )

    _, fid, mid, _, _ = await mirror_case(client)
    ids = [uuid.UUID(int=n) for n in (200, 300, 400)]
    async with db.SessionLocal() as session:
        marker = await session.get(InstanceSetting, "authority_repair_actors_v1")
        marker.value = {
            "state": "pending",
            "stage": "integrations",
            "cursor": None,
            "scanned": 0,
            "invalidated": 0,
        }
        for iid in ids:
            session.add(
                Integration(
                    id=iid,
                    family_id=fid,
                    member_id=mid,
                    provider="oura",
                    status="active",
                    credentials_ciphertext=b"preserved",
                )
            )
        await session.commit()
    first = await repair_authority_batch(phase="actors", batch_size=1)
    assert first["state"] == "pending"
    assert first["scanned"] == first["invalidated"] == 1
    async with db.SessionLocal() as session:
        with pytest.raises(RuntimeError):
            await assert_authority_repairs_complete(session)
        assert (await session.get(Integration, ids[0])).status == "disabled"
        session.add(
            Integration(
                id=uuid.UUID(int=100),
                family_id=fid,
                member_id=mid,
                provider="oura",
                status="active",
                credentials_ciphertext=b"preserved",
            )
        )
        await session.commit()
    result = await repair_authority(phase="actors", batch_size=1)
    assert result["state"] == "complete"
    assert result["scanned"] == result["invalidated"] == 4
    assert await repair_authority(phase="actors", batch_size=1) == result
    async with db.SessionLocal() as session:
        await assert_authority_repairs_complete(session)
        rows = (
            await session.scalars(select(Integration).where(Integration.family_id == fid))
        ).all()
        assert all(
            r.connected_by_user_id is None
            and r.status == "disabled"
            and r.credentials_ciphertext == b"preserved"
            for r in rows
        )


def test_actor_repair_cli_rejects_unbounded_batches():
    from app.cli import build_parser

    for value in ("0", "501", "-1"):
        with pytest.raises(SystemExit):
            build_parser().parse_args(
                ["repair-authority", "--phase", "actors", "--batch-size", value]
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("marker_state", ["missing", "pending"])
async def test_api_and_worker_start_closed_but_repair_worker_can_boot(
    client, monkeypatch, marker_state
):
    from fastapi import FastAPI

    from app import main
    from app.models.instance_setting import InstanceSetting
    from app.services.erasure import ledger
    from app.worker import main as worker

    async with db.SessionLocal() as session:
        marker = await session.get(InstanceSetting, "authority_repair_actors_v1")
        if marker_state == "missing":
            await session.delete(marker)
        else:
            marker.value = {**marker.value, "state": "pending", "stage": "integrations"}
        await session.commit()
    settings = main.get_settings().model_copy(update={"auto_create_schema": False})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    ordinary = AsyncMock()
    monkeypatch.setattr(ledger, "missing_from_db", ordinary)
    with pytest.raises(RuntimeError, match="Authority repair"):
        await worker.on_startup({})
    ordinary.assert_not_awaited()
    with pytest.raises(RuntimeError, match="Authority repair"):
        async with main.lifespan(FastAPI()):
            pytest.fail("API served before authority repair")
    ctx = {}
    await worker.on_authority_repair_startup(ctx)
    assert ctx["authority_repair_only"] is True
    ordinary.assert_not_awaited()
    assert [f.__name__ for f in worker.AuthorityRepairWorkerSettings.functions] == [
        "repair_authority_pending"
    ]


@pytest.mark.asyncio
async def test_reconnect_records_actual_admin_and_actor_delete_cannot_restart_sync(
    client, monkeypatch, frozen_app_clock
):
    from app.api import integrations as api
    from app.models.user import User
    from tests.test_measurements import _auth, _ctx

    _, fid, mid, dst, uid = await mirror_case(client)
    token, _, _ = await _ctx(client, "reconnecting-admin@example.com")
    async with db.SessionLocal() as session:
        admin = await session.scalar(
            select(User).where(User.email == "reconnecting-admin@example.com")
        )
        admin_id = admin.id
        session.add(Membership(user_id=admin_id, family_id=fid, role=Role.admin))
        row = Integration(
            family_id=fid,
            member_id=mid,
            provider="oura",
            status="disabled",
            credentials_ciphertext=b"old",
        )
        session.add(row)
        await session.commit()
        iid = row.id
    monkeypatch.setattr(oauth_health, "is_enabled", lambda _: True)
    monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))
    monkeypatch.setattr(
        oauth_health, "exchange_code", AsyncMock(return_value={"access_token": "new"})
    )
    monkeypatch.setattr(oauth_health, "ensure_fresh", AsyncMock(side_effect=lambda c, p, b: b))
    monkeypatch.setattr(
        oauth_health, "fetch_readings", AsyncMock(return_value=oauth_health.FetchResult([], []))
    )
    response = await client.post(
        f"/families/{fid}/integrations/oauth/oura/complete",
        headers=_auth(token),
        json={
            "member_id": str(mid),
            "state": oauth_health.sign_state("oura", fid, mid),
            "code": "valid-code",
        },
    )
    assert response.status_code == 201, response.text
    assert "connected_by_user_id" not in response.json()
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert row.connected_by_user_id == admin_id and row.status == "active"
        credentials = row.credentials_ciphertext
        await session.delete(await session.get(User, admin_id))
        await session.commit()
    denied = AsyncMock(side_effect=AssertionError("deleted actor opened credentials"))
    monkeypatch.setattr(oauth_health, "_load_bundle", denied)
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert row.connected_by_user_id is None
        assert await sync_integration(session, row, Principal.worker("integrations")) == 0
        assert row.status == "disabled" and row.credentials_ciphertext == credentials
    denied.assert_not_awaited()
    assert await measurement_count(dst) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["oura", "libreview"])
async def test_source_demotion_after_vendor_await_refuses_persistence(
    client, monkeypatch, frozen_app_clock, provider
):
    from app.services.libreview import GlucoseReading
    from tests.test_connector_ingest import sample
    from tests.test_oauth_sync import _make_integration

    _, fid, mid, dst, uid = await mirror_case(client)
    if provider == "oura":
        iid = await _make_integration(
            str(fid), str(mid), {"access_token": "AT"}, connected_by_user_id=uid
        )
        monkeypatch.setattr(oauth_health, "ensure_fresh", AsyncMock(side_effect=lambda c, p, b: b))
    else:
        async with db.SessionLocal() as session:
            row = Integration(
                family_id=fid,
                member_id=mid,
                provider="libreview",
                status="active",
                connected_by_user_id=uid,
                credentials_ciphertext=b"",
            )
            session.add(row)
            await session.flush()
            await libreview.encrypt_credentials(
                session,
                row,
                {"email": "synthetic@example.com", "password": "synthetic"},
                Principal.user(str(uid)),
            )
            await session.commit()
            iid = row.id

    async def demote():
        async with db.SessionLocal() as session:
            (
                await session.scalar(select(Membership).where(Membership.family_id == fid))
            ).role = Role.viewer
            await session.commit()

    async def fetch(*args, **kwargs):
        await demote()
        at = frozen_app_clock - datetime.timedelta(days=1)
        return (
            oauth_health.FetchResult([sample(at, 61)], [])
            if provider == "oura"
            else ([GlucoseReading(at, 108)], "EU", "pat-1")
        )

    import datetime

    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    monkeypatch.setattr(libreview, "fetch_glucose", fetch)
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        sync = (
            oauth_health.sync_oauth_integration
            if provider == "oura"
            else libreview.sync_integration
        )
        assert await sync(session, row, Principal.worker("integrations")) == 0
        assert row.status == "disabled"
        await session.commit()
    assert await measurement_count(fid) == await measurement_count(dst) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("creator", ["self", "caregiver"])
async def test_only_the_subjects_real_connector_creator_mirrors(
    client, monkeypatch, frozen_app_clock, creator
):
    import datetime

    from app.models.user import User
    from app.services.connector_ingest import persist_pulled_samples
    from tests.test_connector_ingest import sample
    from tests.test_measurements import _ctx
    from tests.test_oauth_sync import _make_integration
    from tests.test_profile_sync_permissions import track_opens

    _, fid, mid, dst, uid = await mirror_case(client)
    if creator == "caregiver":
        await _ctx(client, "connector-caregiver@example.com")
        async with db.SessionLocal() as session:
            uid = await session.scalar(
                select(User.id).where(User.email == "connector-caregiver@example.com")
            )
            session.add(Membership(user_id=uid, family_id=fid, role=Role.member))
            await session.commit()
    iid = await _make_integration(
        str(fid), str(mid), {"access_token": "AT"}, connected_by_user_id=uid
    )
    opened = track_opens(monkeypatch)
    async with db.SessionLocal() as session:
        result = await persist_pulled_samples(
            session,
            integration=await session.get(Integration, iid),
            principal=Principal.worker("integrations"),
            provider="oura",
            samples=[sample(frozen_app_clock - datetime.timedelta(days=1), 61)],
        )
        assert result.created == 1
        await session.commit()
    assert await measurement_count(fid) == 1
    assert await measurement_count(dst) == (1 if creator == "self" else 0)
    if creator == "caregiver":
        assert dst not in opened


@pytest.mark.asyncio
async def test_old_oauth_completion_cannot_overwrite_newer_actor_and_credentials(
    client, monkeypatch, frozen_app_clock
):
    import asyncio

    from app.api import integrations as api
    from app.models.user import User
    from tests.test_measurements import _auth, _ctx

    token, fid, mid, _, _ = await mirror_case(client)
    admin_token, _, _ = await _ctx(client, "new-connector-admin@example.com")
    async with db.SessionLocal() as session:
        admin = await session.scalar(
            select(User.id).where(User.email == "new-connector-admin@example.com")
        )
        session.add(Membership(user_id=admin, family_id=fid, role=Role.admin))
        await session.commit()
    monkeypatch.setattr(oauth_health, "is_enabled", lambda _: True)
    monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))
    monkeypatch.setattr(
        oauth_health,
        "exchange_code",
        AsyncMock(side_effect=lambda c, p, code, **kw: {"access_token": code}),
    )
    monkeypatch.setattr(oauth_health, "ensure_fresh", AsyncMock(side_effect=lambda c, p, b: b))
    pulled, release = asyncio.Event(), asyncio.Event()

    async def fetch(client, provider, access, since, until, **kwargs):
        if access == "OLD":
            pulled.set()
            await release.wait()
        return oauth_health.FetchResult([], [])

    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)

    async def complete(auth, code):
        return await client.post(
            f"/families/{fid}/integrations/oauth/oura/complete",
            headers=_auth(auth),
            json={
                "member_id": str(mid),
                "code": code,
                "state": oauth_health.sign_state("oura", fid, mid),
            },
        )

    task = asyncio.create_task(complete(token, "OLD"))
    try:
        await asyncio.wait_for(pulled.wait(), 10)
        newer = await complete(admin_token, "NEW")
        assert newer.status_code == 201, newer.text
        release.set()
        older = await asyncio.wait_for(task, 10)
        assert older.status_code == 201, older.text
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    async with db.SessionLocal() as session:
        row = await session.scalar(
            select(Integration).where(Integration.family_id == fid, Integration.provider == "oura")
        )
        assert row.connected_by_user_id == admin
        assert (await oauth_health._load_bundle(session, row, Principal.worker("test")))[
            "access_token"
        ] == "NEW"


@pytest.mark.asyncio
async def test_oauth_lock_conflict_stays_retryable_without_status_rewrite(
    client, monkeypatch, frozen_app_clock
):
    from fastapi import HTTPException

    from app.services import integration_authority
    from tests.test_oauth_sync import _make_integration

    _, fid, mid, _, uid = await mirror_case(client)
    iid = await _make_integration(
        str(fid), str(mid), {"access_token": "AT"}, connected_by_user_id=uid
    )
    lock = integration_authority.lock_integration_actor
    calls = 0

    async def busy_after_vendor(session, integration):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise HTTPException(409, "family busy", headers={"Retry-After": "1"})
        return await lock(session, integration)

    monkeypatch.setattr(integration_authority, "lock_integration_actor", busy_after_vendor)
    monkeypatch.setattr(oauth_health, "ensure_fresh", AsyncMock(side_effect=lambda c, p, b: b))
    monkeypatch.setattr(
        oauth_health, "fetch_readings", AsyncMock(return_value=oauth_health.FetchResult([], []))
    )
    async with db.SessionLocal() as session:
        with pytest.raises(HTTPException) as error:
            await oauth_health.sync_oauth_integration(
                session, await session.get(Integration, iid), Principal.worker("test")
            )
        assert error.value.status_code == 409 and error.value.headers["Retry-After"] == "1"
        assert calls == 2
    async with db.SessionLocal() as session:
        assert (await session.get(Integration, iid)).status == "active"
