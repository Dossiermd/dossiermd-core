"""Polar workouts take cloud precedence from the AccessLink registration.

Polar lists only exercises uploaded AFTER our client is registered with the user's Polar
account, and registration happens on the first sync that gets through, which can be days after
connecting. So a phone workout may be skipped only from `Integration.registration_confirmed_at` (a Tier-0
stamp the sync writes once registration is confirmed), never from `connected_at`: before
registration the cloud can never fetch it, and skipping the phone copy would lose it.
"""

from __future__ import annotations

import datetime
import json
import uuid
from unittest.mock import AsyncMock

import pytest

import app.db as _appdb
from app.models.integration import Integration
from app.security.principal import Principal
from app.services import oauth_health as oh
from tests.test_device_precedence import (  # noqa: F401 — _providers_enabled is autouse
    _auth,
    _ctx,
    _providers_enabled,
    ago,
    connect,
    coverage_for,
    covered_kinds,
    now,
    reconnect,
    set_row,
    singleton,
)
from tests.test_oauth_sync import _creator_user_id, _make_integration

FLOOR = datetime.datetime(2026, 10, 9, tzinfo=datetime.UTC)


@pytest.fixture(autouse=True)
def _polar_configured(monkeypatch):
    """A sync re-checks the target-family policy, which counts a connector only when
    the server holds its credentials; these tests hold none, so the provider reads as set up."""
    monkeypatch.setattr(oh, "is_enabled", lambda provider: True)


# --- The sync stamps registration_confirmed_at ------------------------------------------------------


def _polar_fakes(monkeypatch, *, register_fails: bool = False) -> list[int]:
    registrations: list[int] = []

    async def fresh(client, provider, bundle):
        return bundle

    async def register(client, token, member_id, *, expected_provider_user_id):
        if register_fails:
            raise oh.PolarAccessError("polar_registration_failed")
        registrations.append(expected_provider_user_id)
        return "registered"

    async def fetch(client, provider, token, since, until, *, scopes=None):
        return oh.FetchResult([], [])

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "register_polar_user", register)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    return registrations


async def _sync(integration_id: uuid.UUID) -> Integration:
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        assert integration is not None
        await oh.sync_oauth_integration(session, integration, Principal.worker("test"))
        await session.commit()
    async with _appdb.SessionLocal() as session:
        stored = await session.get(Integration, integration_id)
        assert stored is not None
        return stored


def _utc(at: datetime.datetime | None) -> datetime.datetime | None:
    return None if at is None else at.replace(tzinfo=at.tzinfo or datetime.UTC)


async def test_registration_stamps_the_confirmation_once(client, monkeypatch):
    _, unit, member = await _ctx(client, "polar-anchor-first@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "refresh_token": "RT", "x_user_id": 42},
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    registrations = _polar_fakes(monkeypatch)
    first = datetime.datetime(2026, 10, 12, 9, tzinfo=datetime.UTC)
    monkeypatch.setattr(oh, "_now", lambda: first)
    assert _utc((await _sync(integration_id)).registration_confirmed_at) == first
    # A later sync is already registered: the anchor never moves forward.
    monkeypatch.setattr(oh, "_now", lambda: first + datetime.timedelta(hours=2))
    assert _utc((await _sync(integration_id)).registration_confirmed_at) == first
    assert registrations == [42]


async def test_a_grant_registered_before_this_column_is_anchored_on_its_next_sync(
    client, monkeypatch
):
    _, unit, member = await _ctx(client, "polar-anchor-legacy@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {
            "access_token": "AT",
            "refresh_token": "RT",
            "x_user_id": 42,
            "polar_registered_user_id": 42,
        },
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    registrations = _polar_fakes(monkeypatch)
    at = datetime.datetime(2026, 10, 12, 9, tzinfo=datetime.UTC)
    monkeypatch.setattr(oh, "_now", lambda: at)
    writes = []
    from sqlalchemy import event

    async with _appdb.SessionLocal() as session:
        engine = session.bind.sync_engine

    def record_write(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE integrations"):
            writes.append(statement)

    async def fetch(*args, **kwargs):
        assert writes == []  # no registration UPDATE/row lock before vendor I/O
        return oh.FetchResult([], [])

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    event.listen(engine, "before_cursor_execute", record_write)
    try:
        stored = await _sync(integration_id)
    finally:
        event.remove(engine, "before_cursor_execute", record_write)
    assert stored.status == "active"
    assert _utc(stored.registration_confirmed_at) == at
    assert registrations == []


async def test_a_revoked_legacy_registration_never_gets_confirmed(client, monkeypatch):
    _, unit, member = await _ctx(client, "polar-anchor-revoked@example.com")
    iid = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "x_user_id": 42, "polar_registered_user_id": 42},
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    _polar_fakes(monkeypatch)
    monkeypatch.setattr(
        oh, "fetch_readings", AsyncMock(side_effect=oh.OAuthUnauthorized("HTTP 401"))
    )
    stored = await _sync(iid)
    assert stored.status == "error"
    assert stored.registration_confirmed_at is None


async def test_a_rejected_polar_workout_withholds_coverage_and_accepts_the_phone_copy(
    client, monkeypatch
):
    import httpx

    from app.services import connector_activity as activity
    from tests.test_polar_activity import exercise_body, run_workouts

    token, unit, member = await _ctx(client, "polar-persist-rejected@example.com")
    iid = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "x_user_id": 42, "polar_registered_user_id": 42},
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    await set_row(iid, connected_at=ago(0.1), registration_confirmed_at=ago(0.1))
    _polar_fakes(monkeypatch)
    result = await run_workouts(
        lambda request: httpx.Response(
            200, json=[exercise_body(start_time="2026-10-09T11:00:00", start_time_utc_offset=0)]
        ),
        until=now(),
    )
    assert len(result.workouts) == 1
    monkeypatch.setattr(oh, "fetch_readings", AsyncMock(return_value=result))
    real_create = activity.create_workout_session
    monkeypatch.setattr(
        activity, "create_workout_session", AsyncMock(side_effect=ValueError("rejected"))
    )
    stored = await _sync(iid)
    assert stored.status == "active"
    assert stored.coverage_withheld is not None and "workouts" in stored.coverage_withheld
    body = singleton("workout-sessions", member, label="Polar")
    body.update(
        performed_on=result.workouts[0].start.date().isoformat(),
        started_at=result.workouts[0].start.isoformat(),
    )
    monkeypatch.setattr(activity, "create_workout_session", real_create)
    response = await client.post(
        f"/families/{unit}/workout-sessions", headers=_auth(token), json=body
    )
    assert response.status_code == 201, response.text


async def test_a_rejected_polar_workout_withholds_coverage_on_a_partial_pull(client, monkeypatch):
    # Adversarial review: another endpoint failing in the same pull kept the old (empty)
    # coverage snapshot, so coverage stayed on and the phone copy was refused too.
    import httpx

    from app.services import connector_activity as activity
    from tests.test_polar_activity import exercise_body, run_workouts

    token, unit, member = await _ctx(client, "polar-persist-rejected-partial@example.com")
    iid = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "x_user_id": 42, "polar_registered_user_id": 42},
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    await set_row(
        iid,
        connected_at=ago(0.1),
        registration_confirmed_at=ago(0.1),
        last_synced_at=ago(0.05),
        coverage_withheld='{"sleep": [["2026-10-01T00:00:00+00:00", null]]}',
    )
    _polar_fakes(monkeypatch)
    result = await run_workouts(
        lambda request: httpx.Response(
            200, json=[exercise_body(start_time="2026-10-09T11:00:00", start_time_utc_offset=0)]
        ),
        until=now(),
    )
    assert len(result.workouts) == 1
    result.failures.append("continuous-heart-rate")
    monkeypatch.setattr(oh, "fetch_readings", AsyncMock(return_value=result))
    real_create = activity.create_workout_session
    monkeypatch.setattr(
        activity, "create_workout_session", AsyncMock(side_effect=ValueError("rejected"))
    )
    stored = await _sync(iid)
    assert stored.status == "error"
    # Added to the previous snapshot, which a partial pull otherwise keeps unchanged.
    assert list(json.loads(stored.coverage_withheld)) == ["sleep", "workouts"]
    body = singleton("workout-sessions", member, label="Polar")
    body.update(
        performed_on=result.workouts[0].start.date().isoformat(),
        started_at=result.workouts[0].start.isoformat(),
    )
    monkeypatch.setattr(activity, "create_workout_session", real_create)
    response = await client.post(
        f"/families/{unit}/workout-sessions", headers=_auth(token), json=body
    )
    assert response.status_code == 201, response.text


async def test_a_failed_registration_leaves_no_anchor(client, monkeypatch):
    _, unit, member = await _ctx(client, "polar-anchor-failed@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "refresh_token": "RT", "x_user_id": 42},
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    _polar_fakes(monkeypatch, register_fails=True)
    stored = await _sync(integration_id)
    assert stored.registration_confirmed_at is None
    assert stored.status == "error"


async def test_reconnecting_clears_the_anchor_until_the_new_grant_registers(client, monkeypatch):
    from app.api import integrations as api

    token, unit, member = await _ctx(client, "polar-anchor-reconnect@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {
            "access_token": "AT",
            "refresh_token": "RT",
            "x_user_id": 42,
            "polar_registered_user_id": 42,
        },
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    await set_row(integration_id, registration_confirmed_at=ago(30))
    _polar_fakes(monkeypatch, register_fails=True)
    monkeypatch.setattr(oh, "is_enabled", lambda key: key == "polar")
    monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))
    monkeypatch.setattr(
        oh,
        "exchange_code",
        AsyncMock(return_value={"access_token": "AT2", "refresh_token": "RT2", "x_user_id": 42}),
    )
    # The signed state's expiry is checked against the real clock, not the suite's pinned one.
    monkeypatch.setattr(oh, "_now", lambda: datetime.datetime.now(datetime.UTC))
    state = oh.sign_state("polar", uuid.UUID(unit), uuid.UUID(member))
    response = await client.post(
        f"/families/{unit}/integrations/oauth/polar/complete",
        headers=_auth(token),
        json={"code": "code", "state": state, "member_id": member},
    )
    assert response.status_code == 201, response.text
    async with _appdb.SessionLocal() as session:
        stored = await session.get(Integration, integration_id)
        assert stored is not None
        assert stored.registration_confirmed_at is None


# --- Coverage follows registration_confirmed_at -------------------------------------------------------


async def test_polar_workouts_are_not_covered_before_registration(client):
    _, unit, member = await _ctx(client, "polar-cover-unregistered@example.com")
    await connect(unit, member, "polar", connected_at=ago(5))
    assert "workouts" not in await covered_kinds(unit, member, "Polar")


def _window() -> tuple[datetime.datetime, datetime.datetime]:
    """A span after the Polar workouts code floor and before the suite's pinned clock."""
    return max(FLOOR, now() - datetime.timedelta(days=3)), now()


def _between(fraction: float) -> datetime.datetime:
    low, high = _window()
    return low + (high - low) * fraction


async def test_polar_workouts_are_covered_from_registration(client):
    _, unit, member = await _ctx(client, "polar-cover-registered@example.com")
    connected = ago(5)
    row_id = await connect(unit, member, "polar", connected_at=connected)
    registered = _between(0.5)
    await set_row(row_id, registration_confirmed_at=registered)
    starts = (await coverage_for(unit, member))["Polar"].kinds
    assert starts["workouts"] == registered
    # Registration moves only the workouts start.
    assert starts["heart_rate"] == connected - datetime.timedelta(days=90)


async def test_a_reconnect_drops_polar_workout_coverage_until_registration(client):
    _, unit, member = await _ctx(client, "polar-cover-reconnect@example.com")
    row_id = await connect(unit, member, "polar", connected_at=ago(5))
    await set_row(row_id, registration_confirmed_at=ago(3))
    await reconnect(row_id, connected_at=ago(0.01))
    await set_row(row_id, last_synced_at=ago(0.001), registration_confirmed_at=None)
    assert "workouts" not in await covered_kinds(unit, member, "Polar")


@pytest.mark.parametrize(
    "synced_days_ago,covered",
    [(29, True), (31, False)],  # Polar lists exercises uploaded in the last 30 days
)
async def test_polar_workout_coverage_needs_a_pull_inside_the_exercise_window(
    client, synced_days_ago, covered
):
    _, unit, member = await _ctx(client, f"polar-cover-stale-{synced_days_ago}@example.com")
    row_id = await connect(
        unit, member, "polar", connected_at=ago(200), synced_days_ago=synced_days_ago
    )
    await set_row(row_id, registration_confirmed_at=ago(150))
    assert ("workouts" in await covered_kinds(unit, member, "Polar")) is covered


async def test_phone_workouts_before_registration_are_kept_and_after_it_skipped(client):
    """The U3 duplicate fixed: after registration the phone copy of a Polar workout is
    refused (the cloud supplies it); before registration it is still stored."""
    token, unit, member = await _ctx(client, "polar-cover-uploads@example.com")
    h = _auth(token)
    row_id = await connect(unit, member, "polar", connected_at=ago(6))
    await set_row(row_id, registration_confirmed_at=_between(0.5))
    for fraction, expected in [(0.25, 201), (0.75, 409)]:
        started = _between(fraction)
        body = singleton("workout-sessions", member, label="Polar")
        body.update(performed_on=started.date().isoformat(), started_at=started.isoformat())
        result = await client.post(f"/families/{unit}/workout-sessions", headers=h, json=body)
        assert result.status_code == expected, (fraction, result.text)


# --- An exercise Polar lists but we cannot map withholds workout coverage -----------------


@pytest.mark.parametrize(
    "broken",
    [{"start_time_utc_offset": None}, {"duration": None}, {"start_time": 7}],
    ids=["no-offset", "no-duration", "bad-start"],
)
async def test_an_unmappable_listed_exercise_marks_the_list_skipped(broken):
    """A skipped exercise must not leave workouts covered, or the phone's
    copy is refused and neither copy is stored."""
    import httpx

    from tests.test_polar_activity import exercise_body, run_workouts

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=[exercise_body(id="GOOD1"), exercise_body(id="BAD1", **broken)]
        )

    result = await run_workouts(handler)
    assert [w.external_id for w in result.workouts] == ["polar:GOOD1"]
    assert result.skipped == ["polar_exercises"]
    assert "polar_exercises" not in result.failures  # never holds the cursor


async def test_a_clean_exercise_list_is_not_skipped():
    import httpx

    from tests.test_polar_activity import exercise_body, run_workouts

    result = await run_workouts(lambda request: httpx.Response(200, json=[exercise_body()]))
    assert result.skipped == []


async def test_a_skipped_exercise_withholds_registered_workout_coverage(client):
    _, unit, member = await _ctx(client, "polar-cover-skipped@example.com")
    row_id = await connect(unit, member, "polar", connected_at=ago(5))
    await set_row(
        row_id,
        registration_confirmed_at=_between(0.5),
        coverage_withheld='{"workouts": [["2026-10-01T00:00:00+00:00", null]]}',
    )
    kinds = await covered_kinds(unit, member, "Polar")
    assert "workouts" not in kinds
    assert "heart_rate" in kinds  # only the exercise list's kind is withheld
