import datetime as dt
import uuid
from dataclasses import replace

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import func, select

from app import db
from app.models.audit import AuditLog
from app.models.exercise import WorkoutSession
from app.models.integration import Integration
from app.models.sleep import SleepEntry
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.connector_activity import (
    PulledNight,
    PulledWorkout,
    SleepSegment,
    night_of,
    performed_on,
    upsert_pulled_night,
    upsert_pulled_workout,
)
from app.services.exercise import get_workout_route, list_workout_sessions
from app.services.profile_sync import lock_profile_families
from app.services.route_import import MAX_ROUTE_POINTS
from app.services.sleep import list_sleep_entries, update_sleep_entry
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.device_transport import open_families_on_the_server
from tests.test_oauth_sync import _creator_user_id
from tests.test_sleep import _auth, _ctx, _night
from tests.test_workout_route import _ROUTE

WORKER = Principal.worker("connector-test")
DATA_AUDITS = ("sleep_create", "sleep_update", "workout_create", "workout_update")


def night():
    start = dt.datetime.fromisoformat("2024-01-15T22:00:00-04:00")
    end = dt.datetime.fromisoformat("2024-01-16T00:30:00-05:00")
    return PulledNight(start, end, -240, 180, [SleepSegment("light", start, end)])


def workout():
    start = dt.datetime.fromisoformat("2024-01-15T23:30:00+02:00")
    return PulledWorkout(
        "oura:1",
        "running",
        "Evening run",
        start,
        start + dt.timedelta(hours=1),
        120,
        None,
        3600,
        5000.0,
        130,
        160,
        20.0,
        350.5,
        None,
    )


def ids(family, member, provider="oura"):
    return dict(
        family_id=uuid.UUID(family),
        member_id=uuid.UUID(member),
        provider=provider,
        principal=WORKER,
    )


async def audit_counts(session) -> dict[str, int]:
    rows = await session.execute(select(AuditLog.action, func.count()).group_by(AuditLog.action))
    return {getattr(action, "value", action): count for action, count in rows.all()}


def test_pulled_workout_route_truncation_defaults_and_survives_replacement():
    w = workout()
    assert w.route_truncated is False
    capped = replace(w, route_points=_ROUTE, route_truncated=True)
    assert capped.route_truncated is True
    assert replace(capped, distance_m=12345.0).route_truncated is True
    assert replace(capped, route_truncated=False).route_truncated is False


def test_dates_use_local_wake_and_start():
    assert night_of(night()) == dt.date(2024, 1, 16)
    w = replace(
        workout(), start=dt.datetime.fromisoformat("2024-01-15T23:30:00Z"), tz_offset_min=120
    )
    assert performed_on(w) == dt.date(2024, 1, 16)


async def test_frozen_connector_night_reaches_canonical_sleep_writer(client, frozen_app_clock):
    _, family, member = await _ctx(client, "frozen-connector-night@example.com")
    start = frozen_app_clock - dt.timedelta(hours=14)
    end = frozen_app_clock - dt.timedelta(hours=6)
    pulled = replace(
        night(),
        start=start,
        end=end,
        tz_offset_min=0,
        duration_min=480,
        stages=[SleepSegment("light", start, end)],
    )
    async with db.SessionLocal() as session:
        assert await upsert_pulled_night(session, night=pulled, **ids(family, member)) == "created"
        await session.commit()
    async with db.SessionLocal() as session:
        entry = await session.scalar(select(SleepEntry))
        assert entry.night_of == frozen_app_clock.date() and entry.source_app == "Oura"


async def test_same_source_night_updates_machine_fields_preserves_patient_fields(client):
    _, family, member = await _ctx(client, "seam-night@example.com")
    async with db.SessionLocal() as session:
        assert await upsert_pulled_night(session, night=night(), **ids(family, member)) == "created"
        entry = (await session.execute(select(SleepEntry))).scalar_one()
        before_id, before_ct = entry.id, entry.payload_ciphertext
        await update_sleep_entry(
            session,
            entry=entry,
            patch={"journal": "My note", "quality": 4, "nocturia": 1, "latency_min": 60},
            principal=WORKER,
        )
        corrected = replace(night(), duration_min=170)
        assert (
            await upsert_pulled_night(session, night=corrected, **ids(family, member)) == "updated"
        )
        rows = await list_sleep_entries(
            session,
            uuid.UUID(family),
            uuid.UUID(member),
            WORKER,
            start=dt.date(2024, 1, 1),
            end=dt.date(2024, 2, 1),
        )
        assert len(rows) == 1
        stored, payload = rows[0]
        assert stored.id == before_id and stored.payload_ciphertext != before_ct
        assert stored.source.value == "device" and stored.source_app == "Oura"
        assert payload["duration_min"] == 170
        assert payload["duration_basis"] == "device" and payload["latency_min"] == 60
        assert (payload["journal"], payload["quality"], payload["nocturia"]) == ("My note", 4, 1)
        assert payload["stages"][0]["stage"] == "light"
        await session.commit()


async def test_identical_night_replay_is_unchanged_and_writes_nothing(client):
    _, family, member = await _ctx(client, "seam-night-same@example.com")
    async with db.SessionLocal() as session:
        await upsert_pulled_night(session, night=night(), **ids(family, member))
        entry = (await session.execute(select(SleepEntry))).scalar_one()
        # The patient corrects a vendor-owned field; an identical replay must not revert it.
        await update_sleep_entry(
            session, entry=entry, patch={"duration_min": 175}, principal=WORKER
        )
        await session.commit()
        before_ct, before_audits = entry.payload_ciphertext, await audit_counts(session)
        assert (
            await upsert_pulled_night(session, night=night(), **ids(family, member)) == "unchanged"
        )
        await session.flush()
        after = await audit_counts(session)
        assert entry.payload_ciphertext == before_ct and entry not in session.dirty
        assert {a: after.get(a, 0) for a in DATA_AUDITS} == {
            a: before_audits.get(a, 0) for a in DATA_AUDITS
        }
        # The comparison read is the one boundary open, recorded like every other read.
        assert after.get("key_unwrap", 0) == before_audits.get("key_unwrap", 0) + 1
        _, payload = (
            await list_sleep_entries(
                session,
                uuid.UUID(family),
                uuid.UUID(member),
                WORKER,
                start=dt.date(2024, 1, 1),
                end=dt.date(2024, 2, 1),
            )
        )[0]
        assert payload["duration_min"] == 175


@pytest.mark.parametrize(
    "source,source_app",
    [
        ("manual", None),
        ("manual", "Oura"),  # typed in, whatever the label
        ("health_app", "Oura"),  # the phone's sync of the same ring
        ("device", "Health Connect"),
        ("device", "Polar"),
        ("device", None),  # other sources
    ],
)
async def test_every_other_night_wins_and_stays_byte_for_byte(client, source, source_app):
    # The parameters hold spaces and None, so the address is built from a uuid instead.
    token, family, member = await _ctx(client, f"seam-own-{uuid.uuid4().hex}@example.com")
    response = await client.post(
        f"/families/{family}/sleep-entries",
        headers=_auth(token),
        json=_night(member, source=source, source_app=source_app),
    )
    assert response.status_code == 201, response.text
    day = dt.date.fromisoformat(response.json()["night_of"])
    pulled = replace(
        night(),
        start=dt.datetime.combine(day - dt.timedelta(days=1), dt.time(23), dt.UTC),
        end=dt.datetime.combine(day, dt.time(7), dt.UTC),
        tz_offset_min=0,
    )
    async with db.SessionLocal() as session:
        entry = await session.get(SleepEntry, uuid.UUID(response.json()["id"]))
        before = entry.payload_ciphertext
        assert await upsert_pulled_night(session, night=pulled, **ids(family, member)) == "skipped"
        assert entry.payload_ciphertext == before
        assert (entry.source.value, entry.source_app) == (source, source_app)


async def test_patient_latency_compares_with_span_not_vendor_asleep_total(client):
    _, family, member = await _ctx(client, "seam-latency@example.com")
    async with db.SessionLocal() as session:
        await upsert_pulled_night(session, night=night(), **ids(family, member))
        entry = (await session.execute(select(SleepEntry))).scalar_one()
        await update_sleep_entry(session, entry=entry, patch={"latency_min": 175}, principal=WORKER)
        assert (
            await upsert_pulled_night(
                session, night=replace(night(), duration_min=170), **ids(family, member)
            )
            == "updated"
        )
        rows = await list_sleep_entries(
            session,
            uuid.UUID(family),
            uuid.UUID(member),
            WORKER,
            start=dt.date(2024, 1, 1),
            end=dt.date(2024, 2, 1),
        )
        assert rows[0][1]["duration_min"] == 170 and rows[0][1]["latency_min"] == 175


async def test_workout_replay_preserves_patient_fields(client):
    token, family, member = await _ctx(client, "seam-annotated@example.com")
    async with db.SessionLocal() as session:
        await upsert_pulled_workout(session, workout=workout(), **ids(family, member))
        await session.commit()
    rows = (await client.get(f"/families/{family}/workout-sessions", headers=_auth(token))).json()
    annotated = await client.put(
        f"/families/{family}/workout-sessions/{rows[0]['id']}",
        headers=_auth(token),
        json={
            "member_id": member,
            "performed_on": rows[0]["performed_on"],
            "activity_type": "running",
            "title": "Evening run",
            "notes": "Felt strong",
            "class_name": "Track club",
            "studio": "Stadium",
            "instructor": "Sam",
            "exercises": [
                {
                    "name": "Strides",
                    "measurement_type": "duration",
                    "sets": [{"duration_seconds": 60}],
                }
            ],
        },
    )
    assert annotated.status_code == 200, annotated.text
    assert annotated.json()["elapsed_seconds"] == 3600  # a PUT keeps server-owned keys
    async with db.SessionLocal() as session:
        corrected = replace(workout(), calories=371.0)
        assert (
            await upsert_pulled_workout(session, workout=corrected, **ids(family, member))
            == "updated"
        )
        await session.commit()
    row = (await client.get(f"/families/{family}/workout-sessions", headers=_auth(token))).json()[0]
    assert row["calories"] == 371.0
    assert (row["notes"], row["class_name"], row["studio"], row["instructor"]) == (
        "Felt strong",
        "Track club",
        "Stadium",
        "Sam",
    )
    assert [e["name"] for e in row["exercises"]] == ["Strides"]
    assert row["exercises"][0]["sets"][0]["duration_seconds"] == 60


async def test_identical_workout_replay_is_unchanged_and_never_replaces(client, monkeypatch):
    token, family, member = await _ctx(client, "seam-workout-same@example.com")
    from app.services import connector_activity as activity

    calls = []
    original = activity.replace_workout_session

    async def tracked(*args, **kwargs):
        calls.append(kwargs["ws"].id)
        return await original(*args, **kwargs)

    monkeypatch.setattr(activity, "replace_workout_session", tracked)
    async with db.SessionLocal() as session:
        await upsert_pulled_workout(session, workout=workout(), **ids(family, member))
        await session.commit()
    rows = (await client.get(f"/families/{family}/workout-sessions", headers=_auth(token))).json()
    renamed = await client.put(
        f"/families/{family}/workout-sessions/{rows[0]['id']}",
        headers=_auth(token),
        json={
            "member_id": member,
            "performed_on": rows[0]["performed_on"],
            "activity_type": "running",
            "title": "Hill repeats",
        },
    )
    assert renamed.status_code == 200
    async with db.SessionLocal() as session:
        ws = (await session.execute(select(WorkoutSession))).scalar_one()
        before_ct, before_audits = ws.payload_ciphertext, await audit_counts(session)
        assert (
            await upsert_pulled_workout(session, workout=workout(), **ids(family, member))
            == "unchanged"
        )
        await session.flush()
        after = await audit_counts(session)
        assert calls == [] and ws.payload_ciphertext == before_ct and ws not in session.dirty
        assert {a: after.get(a, 0) for a in DATA_AUDITS} == {
            a: before_audits.get(a, 0) for a in DATA_AUDITS
        }
        await session.commit()
    row = (await client.get(f"/families/{family}/workout-sessions", headers=_auth(token))).json()[0]
    assert row["title"] == "Hill repeats"  # the patient's rename survives an identical replay


async def test_changed_workout_calls_replace_and_keeps_identity_and_vendor_summary(
    client, monkeypatch
):
    _, family, member = await _ctx(client, "seam-workout@example.com")
    from app.services import connector_activity as activity

    calls = []
    original = activity.replace_workout_session

    async def tracked(*args, **kwargs):
        calls.append(kwargs["ws"].id)
        return await original(*args, **kwargs)

    monkeypatch.setattr(activity, "replace_workout_session", tracked)
    async with db.SessionLocal() as session:
        assert (
            await upsert_pulled_workout(session, workout=workout(), **ids(family, member))
            == "created"
        )
        ws = (await session.execute(select(WorkoutSession))).scalar_one()
        old_id = ws.id
        corrected = replace(
            workout(),
            title="Corrected run",
            distance_m=5500,
            calories=370,
            route_points=_ROUTE,
            moving_seconds=3000,
        )
        assert (
            await upsert_pulled_workout(session, workout=corrected, **ids(family, member))
            == "updated"
        )
        assert calls == [old_id]
        rows = (
            await list_workout_sessions(
                session, uuid.UUID(family), uuid.UUID(member), None, None, WORKER
            )
        ).items
        assert len(rows) == 1 and rows[0]["id"] == old_id
        row = rows[0]
        assert row["source"] == "oura" and row["source_app"] == "Oura"
        assert row["external_id"] == "oura:1" and row["title"] == "Corrected run"
        assert row["total_distance_m"] == 5500 and row["moving_seconds"] == 3000
        assert row["elapsed_seconds"] == 3600 and row["calories"] == 370
        assert (row["avg_hr"], row["max_hr"], row["elevation_gain_m"]) == (130, 160, 20)
        assert row["has_route"]
        assert (await get_workout_route(session, uuid.UUID(family), ws, WORKER))["points"] == _ROUTE
        async with open_family_cipher(
            session, uuid.UUID(family), WORKER, reason="check AAD"
        ) as cipher:
            with pytest.raises(InvalidTag):
                cipher.decrypt_str(ws.payload_ciphertext, context=b"workout_session:wrong")
        await session.commit()


@pytest.mark.parametrize("cut_by", ["mapper", "upsert"])
@pytest.mark.parametrize("vendor_totals", [False, True])
async def test_truncated_route_keeps_vendor_totals_or_clears_them(client, cut_by, vendor_totals):
    token, family, member = await _ctx(client, f"seam-cut-{cut_by}-{vendor_totals}@example.com")
    if cut_by == "mapper":  # the provider mapper already capped it and says so
        points, flagged = _ROUTE, True
    else:  # an over-long route the mapper didn't flag: the upsert cuts it and treats it as capped
        points = (_ROUTE * (MAX_ROUTE_POINTS // len(_ROUTE) + 1))[: MAX_ROUTE_POINTS + 1]
        flagged = False
    w = replace(
        workout(),
        external_id="polar:1",
        route_points=points,
        route_truncated=flagged,
        distance_m=12345.0 if vendor_totals else None,
        elevation_gain_m=180.0 if vendor_totals else None,
        moving_seconds=1800 if vendor_totals else None,
    )
    async with db.SessionLocal() as session:
        assert (
            await upsert_pulled_workout(session, workout=w, **ids(family, member, "polar"))
            == "created"
        )
        await session.commit()
    row = (await client.get(f"/families/{family}/workout-sessions", headers=_auth(token))).json()[0]
    assert row["has_route"] is True
    expected = (12345, 180, 1800) if vendor_totals else (None, None, None)
    assert (row["total_distance_m"], row["elevation_gain_m"], row["moving_seconds"]) == expected
    assert row["elevation_loss_m"] is None and row["break_count"] is None
    route = (
        await client.get(
            f"/families/{family}/workout-sessions/{row['id']}/route", headers=_auth(token)
        )
    ).json()["points"]
    assert len(route) <= MAX_ROUTE_POINTS


async def test_workout_same_start_distinct_ids_and_sources_do_not_collide(client):
    _, family, member = await _ctx(client, "seam-identities@example.com")
    async with db.SessionLocal() as session:
        for provider, external in (("oura", "oura:1"), ("oura", "oura:2"), ("polar", "oura:1")):
            assert (
                await upsert_pulled_workout(
                    session,
                    workout=replace(workout(), external_id=external),
                    **ids(family, member, provider),
                )
                == "created"
            )
        assert len((await session.execute(select(WorkoutSession))).scalars().all()) == 3


async def test_the_fingerprint_ignores_the_route_but_a_first_route_is_an_update(client):
    _, family, member = await _ctx(client, f"seam-route-{uuid.uuid4().hex}@example.com")
    async with db.SessionLocal() as session:
        bare = workout()
        routed = replace(bare, route_points=_ROUTE)
        assert await upsert_pulled_workout(session, workout=bare, **ids(family, member)) == (
            "created"
        )
        # Same vendor record, now with its route: the fingerprint matches, the route is new.
        assert await upsert_pulled_workout(session, workout=routed, **ids(family, member)) == (
            "updated"
        )
        assert await upsert_pulled_workout(session, workout=routed, **ids(family, member)) == (
            "unchanged"
        )
        # A later listing that defers the route (or flags a cut) is still the same record,
        # and never drops the stored route.
        for again in (bare, replace(routed, route_truncated=True)):
            assert await upsert_pulled_workout(session, workout=again, **ids(family, member)) == (
                "unchanged"
            )
        ws = (await session.execute(select(WorkoutSession))).scalar_one()
        assert ws.has_route
        assert (await get_workout_route(session, uuid.UUID(family), ws, WORKER))["points"] == _ROUTE
        await session.commit()


@pytest.mark.parametrize("route_truncated", [False, True])
@pytest.mark.parametrize("vendor_totals", [False, True])
async def test_first_route_preserves_patient_edits_until_vendor_changes(
    client, route_truncated, vendor_totals
):
    token, family, member = await _ctx(
        client, f"seam-route-edits-{route_truncated}-{vendor_totals}@example.com"
    )
    bare = replace(
        workout(),
        distance_m=5000.0 if vendor_totals else None,
        elevation_gain_m=20.0 if vendor_totals else None,
    )
    async with db.SessionLocal() as session:
        assert (
            await upsert_pulled_workout(session, workout=bare, **ids(family, member)) == "created"
        )
        ws = (await session.execute(select(WorkoutSession))).scalar_one()
        session_id = ws.id
        await session.commit()
    edits = {
        "member_id": member,
        "performed_on": "2024-01-16",
        "activity_type": "cycling",
        "status": "in_progress",
        "started_at": "2024-01-16T22:00:00Z",
        "ended_at": None,
        "source_app": "My bike computer",
        "title": "Hill repeats",
        "duration_min": 45.0,
        "notes": "Felt strong",
        "class_name": "Track club",
        "studio": "Stadium",
        "instructor": "Sam",
        "exercises": [
            {
                "name": "Hill climb",
                "measurement_type": "distance_duration",
                "sets": [{"distance_m": 1500.0, "duration_seconds": 600}],
            }
        ],
    }
    edited = await client.put(
        f"/families/{family}/workout-sessions/{session_id}",
        headers=_auth(token),
        json=edits,
    )
    assert edited.status_code == 200, edited.text
    routed = replace(bare, route_points=_ROUTE, route_truncated=route_truncated)
    async with db.SessionLocal() as session:
        assert (
            await upsert_pulled_workout(session, workout=routed, **ids(family, member)) == "updated"
        )
        row = (
            await list_workout_sessions(
                session, uuid.UUID(family), uuid.UUID(member), None, None, WORKER
            )
        ).items[0]
        assert row["id"] == session_id and row["has_route"] is True
        ws = await session.get(WorkoutSession, session_id)
        assert (await get_workout_route(session, uuid.UUID(family), ws, WORKER))["points"] == _ROUTE
        assert row["title"] == "Hill repeats"
        for key, value in edits.items():
            if key == "exercises":
                exercise = row[key][0]
                assert exercise["name"] == "Hill climb"
                assert exercise["measurement_type"] == "distance_duration"
                assert exercise["sets"][0]["distance_m"] == 1500.0
                assert exercise["sets"][0]["duration_seconds"] == 600
            elif key == "member_id":
                assert str(row[key]) == value
            elif key == "performed_on":
                assert row[key] == dt.date(2024, 1, 16)
            elif key == "started_at":
                assert row[key].replace(tzinfo=dt.UTC) == dt.datetime(
                    2024, 1, 16, 22, tzinfo=dt.UTC
                )
            else:
                assert row[key] == value
        if vendor_totals:
            assert (row["total_distance_m"], row["elevation_gain_m"]) == (5000.0, 20.0)
        elif route_truncated:
            assert row["total_distance_m"] is None and row["elevation_gain_m"] is None
        else:
            assert 150 < row["total_distance_m"] < 280 and row["elevation_gain_m"] == 5.0
        if route_truncated:
            assert row["moving_seconds"] is None
            assert row["elevation_loss_m"] is None and row["break_count"] is None
        else:
            assert row["moving_seconds"] == 120
            assert row["elevation_loss_m"] == 3.0 and row["break_count"] == 1
        assert (
            await upsert_pulled_workout(session, workout=routed, **ids(family, member))
            == "unchanged"
        )
        corrected = replace(routed, calories=371.0)
        assert (
            await upsert_pulled_workout(session, workout=corrected, **ids(family, member))
            == "updated"
        )
        row = (
            await list_workout_sessions(
                session, uuid.UUID(family), uuid.UUID(member), None, None, WORKER
            )
        ).items[0]
        assert row["title"] == "Evening run" and row["calories"] == 371.0
        assert row["performed_on"] == dt.date(2024, 1, 15)
        assert row["activity_type"] == "running" and row["status"] == "completed"
        assert row["started_at"] == bare.start and row["ended_at"] == bare.end
        assert row["duration_min"] == 60.0 and row["source_app"] == "Oura"
        for key in ("notes", "class_name", "studio", "instructor"):
            assert row[key] == edits[key]
        assert row["exercises"][0]["sets"][0]["distance_m"] == 1500.0
        await session.commit()


SINCE_ALL = dt.datetime(2024, 1, 1, tzinfo=dt.UTC)  # older than every factory item


def oura_integration(family, member, **fields):
    return Integration(
        family_id=uuid.UUID(family),
        member_id=uuid.UUID(member),
        provider="oura",
        credentials_ciphertext=b"",
        **fields,
    )


async def test_activity_persistence_counts_and_isolates_a_database_failure(client, monkeypatch):
    _, family, member = await _ctx(client, "activity-persist@example.com")
    from sqlalchemy import text

    from app.services import oauth_health as oh

    original = oh.upsert_pulled_workout

    async def fail_bad(session, **kwargs):
        if kwargs["workout"].external_id == "oura:bad":
            await session.execute(text("INSERT INTO phase4_missing_table VALUES (1)"))
        return await original(session, **kwargs)

    monkeypatch.setattr(oh, "upsert_pulled_workout", fail_bad)
    async with db.SessionLocal() as session:
        integration = oura_integration(family, member)
        result = oh.FetchResult(
            samples=[],
            failures=[],
            nights=[night()],
            workouts=[workout(), replace(workout(), external_id="oura:bad")],
        )
        nights, workouts = await oh._persist_pulled_activities(
            session, integration=integration, principal=WORKER, result=result, since=SINCE_ALL
        )
        assert (nights.created, workouts.created) == (1, 1)
        assert result.failures == ["workouts:persist"]
        assert len((await session.execute(select(WorkoutSession))).scalars().all()) == 1
        # The same night again is unchanged, never a second row.
        again = oh.FetchResult(samples=[], failures=[], nights=[night()])
        nights, _ = await oh._persist_pulled_activities(
            session, integration=integration, principal=WORKER, result=again, since=SINCE_ALL
        )
        assert (nights.created, nights.updated, nights.unchanged) == (0, 0, 1)
        await session.commit()


async def test_an_unreadable_stored_workout_fails_only_its_own_item(client, monkeypatch):
    """The sync still stores its readings, its night and the other workout."""
    from app.models.measurement import Measurement, MetricType
    from app.services import oauth_health as oh
    from app.services.health_import import ImportedSample

    _, family, member = await _ctx(client, "activity-unreadable@example.com")
    monkeypatch.setattr(oh, "_now", lambda: dt.datetime(2024, 2, 1, tzinfo=dt.UTC))
    open_families_on_the_server(monkeypatch.setattr)  # as in a sync the person asks for
    bad = replace(workout(), external_id="oura:bad")

    async def load(*args):
        return {
            "access_token": "test",
            "expires_at": "2030-01-01T00:00:00Z",
            oh.DEDUP_KEY: "A" * 43,  # every stored grant has one
        }

    async def fresh(client, provider, bundle):
        return bundle

    async def fetch(client, provider, token, since, until, *, scopes=None):
        at = dt.datetime(2024, 1, 20, 8, tzinfo=dt.UTC)
        return oh.FetchResult(
            samples=[ImportedSample(MetricType.heart_rate, 60, None, "bpm", at, None, None)],
            failures=[],
            nights=[night()],
            workouts=[bad, workout()],
        )

    monkeypatch.setattr(oh, "_load_bundle", load)
    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with db.SessionLocal() as session:
        await upsert_pulled_workout(session, workout=bad, **ids(family, member))
        stored = (await session.execute(select(WorkoutSession))).scalar_one()
        blob = stored.payload_ciphertext
        stored.payload_ciphertext = damaged = blob[:-1] + bytes([blob[-1] ^ 1])
        await session.commit()
    async with db.SessionLocal() as session:
        integration = oura_integration(
            family,
            member,
            reading_count=0,
            connected_by_user_id=await _creator_user_id(family, session=session),
        )
        await lock_profile_families(
            session,
            source_family_ids={integration.family_id},
            acting_user_id=integration.connected_by_user_id,
        )
        session.add(integration)
        await session.flush()
        await oh.sync_oauth_integration(session, integration, WORKER)
        assert integration.last_error == "partial: workouts:persist"
        await session.commit()
        assert len((await session.scalars(select(Measurement))).all()) == 1
        assert len((await session.scalars(select(SleepEntry))).all()) == 1
        payloads = {
            row.external_id: row.payload_ciphertext
            for row in await session.scalars(select(WorkoutSession))
        }
        assert len(payloads) == 2 and payloads["oura:bad"] == damaged


@pytest.mark.filterwarnings("error::RuntimeWarning")
async def test_a_savepoint_that_cannot_open_never_starts_the_write(monkeypatch):
    from sqlalchemy.exc import OperationalError

    from app.services import oauth_health as oh
    from app.services.connector_ingest import PulledCounts

    class Broken:
        def begin_nested(self):
            raise OperationalError("SAVEPOINT", {}, Exception("gone"))

    started = []

    async def write(*args, **kwargs):
        started.append(True)
        return "created"

    monkeypatch.setattr(oh, "upsert_pulled_night", write)
    result, counts = oh.FetchResult([], []), PulledCounts()
    identity = {"family_id": uuid.uuid4(), "member_id": uuid.uuid4(), "provider": "oura"}
    await oh._persist_one(
        Broken(), result, counts, night(), **identity, principal=WORKER, cipher=None
    )
    assert result.failures == ["nights:persist"] and not started and counts.created == 0


async def test_canonical_value_errors_are_skipped_and_never_hold_the_cursor(client):
    _, family, member = await _ctx(client, "activity-skipped@example.com")
    from app.services import oauth_health as oh

    async with db.SessionLocal() as session:
        await upsert_pulled_night(session, night=night(), **ids(family, member))
        entry = (await session.execute(select(SleepEntry))).scalar_one()
        # The patient latency (175) fits the 210-minute interval, even after the
        # vendor corrects the independently recorded asleep total to 170.
        await update_sleep_entry(session, entry=entry, patch={"latency_min": 175}, principal=WORKER)
        # SleepEntryCreate rejects an offset beyond +14:00 with a ValidationError (a ValueError).
        later = replace(
            night(),
            start=dt.datetime(2024, 1, 20, 23, tzinfo=dt.UTC),
            end=dt.datetime(2024, 1, 21, 6, tzinfo=dt.UTC),
            tz_offset_min=900,
            stages=[],
        )
        result = oh.FetchResult(
            samples=[], failures=[], nights=[replace(night(), duration_min=170), later]
        )
        nights, _ = await oh._persist_pulled_activities(
            session,
            integration=oura_integration(family, member),
            principal=WORKER,
            result=result,
            since=SINCE_ALL,
        )
        assert (nights.skipped, nights.created, nights.updated) == (1, 0, 1)
        assert result.failures == []
        assert len((await session.execute(select(SleepEntry))).scalars().all()) == 1


@pytest.mark.parametrize("failures,unavailable", [([], []), ([], ["workout"]), (["workout"], [])])
async def test_sync_persists_activities_and_advances_only_a_complete_window(
    client,
    monkeypatch,
    failures,
    unavailable,
):
    # The parameters are lists (brackets, quotes), so the address is built from a uuid.
    _, family, member = await _ctx(client, f"activity-sync-{uuid.uuid4().hex}@example.com")
    from app.services import oauth_health as oh

    captured = dt.datetime(2024, 2, 1, tzinfo=dt.UTC)
    cursor = dt.datetime(2024, 1, 17, tzinfo=dt.UTC)
    monkeypatch.setattr(oh, "_now", lambda: captured)

    async def load(*args):
        return {"access_token": "test", "expires_at": "2030-01-01T00:00:00Z"}

    async def store(*args):
        return None

    async def fresh(client, provider, bundle):
        return bundle

    async def fetch(client, provider, token, since, until, *, scopes=None):
        assert until == captured
        return oh.FetchResult(
            samples=[],
            failures=list(failures),
            unavailable=list(unavailable),
            nights=[night()],
            workouts=[workout()],
        )

    monkeypatch.setattr(oh, "_load_bundle", load)
    monkeypatch.setattr(oh, "store_bundle", store)
    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with db.SessionLocal() as session:
        integration = oura_integration(
            family,
            member,
            last_synced_at=cursor,
            reading_count=0,
            unavailable="vO2_max",
            connected_by_user_id=await _creator_user_id(family, session=session),
        )
        await lock_profile_families(
            session,
            source_family_ids={integration.family_id},
            acting_user_id=integration.connected_by_user_id,
        )
        session.add(integration)
        await session.flush()
        await oh.sync_oauth_integration(session, integration, WORKER)
        assert len((await session.execute(select(SleepEntry))).scalars().all()) == 1
        assert len((await session.execute(select(WorkoutSession))).scalars().all()) == 1
        assert integration.last_synced_at.replace(tzinfo=dt.UTC) == (
            cursor if failures else captured
        )
        assert integration.status == ("error" if failures else "active")
        assert integration.last_error == ("partial: workout" if failures else None)
        # Persisted only from a complete pull; a partial one keeps the previous value.
        assert integration.unavailable == (
            "vO2_max" if failures else (",".join(unavailable) or None)
        )
        await session.commit()


def shifted(item, days):
    """The factory night/workout moved ``days`` later (a workout also gets its own id)."""
    delta = dt.timedelta(days=days)
    if isinstance(item, PulledNight):
        return replace(
            item,
            start=item.start + delta,
            end=item.end + delta,
            stages=[replace(s, start=s.start + delta, end=s.end + delta) for s in item.stages],
        )
    return replace(item, external_id=f"oura:{days}", start=item.start + delta, end=item.end + delta)


async def test_a_replayed_window_opens_the_boundary_once_or_not_at_all(client):
    _, family, member = await _ctx(client, f"activity-unwrap-{uuid.uuid4().hex}@example.com")
    from app.services import oauth_health as oh

    integration = oura_integration(family, member)
    pulled = oh.FetchResult(
        samples=[],
        failures=[],
        nights=[shifted(night(), d) for d in (0, 1)],
        workouts=[shifted(workout(), d) for d in (0, 1, 2)],
    )
    async with db.SessionLocal() as session:
        for since, outcome, opens in (
            (SINCE_ALL, "created", 1),  # five new rows, one boundary open
            (SINCE_ALL, "unchanged", 1),  # all compared inside the window, still one open
            (dt.datetime(2024, 2, 1, tzinfo=dt.UTC), "unchanged", 0),  # all stored and older
        ):
            before = (await audit_counts(session)).get("key_unwrap", 0)
            nights, workouts = await oh._persist_pulled_activities(
                session, integration=integration, principal=WORKER, result=pulled, since=since
            )
            assert (getattr(nights, outcome), getattr(workouts, outcome)) == (2, 3)
            assert (await audit_counts(session)).get("key_unwrap", 0) - before == opens
        assert pulled.failures == []
        await session.commit()


async def test_a_stored_routeless_workout_before_since_still_takes_its_route(client):
    # Contract Tier-0 pre-skip: a stored row WITHOUT a route is never pre-skipped when its
    # replay carries route_points — phases 5 and 6 attach budget-deferred routes this way.
    _, family, member = await _ctx(client, f"activity-late-route-{uuid.uuid4().hex}@example.com")
    from app.services import oauth_health as oh

    integration = oura_integration(family, member)
    later = dt.datetime(2024, 2, 1, tzinfo=dt.UTC)  # after the workout's start
    routed = replace(workout(), route_points=_ROUTE)
    async with db.SessionLocal() as session:
        for result_workout, since, outcome in (
            (workout(), SINCE_ALL, "created"),
            (routed, later, "updated"),  # older than since, but its first route: not skipped
            (routed, later, "unchanged"),  # stored with its route now: pre-skipped
        ):
            _, workouts = await oh._persist_pulled_activities(
                session,
                integration=integration,
                principal=WORKER,
                result=oh.FetchResult(samples=[], failures=[], workouts=[result_workout]),
                since=since,
            )
            assert getattr(workouts, outcome) == 1
        ws = (await session.execute(select(WorkoutSession))).scalar_one()
        assert ws.has_route
        assert (await get_workout_route(session, uuid.UUID(family), ws, WORKER))["points"] == _ROUTE
        await session.commit()


def test_unavailable_column_sorts_dedups_and_never_cuts_a_name():
    from app.services import oauth_health as oh

    assert oh.unavailable_column([]) is None
    assert oh.unavailable_column(["workout", "daily_spo2", "workout"]) == "daily_spo2,workout"
    names = [f"endpoint_{i:03d}" for i in range(40)]  # 40 x 12 characters: far over 200
    joined = oh.unavailable_column(names)
    assert joined is not None and len(joined) <= 200  # Integration.unavailable is String(200)
    assert all(name in names for name in joined.split(","))


# Never "fitbit": this drives the real sync, which retires a legacy Fitbit bundle on the real
# clock after 2026-10-30 (the Fitbit stop-gap) and would record nothing.
@pytest.mark.parametrize("provider", ["oura", "withings", "polar"])
async def test_sync_records_changed_resources_and_a_replay_records_none(
    client, monkeypatch, provider
):
    from app.services import oauth_health as oh
    from tests.hub_helpers import enable_flag

    _, family, member = await _ctx(client, f"activity-resources-{uuid.uuid4().hex}@example.com")
    if provider == "polar":
        await enable_flag("integration_polar")

    async def load(*args):
        bundle = {"access_token": "test", "expires_at": "2030-01-01T00:00:00Z"}
        if provider == "polar":
            # Already registered (phase 1's receipt), so the sync makes no registration call;
            # x_user_id may be stored as a string, the receipt is the parsed int.
            bundle |= {"x_user_id": "42", "polar_registered_user_id": 42}
        return bundle

    async def store(*args):
        return None

    async def fresh(client, provider, bundle):
        return bundle

    async def fetch(client, provider_key, token, since, until, *, scopes=None):
        return oh.FetchResult(
            samples=[],
            failures=[],
            nights=[night()],
            workouts=[replace(workout(), external_id=f"{provider}:resources")],
        )

    monkeypatch.setattr(oh, "_load_bundle", load)
    monkeypatch.setattr(oh, "store_bundle", store)
    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with db.SessionLocal() as session:
        integration = Integration(
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member),
            provider=provider,
            credentials_ciphertext=b"",
            reading_count=0,
            connected_by_user_id=await _creator_user_id(family, session=session),
        )
        await lock_profile_families(
            session,
            source_family_ids={integration.family_id},
            acting_user_id=integration.connected_by_user_id,
        )
        session.add(integration)
        await session.flush()
        created = await oh.sync_oauth_integration(session, integration, WORKER)
        assert oh.sync_resources(integration, created) == (
            "sleep",
            "workouts",
            "notifications",
            "integrations",
        )
        created = await oh.sync_oauth_integration(session, integration, WORKER)
        assert oh.sync_resources(integration, created) == ("integrations",)
        await session.commit()


async def test_sync_resources_include_corrected_activities_and_exclude_identical_replays(
    client, monkeypatch
):
    from app.services import oauth_health as oh

    _, family, member = await _ctx(client, f"activity-corrections-{uuid.uuid4().hex}@example.com")
    captured = dt.datetime(2024, 1, 17, tzinfo=dt.UTC)
    monkeypatch.setattr(oh, "_now", lambda: captured)

    async def load(*args):
        return {"access_token": "test", "expires_at": "2030-01-01T00:00:00Z"}

    async def store(*args):
        return None

    async def fresh(client, provider, bundle):
        return bundle

    initial = oh.FetchResult(samples=[], failures=[], nights=[night()], workouts=[workout()])

    async def fetch(client, provider, token, since, until, *, scopes=None):
        assert provider == "oura" and until == captured
        return pulled

    monkeypatch.setattr(oh, "_load_bundle", load)
    monkeypatch.setattr(oh, "store_bundle", store)
    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with db.SessionLocal() as session:
        integration = oura_integration(
            family,
            member,
            reading_count=0,
            connected_by_user_id=await _creator_user_id(family, session=session),
        )
        await lock_profile_families(
            session,
            source_family_ids={integration.family_id},
            acting_user_id=integration.connected_by_user_id,
        )
        session.add(integration)
        await session.flush()
        corrected = oh.FetchResult(
            samples=[],
            failures=[],
            nights=[replace(night(), duration_min=170)],
            workouts=[replace(workout(), distance_m=5500)],
        )
        for result, expected in (
            (initial, ("sleep", "workouts", "notifications", "integrations")),
            (corrected, ("sleep", "workouts", "notifications", "integrations")),
            (corrected, ("integrations",)),
        ):
            pulled = result
            created = await oh.sync_oauth_integration(session, integration, WORKER)
            assert created == 0
            assert oh.sync_resources(integration, created) == expected
        entries = await list_sleep_entries(
            session,
            uuid.UUID(family),
            uuid.UUID(member),
            WORKER,
            start=dt.date(2024, 1, 15),
            end=dt.date(2024, 1, 17),
        )
        assert len(entries) == 1 and entries[0][1]["duration_min"] == 170
        ws = (await session.execute(select(WorkoutSession))).scalar_one()
        assert ws.total_distance_m == 5500
        await session.commit()


@pytest.mark.parametrize("lands", ["mid_pull", "before_tail"])
async def test_a_sync_running_when_a_reconnect_lands_never_overwrites_it(
    client, monkeypatch, lands
):
    from sqlalchemy import update

    from app.services import oauth_health as oh

    _, family, member = await _ctx(client, f"activity-race-{uuid.uuid4().hex}@example.com")
    original_persist = oh._persist_pulled_activities
    async with db.SessionLocal() as session:
        integration = oura_integration(
            family,
            member,
            last_synced_at=dt.datetime(2024, 1, 17, tzinfo=dt.UTC),
            unavailable="workout",
            connected_by_user_id=await _creator_user_id(family, session=session),
        )
        await lock_profile_families(
            session,
            source_family_ids={integration.family_id},
            acting_user_id=integration.connected_by_user_id,
        )
        session.add(integration)
        await session.flush()
        old = {"access_token": "old-grant", "expires_at": "2030-01-01T00:00:00Z"}
        await oh.store_bundle(session, integration, old, WORKER)
        await session.commit()

        async def reconnect():
            await lock_profile_families(
                session,
                source_family_ids={integration.family_id},
                acting_user_id=integration.connected_by_user_id,
            )
            sealed = await oh.seal_bundle(session, integration, {"access_token": "new"}, WORKER)
            await session.execute(
                update(Integration)
                .where(Integration.id == integration.id)
                .values(credentials_ciphertext=sealed, last_synced_at=None, unavailable=None)
                .execution_options(synchronize_session=False)
            )

        async def fresh(client, provider, bundle):
            return {**bundle, "access_token": "old-grant-refreshed"}  # a mid-sync rotation

        async def fetch(client, provider, token, since, until, *, scopes=None):
            if lands == "mid_pull":
                await reconnect()
            return oh.FetchResult(samples=[], failures=[], nights=[night()])

        async def late_reconnect(*args, **kwargs):
            outcome = await original_persist(*args, **kwargs)
            if lands == "before_tail":  # after this sync persisted its rows
                await reconnect()
            return outcome

        monkeypatch.setattr(oh, "ensure_fresh", fresh)
        monkeypatch.setattr(oh, "fetch_readings", fetch)
        monkeypatch.setattr(oh, "_persist_pulled_activities", late_reconnect)
        await oh.sync_oauth_integration(session, integration, WORKER)
        bundle = await oh._load_bundle(session, integration, WORKER)
        assert bundle["access_token"] == "new"  # never the old or the rotated old grant
        assert integration.last_synced_at is None and integration.unavailable is None
        nights = (await session.execute(select(SleepEntry))).scalars().all()
        assert len(nights) == (0 if lands == "mid_pull" else 1)
        await session.commit()


async def test_sync_takes_crypto_lock_before_any_guarded_integration_update(client, monkeypatch):
    from sqlalchemy import event

    from app.security import locks
    from app.services import oauth_health as oh

    _, family, member = await _ctx(client, "sleep-sync-lock-order@example.com")
    bundle = {"access_token": "synthetic", "expires_at": "2030-01-01T00:00:00Z"}
    async with db.SessionLocal() as session:
        integration = oura_integration(family, member)
        session.add(integration)
        await session.flush()
        await oh.store_bundle(session, integration, bundle, WORKER)
        await session.commit()
        held, writes = False, []
        real_lock = locks.acquire_family_crypto_lock

        async def lock(s, fid, **kwargs):
            nonlocal held
            result = await real_lock(s, fid, **kwargs)
            held = result
            return result

        def inspect_write(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("UPDATE INTEGRATIONS"):
                writes.append(held)

        async def fresh(*args):
            return bundle

        async def fetch(*args, **kwargs):
            return oh.FetchResult([], [], nights=[night()])

        monkeypatch.setattr(locks, "acquire_family_crypto_lock", lock)
        monkeypatch.setattr(oh, "acquire_family_crypto_lock", lock, raising=False)
        # The audit's final phase takes the family set through lock_profile_families, whose
        # sorted crypto locks come from the inbound-mail retention module.
        from app.services.inbound_mail import retention

        monkeypatch.setattr(retention, "acquire_family_crypto_lock", lock)
        monkeypatch.setattr(oh, "ensure_fresh", fresh)
        monkeypatch.setattr(oh, "fetch_readings", fetch)
        engine = session.bind.sync_engine
        event.listen(engine, "before_cursor_execute", inspect_write)
        try:
            await oh.sync_oauth_integration(session, integration, WORKER)
        finally:
            event.remove(engine, "before_cursor_execute", inspect_write)
        assert writes and all(writes), (
            "Integration row writes must follow the real family-lock call"
        )
