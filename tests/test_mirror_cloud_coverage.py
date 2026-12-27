"""A phone reading is not copied into a unit whose own cloud connection already supplies it."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.measurement import Measurement
from app.services import oauth_health as oh
from tests.test_connector_ingest import put, sample
from tests.test_device_precedence import (  # noqa: F401 — _providers_enabled is autouse
    _providers_enabled,
    ago,
    connect,
    counted,
    disconnect,
    reading,
)
from tests.test_measurements import _auth
from tests.test_mirror_rollups_after_delete import _two_units
from tests.test_oauth_sync import _creator_user_id, _make_integration

pytestmark = pytest.mark.asyncio


async def _connected_elsewhere(client, email: str):
    """Unit A, and unit B where the same person's Oura account is connected."""
    token, a, a_self, b = await _two_units(client, email)
    members = (await client.get(f"/families/{b}/members", headers=_auth(token))).json()
    b_self = next(m["id"] for m in members if m["is_self"])
    row_id = await connect(b, b_self, "oura")
    return token, a, a_self, b, b_self, row_id


async def _stored(unit: str) -> list[tuple[str, str | None]]:
    async with db.SessionLocal() as session:
        rows = await session.scalars(
            select(Measurement).where(Measurement.family_id == uuid.UUID(unit))
        )
        return sorted((m.custom_metric or m.metric_type.value, m.source_app) for m in rows)


async def test_a_covered_phone_reading_is_not_copied(client):
    token, a, a_self, b, _, row_id = await _connected_elsewhere(client, "mirror-cover@example.com")
    rows = [
        reading(a_self),  # covered
        reading(a_self, metric_type="other", custom_metric="resting_heart_rate"),  # covered too
        reading(a_self, days_ago=200),  # older than the connection reaches
        reading(a_self, label="Garmin"),  # not the connected provider's
        reading(a_self, metric_type="weight", unit="kg"),  # Oura has no weight
        reading(a_self, source="device"),  # a direct device upload is never covered
    ]
    result = await counted(client, a, _auth(token), rows)
    assert result.status_code == 201, result.text
    # Unit A has no connection: it keeps every reading, and its answer says nothing about B's.
    assert result.json()["skipped_cloud"] == 0 and len(result.json()["measurements"]) == 6
    assert await _stored(b) == [
        ("heart_rate", "Garmin"),
        ("heart_rate", "Oura"),
        ("heart_rate", "Oura"),
        ("weight", "Oura"),
    ]
    # Once the connection is gone, the history sync copies the rest.
    await disconnect(row_id)
    synced = await client.post(f"/families/{a}/profile-sync", headers=_auth(token))
    assert synced.json() == {"mirrored": 2}


@pytest.mark.parametrize("batch", [False, True])
async def test_a_resync_keeps_a_copy_made_before_the_connection(client, batch):
    """An overwrite deletes the reading and its copies, then writes them again. The cloud may not
    hold this one, and connecting never deletes."""
    token, a, a_self, b, b_self, row_id = await _connected_elsewhere(
        client, f"mirror-kept-{batch}@example.com"
    )
    await disconnect(row_id)
    first = reading(a_self, overwrite=True)
    await counted(client, a, _auth(token), [first])
    await connect(b, b_self, "oura")
    again = [first | {"value": 64}, reading(a_self, days_ago=2, overwrite=True)]
    if batch:
        result = await counted(client, a, _auth(token), again)
        assert result.status_code == 201, result.text
    else:
        for row in again:
            saved = await client.post(f"/families/{a}/measurements", headers=_auth(token), json=row)
            assert saved.status_code == 201, saved.text
    listed = await client.get(
        f"/families/{b}/measurements",
        headers=_auth(token),
        params={"start": "2026-01-01T00:00:00Z"},
    )
    assert [m["value"] for m in listed.json()] == [64]  # and only the one it already had


async def test_the_history_sync_and_single_saves_respect_coverage(client):
    token, a, a_self, b, _, _ = await _connected_elsewhere(client, "mirror-cover-2@example.com")
    saved = await client.post(
        f"/families/{a}/measurements", headers=_auth(token), json=reading(a_self)
    )
    assert saved.status_code == 201, saved.text
    synced = await client.post(f"/families/{a}/profile-sync", headers=_auth(token))
    assert synced.status_code == 200 and synced.json() == {"mirrored": 0}
    assert await _stored(b) == []


async def test_a_cloud_reading_copied_in_leaves_the_phones_reading(client, monkeypatch):
    monkeypatch.setattr(oh, "is_enabled", lambda provider: True)
    token, a, a_self, b, b_self, row_id = await _connected_elsewhere(
        client, "mirror-in@example.com"
    )
    await disconnect(row_id)
    row_id = await _make_integration(
        b, b_self, {"access_token": "AT"}, connected_by_user_id=await _creator_user_id(a)
    )
    await counted(client, a, _auth(token), [reading(a_self)])
    assert (await put(row_id, [sample(ago(1), 61)])).created == 1
    # The connection had not finished a pull when the phone's reading arrived, so B has both too.
    both = [("heart_rate", "Oura"), ("heart_rate", "Oura")]
    assert await _stored(a) == both and await _stored(b) == both
