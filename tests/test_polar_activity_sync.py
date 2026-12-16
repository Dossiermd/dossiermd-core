from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

import app.db as appdb
from app.models.exercise import WorkoutSession
from app.models.feature_flag import FeatureFlag
from app.models.integration import Integration
from app.models.sleep import SleepEntry
from app.security.principal import Principal
from app.services import connector_activity as ca
from app.services import exercise as exercise_service
from app.services import oauth_health as oh
from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers
from tests.test_oauth_sync import _creator_user_id
from tests.test_polar_activity import exercise_body, sleep_body


async def register_family(client, email):
    response = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "Polar tester",
            "family_name": "Polar unit",
            "country": "GB",
        },
    )
    assert response.status_code == 201, response.text
    headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
    me = (await client.get("/me", headers=headers)).json()
    family_id = me["units"][0]["id"]
    members = (await client.get(f"/families/{family_id}/members", headers=headers)).json()
    member_id = next(m["id"] for m in members if m["is_self"])
    return headers, family_id, member_id


@pytest.fixture
async def polar_context(client, monkeypatch):
    headers, family, member = await register_family(client, "polar-sync@example.com")
    cursor = datetime.datetime(2024, 1, 15, 12, tzinfo=datetime.UTC)
    now = datetime.datetime(2024, 1, 16, 12, tzinfo=datetime.UTC)
    state = {
        "nights": [sleep_body()],
        "sleep_status": 200,
        # Uploaded 2024-01-15T08:00Z, after `since` (cursor - 2 days): its route is fetched.
        "workouts": [exercise_body(has_route=True)],
        "exercise_status": 200,
        "exercise_content": None,
        "route": [
            {"latitude": 51.5, "longitude": -0.1, "time": "PT0S"},
            {"latitude": 51.5009, "longitude": -0.1, "time": "PT60S"},
        ],
        "route_status": 200,
        "route_statuses": {},  # per-exercise override of route_status
        "route_token": None,
        "route_retries": 0,
    }
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        path = request.url.path
        if request.method == "POST" and path == "/v2/oauth2/token":
            assert request.url.host == "polarremote.com"
            assert dict(httpx.QueryParams(request.content.decode())) == {
                "grant_type": "refresh_token",
                "refresh_token": "REFRESH",
            }
            return httpx.Response(200, json={"access_token": "ROTATED", "expires_in": 3600})
        if request.method == "POST" and path == "/v3/users":
            return httpx.Response(200, json={"polar-user-id": 123, "member-id": member})
        if path == "/v3/users/123":
            return httpx.Response(200, json={"polar-user-id": 123, "member-id": member})
        if path == "/v3/users/sleep":
            assert not request.url.params
            if state["sleep_status"] != 200:
                return httpx.Response(state["sleep_status"], content=b"failed")
            return httpx.Response(200, json={"nights": state["nights"]})
        if path == "/v3/exercises":
            assert not request.url.params  # summaries only: never route=true on the list
            if state["exercise_status"] != 200 or state["exercise_content"] is not None:
                return httpx.Response(
                    state["exercise_status"], content=state["exercise_content"] or b"failed"
                )
            return httpx.Response(200, json=state["workouts"])
        if path.startswith("/v3/exercises/"):
            assert dict(request.url.params) == {"route": "true"}
            exercise_id = path.rsplit("/", 1)[1]
            if state["route_token"] and request.headers["Authorization"] != state["route_token"]:
                return httpx.Response(401)
            if state["route_retries"]:
                state["route_retries"] -= 1
                return httpx.Response(429, headers={"Retry-After": "0"})
            status = state["route_statuses"].get(exercise_id, state["route_status"])
            if status == 204:
                return httpx.Response(204)
            if status != 200:
                return httpx.Response(status, content=b"failed")
            listed = next(w for w in state["workouts"] if w["id"] == exercise_id)
            return httpx.Response(200, json={**listed, "route": state["route"]})
        if path in {
            "/v3/users/continuous-heart-rate",
            "/v3/users/biosensing/spo2",
            "/v3/users/biosensing/bodytemperature",
            "/v3/users/biosensing/skintemperature",
        }:
            return httpx.Response(204)
        raise AssertionError(f"Unexpected Polar request: {request.method} {path}")

    original_client = httpx.AsyncClient

    def vendor_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return original_client(*args, **kwargs)

    async def fresh(client, provider, bundle):
        return bundle  # Polar tokens do not expire; no vendor token call in these tests

    monkeypatch.setattr(oh.httpx, "AsyncClient", vendor_client)
    monkeypatch.setattr(oh, "_now", lambda: now)
    monkeypatch.setattr(oh, "_credentials", lambda provider: ("client", "secret"))
    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    async with appdb.SessionLocal() as session:
        # These are enabled-connector behavior tests; Polar is launch-held by default.
        flag = await session.scalar(
            select(FeatureFlag).where(FeatureFlag.key == "integration_polar")
        )
        if flag is None:
            flag = FeatureFlag(key="integration_polar")
            session.add(flag)
        flag.default_enabled, flag.rules = True, {}
        integration = Integration(
            connected_by_user_id=await _creator_user_id(uuid.UUID(family), session=session),
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member),
            provider="polar",
            credentials_ciphertext=b"",
            status="active",
            last_synced_at=cursor,
            reading_count=0,
        )
        session.add(integration)
        await session.flush()
        await oh.store_bundle(
            session,
            integration,
            {"access_token": "TOKEN", "refresh_token": "REFRESH", "x_user_id": 123},
            Principal.worker("polar-test"),
        )
        await session.commit()
        integration_id = integration.id
    return {
        "headers": headers,
        "family": family,
        "member": member,
        "integration_id": integration_id,
        "cursor": cursor,
        "now": now,
        "state": state,
        "seen": seen,
    }


async def run_polar_sync(context):
    async with appdb.SessionLocal() as session:
        integration = await session.get(Integration, context["integration_id"])
        await oh.sync_oauth_integration(session, integration, Principal.worker("polar-test"))
        await session.commit()
        return integration


def as_utc(value):
    return (
        value.replace(tzinfo=datetime.UTC)
        if value.tzinfo is None
        else value.astimezone(datetime.UTC)
    )


async def list_polar_records(client, context):
    base = f"/families/{context['family']}"
    nights = await client.get(
        f"{base}/sleep-entries",
        headers=context["headers"],
        params={
            "member_id": context["member"],
            "start": "2024-01-15",
            "end": "2024-01-16",
        },
    )
    workouts = await client.get(
        f"{base}/workout-sessions",
        headers=context["headers"],
        params={
            "member_id": context["member"],
        },
    )
    assert nights.status_code == workouts.status_code == 200
    return nights.json(), workouts.json()


async def stored_route(client, context, workout_id):
    response = await client.get(
        f"/families/{context['family']}/workout-sessions/{workout_id}/route",
        headers=context["headers"],
    )
    assert response.status_code == 200
    return response.json()["points"]


def route_requests(context):
    return [path for _, path in context["seen"] if path.startswith("/v3/exercises/")]


async def stored_bundle(context):
    async with appdb.SessionLocal() as session:
        integration = await session.get(Integration, context["integration_id"])
        return await oh._load_bundle(session, integration, Principal.worker("polar-test"))


async def enrich(context, pending=None):
    """Run the list fetch and the session-aware enrichment alone, outside the spine."""
    fetched = oh._PolarFetch(samples=[], failures=[])
    # httpx.AsyncClient is the fixture's vendor double (patched module-wide).
    async with appdb.SessionLocal() as session, httpx.AsyncClient() as vendor:
        await oh._fetch_polar_workouts(vendor, "TOKEN", context["now"], fetched)
        integration = await session.get(Integration, context["integration_id"])
        next_pending = await oh._enrich_polar_routes(
            session, integration, vendor, "TOKEN", fetched, pending or {}
        )
    return fetched, next_pending


def gps_uploads(*days):
    return [
        exercise_body(id=f"E{day}", has_route=True, upload_time=f"2024-01-{day}T08:00:00.000Z")
        for day in days
    ]


def upload_epoch(day):
    return int(datetime.datetime(2024, 1, day, 8, tzinfo=datetime.UTC).timestamp())


async def test_polar_route_budget_takes_newest_uploads_and_defers_the_rest(
    polar_context, monkeypatch
):
    monkeypatch.setattr(oh, "_POLAR_ROUTE_FETCH_BUDGET", 2)
    polar_context["state"]["workouts"] = gps_uploads(14, 16, 15)
    fetched, next_pending = await enrich(polar_context, {"polar:GONE": (upload_epoch(12), 0)})
    assert route_requests(polar_context) == ["/v3/exercises/E16", "/v3/exercises/E15"]
    assert fetched.failures == []  # a deferred route never holds the cursor
    assert {w.external_id: w.route_points is not None for w in fetched.workouts} == {
        "polar:E14": False,
        "polar:E16": True,
        "polar:E15": True,
    }
    # E14 waits for a later sync; E16/E15 stay until a stored row confirms their routes;
    # GONE is no longer listed (aged out), so it is dropped. No read failed: attempts stay 0.
    assert next_pending == {f"polar:E{day}": (upload_epoch(day), 0) for day in (14, 15, 16)}


async def test_polar_route_enrichment_stops_at_the_first_transient_error(polar_context):
    polar_context["state"]["workouts"] = gps_uploads(14, 16, 15)
    polar_context["state"]["route_statuses"] = {"E16": 503}
    fetched, next_pending = await enrich(polar_context)
    assert route_requests(polar_context) == ["/v3/exercises/E16"]
    assert fetched.failures == []  # route enrichment never holds the cursor
    assert all(w.route_points is None for w in fetched.workouts)
    assert next_pending == {
        "polar:E16": (upload_epoch(16), 1),  # the failed read counts one attempt
        "polar:E15": (upload_epoch(15), 0),  # never attempted: deferred, not failed
        "polar:E14": (upload_epoch(14), 0),
    }


async def test_polar_route_turns_terminal_after_three_failed_attempts(client, polar_context):
    # Without a cap, a newest route that fails every sync would block every older pending
    # route (enrichment stops at the first transient error) until it aged out after 30 days.
    polar_context["state"]["route_status"] = 503
    for attempt in (1, 2):
        await run_polar_sync(polar_context)
        pending = (await stored_bundle(polar_context))["polar_route_pending"]
        assert pending == {"polar:ABC123": [upload_epoch(15), attempt]}
    polar_context["seen"].clear()
    third = await run_polar_sync(polar_context)
    assert third.status == "active" and third.last_error is None  # never cursor-holding
    assert route_requests(polar_context) == ["/v3/exercises/ABC123"]
    assert "polar_route_pending" not in await stored_bundle(polar_context)
    polar_context["seen"].clear()
    polar_context["state"]["route_status"] = 200
    await run_polar_sync(polar_context)  # terminal: stored without a route, not pending
    assert route_requests(polar_context) == []
    _, workouts = await list_polar_records(client, polar_context)
    assert workouts[0]["has_route"] is False and workouts[0]["total_distance_m"] == 12345


async def test_polar_rate_limited_route_read_never_counts_as_an_attempt(client, polar_context):
    polar_context["state"]["route_status"] = 429  # no Retry-After: "rate_limited" at once
    for _ in range(4):  # more syncs than the attempt cap
        synced = await run_polar_sync(polar_context)
        assert synced.status == "active" and synced.last_error is None
        pending = (await stored_bundle(polar_context))["polar_route_pending"]
        assert pending == {"polar:ABC123": [upload_epoch(15), 0]}
    polar_context["seen"].clear()
    polar_context["state"]["route_status"] = 200
    await run_polar_sync(polar_context)
    assert route_requests(polar_context) == ["/v3/exercises/ABC123"]
    _, workouts = await list_polar_records(client, polar_context)
    assert workouts[0]["has_route"] is True


async def test_polar_route_detail_401_propagates_out_of_enrichment(polar_context):
    polar_context["state"]["route_status"] = 401
    with pytest.raises(oh.OAuthUnauthorized):
        await enrich(polar_context)


async def test_polar_over_budget_route_arrives_on_a_later_sync_after_the_cursor_moved(
    client, polar_context, monkeypatch
):
    # Regression: routes were chosen by `upload_time >= since`, so a route the budget
    # deferred was lost for good once the cursor moved past its upload.
    monkeypatch.setattr(oh, "_POLAR_ROUTE_FETCH_BUDGET", 1)
    polar_context["state"]["workouts"] = [
        exercise_body(
            id="OLDER",
            has_route=True,
            start_time="2024-01-13T20:00:00",  # 18:00Z
            upload_time="2024-01-14T08:00:00.000Z",
        ),
        exercise_body(
            id="NEWER",
            has_route=True,
            start_time="2024-01-15T09:00:00",  # 07:00Z
            upload_time="2024-01-15T08:00:00.000Z",
        ),
    ]
    first = await run_polar_sync(polar_context)
    assert first.status == "active" and first.last_error is None
    assert as_utc(first.last_synced_at) == polar_context["now"]
    assert route_requests(polar_context) == ["/v3/exercises/NEWER"]
    # OLDER is deferred; NEWER waits only for a stored row to confirm its route.
    assert set((await stored_bundle(polar_context))["polar_route_pending"]) == {
        "polar:OLDER",
        "polar:NEWER",
    }
    # Five days on, `since` (new cursor - 2 days = 2024-01-14T12:00Z) is past OLDER's upload
    # and start. The stored-row query still finds it pending without a route, and phase 4's
    # Tier-0 pre-skip keeps its replay because it now carries a route the row lacks.
    later = polar_context["now"] + datetime.timedelta(days=5)
    monkeypatch.setattr(oh, "_now", lambda: later)
    polar_context["seen"].clear()
    second = await run_polar_sync(polar_context)
    assert second.status == "active" and as_utc(second.last_synced_at) == later
    assert route_requests(polar_context) == ["/v3/exercises/OLDER"]
    assert set((await stored_bundle(polar_context))["polar_route_pending"]) == {"polar:OLDER"}
    _, workouts = await list_polar_records(client, polar_context)
    assert {w["external_id"]: w["has_route"] for w in workouts} == {
        "polar:OLDER": True,
        "polar:NEWER": True,
    }
    polar_context["seen"].clear()
    await run_polar_sync(polar_context)
    assert route_requests(polar_context) == []  # a stored route is never re-requested
    assert "polar_route_pending" not in await stored_bundle(polar_context)  # confirmed


@pytest.mark.parametrize("route_status", [404, 204])
async def test_polar_terminal_no_route_answer_is_not_requested_again(
    client, polar_context, route_status
):
    polar_context["state"]["route_status"] = route_status
    first = await run_polar_sync(polar_context)
    assert first.status == "active" and first.last_error is None  # never cursor-holding
    assert as_utc(first.last_synced_at) == polar_context["now"]
    assert route_requests(polar_context) == ["/v3/exercises/ABC123"]
    assert "polar_route_pending" not in await stored_bundle(polar_context)
    _, workouts = await list_polar_records(client, polar_context)
    assert workouts[0]["has_route"] is False and workouts[0]["total_distance_m"] == 12345
    polar_context["seen"].clear()
    polar_context["state"]["route_status"] = 200
    await run_polar_sync(polar_context)  # still listed with has_route: true
    assert route_requests(polar_context) == []


async def test_polar_pending_routes_survive_a_token_refresh(client, polar_context, monkeypatch):
    polar_context["state"]["route_status"] = 503
    await run_polar_sync(polar_context)
    assert set((await stored_bundle(polar_context))["polar_route_pending"]) == {"polar:ABC123"}

    async def rotated(client, provider, bundle):
        # A token response carries no route memory; persist_tokens must keep it.
        return {key: value for key, value in bundle.items() if key != "polar_route_pending"}

    monkeypatch.setattr(oh, "ensure_fresh", rotated)
    polar_context["state"]["route_status"] = 200
    polar_context["seen"].clear()
    await run_polar_sync(polar_context)
    assert route_requests(polar_context) == ["/v3/exercises/ABC123"]
    _, workouts = await list_polar_records(client, polar_context)
    assert workouts[0]["has_route"] is True


async def test_polar_direct_sync_updates_external_id_replay_and_same_source_night(
    client, polar_context, monkeypatch
):
    applied_routes = []
    original_apply = exercise_service._apply_route

    async def tracked_apply(session, cipher, ws, prepared, *, store):
        # The route arrives prepared (validated points + exact plaintext) for quota.
        if prepared:
            applied_routes.append(list(prepared.points))
        await original_apply(session, cipher, ws, prepared, store=store)

    monkeypatch.setattr(exercise_service, "_apply_route", tracked_apply)
    first = await run_polar_sync(polar_context)
    assert first.status == "active" and first.last_error is None
    nights, workouts = await list_polar_records(client, polar_context)
    assert len(nights) == len(workouts) == 1
    night_id, workout_id = nights[0]["id"], workouts[0]["id"]
    assert nights[0]["source"] == "device" and nights[0]["source_app"] == "Polar"
    assert nights[0]["night_of"] == "2024-01-15"
    assert nights[0]["duration_min"] == 450 and nights[0]["quality"] is None
    assert nights[0]["stages"][-1]["end"] == nights[0]["sleep_end"]
    assert workouts[0]["source"] == "polar" and workouts[0]["source_app"] == "Polar"
    assert workouts[0]["external_id"] == "polar:ABC123"
    assert workouts[0]["performed_on"] == "2024-01-15"
    assert workouts[0]["has_route"] is True
    assert workouts[0]["total_distance_m"] == 12345  # vendor total, not ~100 m route prefix
    assert applied_routes[0][0]["lat"] == 51.5
    assert (
        applied_routes[0][0]["t"]
        == datetime.datetime(2024, 1, 14, 22, 30, tzinfo=datetime.UTC).timestamp()
    )

    polar_context["state"]["nights"][0]["light_sleep"] = 12600
    # Stable identity with an edited clock proves this is not start-second dedup.
    polar_context["state"]["workouts"][0].update(
        start_time="2024-01-15T00:35:00",
        calories=600,
        distance=13000,
    )
    await run_polar_sync(polar_context)
    await run_polar_sync(polar_context)  # unchanged replay must also remain singular
    nights, workouts = await list_polar_records(client, polar_context)
    assert len(nights) == len(workouts) == 1
    assert nights[0]["id"] == night_id and nights[0]["duration_min"] == 420
    assert workouts[0]["id"] == workout_id and workouts[0]["total_distance_m"] == 13000
    assert workouts[0]["calories"] == 600
    assert workouts[0]["avg_hr"] == 135 and workouts[0]["max_hr"] == 171
    assert as_utc(datetime.datetime.fromisoformat(workouts[0]["started_at"])).minute == 35
    # The route was read once; both replays found the stored row with a route and asked
    # for nothing: candidates come from stored rows.
    assert len(applied_routes) == 1
    assert route_requests(polar_context) == ["/v3/exercises/ABC123"]
    assert (await stored_route(client, polar_context, workout_id))[0]["lat"] == 51.5
    assert not workouts[0].get("route")
    async with appdb.SessionLocal() as session:
        row = await session.get(WorkoutSession, uuid.UUID(workout_id))
        encrypted = await exercise_service.load_route_ciphertext(session, row)
        assert encrypted and b'"lat"' not in encrypted
        assert row.external_id == "polar:ABC123"
        sleep_row = await session.get(SleepEntry, uuid.UUID(night_id))
        assert sleep_row.payload_ciphertext and b'"stages"' not in sleep_row.payload_ciphertext


async def test_polar_replay_never_rerequests_a_stored_route_and_keeps_the_track(
    client, polar_context, monkeypatch
):
    await run_polar_sync(polar_context)
    assert route_requests(polar_context) == ["/v3/exercises/ABC123"]
    # Inside the overlap a summary edit still replays, route-less: the Tier-0 query finds
    # the stored row with a route, so no detail is requested, and the track survives.
    polar_context["seen"].clear()
    polar_context["state"]["workouts"][0]["calories"] = 600
    synced = await run_polar_sync(polar_context)
    assert synced.status == "active" and route_requests(polar_context) == []
    _, workouts = await list_polar_records(client, polar_context)
    assert workouts[0]["calories"] == 600 and workouts[0]["has_route"] is True
    assert (await stored_route(client, polar_context, workouts[0]["id"]))[0]["lat"] == 51.5
    # Ten days on the exercise is still in Polar's 30-day list but starts before `since`:
    # phase 4's Tier-0 pre-skip drops it from the replay, and still no route is requested.
    later = datetime.datetime(2024, 1, 26, 12, tzinfo=datetime.UTC)
    monkeypatch.setattr(oh, "_now", lambda: later)
    async with appdb.SessionLocal() as session:
        integration = await session.get(Integration, polar_context["integration_id"])
        integration.last_synced_at = later - datetime.timedelta(days=1)
        await session.commit()
    polar_context["seen"].clear()
    synced = await run_polar_sync(polar_context)
    assert synced.status == "active" and route_requests(polar_context) == []
    _, workouts = await list_polar_records(client, polar_context)
    assert workouts[0]["calories"] == 600 and workouts[0]["has_route"] is True
    assert (await stored_route(client, polar_context, workouts[0]["id"]))[0]["lat"] == 51.5


@pytest.mark.parametrize("source_app, source", [(None, "manual"), ("Oura", "device")])
async def test_polar_manual_and_other_source_nights_win_and_are_counted_skipped(
    client, polar_context, source_app, source
):
    made = await client.post(
        f"/families/{polar_context['family']}/sleep-entries",
        headers=polar_context["headers"],
        json={
            "member_id": polar_context["member"],
            "night_of": "2024-01-15",
            "sleep_start": "2024-01-14T23:00:00+02:00",
            "sleep_end": "2024-01-15T07:00:00+02:00",
            "duration_min": 390,
            "source": source,
            "source_app": source_app,
            "quality": 4,
            "journal": "Patient annotation survives.",
        },
    )
    assert made.status_code == 201, made.text
    await run_polar_sync(polar_context)
    nights, workouts = await list_polar_records(client, polar_context)
    assert len(nights) == len(workouts) == 1
    assert nights[0]["id"] == made.json()["id"]
    assert nights[0]["duration_min"] == 390 and nights[0]["quality"] == 4
    assert nights[0]["journal"] == "Patient annotation survives."
    assert nights[0]["source_app"] == source_app
    async with appdb.SessionLocal() as session:
        outcome = await ca.upsert_pulled_night(
            session,
            family_id=uuid.UUID(polar_context["family"]),
            member_id=uuid.UUID(polar_context["member"]),
            provider="polar",
            night=oh.map_polar_sleep(sleep_body()),
            principal=Principal.worker("polar-test"),
        )
        assert outcome == "skipped"
        await session.commit()


async def test_polar_sleep_list_failure_holds_the_cursor_and_keeps_workouts(client, polar_context):
    polar_context["state"]["sleep_status"] = 500
    failed = await run_polar_sync(polar_context)
    assert failed.status == "error" and failed.last_error == "partial: polar_sleep"
    assert as_utc(failed.last_synced_at) == polar_context["cursor"]
    nights, workouts = await list_polar_records(client, polar_context)
    assert nights == [] and len(workouts) == 1  # the successful sibling was persisted
    polar_context["state"]["sleep_status"] = 200
    recovered = await run_polar_sync(polar_context)
    assert recovered.status == "active" and recovered.last_error is None
    assert as_utc(recovered.last_synced_at) == polar_context["now"]
    nights, again = await list_polar_records(client, polar_context)
    assert len(nights) == 1 and again[0]["id"] == workouts[0]["id"]


@pytest.mark.parametrize(
    "bad",
    [
        {"sleep_start_time": "bad"},
        {"sleep_start_time": None},
        {"sleep_end_time": 123},
    ],
)
async def test_polar_malformed_night_is_skipped_and_a_corrected_night_still_arrives(
    client, polar_context, bad
):
    correct = sleep_body(
        date="2024-01-16",
        sleep_start_time="2024-01-15T23:00:00+02:00",
        sleep_end_time="2024-01-16T07:00:00+02:00",
    )
    polar_context["state"]["nights"].append({**correct, **bad})
    synced = await run_polar_sync(polar_context)
    assert synced.status == "active" and synced.last_error is None
    assert as_utc(synced.last_synced_at) == polar_context["now"]  # never cursor-holding
    nights, _ = await list_polar_records(client, polar_context)
    assert len(nights) == 1
    polar_context["state"]["nights"][-1] = correct
    await run_polar_sync(polar_context)  # the 28-day list is re-read whatever the cursor
    nights, _ = await list_polar_records(client, polar_context)
    assert len(nights) == 2


async def test_polar_malformed_exercise_is_skipped_and_a_corrected_replay_imports(
    client, polar_context
):
    polar_context["state"]["workouts"][0]["duration"] = "broken"
    synced = await run_polar_sync(polar_context)
    assert synced.status == "active" and synced.last_error is None
    assert as_utc(synced.last_synced_at) == polar_context["now"]
    nights, workouts = await list_polar_records(client, polar_context)
    assert len(nights) == 1 and workouts == []
    polar_context["state"]["workouts"][0]["duration"] = "PT1H2M3.5S"
    await run_polar_sync(polar_context)  # still in Polar's 30-day list: no lower bound
    _, workouts = await list_polar_records(client, polar_context)
    assert len(workouts) == 1 and workouts[0]["has_route"] is True


@pytest.mark.parametrize("field", ["sport", "detailed_sport_info"])
@pytest.mark.parametrize("value", [["RUNNING"], {"name": "RUNNING"}])
async def test_polar_malformed_sport_field_imports_generic_workout_with_route(
    client, polar_context, field, value
):
    polar_context["state"]["workouts"][0][field] = value
    synced = await run_polar_sync(polar_context)
    assert synced.status == "active" and synced.last_error is None
    assert as_utc(synced.last_synced_at) == polar_context["now"]
    _, workouts = await list_polar_records(client, polar_context)
    assert len(workouts) == 1
    assert workouts[0]["activity_type"] == "sport"
    assert workouts[0]["external_id"] == "polar:ABC123"
    assert workouts[0]["total_distance_m"] == 12345
    assert workouts[0]["has_route"] is True


async def test_polar_transient_route_failure_stays_pending_without_holding_the_cursor(
    client, polar_context
):
    polar_context["state"]["route_status"] = 503
    synced = await run_polar_sync(polar_context)
    assert synced.status == "active" and synced.last_error is None
    assert as_utc(synced.last_synced_at) == polar_context["now"]  # enrichment never holds it
    assert set((await stored_bundle(polar_context))["polar_route_pending"]) == {"polar:ABC123"}
    _, workouts = await list_polar_records(client, polar_context)
    assert len(workouts) == 1 and workouts[0]["has_route"] is False
    assert workouts[0]["total_distance_m"] == 12345
    polar_context["state"]["route_status"] = 200
    recovered = await run_polar_sync(polar_context)
    assert recovered.status == "active"
    _, again = await list_polar_records(client, polar_context)
    assert again[0]["id"] == workouts[0]["id"] and again[0]["has_route"] is True
    polar_context["seen"].clear()
    await run_polar_sync(polar_context)  # the stored route confirms the pending entry
    assert route_requests(polar_context) == []
    assert "polar_route_pending" not in await stored_bundle(polar_context)


@pytest.mark.parametrize("distance", [12345, None])
async def test_polar_capped_route_clears_unavailable_whole_session_summaries(
    client, polar_context, monkeypatch, distance
):
    # Exercises phase 4's `route_truncated` handling with a Polar route; it does not
    # re-implement it. A failure here is a phase-4 defect (see Step 3).
    monkeypatch.setattr(oh, "MAX_ROUTE_POINTS", 2)
    polar_context["state"]["workouts"] = [exercise_body(has_route=True, distance=distance)]
    polar_context["state"]["route"] = [
        {"latitude": 51.5, "longitude": -0.1, "time": "PT0S"},
        {"latitude": 51.5009, "longitude": -0.1, "time": "PT60S"},
        {"latitude": 51.5018, "longitude": -0.1, "time": "PT120S"},
    ]
    await run_polar_sync(polar_context)
    _, workouts = await list_polar_records(client, polar_context)
    workout = workouts[0]
    assert workout["total_distance_m"] == distance
    for name in ("elevation_gain_m", "elevation_loss_m", "moving_seconds", "break_count"):
        assert workout[name] is None  # a capped prefix is not a whole-session summary
    assert len(await stored_route(client, polar_context, workout["id"])) == 2


async def test_polar_canonical_records_and_routes_round_trip_archive(client, polar_context):
    await run_polar_sync(polar_context)
    response = await client.get(
        f"/families/{polar_context['family']}/archive",
        headers=await proof_headers(client, polar_context["headers"], polar_context["family"]),
    )
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        nights = json.loads(archive.read("data/sleep_entries.json"))
        workouts = json.loads(archive.read("data/workouts.json"))
        assert nights[0]["source_app"] == "Polar" and nights[0]["duration_min"] == 450
        assert nights[0]["stages"][-1]["end"] == nights[0]["sleep_end"]
        assert workouts[0]["source_app"] == "Polar" and workouts[0]["external_id"] == "polar:ABC123"
        assert workouts[0]["route"][0]["lat"] == 51.5
        assert "index.html" in archive.namelist()
        assert any(name.startswith("viewer/data/") for name in archive.namelist())
    headers, family, _ = await register_family(client, "polar-archive-target@example.com")
    imported = await client.post(
        f"/families/{family}/archive/import",
        headers=headers,
        files={"file": ("polar.zip", response.content, "application/zip")},
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["counts"]["sleep_entries"] == 1
    assert imported.json()["counts"]["workouts"] == 1
    restored_nights = (
        await client.get(
            f"/families/{family}/sleep-entries",
            headers=headers,
            params={"start": "2024-01-15", "end": "2024-01-16"},
        )
    ).json()
    restored_workouts = (
        await client.get(f"/families/{family}/workout-sessions", headers=headers)
    ).json()
    assert restored_nights[0]["source_app"] == "Polar"
    assert restored_nights[0]["duration_min"] == 450
    assert restored_nights[0]["stages"] == nights[0]["stages"]
    assert restored_workouts[0]["source_app"] == "Polar"
    assert restored_workouts[0]["external_id"] == "polar:ABC123"
    # Phase 4's portable vendor-total retention, exercised with Polar data.
    assert restored_workouts[0]["total_distance_m"] == 12345
    restored_route = (
        await client.get(
            f"/families/{family}/workout-sessions/{restored_workouts[0]['id']}/route",
            headers=headers,
        )
    ).json()
    assert restored_route["points"][0]["lat"] == 51.5


async def test_polar_pending_survives_malformed_listed_row_after_cursor_advances(
    client, polar_context, monkeypatch
):
    polar_context["state"]["route_status"] = 503
    await run_polar_sync(polar_context)
    _, workouts = await list_polar_records(client, polar_context)
    workout_id = workouts[0]["id"]
    expected_pending = {"polar:ABC123": [upload_epoch(15), 1]}
    assert (await stored_bundle(polar_context))["polar_route_pending"] == expected_pending

    polar_context["state"]["workouts"][0]["duration"] = "broken"
    later = polar_context["now"] + datetime.timedelta(days=5)
    monkeypatch.setattr(oh, "_now", lambda: later)
    polar_context["seen"].clear()
    synced = await run_polar_sync(polar_context)
    assert synced.status == "active" and as_utc(synced.last_synced_at) == later
    assert route_requests(polar_context) == []
    assert (await stored_bundle(polar_context))["polar_route_pending"] == expected_pending

    polar_context["state"]["workouts"][0]["duration"] = "PT1H2M3.5S"
    polar_context["state"]["route_status"] = 200
    monkeypatch.setattr(oh, "_now", lambda: later + datetime.timedelta(days=1))
    await run_polar_sync(polar_context)
    assert route_requests(polar_context) == ["/v3/exercises/ABC123"]
    _, workouts = await list_polar_records(client, polar_context)
    assert workouts[0]["id"] == workout_id and workouts[0]["has_route"] is True
    assert (await stored_route(client, polar_context, workout_id))[0]["lat"] == 51.5


async def test_polar_complete_list_drops_truly_absent_pending_route(polar_context):
    polar_context["state"]["route_status"] = 503
    await run_polar_sync(polar_context)
    assert "polar_route_pending" in await stored_bundle(polar_context)
    polar_context["state"]["workouts"] = []
    polar_context["seen"].clear()
    await run_polar_sync(polar_context)
    assert "polar_route_pending" not in await stored_bundle(polar_context)
    assert route_requests(polar_context) == []


async def test_polar_success_on_last_attempt_survives_persist_rollback(
    client, polar_context, monkeypatch
):
    # Real failed reads establish count 2 and a stored route-less canonical workout.
    polar_context["state"]["route_status"] = 503
    for _ in range(2):
        await run_polar_sync(polar_context)
    expected_pending = {"polar:ABC123": [upload_epoch(15), 2]}
    assert (await stored_bundle(polar_context))["polar_route_pending"] == expected_pending
    polar_context["state"]["route_status"] = 200
    polar_context["seen"].clear()
    real_upsert = oh.upsert_pulled_workout

    async def rolled_back_upsert(*args, **kwargs):
        outcome = await real_upsert(*args, **kwargs)
        assert outcome == "updated"
        await args[0].flush()
        raise SQLAlchemyError("force rollback after attaching the route")

    with monkeypatch.context() as patch:
        patch.setattr(oh, "upsert_pulled_workout", rolled_back_upsert)
        failed = await run_polar_sync(polar_context)
    assert failed.status == "error" and failed.last_error == "partial: workouts:persist"
    assert (await stored_bundle(polar_context))["polar_route_pending"] == expected_pending
    _, workouts = await list_polar_records(client, polar_context)
    assert workouts[0]["has_route"] is False  # the flushed route really rolled back

    recovered = await run_polar_sync(polar_context)
    assert recovered.status == "active" and recovered.last_error is None
    _, workouts = await list_polar_records(client, polar_context)
    assert workouts[0]["has_route"] is True
    assert (await stored_bundle(polar_context))["polar_route_pending"] == expected_pending
    assert (await stored_route(client, polar_context, workouts[0]["id"]))[0]["lat"] == 51.5
    await run_polar_sync(polar_context)
    assert "polar_route_pending" not in await stored_bundle(polar_context)
    assert route_requests(polar_context) == ["/v3/exercises/ABC123"] * 2


@pytest.mark.parametrize("oversize", [False, True], ids=["server-error", "oversize-list"])
async def test_polar_exercise_list_failure_keeps_nights_cursor_and_pending(
    client, polar_context, monkeypatch, oversize
):
    polar_context["state"]["route_status"] = 503
    await run_polar_sync(polar_context)
    expected_pending = {"polar:ABC123": [upload_epoch(15), 1]}
    # Supply a second valid night to prove the successful sibling still writes.
    polar_context["state"]["nights"].append(
        sleep_body(
            date="2024-01-16",
            sleep_start_time="2024-01-15T23:00:00+02:00",
            sleep_end_time="2024-01-16T07:00:00+02:00",
        )
    )
    if oversize:
        monkeypatch.setattr(oh, "DATA_MAX_BYTES", 2048)
        polar_context["state"]["exercise_content"] = b" " * 2049
    else:
        polar_context["state"]["exercise_status"] = 500
    later = polar_context["now"] + datetime.timedelta(days=1)
    monkeypatch.setattr(oh, "_now", lambda: later)
    polar_context["seen"].clear()
    failed = await run_polar_sync(polar_context)
    assert failed.status == "error" and failed.last_error == "partial: polar_exercises"
    assert as_utc(failed.last_synced_at) == polar_context["now"]
    assert (await stored_bundle(polar_context))["polar_route_pending"] == expected_pending
    nights, workouts = await list_polar_records(client, polar_context)
    assert len(nights) == 2 and len(workouts) == 1
    assert route_requests(polar_context) == []
    polar_context["state"].update(exercise_content=None, exercise_status=200, route_status=200)
    recovered = await run_polar_sync(polar_context)
    assert recovered.status == "active" and as_utc(recovered.last_synced_at) == later
    _, workouts = await list_polar_records(client, polar_context)
    assert workouts[0]["has_route"] is True


async def test_polar_route_401_refreshes_real_tokens_preserving_grant_receipt_and_pending(
    client, polar_context, monkeypatch
):
    monkeypatch.setattr(oh, "_POLAR_ROUTE_FETCH_BUDGET", 1)
    polar_context["state"]["workouts"] = gps_uploads(14, 15)
    expected_pending = {f"polar:E{day}": [upload_epoch(day), 2] for day in (14, 15)}
    async with appdb.SessionLocal() as session:
        integration = await session.get(Integration, polar_context["integration_id"])
        bundle = await oh._load_bundle(session, integration, Principal.worker("polar-test"))
        # The read lease holds the SHARED family lock to commit; the store below is a write.
        await session.commit()
        bundle.update(
            scope="accesslink.read_all",
            polar_registered_user_id=123,
            polar_route_pending=expected_pending,
        )
        await oh.store_bundle(session, integration, bundle, Principal.worker("polar-test"))
        await session.commit()
    polar_context["state"]["route_token"] = "Bearer ROTATED"
    synced = await run_polar_sync(polar_context)
    assert synced.status == "active" and synced.last_error is None
    assert as_utc(synced.last_synced_at) == polar_context["now"]
    assert route_requests(polar_context) == ["/v3/exercises/E15"] * 2
    assert polar_context["seen"].count(("POST", "/v2/oauth2/token")) == 1
    assert ("POST", "/v3/users") not in polar_context["seen"]  # registration receipt survived
    bundle = await stored_bundle(polar_context)
    assert bundle["access_token"] == "ROTATED" and bundle["refresh_token"] == "REFRESH"
    assert bundle["x_user_id"] == bundle["polar_registered_user_id"] == 123
    assert bundle["scope"] == "accesslink.read_all"
    assert bundle["polar_route_pending"] == expected_pending
    _, workouts = await list_polar_records(client, polar_context)
    assert {w["external_id"]: w["has_route"] for w in workouts} == {
        "polar:E14": False,
        "polar:E15": True,
    }


async def test_polar_route_budget_counts_logical_reads_including_recovered_429s(
    client, polar_context, monkeypatch
):
    monkeypatch.setattr(oh, "_POLAR_ROUTE_FETCH_BUDGET", 1)
    polar_context["state"]["workouts"] = gps_uploads(14, 15)
    polar_context["state"]["route_retries"] = 2
    synced = await run_polar_sync(polar_context)
    assert synced.status == "active" and synced.last_error is None
    assert route_requests(polar_context) == ["/v3/exercises/E15"] * 3
    assert (await stored_bundle(polar_context))["polar_route_pending"] == {
        f"polar:E{day}": [upload_epoch(day), 0] for day in (14, 15)
    }
    _, workouts = await list_polar_records(client, polar_context)
    assert {w["external_id"]: w["has_route"] for w in workouts} == {
        "polar:E14": False,
        "polar:E15": True,
    }
