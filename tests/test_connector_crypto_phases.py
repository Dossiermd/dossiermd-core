"""Connector vendor work runs between committed, generation-fenced crypto phases."""

import datetime
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit import AuditAction, AuditLog
from app.models.family import Membership, Role
from app.models.integration import Integration
from app.models.measurement import Measurement
from app.models.user import User
from app.security.principal import Principal
from app.services import libreview, oauth_health
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.crypto_write_cases import seed_crypto_family
from tests.device_transport import open_family_cipher

pytestmark = pytest.mark.security_foundation

PRINCIPAL = Principal.worker("connector-phase-test")
AT = datetime.datetime(2026, 1, 15, 12, tzinfo=datetime.UTC)


async def seed_integration(session, provider="oura"):
    seed = await seed_crypto_family(session)
    actor_id = uuid.uuid4()
    session.add(
        User(
            id=actor_id,
            email=f"{actor_id}@example.com",
            display_name="Connector actor",
            password_hash="unused",
        )
    )
    await session.flush()
    session.add(Membership(family_id=seed.family_id, user_id=actor_id, role=Role.owner))
    await session.flush()
    integration = Integration(
        id=uuid.uuid4(),
        family_id=seed.family_id,
        member_id=seed.member_id,
        connected_by_user_id=actor_id,
        provider=provider,
        status="active",
        credentials_ciphertext=b"",
    )
    session.add(integration)
    bundle = (
        {"email": "synthetic@example.com", "password": "synthetic"}
        if provider == "libreview"
        else {"access_token": "old", "refresh_token": "old-refresh", "expires_at": 0}
    )
    await oauth_health.store_bundle(session, integration, bundle, PRINCIPAL)
    await session.commit()
    return integration


@pytest.mark.parametrize("provider", ["oura", "libreview"])
async def test_vendor_calls_observe_committed_credentials_read(db_session, monkeypatch, provider):
    integration = await seed_integration(db_session, provider)
    observations = []
    unwraps = select(AuditLog.id).where(
        AuditLog.family_id == integration.family_id,
        AuditLog.actor_type == PRINCIPAL.actor_type,
        AuditLog.actor_id == PRINCIPAL.actor_id,
        AuditLog.action == AuditAction.key_unwrap,
    )
    async with AsyncSession(bind=db_session.bind) as observer:
        setup_unwraps = set(await observer.scalars(unwraps))
    assert setup_unwraps
    read_unwraps = []

    async def observe(committed_unwraps: int = 1):
        observations.append(not db_session.in_transaction())
        async with AsyncSession(bind=db_session.bind) as observer:
            # Reasons are sanitized. A fresh, attributed committed row proves the
            # credential read; setup's existing unwraps cannot satisfy this check.
            current = set(await observer.scalars(unwraps)) - setup_unwraps
            observations.append(len(current) == committed_unwraps)
            read_unwraps.append(current)

    async def fresh(client, provider, bundle):
        await observe()
        return {**bundle, "access_token": "new", "refresh_token": "new-refresh"}

    async def fetch(*args, **kwargs):
        if provider == "libreview":
            await observe()
            return [], "eu", "pat-1"
        # The rotated tokens are sealed and COMMITTED before the vendor pull (one more
        # attributed unwraps: the locked grant-generation check and the seal), so a pull that
        # later exhausts the key budget cannot lose them.
        await observe(committed_unwraps=3)
        async with AsyncSession(bind=db_session.bind) as observer:
            row = await observer.get(Integration, integration.id)
            stored = await oauth_health._load_bundle(observer, row, PRINCIPAL)
            observations.append(stored["refresh_token"] == "new-refresh")
        return oauth_health.FetchResult([], [])

    monkeypatch.setattr(oauth_health, "ensure_fresh", fresh)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    monkeypatch.setattr(libreview, "fetch_glucose", fetch)
    sync = (
        libreview.sync_integration
        if provider == "libreview"
        else oauth_health.sync_oauth_integration
    )
    assert await sync(db_session, integration, PRINCIPAL) == 0
    await db_session.commit()
    assert observations and all(observations), observations
    # Every later phase still observes the first committed credential read.
    assert read_unwraps and all(read_unwraps[0] <= ids for ids in read_unwraps)
    assert integration.status == "active"


@pytest.mark.parametrize("provider", ["oura", "libreview"])
@pytest.mark.parametrize("change", ["disabled", "deleted", "reconnected"])
async def test_stale_vendor_result_never_changes_a_grant(db_session, monkeypatch, provider, change):
    integration = await seed_integration(db_session, provider)
    integration_id = integration.id

    async def fresh(client, provider, bundle):
        return {**bundle, "access_token": "refreshed"}

    async def fetch(*args, **kwargs):
        async with AsyncSession(bind=db_session.bind, expire_on_commit=False) as other:
            row = await other.get(Integration, integration_id)
            if change == "deleted":
                await other.delete(row)
            elif change == "disabled":
                row.status = "disabled"
            else:
                row.connected_at = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
                await oauth_health.store_bundle(
                    other, row, {"access_token": "replacement"}, PRINCIPAL
                )
                row.last_error = "replacement marker"
            await other.commit()
        if provider == "libreview":
            return [libreview.GlucoseReading(AT, 108)], "eu", "pat-1"
        from app.models.measurement import MetricType
        from app.services.health_import import ImportedSample

        return oauth_health.FetchResult(
            [ImportedSample(MetricType.heart_rate, 66, None, "bpm", AT, None, None)], []
        )

    monkeypatch.setattr(oauth_health, "ensure_fresh", fresh)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    monkeypatch.setattr(libreview, "fetch_glucose", fetch)
    sync = (
        libreview.sync_integration
        if provider == "libreview"
        else oauth_health.sync_oauth_integration
    )
    assert await sync(db_session, integration, PRINCIPAL) == 0
    await db_session.commit()
    assert await db_session.scalar(select(func.count()).select_from(Measurement)) == 0
    row = await db_session.get(Integration, integration_id, populate_existing=True)
    if change == "deleted":
        assert row is None
    elif change == "disabled":
        assert row.status == "disabled" and row.last_synced_at is None and row.region is None
    else:
        assert row.last_error == "replacement marker" and row.last_synced_at is None
        assert await oauth_health._load_bundle(db_session, row, PRINCIPAL) == {
            "access_token": "replacement"
        }


@pytest.mark.parametrize("provider", ["oura", "libreview"])
async def test_disabled_direct_sync_does_not_unwrap_or_call_vendor(
    db_session, monkeypatch, provider
):
    integration = await seed_integration(db_session, provider)
    integration.status = "disabled"
    await db_session.commit()
    before = await db_session.scalar(select(func.count()).select_from(AuditLog))
    calls = []

    async def vendor(*args, **kwargs):
        calls.append(True)
        raise AssertionError("disabled grant reached vendor")

    monkeypatch.setattr(oauth_health, "ensure_fresh", vendor)
    monkeypatch.setattr(libreview, "fetch_glucose", vendor)
    sync = (
        libreview.sync_integration
        if provider == "libreview"
        else oauth_health.sync_oauth_integration
    )
    assert await sync(db_session, integration, PRINCIPAL) == 0
    assert not calls
    assert await db_session.scalar(select(func.count()).select_from(AuditLog)) == before


async def test_injected_connector_cipher_is_validated_before_lookup(db_session):
    from app.models.measurement import MetricType
    from app.services.connector_ingest import _strict_existing
    from app.services.health_import import ImportedSample

    integration = await seed_integration(db_session)
    async with open_family_cipher(
        db_session, integration.family_id, PRINCIPAL, reason="test"
    ) as cipher:
        with pytest.raises(PermissionError, match="another family"):
            await _strict_existing(
                db_session,
                family_id=uuid.uuid4(),
                member_id=integration.member_id,
                source_id=uuid.uuid4(),
                source_app="Oura",
                samples=[ImportedSample(MetricType.heart_rate, 66, None, "bpm", AT, None, None)],
                cipher=cipher,
            )


@pytest.mark.parametrize("provider", ["oura", "libreview"])
async def test_rotation_during_vendor_pull_keeps_the_same_grant(db_session, monkeypatch, provider):
    from app.security import recovery
    from app.security.rotation import rotate_family_dek

    integration = await seed_integration(db_session, provider)
    family_id = integration.family_id
    integration_id = integration.id
    prepared = await recovery.prepare_recovery_wrap(family_id)

    async def fresh(client, provider, bundle):
        return {**bundle, "access_token": "refreshed", "refresh_token": "new-refresh"}

    async def fetch(*args, **kwargs):
        async with AsyncSession(bind=db_session.bind, expire_on_commit=False) as other:
            await rotate_family_dek(other, family_id, PRINCIPAL, prepared=prepared)
            await other.commit()
        if provider == "libreview":
            return [libreview.GlucoseReading(AT, 108)], "eu", "pat-1"
        from app.models.measurement import MetricType
        from app.services.health_import import ImportedSample

        return oauth_health.FetchResult(
            [ImportedSample(MetricType.heart_rate, 66, None, "bpm", AT, None, None)], []
        )

    monkeypatch.setattr(oauth_health, "ensure_fresh", fresh)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    monkeypatch.setattr(libreview, "fetch_glucose", fetch)
    sync = (
        libreview.sync_integration
        if provider == "libreview"
        else oauth_health.sync_oauth_integration
    )
    assert await sync(db_session, integration, PRINCIPAL) == 1
    await db_session.commit()
    row = await db_session.get(Integration, integration_id, populate_existing=True)
    async with open_family_cipher(
        db_session, family_id, PRINCIPAL, reason="verify", for_write=False
    ) as cipher:
        assert cipher.key_version == 2
        stored = (await db_session.scalars(select(Measurement))).one()
        assert cipher.decrypt_str(
            stored.value_ciphertext, context=stored.aad_context("value_ciphertext")
        )
    assert row.status == "active" and row.reading_count == 1


@pytest.mark.parametrize("change", ["membership", "session"])
async def test_inline_oauth_exchange_is_unlocked_and_rechecks_authority(
    client, monkeypatch, change
):
    import app.db as db
    from app.db import get_session
    from app.main import app
    from app.models.family import Membership
    from app.models.user import User
    from tests.test_oauth_sync import _register

    token, family, member = await _register(client, "connector-authority@example.com")
    family_id, member_id = uuid.UUID(family), uuid.UUID(member)
    monkeypatch.setattr(oauth_health, "is_enabled", lambda provider: True)
    captured_sessions = []
    original_session = app.dependency_overrides[get_session]

    async def tracked_session():
        async for session in original_session():
            captured_sessions.append(session)
            yield session

    app.dependency_overrides[get_session] = tracked_session

    async def exchange(client, provider, code, *, native=False):
        assert not captured_sessions[-1].in_transaction()
        async with db.SessionLocal() as other:
            membership = await other.scalar(
                select(Membership).where(Membership.family_id == family_id)
            )
            if change == "membership":
                await other.delete(membership)
            else:
                user = await other.get(User, membership.user_id)
                user.token_version += 1
            await other.commit()
        return {"access_token": "new"}

    monkeypatch.setattr(oauth_health, "exchange_code", exchange)

    async def fresh(client, provider, bundle):
        return bundle

    async def fetch(*args, **kwargs):
        return oauth_health.FetchResult([], [])

    monkeypatch.setattr(oauth_health, "ensure_fresh", fresh)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    result = await client.post(
        f"/families/{family}/integrations/oauth/oura/complete",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "member_id": member,
            "code": "synthetic",
            "state": oauth_health.sign_state("oura", family_id, member_id),
        },
    )
    assert result.status_code == (404 if change == "membership" else 401), result.text
    if change == "membership":
        assert result.json() == {"detail": "feature not available"}
        assert (
            await client.get("/me", headers={"Authorization": f"Bearer {token}"})
        ).status_code == 200
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(Integration)) == 0


@pytest.mark.parametrize("provider", ["oura", "libreview"])
async def test_manual_sync_rechecks_the_session_after_vendor_work(client, monkeypatch, provider):
    import app.db as db
    from app.models.family import FamilyMember
    from app.models.user import User
    from tests.test_oauth_sync import _register

    token, family, member = await _register(client, "connector-manual-authority@example.com")
    async with db.SessionLocal() as session:
        person = await session.get(FamilyMember, uuid.UUID(member))
        integration = Integration(
            id=uuid.uuid4(),
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member),
            connected_by_user_id=person.user_id,
            provider=provider,
            status="active",
            credentials_ciphertext=b"",
        )
        session.add(integration)
        bundle = (
            {"email": "synthetic@example.com", "password": "synthetic"}
            if provider == "libreview"
            else {"access_token": "old"}
        )
        await oauth_health.store_bundle(session, integration, bundle, PRINCIPAL)
        await session.commit()
        integration_id = integration.id

    async def fresh(client, provider, bundle):
        return bundle

    async def fetch(*args, **kwargs):
        async with db.SessionLocal() as other:
            person = await other.get(FamilyMember, uuid.UUID(member))
            user = await other.get(User, person.user_id)
            user.token_version += 1
            await other.commit()
        if provider == "libreview":
            return [libreview.GlucoseReading(AT, 108)], "eu", "pat-1"
        return oauth_health.FetchResult([], [])

    monkeypatch.setattr(oauth_health, "ensure_fresh", fresh)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    monkeypatch.setattr(libreview, "fetch_glucose", fetch)
    result = await client.post(
        f"/families/{family}/integrations/{integration_id}/sync",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert result.status_code == 401, result.text
    async with db.SessionLocal() as session:
        row = await session.get(Integration, integration_id)
        assert row.last_synced_at is None and row.last_attempt_at is None
        assert await session.scalar(select(func.count()).select_from(Measurement)) == 0
