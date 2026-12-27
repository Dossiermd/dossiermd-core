"""A cloud connector never brings back a night or workout the person deleted, and a pull that
skipped a row lets the phone supply that kind.

Every sync re-reads the last days and a reconnect re-reads the whole backfill window, so a
deleted row was written again. And a skipped malformed row left its kind cloud-covered, so the
phone's copy was refused and the night or workout existed nowhere.
"""

import datetime as dt
import json
import uuid
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import func, select

from app import db
from app.models.exercise import WorkoutSession
from app.models.integration import ConnectorDeletion, Integration
from app.models.measurement import ObservationSource
from app.models.sleep import SleepEntry
from app.security.principal import Principal
from app.services import oauth_health as oh
from app.services.connector_activity import night_of
from tests.test_connector_activity import night, workout
from tests.test_device_precedence import (  # noqa: F401 — _providers_enabled is autouse
    _auth,
    _ctx,
    _providers_enabled,
    ago,
    covered_kinds,
    reconnect,
    set_row,
    singleton,
)
from tests.test_oauth_sync import _creator_user_id, _make_integration

BUNDLES = {
    "oura": {"access_token": "AT"},
    "strava": {"access_token": "AT"},
    "polar": {"access_token": "AT", "x_user_id": 42, "polar_registered_user_id": 42},
}


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    monkeypatch.setattr(oh, "is_enabled", lambda provider: True)

    async def fresh(client, provider, bundle):
        return bundle

    monkeypatch.setattr(oh, "ensure_fresh", fresh)


async def connection(unit: str, member: str, provider: str) -> uuid.UUID:
    row_id = await _make_integration(
        unit,
        member,
        BUNDLES[provider],
        provider,
        connected_by_user_id=await _creator_user_id(unit),
    )
    await set_row(row_id, connected_at=ago(5), registration_confirmed_at=ago(5))
    return row_id


def recent_night():
    end = ago(0.5)
    start = end - dt.timedelta(hours=8)
    return replace(night(), start=start, end=end, tz_offset_min=0, duration_min=420, stages=[])


def recent_workout(provider: str):
    start = ago(0.6)
    return replace(
        workout(),
        external_id=f"{provider}:1",
        start=start,
        end=start + dt.timedelta(hours=1),
        tz_offset_min=0,
    )


async def sync(monkeypatch, row_id: uuid.UUID, **pulled) -> Integration:
    """One sync of ``row_id`` whose vendor answers exactly ``pulled``."""
    result = oh.FetchResult(samples=[], failures=pulled.pop("failures", []), **pulled)
    monkeypatch.setattr(oh, "fetch_readings", AsyncMock(return_value=result))
    return await run_sync(row_id)


async def run_sync(row_id: uuid.UUID) -> Integration:
    async with db.SessionLocal() as session:
        row = await session.get(Integration, row_id)
        await oh.sync_oauth_integration(session, row, Principal.worker("test"))
        await session.commit()
        await session.refresh(row)
        return row


async def rows(model) -> list:
    async with db.SessionLocal() as session:
        return list((await session.scalars(select(model))).all())


@pytest.mark.parametrize("provider", ["oura", "polar"])
async def test_a_deleted_night_and_workout_stay_deleted(client, monkeypatch, provider):
    token, unit, member = await _ctx(client, f"deleted-{provider}@example.com")
    row_id = await connection(unit, member, provider)

    def pulled():
        return {"nights": [recent_night()], "workouts": [recent_workout(provider)]}

    await sync(monkeypatch, row_id, **pulled())
    (stored_night,), (stored_workout,) = await rows(SleepEntry), await rows(WorkoutSession)
    for path in (f"sleep-entries/{stored_night.id}", f"workout-sessions/{stored_workout.id}"):
        response = await client.delete(f"/families/{unit}/{path}", headers=_auth(token))
        assert response.status_code == 204, response.text

    row = await sync(monkeypatch, row_id, **pulled())
    assert await rows(SleepEntry) == [] and await rows(WorkoutSession) == []
    # Not a malformed row: coverage stays, so the phone's copy does not come back either.
    assert row.status == "active" and row.coverage_withheld is None
    assert {"sleep", "workouts"} <= await covered_kinds(unit, member, oh.PROVIDER_LABELS[provider])

    # A reconnect resets the cursor and reads the whole backfill window again.
    await reconnect(row_id, connected_at=ago(0.01))
    await sync(monkeypatch, row_id, **pulled())
    assert await rows(SleepEntry) == [] and await rows(WorkoutSession) == []

    # Only the deleted items: the next night and workout still arrive.
    later = replace(
        recent_night(), start=ago(1.5) - dt.timedelta(hours=8), end=ago(1.5), duration_min=400
    )
    other = replace(recent_workout(provider), external_id=f"{provider}:2")
    await sync(
        monkeypatch,
        row_id,
        nights=[recent_night(), later],
        workouts=[recent_workout(provider), other],
    )
    assert [n.night_of for n in await rows(SleepEntry)] == [night_of(later)]
    assert [w.external_id for w in await rows(WorkoutSession)] == [f"{provider}:2"]

    # The tombstones hold the identity only.
    stones = await rows(ConnectorDeletion)
    assert {(s.provider, s.item_key) for s in stones} == {
        (provider, f"night:{night_of(recent_night()).isoformat()}"),
        (provider, f"{provider}:1"),
    }
    assert {str(s.member_id) for s in stones} == {member}


async def test_a_deletion_is_scoped_to_its_person_and_provider(client, monkeypatch):
    token, unit, member = await _ctx(client, "deleted-scope@example.com")
    created = await client.post(
        f"/families/{unit}/members", headers=_auth(token), json={"display_name": "Sam"}
    )
    assert created.status_code == 201, created.text
    sibling = created.json()["id"]
    async with db.SessionLocal() as session:
        for who, provider in [(member, "polar"), (sibling, "oura")]:
            session.add(
                ConnectorDeletion(
                    family_id=uuid.UUID(unit),
                    member_id=uuid.UUID(who),
                    provider=provider,
                    item_key=f"night:{night_of(recent_night()).isoformat()}",
                )
            )
        await session.commit()
    await sync(monkeypatch, await connection(unit, member, "oura"), nights=[recent_night()])
    assert len(await rows(SleepEntry)) == 1


async def test_deleting_manual_and_phone_rows_records_nothing(client):
    token, unit, member = await _ctx(client, "deleted-manual@example.com")
    for source, source_app in [("manual", None), ("health_app", "Oura")]:
        for route in ("sleep-entries", "workout-sessions"):
            body = singleton(route, member, source=source, source_app=source_app)
            created = await client.post(
                f"/families/{unit}/{route}", headers=_auth(token), json=body
            )
            assert created.status_code == 201, created.text
            path = f"/families/{unit}/{route}/{created.json()['id']}"
            assert (await client.delete(path, headers=_auth(token))).status_code == 204
    assert await rows(ConnectorDeletion) == []


async def test_a_night_logged_by_hand_after_the_deletion_survives_and_deletes_again(
    client, monkeypatch
):
    token, unit, member = await _ctx(client, "deleted-relogged@example.com")
    row_id = await connection(unit, member, "oura")
    await sync(monkeypatch, row_id, nights=[recent_night()])
    (stored,) = await rows(SleepEntry)
    await client.delete(f"/families/{unit}/sleep-entries/{stored.id}", headers=_auth(token))
    # The web app's Undo recreates the entry under its original source.
    for source, source_app in [("manual", None), ("device", "Oura")]:
        created = await client.post(
            f"/families/{unit}/sleep-entries",
            headers=_auth(token),
            json={
                "member_id": member,
                "night_of": night_of(recent_night()).isoformat(),
                "duration_min": 300,
                "source": source,
                "source_app": source_app,
            },
        )
        assert created.status_code == 201, created.text
        await sync(monkeypatch, row_id, nights=[recent_night()])
        (kept,) = await rows(SleepEntry)
        assert str(kept.id) == created.json()["id"]
        path = f"/families/{unit}/sleep-entries/{kept.id}"
        assert (await client.delete(path, headers=_auth(token))).status_code == 204
    assert len(await rows(ConnectorDeletion)) == 1


async def test_the_phone_does_not_bring_a_deleted_night_back(client, monkeypatch):
    """The phone re-sends its recent nights, and a skipped row turns their coverage off."""
    token, unit, member = await _ctx(client, "deleted-phone@example.com")
    row_id = await connection(unit, member, "oura")
    await sync(monkeypatch, row_id, nights=[recent_night()])
    (stored,) = await rows(SleepEntry)
    path = f"/families/{unit}/sleep-entries"
    await client.delete(f"{path}/{stored.id}", headers=_auth(token))
    await sync(monkeypatch, row_id, skipped=["sleep"])

    async def upload(label: str, day: dt.date):
        return await client.post(
            path,
            headers=_auth(token),
            json={
                "member_id": member,
                "night_of": day.isoformat(),
                "duration_min": 420,
                "source": "health_app",
                "source_app": label,
            },
        )

    refused = await upload("Oura", stored.night_of)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "cloud_precedence"
    assert (await upload("Oura", stored.night_of - dt.timedelta(days=1))).status_code == 201
    assert (await upload("Garmin", stored.night_of)).status_code == 201


@pytest.mark.parametrize("relabel", [False, True])
async def test_removing_an_imported_moved_night_spares_the_live_one(client, monkeypatch, relabel):
    """An import can bring in a moved night beside the vendor's own row: deleting the moved one
    must not stop corrections to the other."""
    token, unit, member = await _ctx(client, "moved-beside-live@example.com")
    row_id = await connection(unit, member, "oura")
    await sync(monkeypatch, row_id, nights=[recent_night()])
    day = night_of(recent_night())
    before = day - dt.timedelta(days=1)
    path = f"/families/{unit}/sleep-entries"
    body = {"member_id": member, "night_of": before.isoformat(), "duration_min": 420}
    body |= {"source": "device", "source_app": "Oura", "tz_offset_min": 0}
    body |= {"sleep_start": f"{before}T23:00:00Z", "sleep_end": f"{day}T07:00:00Z"}
    body |= {"synced_night_of": day.isoformat()}
    moved = await client.post(path, headers=_auth(token), json=body)
    assert moved.status_code == 201, moved.text
    moved_id = moved.json()["id"]
    if relabel:
        gone = await client.patch(
            f"{path}/{moved_id}", headers=_auth(token), json={"source": "manual"}
        )
        assert gone.status_code == 200, gone.text
    else:
        gone = await client.delete(f"{path}/{moved_id}", headers=_auth(token))
        assert gone.status_code == 204, gone.text
    assert await rows(ConnectorDeletion) == []
    await sync(monkeypatch, row_id, nights=[replace(recent_night(), duration_min=450)])
    listed = await client.get(path, headers=_auth(token))
    assert 450 in [n["duration_min"] for n in listed.json()]


async def test_two_connections_keep_both_withheld_periods(client):
    from app.services.device_precedence import cloud_covered
    from tests.test_device_precedence import coverage_for

    _, unit, member = await _ctx(client, "withheld-two@example.com")
    for first in (30, 20):
        await set_row(
            await connection(unit, member, "oura"),
            last_synced_at=ago(0.1),
            coverage_withheld=json.dumps(
                {"steps": [[ago(first).isoformat(), ago(first - 2).isoformat()]]}
            ),
        )
    coverage = await coverage_for(unit, member)
    for days, covered in [(29, False), (25, True), (19, False), (10, True)]:
        found = cloud_covered(coverage, source_app="Oura", kind="steps", at=ago(days))
        assert found is covered, days


async def test_undoing_a_synced_night_lets_syncs_correct_it_again(client, monkeypatch):
    token, unit, member = await _ctx(client, "deleted-undo@example.com")
    row_id = await connection(unit, member, "oura")
    await sync(monkeypatch, row_id, nights=[recent_night()])
    (stored,) = await rows(SleepEntry)
    path = f"/families/{unit}/sleep-entries"
    await client.delete(f"{path}/{stored.id}", headers=_auth(token))
    restored = await client.post(
        path,
        headers=_auth(token),
        json={
            "member_id": member,
            "night_of": stored.night_of.isoformat(),
            "duration_min": 420,
            "sleep_start": recent_night().start.isoformat(),
            "sleep_end": recent_night().end.isoformat(),
            "tz_offset_min": 0,
            "source": "device",
            "source_app": "Oura",
        },
    )
    assert restored.status_code == 201, restored.text
    assert await rows(ConnectorDeletion) == []
    await sync(monkeypatch, row_id, nights=[replace(recent_night(), duration_min=450)])
    (night,) = (await client.get(path, headers=_auth(token))).json()
    assert night["id"] == restored.json()["id"] and night["duration_min"] == 450


@pytest.mark.parametrize("change", ["night_of", "source"])
async def test_a_synced_night_that_was_edited_away_does_not_return(client, monkeypatch, change):
    token, unit, member = await _ctx(client, f"moved-{change}@example.com")
    row_id = await connection(unit, member, "oura")
    await sync(monkeypatch, row_id, nights=[recent_night()])
    (stored,) = await rows(SleepEntry)
    path = f"/families/{unit}/sleep-entries/{stored.id}"
    vendor_day = night_of(recent_night())

    async def edit(**patch):
        response = await client.patch(path, headers=_auth(token), json=patch)
        assert response.status_code == 200, response.text

    if change == "night_of":
        await edit(night_of=(vendor_day - dt.timedelta(days=1)).isoformat())
        await sync(monkeypatch, row_id, nights=[recent_night()])
        assert len(await rows(SleepEntry)) == 1
        # Moved back, it is the vendor's night again.
        await edit(night_of=vendor_day.isoformat())
        assert await rows(ConnectorDeletion) == []
        await edit(night_of=(vendor_day - dt.timedelta(days=1)).isoformat())
    else:
        await edit(source="manual", source_app=None)
    assert (await client.delete(path, headers=_auth(token))).status_code == 204
    # The vendor's own night of the date it was moved to is another one, and still arrives.
    before = replace(
        recent_night(), start=recent_night().start - dt.timedelta(days=1), end=ago(1.5)
    )
    assert night_of(before) == vendor_day - dt.timedelta(days=1)
    await sync(monkeypatch, row_id, nights=[recent_night(), before])
    assert [n.night_of for n in await rows(SleepEntry)] == [night_of(before)]


UNDO_FIELDS = (
    "member_id",
    "night_of",
    "synced_night_of",
    "source",
    "source_app",
    "sleep_start",
    "sleep_end",
    "tz_offset_min",
)


async def moved_corrected_night(client, monkeypatch, token, unit, row_id):
    """A synced night the person moved to the day before, as the API and the vendor hold it.
    The web editor stores a corrected wake time in UTC, here on the date the night was moved
    to, so the night's own times no longer tell the vendor's date."""
    # 07:00 this morning in Brisbane is yesterday evening in UTC.
    brisbane = dt.timezone(dt.timedelta(hours=10))
    woke = dt.datetime.combine(dt.datetime.now(dt.UTC).date(), dt.time(7), tzinfo=brisbane)
    synced = replace(
        recent_night(), start=woke - dt.timedelta(hours=8), end=woke, tz_offset_min=600
    )
    await sync(monkeypatch, row_id, nights=[synced])
    path = f"/families/{unit}/sleep-entries"
    (night,) = (await client.get(path, headers=_auth(token))).json()
    assert night["synced_night_of"] is None
    corrected = (woke + dt.timedelta(minutes=30)).astimezone(dt.UTC)
    moved_to = corrected.date()
    assert moved_to == night_of(synced) - dt.timedelta(days=1)
    moved = await client.patch(
        f"{path}/{night['id']}",
        headers=_auth(token),
        json={"night_of": moved_to.isoformat(), "sleep_end": corrected.isoformat()},
    )
    assert moved.status_code == 200, moved.text
    night = moved.json()
    assert night["synced_night_of"] == night_of(synced).isoformat()

    return night, synced


async def test_undoing_a_moved_corrected_night_keeps_it_from_the_vendors_night_of_that_date(
    client, monkeypatch
):
    token, unit, member = await _ctx(client, "moved-undo@example.com")
    row_id = await connection(unit, member, "oura")
    night, synced = await moved_corrected_night(client, monkeypatch, token, unit, row_id)
    path = f"/families/{unit}/sleep-entries"
    await client.delete(f"{path}/{night['id']}", headers=_auth(token))
    body = {"duration_min": 420, **{k: night[k] for k in UNDO_FIELDS}}
    restored = await client.post(path, headers=_auth(token), json=body)
    assert restored.status_code == 201, restored.text
    assert restored.json()["synced_night_of"] == night["synced_night_of"]
    vendors = replace(
        synced,
        start=synced.start - dt.timedelta(days=1),
        end=synced.end - dt.timedelta(days=1),
        duration_min=300,
    )
    moved_to = night_of(vendors)
    assert moved_to.isoformat() == night["night_of"]
    await sync(monkeypatch, row_id, nights=[synced, vendors])
    (kept,) = (await client.get(path, headers=_auth(token))).json()
    assert kept["id"] == restored.json()["id"] and kept["duration_min"] == 420
    # Deleting it again says nothing about the vendor's own night of that date.
    await client.delete(f"{path}/{kept['id']}", headers=_auth(token))
    await sync(monkeypatch, row_id, nights=[synced, vendors])
    assert [n.night_of for n in await rows(SleepEntry)] == [moved_to]


async def test_the_portable_archive_keeps_a_moved_nights_vendor_date(client, monkeypatch):
    from tests.recent_auth_cases import proof_headers
    from tests.test_portable import _import_into_new_unit

    token, unit, member = await _ctx(client, "moved-archive@example.com")
    row_id = await connection(unit, member, "oura")
    night, _ = await moved_corrected_night(client, monkeypatch, token, unit, row_id)
    exported = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
    )
    assert exported.status_code == 200, exported.text
    headers, target = await _import_into_new_unit(
        client, exported.content, "moved-target@example.com"
    )
    (imported,) = (await client.get(f"/families/{target}/sleep-entries", headers=headers)).json()
    assert imported["night_of"] == night["night_of"]
    assert imported["synced_night_of"] == night["synced_night_of"]


async def test_a_recreated_night_on_its_vendors_date_is_not_a_moved_one(client):
    """Its times may say otherwise: only the recorded vendor's date counts."""
    token, unit, member = await _ctx(client, "recreated@example.com")
    body = {"member_id": member, "night_of": "2026-10-10", "duration_min": 200}
    body |= {"source": "device", "source_app": "Polar", "tz_offset_min": 0}
    body |= {"sleep_start": "2026-10-08T23:00Z", "sleep_end": "2026-10-09T07:00Z"}
    body |= {"synced_night_of": "2026-10-10"}
    created = await client.post(f"/families/{unit}/sleep-entries", headers=_auth(token), json=body)
    assert created.status_code == 201, created.text
    (entry,) = await rows(SleepEntry)
    assert entry.synced_night_of is None
    assert await rows(ConnectorDeletion) == []


async def test_a_deleted_workout_costs_no_route_request(client, monkeypatch):
    """Without a stored row, a listed Polar exercise with a route is a route candidate again
    on every sync, and the vendor's limit is shared by every user."""
    token, unit, member = await _ctx(client, "deleted-route@example.com")
    row_id = await connection(unit, member, "polar")
    pulled = recent_workout("polar")

    async def fetch(client, provider, token, since, until, *, scopes=None):
        return oh._PolarFetch(
            samples=[],
            failures=[],
            workouts=[replace(pulled)],
            route_hints={pulled.external_id: pulled.start},
        )

    requested: list[str] = []

    async def attach(client, token, w):
        requested.append(w.external_id)
        return "no_route"

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    monkeypatch.setattr(oh, "_attach_polar_route", attach)
    await run_sync(row_id)
    assert requested == ["polar:1"]
    (stored,) = await rows(WorkoutSession)
    await client.delete(f"/families/{unit}/workout-sessions/{stored.id}", headers=_auth(token))
    await run_sync(row_id)
    assert requested == ["polar:1"] and await rows(WorkoutSession) == []


async def test_a_deletion_made_during_the_pull_is_honoured(client, monkeypatch):
    token, unit, member = await _ctx(client, "deleted-midpull@example.com")
    row_id = await connection(unit, member, "oura")
    await sync(monkeypatch, row_id, nights=[recent_night()])
    (stored,) = await rows(SleepEntry)

    async def fetch(*args, **kwargs):
        response = await client.delete(
            f"/families/{unit}/sleep-entries/{stored.id}", headers=_auth(token)
        )
        assert response.status_code == 204, response.text
        return oh.FetchResult(samples=[], failures=[], nights=[recent_night()])

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    await run_sync(row_id)
    assert await rows(SleepEntry) == []


async def test_deletions_ride_the_encrypted_backup(client, db_session):
    from app.backup.archive import create_backup_archive

    _, unit, member = await _ctx(client, "deleted-backup@example.com")
    async with db.SessionLocal() as session:
        session.add(
            ConnectorDeletion(
                family_id=uuid.UUID(unit),
                member_id=uuid.UUID(member),
                provider="oura",
                item_key="oura:1",
            )
        )
        await session.commit()
        spool, _ = await create_backup_archive(session, uuid.UUID(unit), Principal.worker("b"))
    import zipfile

    with zipfile.ZipFile(spool) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert [r["item_key"] for r in manifest["tables"]["connector_deletions"]] == ["oura:1"]


# --- A pull that skipped a row withholds that kind -----------------------------------------


async def polar_nights_result(*bodies) -> oh.FetchResult:
    from tests.test_polar_activity import run_nights

    return await run_nights(lambda request: httpx.Response(200, json={"nights": list(bodies)}))


async def oura_result(name: str, *items) -> oh.FetchResult:
    from tests.test_oura_activity import EMPTY, endpoint, fetch

    return await fetch(
        lambda request: httpx.Response(
            200,
            json={"data": list(items), "next_token": None} if endpoint(request) == name else EMPTY,
        )
    )


async def polar_malformed_sleep():
    from tests.test_polar_activity import sleep_night

    return await polar_nights_result(
        sleep_night("2024-01-15"), sleep_night("2024-01-16", sleep_start_time=None)
    )


async def oura_malformed_sleep():
    from tests.test_oura_activity import sleep_row

    return await oura_result("sleep", sleep_row(), sleep_row(bedtime_end="not a time"))


async def oura_malformed_workout():
    from tests.test_oura_activity import workout_row

    return await oura_result("workout", workout_row(), workout_row(end_datetime=None))


@pytest.mark.parametrize(
    "provider,broken,kind,route",
    [
        ("polar", polar_malformed_sleep, "sleep", "sleep-entries"),
        ("oura", oura_malformed_sleep, "sleep", "sleep-entries"),
        ("oura", oura_malformed_workout, "workouts", "workout-sessions"),
    ],
)
async def test_a_skipped_row_lets_the_phone_supply_the_kind(
    client, monkeypatch, provider, broken, kind, route
):
    label = oh.PROVIDER_LABELS[provider]
    token, unit, member = await _ctx(client, f"skip-{provider}-{kind}@example.com")
    row_id = await connection(unit, member, provider)

    async def upload() -> int:
        body = singleton(route, member, label=label)
        response = await client.post(f"/families/{unit}/{route}", headers=_auth(token), json=body)
        return response.status_code

    await sync(monkeypatch, row_id)
    assert kind in await covered_kinds(unit, member, label)
    assert await upload() == 409

    # What the real mapper makes of the malformed row, through a real sync.
    skipped = await broken()
    assert skipped.failures == [] and skipped.skipped
    row = await sync(monkeypatch, row_id, skipped=skipped.skipped)
    assert row.status == "active" and kind in json.loads(row.coverage_withheld)
    # The connect cards read this column ("Reconnect to add workouts"); a skip is not that.
    assert row.unavailable is None
    kinds = await covered_kinds(unit, member, label)
    assert kind not in kinds and "heart_rate" in kinds
    assert await upload() == 201

    row = await sync(monkeypatch, row_id)
    assert all(spans[-1][1] for spans in json.loads(row.coverage_withheld or "{}").values())
    assert kind in await covered_kinds(unit, member, label)


async def test_a_skip_no_later_pull_read_again_stays_with_the_phone(client, monkeypatch):
    """The first pull reads 90 days and the next only the last 2: that one is clean, but it says
    nothing about a row skipped weeks ago."""
    from app.services.device_precedence import cloud_covered, cloud_covered_date
    from tests.test_device_precedence import coverage_for

    _, unit, member = await _ctx(client, "skip-old@example.com")
    row_id = await connection(unit, member, "oura")
    asked = {"source_app": "Oura", "kind": "steps"}
    await sync(monkeypatch, row_id, skipped=["daily_activity"])
    for _ in range(2):  # and no later clean pull forgets it either
        await sync(monkeypatch, row_id)
        coverage = await coverage_for(unit, member)
        for days, covered in [(60, False), (3, False), (0.9, True)]:
            assert cloud_covered(coverage, at=ago(days), **asked) is covered, days
        assert not cloud_covered_date(coverage, day=ago(2).date(), **asked)
    # A reconnect reads the whole window again.
    await reconnect(row_id, connected_at=ago(0.01))
    await sync(monkeypatch, row_id)
    assert cloud_covered(await coverage_for(unit, member), at=ago(60), **asked)


def test_withheld_periods_follow_the_pulls():
    from app.services.device_precedence import next_withheld

    def at(day: int) -> dt.datetime:
        return dt.datetime(2026, 9, day, tzinfo=dt.UTC)

    def after(column, day, skipped=(), complete=True, listed=None, unread=(), resumes=None):
        return next_withheld(
            column,
            skipped=set(skipped),
            since=at(day),
            list_since={"sleep": at(listed)} if listed else {},
            unread=set(unread),
            kinds=["sleep"],
            resumes_from=at(resumes) if resumes else None,
            complete=complete,
        )

    def spans(column):
        return {
            k: [[v and dt.datetime.fromisoformat(v).day for v in span] for span in periods]
            for k, periods in json.loads(column or "{}").items()
        }

    skipped = after(None, 10, ["sleep"])
    assert spans(skipped) == {"sleep": [[9, None]]}
    assert after(skipped, 10) is None  # read again in full
    assert spans(after(skipped, 12, complete=False)) == {"sleep": [[9, None]]}
    trimmed = after(skipped, 12)
    assert spans(trimmed) == {"sleep": [[9, 13]]}  # local dates: the 12th may be unread
    assert after(skipped, 12, unread=["sleep"]) == skipped
    assert spans(after(trimmed, 20)) == {"sleep": [[9, 13]]}  # never grows on a clean pull
    # A second skip opens a period of its own: what was read in between stays the cloud's.
    twice = after(trimmed, 20, ["sleep"])
    assert spans(twice) == {"sleep": [[9, 13], [19, None]]}
    assert spans(after(twice, 21, ["sleep"])) == {"sleep": [[9, 13], [19, None]]}
    assert spans(after(twice, 22)) == {"sleep": [[9, 13], [19, 23]]}
    assert spans(after(trimmed, 13, ["sleep"])) == {"sleep": [[9, None]]}  # they touch
    assert spans(after(trimmed, 20, ["workouts"])) == {
        "sleep": [[9, 13]],
        "workouts": [[19, None]],
    }
    # A list that reaches further back than the window restores all it read.
    listed = after(None, 20, ["sleep"], listed=5)
    assert spans(listed) == {"sleep": [[4, None]]}
    assert after(listed, 20, listed=5) is None
    assert spans(after(listed, 21, listed=6)) == {"sleep": [[4, 7]]}
    # A pull that starts where the last one left off leaves no hole.
    assert after(None, 20, resumes=20) is None
    assert after(None, 20, resumes=19) is None  # less than the margin
    # One that could not reach back that far leaves a hole for good, once it is complete.
    assert after(None, 20, resumes=10, complete=False) is None
    hole = after(None, 20, resumes=10)
    assert spans(hole) == {"sleep": [[10, 21]]}
    assert spans(after(hole, 25, resumes=25)) == {"sleep": [[10, 21]]}
    assert spans(after(None, 20, resumes=10, listed=8)) == {}  # its list reaches further back
    assert spans(after(None, 20, ["sleep"], resumes=10)) == {"sleep": [[10, None]]}
    assert spans(after(trimmed, 20, resumes=11)) == {"sleep": [[9, 21]]}
    assert spans(after(trimmed, 20, resumes=15)) == {"sleep": [[9, 13], [15, 21]]}


async def _upload_by_day(client, token, unit, member, *days, **changes) -> list[int]:
    """Which of these days' phone readings a re-import stores."""
    from tests.test_device_precedence import counted, reading

    stored = []
    for days_ago in days:
        row = reading(member, days_ago=days_ago, overwrite=True, **changes)
        result = await counted(client, unit, _auth(token), [row])
        assert result.status_code == 201, result.text
        if result.json()["measurements"]:
            stored.append(days_ago)
    return stored


async def test_a_reimport_fills_a_long_outage_that_ended_by_itself(client, monkeypatch):
    """The phone's readings were skipped at the start of a 120-day outage, and the pull that
    ended it reaches back 90 days. Nobody reconnected."""
    token, unit, member = await _ctx(client, "outage-recovers@example.com")
    row_id = await connection(unit, member, "oura")
    await set_row(row_id, connected_at=ago(300), last_synced_at=ago(120))
    # A pull that is still failing says nothing: the cursor stays and so does the hole's start.
    row = await sync(monkeypatch, row_id, failures=["heartrate"])
    assert row.coverage_withheld is None
    for _ in range(3):  # and later pulls never forget the hole
        await sync(monkeypatch, row_id)
    days = (130, 119, 100, 91, 80, 1)
    assert await _upload_by_day(client, token, unit, member, *days) == [119, 100, 91]


async def test_a_healthy_connection_records_no_hole(client, monkeypatch):
    for provider in ("oura", "polar"):
        _, unit, member = await _ctx(client, f"no-hole-{provider}@example.com")
        row_id = await connection(unit, member, provider)
        await set_row(row_id, connected_at=ago(0.001))
        for last in (None, ago(0.01), ago(20)):
            await set_row(row_id, last_synced_at=last)
            assert (await sync(monkeypatch, row_id)).coverage_withheld is None


async def test_polar_nights_have_a_shorter_reach_than_its_readings(client, monkeypatch):
    from app.services.device_precedence import cloud_covered
    from tests.test_device_precedence import coverage_for

    _, unit, member = await _ctx(client, "polar-hole@example.com")
    row_id = await connection(unit, member, "polar")
    await set_row(row_id, connected_at=ago(200), last_synced_at=ago(40))
    await sync(monkeypatch, row_id)
    coverage = await coverage_for(unit, member)

    def covered(kind, days):
        return cloud_covered(coverage, source_app="Polar", kind=kind, at=ago(days))

    assert covered("heart_rate", 35)
    # Nights before the cloud's own start are the phone's anyway, so ask the recorded hole.
    gaps = coverage["Polar"].gaps
    assert "heart_rate" not in gaps
    [(first, end)] = gaps["sleep"]
    assert first < ago(35) < end < ago(20)


def test_a_date_with_a_withheld_period_inside_it_is_the_phones():
    from app.services.device_precedence import CloudCoverage, cloud_covered_date

    day = dt.datetime(2026, 9, 10, tzinfo=dt.UTC)
    gap = (day + dt.timedelta(hours=6), day + dt.timedelta(hours=7))
    coverage = {
        "Oura": CloudCoverage(
            kinds={"workouts": day - dt.timedelta(days=30)}, gaps={"workouts": [gap]}
        )
    }
    asked = {"source_app": "Oura", "kind": "workouts"}
    assert not cloud_covered_date(coverage, day=day.date(), **asked)
    assert cloud_covered_date(coverage, day=day.date() + dt.timedelta(days=2), **asked)


@pytest.mark.parametrize("kind", ["sleep", "workouts"])
async def test_a_pulled_item_the_canonical_service_refuses_withholds_its_kind(
    client, monkeypatch, kind
):
    _, unit, member = await _ctx(client, f"refused-{kind}@example.com")
    row_id = await connection(unit, member, "oura")
    pulled = (
        {"nights": [replace(recent_night(), tz_offset_min=900)]}
        if kind == "sleep"
        else {"workouts": [recent_workout("oura")]}
    )
    if kind == "workouts":
        monkeypatch.setattr(
            "app.services.connector_activity.create_workout_session",
            AsyncMock(side_effect=ValueError("rejected")),
        )
    row = await sync(monkeypatch, row_id, **pulled)
    assert row.status == "active" and list(json.loads(row.coverage_withheld)) == [kind]
    assert kind not in await covered_kinds(unit, member, "Oura")


async def test_a_night_the_phone_already_supplied_does_not_withhold_sleep(client, monkeypatch):
    """The upsert leaves another source's night alone. That is no malformed row: withholding
    on it would keep the phone supplying nights and the cloud skipping them, for good."""
    _, unit, member = await _ctx(client, "phone-night-wins@example.com")
    row_id = await connection(unit, member, "oura")
    async with db.SessionLocal() as session:
        session.add(
            SleepEntry(
                family_id=uuid.UUID(unit),
                member_id=uuid.UUID(member),
                night_of=night_of(recent_night()),
                source=ObservationSource.health_app,
                source_app="Oura",
                payload_ciphertext=b"unused",
            )
        )
        await session.commit()
    row = await sync(monkeypatch, row_id, nights=[recent_night()])
    assert row.coverage_withheld is None
    assert "sleep" in await covered_kinds(unit, member, "Oura")


async def test_a_partial_pull_only_adds_to_the_withheld_kinds(client, monkeypatch):
    _, unit, member = await _ctx(client, "skip-partial@example.com")
    row_id = await connection(unit, member, "oura")
    await sync(monkeypatch, row_id, skipped=["workout"])
    row = await sync(monkeypatch, row_id, skipped=["daily_activity"], failures=["heartrate"])
    assert row.status == "error" and list(json.loads(row.coverage_withheld)) == [
        "steps",
        "workouts",
    ]


@pytest.mark.parametrize(
    "mapper,body",
    [
        (oh.map_withings, {"measuregrps": [{"measures": [{"type": 1, "value": 7, "unit": 99}]}]}),
        (oh.map_withings, {"measuregrps": [{"measures": [{"type": 1, "value": None}]}]}),
        (oh.map_oura_heartrate, {"data": [{"timestamp": "bad", "bpm": 60}]}),
        (oh.map_oura_activity, {"data": [{"day": "bad", "steps": 60}]}),
        (oh.map_oura_spo2, {"data": [{"day": "bad", "spo2_percentage": {"average": 97}}]}),
        (oh.map_oura_readiness, {"data": [{"day": "bad", "temperature_deviation": 0.1}]}),
        (oh.map_oura_vo2max, {"data": [{"day": "bad", "vo2_max": 40}]}),
        (oh.map_dexcom, {"records": [{"systemTime": "bad", "value": 100}]}),
        (oh.map_polar_continuous_hr, [{"heart_rate_samples": []}]),
        (
            oh.map_polar_continuous_hr,
            [{"date": "2024-01-15", "heart_rate_samples": [{"heart_rate": 60}]}],
        ),
        (oh.map_polar_spo2, [{"test_status": "SPO2_TEST_PASSED", "blood_oxygen_percent": 97}]),
        (oh.map_polar_body_temperature, [{"measurement_type": "TM_CORE_TEMPERATURE"}]),
        (oh.map_polar_sleep_skin_temperature, [{"deviation_from_baseline_celsius": 0.1}]),
    ],
)
def test_every_measurement_mapper_reports_the_row_it_leaves_out(mapper, body):
    skipped: list[str] = []
    with oh._watch_skipped("endpoint", skipped):
        assert mapper(body) == []
    assert skipped == ["endpoint"]


async def test_the_fetchers_name_the_endpoint_that_skipped_a_row():
    result = await oura_result("daily_activity", {"day": "bad", "steps": 60})
    assert result.failures == [] and result.skipped == ["daily_activity"]

    def withings(request):
        groups = [{"date": 1705300000, "measures": [{"type": 1, "value": 7, "unit": 99}]}]
        return httpx.Response(200, json={"status": 0, "body": {"measuregrps": groups}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(withings)) as vendor:
        now = dt.datetime(2024, 1, 16, tzinfo=dt.UTC)
        result = await oh._fetch_withings(vendor, "token", now - dt.timedelta(days=2), now)
    assert result.failures == [] and result.skipped == ["measure"]


async def test_a_row_without_a_value_is_no_data_not_a_skip():
    result = await oura_result("daily_spo2", {"day": "2024-01-15", "spo2_percentage": None})
    assert result.failures == [] and result.skipped == []
    result = await oura_result("vO2_max", {"day": "2024-01-15", "vo2_max": None})
    assert result.failures == [] and result.skipped == [] and result.samples == []


async def test_the_api_never_returns_the_withheld_kinds(client, monkeypatch):
    token, unit, member = await _ctx(client, "skip-api@example.com")
    await sync(monkeypatch, await connection(unit, member, "oura"), skipped=["workout"])
    listed = await client.get(f"/families/{unit}/integrations", headers=_auth(token))
    (row,) = listed.json()
    assert row["unavailable"] == [] and "coverage_withheld" not in row


async def test_count_of_tombstones_is_one_per_item(client):
    """Deleting the same identity twice (an Undo in between) must not hit the unique key."""
    from app.services.connector_activity import connector_identity, remember_deleted

    _, unit, member = await _ctx(client, "deleted-twice@example.com")
    row = WorkoutSession(
        family_id=uuid.UUID(unit),
        member_id=uuid.UUID(member),
        source="oura",
        external_id="oura:1",
    )
    async with db.SessionLocal() as session:
        await remember_deleted(session, connector_identity(row))
        await session.commit()
        await remember_deleted(session, connector_identity(row))
        await session.commit()
        assert await session.scalar(select(func.count()).select_from(ConnectorDeletion)) == 1
