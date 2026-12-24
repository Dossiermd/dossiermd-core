"""Opt-in real-Postgres witnesses for the connector's unlocked vendor phases."""

import datetime
import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.integration import Integration
from app.models.measurement import Measurement, MetricType
from app.security import recovery
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock
from app.services import oauth_health
from app.services.health_import import ImportedSample
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.key_change_helpers import change_family_keys
from tests.test_connector_crypto_phases import AT, PRINCIPAL, seed_integration

pytestmark = [pytest.mark.pg, pytest.mark.pg_race]


@pytest.mark.parametrize("seam", ["oauth_fetch", "oauth_token_refresh"])
@pytest.mark.parametrize("change", ["rotation", "reconnect", "disabled", "deleted"])
async def test_vendor_phase_releases_crypto_and_target_locks(pg_race, monkeypatch, seam, change):
    async with pg_race.observer() as setup:
        integration = await seed_integration(setup)
        integration_id, family_id = integration.id, integration.family_id
    prepared = await recovery.prepare_recovery_wrap(family_id) if change == "rotation" else None
    observed = False

    async with pg_race.participant("connector") as participant:
        session = participant.session
        row = await session.get(Integration, integration_id)

        async def preparation():
            nonlocal observed
            assert not session.in_transaction()
            async with pg_race.observer() as probe:
                assert await acquire_family_crypto_lock(probe, family_id, blocking=False)
                # NOWAIT proves the grant row is also free during the real vendor seam.
                assert (
                    await probe.scalar(
                        select(Integration)
                        .where(Integration.id == integration_id)
                        .with_for_update(nowait=True)
                    )
                    is not None
                )
                await probe.rollback()
            async with pg_race.observer() as writer:
                if change == "rotation":
                    await change_family_keys(writer, family_id, PRINCIPAL, prepared=prepared)
                else:
                    await acquire_family_crypto_lock(writer, family_id, blocking=True)
                    current = await writer.scalar(
                        select(Integration)
                        .where(Integration.id == integration_id)
                        .with_for_update()
                    )
                    if change == "deleted":
                        await writer.delete(current)
                    elif change == "disabled":
                        current.status = "disabled"
                    else:
                        current.connected_at = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
                        await oauth_health.store_bundle(
                            writer, current, {"access_token": "replacement"}, PRINCIPAL
                        )
                await writer.commit()
            observed = True

        async def fresh(client, provider, bundle):
            if seam == "oauth_token_refresh":
                await preparation()
            return {**bundle, "access_token": "fresh", "refresh_token": "fresh-refresh"}

        async def fetch(*args, **kwargs):
            if seam != "oauth_token_refresh":
                await preparation()
            return oauth_health.FetchResult(
                [ImportedSample(MetricType.heart_rate, 66, None, "bpm", AT, None, None)], []
            )

        monkeypatch.setattr(oauth_health, "ensure_fresh", fresh)
        monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
        changed = await oauth_health.sync_oauth_integration(session, row, PRINCIPAL)
        await session.commit()
    assert observed
    assert changed == (1 if change == "rotation" else 0)
    async with pg_race.observer() as observer:
        rows = list(
            await observer.scalars(select(Measurement).where(Measurement.family_id == family_id))
        )
        assert len(rows) == (1 if change == "rotation" else 0)
        if rows:
            async with open_family_cipher(
                observer, family_id, PRINCIPAL, reason="verify connector", for_write=False
            ) as cipher:
                assert cipher.key_version == 2
                assert cipher.decrypt_str(
                    rows[0].value_ciphertext, context=rows[0].aad_context("value_ciphertext")
                )


@pytest.mark.parametrize("change", ["rotation", "disabled"])
async def test_scheduled_sync_job_uses_unlocked_vendor_phase(pg_race, monkeypatch, change):
    import app.worker.main as worker

    async with pg_race.observer() as setup:
        integration = await seed_integration(setup)
        integration_id, family_id = integration.id, integration.family_id
    prepared = await recovery.prepare_recovery_wrap(family_id) if change == "rotation" else None
    sessions = []
    factory = async_sessionmaker(pg_race.engine, expire_on_commit=False)

    @asynccontextmanager
    async def job_session():
        async with factory() as session:
            sessions.append(session)
            yield session

    monkeypatch.setattr(worker, "SessionLocal", job_session)
    monkeypatch.setattr(worker, "provider_enabled", lambda provider: True)
    observed = []

    async def fresh(client, provider, bundle):
        return bundle

    async def fetch(*args, **kwargs):
        observed.append(not sessions[-1].in_transaction())
        async with pg_race.observer() as other:
            assert await acquire_family_crypto_lock(other, family_id, blocking=False)
            row = await other.scalar(
                select(Integration)
                .where(Integration.id == integration_id)
                .with_for_update(nowait=True)
            )
            if change == "rotation":
                await change_family_keys(other, family_id, PRINCIPAL, prepared=prepared)
            else:
                row.status = "disabled"
            await other.commit()
        return oauth_health.FetchResult(
            [ImportedSample(MetricType.heart_rate, 66, None, "bpm", AT, None, None)], []
        )

    monkeypatch.setattr(oauth_health, "ensure_fresh", fresh)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    assert await worker.sync_one_integration({}, str(integration_id)) == (
        1 if change == "rotation" else 0
    )
    assert observed == [True]
    async with pg_race.observer() as observer:
        row = await observer.get(Integration, integration_id)
        assert row.status == ("active" if change == "rotation" else "disabled")


async def test_inline_connect_exchange_and_initial_pull_release_their_locks(
    pg_race, pg_client, monkeypatch
):
    from app.db import get_session
    from app.main import app
    from app.models.family import FamilyMember
    from tests.test_oauth_sync import _register

    token, family, member = await _register(
        pg_client, f"inline-phase-{uuid.uuid4().hex}@example.com"
    )
    family_id, member_id = uuid.UUID(family), uuid.UUID(member)
    prepared = await recovery.prepare_recovery_wrap(family_id)
    monkeypatch.setattr(oauth_health, "is_enabled", lambda provider: True)
    sessions = []
    original = app.dependency_overrides[get_session]

    async def tracked_session():
        async for session in original():
            sessions.append(session)
            yield session

    app.dependency_overrides[get_session] = tracked_session
    observations = []

    async def exchange(*args, **kwargs):
        observations.append(not sessions[-1].in_transaction())
        async with pg_race.observer() as probe:
            assert await acquire_family_crypto_lock(probe, family_id, blocking=False)
            assert (
                await probe.scalar(
                    select(FamilyMember)
                    .where(FamilyMember.id == member_id)
                    .with_for_update(nowait=True)
                )
                is not None
            )
        return {"access_token": "synthetic"}

    async def fresh(client, provider, bundle):
        return bundle

    async def fetch(*args, **kwargs):
        observations.append(not sessions[-1].in_transaction())
        async with pg_race.observer() as probe:
            assert await acquire_family_crypto_lock(probe, family_id, blocking=False)
            assert (
                await probe.scalar(
                    select(Integration)
                    .where(Integration.family_id == family_id)
                    .with_for_update(nowait=True)
                )
                is not None
            )
            await change_family_keys(probe, family_id, PRINCIPAL, prepared=prepared)
            await probe.commit()
        return await one_reading()

    async def one_reading(*args, **kwargs):
        return oauth_health.FetchResult(
            [ImportedSample(MetricType.heart_rate, 66, None, "bpm", AT, None, None)], []
        )

    monkeypatch.setattr(oauth_health, "exchange_code", exchange)
    monkeypatch.setattr(oauth_health, "ensure_fresh", fresh)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    result = await pg_client.post(
        f"/families/{family}/integrations/oauth/oura/complete",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "member_id": member,
            "code": "synthetic",
            "state": oauth_health.sign_state("oura", family_id, member_id),
        },
    )
    assert result.status_code == 201, result.text
    assert observations == [True, True]
    # The keys changed during the first pull. The connection stands, because the vendor's code
    # works only once, and the scheduled sweep brings the readings.
    assert result.json()["reading_count"] == 0
    assert result.json()["status"] == "active"
    async with pg_race.observer() as sweep:
        row = await sweep.scalar(select(Integration).where(Integration.family_id == family_id))
        monkeypatch.setattr(oauth_health, "fetch_readings", one_reading)
        assert await oauth_health.sync_oauth_integration(sweep, row, PRINCIPAL) == 1
