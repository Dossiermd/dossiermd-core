import datetime
import json
import uuid

import pytest
from sqlalchemy import func, select

from app import db
from app.models.audit import AuditAction, AuditLog
from app.models.exercise import WorkoutSession
from app.models.measurement import ObservationSource
from app.models.sleep import SleepEntry
from app.security.boundary import family_cipher_scope, open_family_cipher
from app.security.principal import Principal
from app.services.exercise import (
    _apply_vendor_summary,
    create_workout_session,
    replace_workout_session,
)
from app.services.sleep import create_sleep_entry, decrypt_sleep, update_sleep_entry
from tests.test_sleep import _auth, _ctx, _night

WORKER = Principal.worker("cipher-scope-test")


async def _unwraps(session) -> int:
    return await session.scalar(
        select(func.count()).where(AuditLog.action == AuditAction.key_unwrap)
    )


async def test_cipher_scope_opens_once_or_reuses_the_callers_cipher(client):
    _, family, _ = await _ctx(client, f"scope-{uuid.uuid4().hex}@example.com")
    _, other, _ = await _ctx(client, f"scope-other-{uuid.uuid4().hex}@example.com")
    async with db.SessionLocal() as session:
        before = await _unwraps(session)
        async with family_cipher_scope(session, uuid.UUID(family), WORKER, reason="t"):
            pass
        assert await _unwraps(session) == before + 1  # no cipher given: one audited open
        async with open_family_cipher(session, uuid.UUID(family), WORKER, reason="t") as held:
            sealed = held.encrypt_str("still open", context=b"scope-test")
            for _ in range(3):
                async with family_cipher_scope(
                    session, uuid.UUID(family), WORKER, reason="t", cipher=held
                ) as reused:
                    assert reused is held
                assert held.decrypt_str(sealed, context=b"scope-test") == "still open"
            # Another family's cipher would seal this family's rows under the wrong DEK.
            with pytest.raises(PermissionError):
                async with family_cipher_scope(
                    session, uuid.UUID(other), WORKER, reason="t", cipher=held
                ):
                    pass
        assert await _unwraps(session) == before + 2


async def test_sleep_source_app_round_trip_and_patch_keeps_it(client):
    token, family, member = await _ctx(client, "activity-api-sleep@example.com")
    headers = _auth(token)
    response = await client.post(
        f"/families/{family}/sleep-entries",
        headers=headers,
        json=_night(member, source="device", source_app="Oura"),
    )
    assert response.status_code == 201, response.text
    row = response.json()
    assert row["source_app"] == "Oura"
    assert "vendor_sha256" not in row
    patched = await client.patch(
        f"/families/{family}/sleep-entries/{row['id']}",
        headers=headers,
        json={"journal": "My note"},
    )
    assert patched.status_code == 200
    assert patched.json()["source_app"] == "Oura"
    listed = await client.get(f"/families/{family}/sleep-entries", headers=headers)
    assert listed.json()[0]["source_app"] == "Oura"


async def test_workout_source_app_and_legacy_nulls(client):
    token, family, member = await _ctx(client, "activity-api-workout@example.com")
    body = {
        "member_id": member,
        "performed_on": "2024-01-15",
        "activity_type": "running",
        "source": "device",
        "source_app": "Oura",
        "title": "My run",
    }
    headers = _auth(token)
    response = await client.post(f"/families/{family}/workout-sessions", headers=headers, json=body)
    assert response.status_code == 201, response.text
    row = response.json()
    assert row["source_app"] == "Oura"
    assert row["external_id"] is None
    assert "vendor_sha256" not in row
    body.pop("source_app")
    updated = await client.put(
        f"/families/{family}/workout-sessions/{row['id']}", headers=headers, json=body
    )
    assert updated.status_code == 200
    assert updated.json()["source_app"] == "Oura"
    legacy = await client.post(f"/families/{family}/workout-sessions", headers=headers, json=body)
    assert legacy.json()["source_app"] is None
    assert legacy.json()["external_id"] is None


async def test_source_app_length_is_bounded(client):
    token, family, member = await _ctx(client, "activity-api-bound@example.com")
    for resource, body in (
        ("sleep-entries", _night(member, source_app="x" * 121)),
        (
            "workout-sessions",
            {"member_id": member, "performed_on": "2024-01-15", "source_app": "x" * 121},
        ),
    ):
        response = await client.post(
            f"/families/{family}/{resource}", headers=_auth(token), json=body
        )
        assert response.status_code == 422


def _routed(**changes) -> WorkoutSession:
    return WorkoutSession(
        has_route=True,
        total_distance_m=100.0,
        elevation_gain_m=10.0,
        moving_seconds=60,
        elevation_loss_m=5.0,
        break_count=1,
        **changes,
    )


def test_vendor_totals_win_and_bad_values_never_reach_tier0():
    ws = _routed()
    _apply_vendor_summary(
        ws, {"total_distance_m": float("inf"), "elevation_gain_m": -5, "moving_seconds": True}
    )
    assert (ws.total_distance_m, ws.elevation_gain_m, ws.moving_seconds) == (100.0, 10.0, 60)
    _apply_vendor_summary(ws, {"total_distance_m": 0, "elevation_gain_m": 0, "moving_seconds": 0})
    assert (ws.total_distance_m, ws.elevation_gain_m, ws.moving_seconds) == (0.0, 0.0, 0)
    assert (ws.elevation_loss_m, ws.break_count) == (5.0, 1)


def test_truncated_route_never_publishes_its_prefix_totals_as_the_session_totals():
    ws = _routed()
    _apply_vendor_summary(
        ws,
        {
            "total_distance_m": 12345,
            "elevation_gain_m": None,
            "moving_seconds": None,
            "route_truncated": True,
        },
    )
    assert (ws.total_distance_m, ws.elevation_gain_m, ws.moving_seconds) == (12345.0, None, None)
    assert (ws.elevation_loss_m, ws.break_count) == (None, None)


def test_a_routeless_vendor_correction_can_clear_a_total():
    ws = WorkoutSession(has_route=False, total_distance_m=5000.0)
    _apply_vendor_summary(
        ws, {"total_distance_m": None, "elevation_gain_m": None, "moving_seconds": None}
    )
    assert ws.total_distance_m is None


@pytest.mark.parametrize(
    "value", [10**400, -(10**400), float("nan"), float("inf"), float("-inf"), True, "12", -1, None]
)
@pytest.mark.parametrize("has_route,truncated", [(True, False), (True, True), (False, False)])
def test_malformed_vendor_totals_are_rejected_at_each_value(value, has_route, truncated):
    ws = _routed() if has_route else WorkoutSession(has_route=False)
    _apply_vendor_summary(
        ws,
        {
            "total_distance_m": 12345,
            "elevation_gain_m": value,
            "moving_seconds": 3600,
            "route_truncated": truncated,
        },
    )
    assert ws.total_distance_m == 12345.0
    assert ws.moving_seconds == 3600
    assert ws.elevation_gain_m == (10.0 if has_route and not truncated else None)


@pytest.mark.parametrize("name", ["total_distance_m", "elevation_gain_m", "moving_seconds"])
def test_huge_vendor_integer_never_escapes_summary_conversion(name):
    ws = _routed()
    _apply_vendor_summary(
        ws,
        {
            "total_distance_m": 5000,
            "elevation_gain_m": 50,
            "moving_seconds": 3600,
            name: 10**400,
            "route_truncated": True,
        },
    )
    assert getattr(ws, name) is None
    for other, expected in (
        ("total_distance_m", 5000.0),
        ("elevation_gain_m", 50.0),
        ("moving_seconds", 3600),
    ):
        if other != name:
            assert getattr(ws, other) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        (2_147_483_647, 2_147_483_647),
        (2_147_483_647.9, 2_147_483_647),
        (2_147_483_648, None),
        (10**30, None),
        (1e30, None),
    ],
)
@pytest.mark.parametrize("has_route,truncated", [(True, False), (True, True), (False, False)])
def test_vendor_moving_seconds_respects_storage_range(value, expected, has_route, truncated):
    ws = _routed()
    ws.has_route = has_route
    _apply_vendor_summary(
        ws,
        {
            "total_distance_m": 5000,
            "elevation_gain_m": 50,
            "moving_seconds": value,
            "route_truncated": truncated,
        },
    )
    assert ws.total_distance_m == 5000.0
    assert ws.elevation_gain_m == 50.0
    if expected is None and has_route and not truncated:
        expected = 60
    assert ws.moving_seconds == expected


@pytest.mark.parametrize("moving_seconds", [10**400, 10**30, 2_147_483_648])
async def test_canonical_activity_writes_share_one_cipher_and_preserve_vendor_metadata(
    client, moving_seconds
):
    _, family, member = await _ctx(client, "activity-api-canonical@example.com")
    family_id, member_id = uuid.UUID(family), uuid.UUID(member)
    async with db.SessionLocal() as session:
        before = await _unwraps(session)
        async with open_family_cipher(session, family_id, WORKER, reason="sync activities") as held:
            night = await create_sleep_entry(
                session,
                family_id=family_id,
                member_id=member_id,
                night_of=datetime.date(2024, 1, 15),
                payload={
                    "duration_min": 480,
                    "journal": "My night",
                    "vendor_sha256": "night-fingerprint",
                },
                principal=WORKER,
                source=ObservationSource.device,
                source_app="Oura",
                cipher=held,
            )
            await update_sleep_entry(
                session, entry=night, patch={"quality": 4}, principal=WORKER, cipher=held
            )
            night_payload = decrypt_sleep(held, night)
            assert night_payload["vendor_sha256"] == "night-fingerprint"
            assert night_payload["journal"] == "My night"
            assert night_payload["quality"] == 4
            assert night.source_app == "Oura"
            assert "source_app" not in night_payload

            made = await create_workout_session(
                session,
                family_id=family_id,
                data={
                    "member_id": member_id,
                    "performed_on": datetime.date(2024, 1, 15),
                    "source": "oura",
                    "source_app": "Oura",
                    "external_id": "oura:workout-1",
                    "elapsed_seconds": 3600,
                    "avg_hr": 130,
                    "max_hr": 170,
                    "calories": 350.5,
                    "tz_offset_min": 60,
                    "vendor_sha256": "workout-fingerprint",
                    "_pulled_summary": {
                        "total_distance_m": 5000,
                        "elevation_gain_m": 50,
                        "moving_seconds": moving_seconds,
                    },
                },
                principal=WORKER,
                cipher=held,
            )
            assert made["source_app"] == "Oura"
            assert made["external_id"] == "oura:workout-1"
            assert made["total_distance_m"] == 5000.0
            assert made["elevation_gain_m"] == 50.0
            assert made["moving_seconds"] is None
            assert "vendor_sha256" not in made
            ws = await session.get(WorkoutSession, made["id"])
            updated = await replace_workout_session(
                session,
                family_id=family_id,
                ws=ws,
                data={"title": "Patient title", "source_app": None},
                principal=WORKER,
                cipher=held,
            )
            assert updated["title"] == "Patient title"
            assert updated["source_app"] == "Oura"
            assert updated["external_id"] == "oura:workout-1"
            assert {
                key: updated[key]
                for key in ("elapsed_seconds", "avg_hr", "max_hr", "calories", "tz_offset_min")
            } == {
                "elapsed_seconds": 3600,
                "avg_hr": 130,
                "max_hr": 170,
                "calories": 350.5,
                "tz_offset_min": 60,
            }
            assert "vendor_sha256" not in updated
            raw = json.loads(
                held.decrypt_str(
                    ws.payload_ciphertext, context=ws.aad_context("payload_ciphertext")
                )
            )
            assert raw["vendor_sha256"] == "workout-fingerprint"
            assert "source_app" not in raw
        assert await _unwraps(session) == before + 1
        await session.commit()

    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, family_id, WORKER, reason="read stored activities"
        ) as held:
            stored_night = await session.get(SleepEntry, night.id)
            assert decrypt_sleep(held, stored_night)["vendor_sha256"] == "night-fingerprint"
            stored_workout = await session.get(WorkoutSession, made["id"])
            assert (
                stored_workout.total_distance_m,
                stored_workout.elevation_gain_m,
                stored_workout.moving_seconds,
            ) == (5000.0, 50.0, None)
            raw = json.loads(
                held.decrypt_str(
                    stored_workout.payload_ciphertext,
                    context=stored_workout.aad_context("payload_ciphertext"),
                )
            )
            assert raw["vendor_sha256"] == "workout-fingerprint"


async def test_existing_activity_writes_keep_their_audited_opens(client):
    _, family, member = await _ctx(client, "activity-api-opens@example.com")
    family_id, member_id = uuid.UUID(family), uuid.UUID(member)
    async with db.SessionLocal() as session:
        before = await _unwraps(session)
        night = await create_sleep_entry(
            session,
            family_id=family_id,
            member_id=member_id,
            night_of=datetime.date(2024, 1, 15),
            payload={"duration_min": 480},
            principal=WORKER,
        )
        assert await _unwraps(session) == before + 1
        await update_sleep_entry(
            session, entry=night, patch={"journal": "My note"}, principal=WORKER
        )
        assert await _unwraps(session) == before + 2
        made = await create_workout_session(
            session,
            family_id=family_id,
            data={"member_id": member_id, "performed_on": datetime.date(2024, 1, 15)},
            principal=WORKER,
        )
        assert await _unwraps(session) == before + 4
        ws = await session.get(WorkoutSession, made["id"])
        await replace_workout_session(
            session, family_id=family_id, ws=ws, data={"title": "Edited"}, principal=WORKER
        )
        assert await _unwraps(session) == before + 6
