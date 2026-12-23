import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.feature_flag import FeatureFlag
from app.models.integration import Integration
from app.services import oauth_health as oh
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.test_oauth_sync import _creator_user_id
from tests.test_sleep import _auth, _ctx

# (measurements, nights, workouts) changed -> literal resources, in order.
CASES = [
    ((0, 0, 0), ("integrations",)),
    ((5, 0, 0), ("measurements", "integrations")),
    ((0, 1, 0), ("sleep", "notifications", "integrations")),
    ((0, 0, 2), ("workouts", "integrations")),
    ((3, 1, 2), ("measurements", "sleep", "workouts", "notifications", "integrations")),
]


@pytest.mark.parametrize("changed,expected", CASES)
def test_resources_follow_changed_rows_only(changed, expected):
    measurements, nights, workouts = changed
    assert (
        oh.oauth_sync_resources(measurements=measurements, nights=nights, workouts=workouts)
        == expected
    )


def test_recorded_resources_win_once_and_unrecorded_paths_keep_todays_rule():
    unrecorded = Integration(provider="withings")
    assert oh.sync_resources(unrecorded, 4) == ("measurements", "integrations")
    assert oh.sync_resources(unrecorded, 0) == ("integrations",)
    oura = Integration(provider="oura")
    oh.record_sync_resources(oura, nights=1)
    assert oh.sync_resources(oura, 0) == ("sleep", "notifications", "integrations")
    assert oh.sync_resources(oura, 0) == ("integrations",)  # popped: never stale


@pytest.mark.parametrize("caller", ["complete", "manual", "worker"])
@pytest.mark.parametrize("seed_provider_flag", [False, True])
# Never "fitbit": its connect answers 410 after 2026-10-30 (the Fitbit stop-gap).
@pytest.mark.parametrize("provider", ["oura", "withings", "polar"])
@pytest.mark.parametrize("changed,expected", CASES)
async def test_activity_sync_publishes_after_commit_even_with_zero_measurements(
    client,
    monkeypatch,
    caller,
    provider,
    seed_provider_flag,
    changed,
    expected,
):
    from unittest.mock import AsyncMock

    from app.api import integrations as api
    from app.worker import main as worker

    # `changed` is a tuple (spaces, parentheses), so the address is built from a uuid.
    token, family, member = await _ctx(client, f"activity-events-{uuid.uuid4().hex}@example.com")
    if seed_provider_flag:
        async with db.SessionLocal() as session:
            key = f"integration_{provider}"
            flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == key))
            if flag is None:
                flag = FeatureFlag(key=key)
                session.add(flag)
            flag.default_enabled, flag.rules = False, {}
            await session.commit()
    # Provider rows may already be seeded OFF on PostgreSQL. Allow this fixture
    # family explicitly without bypassing the manual sync's real policy checks.
    async with db.SessionLocal() as session:
        key = f"integration_{provider}"
        flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == key))
        if flag is None:
            flag = FeatureFlag(key=key, default_enabled=False)
            session.add(flag)
        flag.rules = {"allow": {"families": [family]}}
        await session.commit()
    integration_id = None
    if caller != "complete":
        async with db.SessionLocal() as session:
            integration = Integration(
                connected_by_user_id=await _creator_user_id(uuid.UUID(family), session=session),
                family_id=uuid.UUID(family),
                member_id=uuid.UUID(member),
                provider=provider,
                status="active",
                credentials_ciphertext=b"",
                reading_count=0,
            )
            session.add(integration)
            await session.flush()
            integration_id = integration.id
            await session.commit()
    measurements, nights, workouts = changed

    async def sync(session, integration, principal, *, reauthorize=None):
        nonlocal integration_id
        if reauthorize is not None:
            await reauthorize()
        integration_id = integration.id
        integration.last_error = "commit-marker"
        oh.record_sync_resources(
            integration, measurements=measurements, nights=nights, workouts=workouts
        )
        return measurements

    published = []

    async def publish(redis, family_id, resource):
        async with db.SessionLocal() as session:
            stored = await session.get(Integration, integration_id)
            assert stored.last_error == "commit-marker", "publish must be after commit"
        assert family_id == uuid.UUID(family)
        published.append(resource)

    if caller == "complete":
        monkeypatch.setattr(oh, "is_enabled", lambda key: key == provider)
        monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))
        monkeypatch.setattr(oh, "exchange_code", AsyncMock(return_value={"access_token": "AT"}))
        monkeypatch.setattr(oh, "store_bundle", AsyncMock())
        monkeypatch.setattr(oh, "sync_oauth_integration", sync)
        monkeypatch.setattr(api, "publish_change", publish)
        state = oh.sign_state(provider, uuid.UUID(family), uuid.UUID(member))
        response = await client.post(
            f"/families/{family}/integrations/oauth/{provider}/complete",
            headers=_auth(token),
            json={"code": "code", "state": state, "member_id": member},
        )
        assert response.status_code == 201, response.text
    elif caller == "manual":
        monkeypatch.setattr(api, "sync_integration", sync)
        monkeypatch.setattr(api, "publish_change", publish)
        response = await client.post(
            f"/families/{family}/integrations/{integration_id}/sync", headers=_auth(token)
        )
        assert response.status_code == 200, response.text
    else:
        monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
        monkeypatch.setattr(worker, "sync_integration", sync)
        monkeypatch.setattr(worker, "provider_enabled", lambda key: True)
        monkeypatch.setattr(worker, "publish_change", publish)
        assert (
            await worker.sync_one_integration({"redis": None}, str(integration_id)) == measurements
        )
    assert published == list(expected)
