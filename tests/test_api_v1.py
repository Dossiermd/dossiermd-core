"""The public developer API data plane: auth, scope
enforcement, the family binding (IDOR), Tier-2 filtering, rate limiting, usage
metering, and idempotency.
"""

from __future__ import annotations

import datetime
import uuid
from zoneinfo import ZoneInfo

import pytest

import app.api.v1 as v1_module
from app.main import app
from tests.account_acceptance import valid_acceptance
from tests.measurement_window_cases import as_utc
from tests.measurement_window_cases import window_case as window_case
from tests.target_policy_helpers import PLAN_OFF, restore_billing  # noqa: F401
from tests.window_counter import CountsInWindow

PASSWORD = "correct horse battery staple"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PASSWORD,
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]} unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    """Returns (session_token, unit_id, self_member_id)."""
    token = await _register(client, email)
    me = (await client.get("/me", headers=_auth(token))).json()
    unit_id = me["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _mint(client, session_token: str, scopes: list[str]) -> str:
    r = await client.post(
        "/me/api-tokens",
        json={"name": "test key", "scopes": scopes, "current_password": PASSWORD},
        headers=_auth(session_token),
    )
    assert r.status_code == 201, r.text
    return r.json()["token"]


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_profile_scope_roster_is_exactly_names_only(client):
    from app import db
    from app.models.family import BiologicalSex, FamilyMember, JournalVisibility

    token, family_id, member_id = await _ctx(client, "pat-roster@example.com")
    async with db.SessionLocal() as session:
        person = await session.get(FamilyMember, uuid.UUID(member_id))
        person.birth_date = datetime.date(1990, 1, 2)
        person.birth_year = 1990
        person.blood_type = "O+"
        person.sex = BiologicalSex.female
        person.journal_visibility = JournalVisibility.private
        session.add(
            FamilyMember(
                family_id=uuid.UUID(family_id),
                display_name="Erasing",
                erasure_requested_at=datetime.datetime.now(datetime.UTC),
            )
        )
        await session.commit()
    pat = await _mint(client, token, ["profile:read"])
    response = await client.get("/api/v1/members", headers=_auth(pat))
    assert response.status_code == 200
    assert {row["id"] for row in response.json()} == {member_id}
    assert all(set(row) == {"id", "display_name", "relationship_label"} for row in response.json())
    from app.api.v1.core import PatRosterMemberOut

    assert set(PatRosterMemberOut.model_json_schema()["properties"]) == {
        "id",
        "display_name",
        "relationship_label",
    }
    patient = await client.get(f"/families/{family_id}/members", headers=_auth(token))
    assert {"birth_date", "birth_year", "user_id", "blood_type"} <= set(patient.json()[0])


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_missing_public_api_row_allows_pat_mint_and_use(client):
    from sqlalchemy import delete

    from app import db
    from app.models.feature_flag import FeatureFlag

    token, _, member_id = await _ctx(client, "pat-default-on@example.com")
    async with db.SessionLocal() as session:
        await session.execute(delete(FeatureFlag).where(FeatureFlag.key == "public_api"))
        await session.commit()
    pat = await _mint(client, token, ["profile:read"])
    response = await client.get("/api/v1/members", headers=_auth(pat))
    assert response.status_code == 200
    assert {row["id"] for row in response.json()} == {member_id}
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
async def test_pat_demotion_refuses_write_but_allows_read_and_viewer_mint(client):
    from tests.target_policy_helpers import make_policy_case

    case = await make_policy_case(client)
    body = {
        "name": "B key",
        "family_id": str(case.denied_family_id),
        "scopes": ["write"],
        "current_password": PASSWORD,
    }
    minted = await client.post("/me/api-tokens", json=body, headers=_auth(case.token))
    assert minted.status_code == 201
    await case.set_denial("viewer")
    response = await client.post(
        "/api/v1/measurements",
        headers=_auth(minted.json()["token"]),
        json={
            "member_id": str(case.denied_member_id),
            "metric_type": "weight",
            "value": 70,
            "unit": "kg",
        },
    )
    assert response.status_code == 404
    assert (
        await client.get("/api/v1/members", headers=_auth(minted.json()["token"]))
    ).status_code == 200
    viewer = await client.post("/me/api-tokens", json=body, headers=_auth(case.token))
    assert viewer.status_code == 201
    assert all(scope.endswith(":read") for scope in viewer.json()["scopes"])
    assert (await client.get("/me", headers=_auth(case.token))).status_code == 200


@pytest.mark.asyncio
async def test_mint_core_refreshes_current_role_ceiling(client):
    from app import db
    from app.security.principal import Principal
    from app.services.api_key import mint_token
    from tests.target_policy_helpers import make_policy_case

    case = await make_policy_case(client)
    await case.set_denial("viewer")
    async with db.SessionLocal() as session:
        row, _ = await mint_token(
            session,
            user_id=case.user_id,
            family_id=case.denied_family_id,
            name="stale ceiling",
            requested_scopes={"measurements:read", "measurements:write"},
            read_only=False,
            expires_in="90d",
            owner_can_write=True,
            principal=Principal.user(str(case.user_id)),
        )
        assert row.scopes == ["measurements:read"]
        assert row.read_only is True


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["flag_off", PLAN_OFF, "departed_actor"])
async def test_pat_policy_refuses_before_effects_and_keeps_management(client, monkeypatch, reason):
    from sqlalchemy import func, select

    from app import db
    from app.models.api_key import PersonalAccessToken
    from app.models.audit import AuditLog
    from tests.policy_assertions import no_policy_effects
    from tests.target_policy_helpers import make_policy_case

    case = await make_policy_case(client)
    body = {
        "name": "bound B",
        "family_id": str(case.denied_family_id),
        "scopes": ["read"],
        "current_password": PASSWORD,
    }
    minted = await client.post("/me/api-tokens", json=body, headers=_auth(case.token))
    assert minted.status_code == 201
    pat = minted.json()["token"]
    await case.set_denial(reason)
    async with db.SessionLocal() as session:
        before = await session.scalar(select(func.count()).select_from(AuditLog))
        count = await session.scalar(select(func.count()).select_from(PersonalAccessToken))
    with no_policy_effects(monkeypatch) as effects:
        refused = await client.post("/me/api-tokens", json=body, headers=_auth(case.token))
        assert refused.status_code == 404
        assert refused.json()["detail"] == "feature not available"
        for path in (
            "whoami",
            "members",
            "measurements",
            "measurements/latest",
            f"documents/{uuid.uuid4()}/content",
            "documents",
            "events",
            "labs",
            "records",
            "supplements",
        ):
            response = await client.get(f"/api/v1/{path}", headers=_auth(pat))
            assert response.status_code == 404, (path, response.text)
            assert response.json()["error"]["message"] == "feature not available"
        for path in (
            "measurements",
            "measurements/batch",
            "events",
            "documents",
            f"supplements/{uuid.uuid4()}/log",
        ):
            response = await client.post(f"/api/v1/{path}", json={}, headers=_auth(pat))
            assert response.status_code == 404, (path, response.text)
            assert response.json()["error"]["message"] == "feature not available"
        assert (await client.get("/me", headers=_auth(case.token))).status_code == 200
    effects.assert_zero()
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(AuditLog)) == before
        assert await session.scalar(select(func.count()).select_from(PersonalAccessToken)) == count
        row = await session.get(PersonalAccessToken, uuid.UUID(minted.json()["id"]))
        assert row.last_used_at is None
    assert (await client.get("/me/api-tokens", headers=_auth(case.token))).status_code == 200
    if reason == "flag_off":
        from sqlalchemy import delete

        from app.models.feature_flag import FeatureFlag

        async with db.SessionLocal() as session:
            await session.execute(delete(FeatureFlag).where(FeatureFlag.key == "public_api"))
            await session.commit()
        assert (await client.get("/api/v1/members", headers=_auth(pat))).status_code == 200
    assert (
        await client.delete(f"/me/api-tokens/{minted.json()['id']}", headers=_auth(case.token))
    ).status_code == 204
    assert (await client.get("/api/v1/members", headers=_auth(pat))).status_code == 401
    assert (await client.delete("/me/api-tokens", headers=_auth(case.token))).status_code == 204


# --- auth -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_token_is_401(client):
    r = await client.get("/api/v1/whoami")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"


@pytest.mark.asyncio
async def test_wrong_prefix_token_is_401(client):
    r = await client.get("/api/v1/whoami", headers=_auth("Bearer sk_not_a_dossiermd_token"))
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_garbage_dmk_token_is_401(client):
    r = await client.get("/api/v1/whoami", headers=_auth("dmk_" + "x" * 40))
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_session_jwt_is_rejected_on_data_plane(client):
    """The data plane is deliberately PAT-only — a
    normal session access token must NOT authenticate /api/v1."""
    session_token, _, _ = await _ctx(client, "sessionreject@example.com")
    r = await client.get("/api/v1/whoami", headers=_auth(session_token))
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_error_shape_is_stable(client):
    r = await client.get("/api/v1/whoami")
    assert r.status_code == 401
    body = r.json()
    assert set(body.keys()) == {"error"}
    assert set(body["error"].keys()) == {"code", "message"}
    assert r.headers["cache-control"] == "no-store"


# --- scope enforcement --------------------------------------------------------


@pytest.mark.asyncio
async def test_read_scope_cannot_write(client):
    session_token, unit_id, member_id = await _ctx(client, "scopetest@example.com")
    pat = await _mint(client, session_token, ["read"])
    r = await client.post(
        "/api/v1/measurements",
        json={"member_id": member_id, "metric_type": "weight", "value": 70.0, "unit": "kg"},
        headers=_auth(pat),
    )
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "forbidden"


@pytest.mark.asyncio
async def test_write_scope_can_read_and_write(client):
    session_token, unit_id, member_id = await _ctx(client, "scopewrite@example.com")
    pat = await _mint(client, session_token, ["write"])
    created = await client.post(
        "/api/v1/measurements",
        json={"member_id": member_id, "metric_type": "weight", "value": 70.5, "unit": "kg"},
        headers=_auth(pat),
    )
    assert created.status_code == 201, created.text
    listed = await client.get("/api/v1/measurements", headers=_auth(pat))
    assert listed.status_code == 200
    assert any(m["value"] == 70.5 for m in listed.json())


@pytest.mark.asyncio
async def test_absurd_offset_is_rejected_not_500(client):
    """The v1 API declares its own `offset` and calls the internal function
    directly, so the internal route's bound never runs. With `limit`, `offset + limit` became
    the SQL LIMIT and overflowed (a 500). The reading matters: an empty family returns []
    before any SQL."""
    session_token, _unit_id, member_id = await _ctx(client, "v1offset@example.com")
    pat = await _mint(client, session_token, ["write"])
    created = await client.post(
        "/api/v1/measurements",
        json={"member_id": member_id, "metric_type": "weight", "value": 70.5, "unit": "kg"},
        headers=_auth(pat),
    )
    assert created.status_code == 201, created.text
    r = await client.get(
        "/api/v1/measurements",
        params={"limit": 10, "offset": 99999999999999999999},
        headers=_auth(pat),
    )
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "validation_error"


@pytest.mark.asyncio
async def test_validation_error_names_the_field_without_echoing_the_input(client):
    """Pre-launch fix: the 422 handler returned ``str(exc.errors())``, which carries every
    submitted ``input`` (and ``ctx``) — PHI on this surface. Locations and messages only."""
    session_token, _unit_id, member_id = await _ctx(client, "v1-422@example.com")
    pat = await _mint(client, session_token, ["write"])
    secret = "SECRET-DIAGNOSIS-schizophrenia"
    r = await client.post(
        "/api/v1/measurements",
        json={"member_id": member_id, "metric_type": "weight", "value": secret, "unit": "kg"},
        headers=_auth(pat),
    )
    assert r.status_code == 422, r.text
    error = r.json()["error"]
    assert error["code"] == "validation_error"
    assert "body.value" in error["message"]
    assert secret not in r.text


# --- family binding / IDOR ----------------------------------------------------


@pytest.mark.asyncio
async def test_token_is_bound_to_one_family_cross_family_member_404s(client):
    session_a, unit_a, member_a = await _ctx(client, "famA@example.com")
    session_b, unit_b, member_b = await _ctx(client, "famB@example.com")
    pat_a = await _mint(client, session_a, ["write"])

    # Try to log a measurement against family B's member using family A's token.
    r = await client.post(
        "/api/v1/measurements",
        json={"member_id": member_b, "metric_type": "weight", "value": 1.0, "unit": "kg"},
        headers=_auth(pat_a),
    )
    assert r.status_code == 404

    # Members list only ever shows the token's OWN family.
    members = await client.get("/api/v1/members", headers=_auth(pat_a))
    assert {m["id"] for m in members.json()} == {member_a}


# --- whoami / members ---------------------------------------------------------


@pytest.mark.asyncio
async def test_whoami(client):
    session_token, unit_id, _ = await _ctx(client, "whoami@example.com")
    pat = await _mint(client, session_token, ["read"])
    r = await client.get("/api/v1/whoami", headers=_auth(pat))
    assert r.status_code == 200
    body = r.json()
    assert body["family_id"] == unit_id
    assert body["email"] == "whoami@example.com"
    assert "profile:read" in body["scopes"]


# --- measurements round-trip ---------------------------------------------------


@pytest.mark.asyncio
async def test_measurement_batch_round_trip(client):
    session_token, unit_id, member_id = await _ctx(client, "batch@example.com")
    pat = await _mint(client, session_token, ["write"])
    r = await client.post(
        "/api/v1/measurements/batch",
        json={
            "source": "device",
            "measurements": [
                {"member_id": member_id, "metric_type": "weight", "value": 71.0, "unit": "kg"},
                {"member_id": member_id, "metric_type": "weight", "value": 71.5, "unit": "kg"},
            ],
        },
        headers=_auth(pat),
    )
    assert r.status_code == 201, r.text
    assert len(r.json()) == 2

    listed = await client.get(
        "/api/v1/measurements", params={"metric_type": "weight"}, headers=_auth(pat)
    )
    values = {m["value"] for m in listed.json()}
    assert {71.0, 71.5}.issubset(values)


@pytest.mark.asyncio
async def test_latest_returns_newest_per_series_and_a_dense_series_cannot_crowd_out_a_sparse_one(
    client,
):
    """`/measurements/latest` is what a polling dashboard/home-automation client uses
    (Home Assistant, Homey). Its whole reason to exist over `GET /measurements?limit=N`
    is that a dense series (a CGM) must never bury a sparse one (a monthly weigh-in) —
    so assert both the per-series newest AND that plain `limit=N` really does bury it.
    """
    session_token, unit_id, member_id = await _ctx(client, "latest@example.com")
    pat = await _mint(client, session_token, ["write"])

    now = datetime.datetime.now(tz=datetime.UTC)
    # One weigh-in ten days ago (so only the ROLLUP discovery path can find it — it is
    # outside latest_per_series' short raw-table safety-net window), then a burst of
    # glucose readings that would swamp any most-recent-N read.
    readings: list[dict] = [
        {
            "member_id": member_id,
            "metric_type": "weight",
            "value": 70.0,
            "unit": "kg",
            "measured_at": (now - datetime.timedelta(days=10)).isoformat(),
        }
    ]
    readings += [
        {
            "member_id": member_id,
            "metric_type": "blood_glucose",
            "value": 5.0 + i / 10,
            "unit": "mmol/L",
            "measured_at": (now - datetime.timedelta(minutes=30 - i)).isoformat(),
        }
        for i in range(30)
    ]
    created = await client.post(
        "/api/v1/measurements/batch",
        json={"source": "device", "measurements": readings},
        headers=_auth(pat),
    )
    assert created.status_code == 201, created.text

    latest = await client.get("/api/v1/measurements/latest", headers=_auth(pat))
    assert latest.status_code == 200, latest.text
    assert latest.headers["x-measurement-time-zone"] == "UTC"
    assert latest.headers["x-measurement-time-zone-source"] == "default-utc"
    by_metric = {m["metric_type"]: m for m in latest.json()}
    # Exactly one entry per series — the newest of each.
    assert len(latest.json()) == len(by_metric) == 2
    assert by_metric["weight"]["value"] == 70.0
    assert by_metric["blood_glucose"]["value"] == pytest.approx(7.9)

    # The contrast that justifies the endpoint: a most-recent-N read is all glucose.
    crowded = await client.get("/api/v1/measurements", params={"limit": 5}, headers=_auth(pat))
    assert {m["metric_type"] for m in crowded.json()} == {"blood_glucose"}


@pytest.mark.asyncio
async def test_latest_requires_the_measurements_read_scope(client):
    session_token, _unit_id, _member_id = await _ctx(client, "latestscope@example.com")
    pat = await _mint(client, session_token, ["events:read"])
    r = await client.get("/api/v1/measurements/latest", headers=_auth(pat))
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "forbidden"


# --- records: Tier-2 filtering -------------------------------------------------


@pytest.mark.asyncio
async def test_records_list_excludes_tier2_private_records(client):
    session_token, unit_id, member_id = await _ctx(client, "recordstier2@example.com")
    # A normal, visible record.
    ok = await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": member_id, "record_type": "condition", "title": "Asthma"},
        headers=_auth(session_token),
    )
    assert ok.status_code == 201, ok.text
    # A "keep private" (Tier-2) record.
    private = await client.post(
        f"/families/{unit_id}/records",
        json={
            "member_id": member_id,
            "record_type": "condition",
            "title": "Confidential condition",
            "exclude_from_processing": True,
        },
        headers=_auth(session_token),
    )
    assert private.status_code == 201, private.text

    pat = await _mint(client, session_token, ["read"])
    listed = await client.get("/api/v1/records", headers=_auth(pat))
    assert listed.status_code == 200
    titles = {r["title"] for r in listed.json()}
    assert "Asthma" in titles
    assert "Confidential condition" not in titles

    # Sanity: the in-app session view (not the public API) DOES show it.
    session_view = await client.get(f"/families/{unit_id}/records", headers=_auth(session_token))
    assert "Confidential condition" in {r["title"] for r in session_view.json()}


# --- supplements: Tier-2 filtering + logging ------------------------------------


@pytest.mark.asyncio
async def test_supplements_list_excludes_private_and_log_works(client):
    session_token, unit_id, member_id = await _ctx(client, "supptier2@example.com")
    visible = await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": member_id, "name": "Vitamin D", "frequency": "daily"},
        headers=_auth(session_token),
    )
    assert visible.status_code == 201, visible.text
    private = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": member_id,
            "name": "Private med",
            "frequency": "daily",
            "exclude_from_processing": True,
        },
        headers=_auth(session_token),
    )
    assert private.status_code == 201, private.text

    pat = await _mint(client, session_token, ["read", "supplements:write"])
    listed = await client.get("/api/v1/supplements", headers=_auth(pat))
    assert listed.status_code == 200
    names = {s["name"] for s in listed.json()}
    assert "Vitamin D" in names
    assert "Private med" not in names

    log = await client.post(
        f"/api/v1/supplements/{visible.json()['id']}/log",
        json={"source": "manual"},
        headers=_auth(pat),
    )
    assert log.status_code == 201, log.text
    assert log.json()["supplement_id"] == visible.json()["id"]

    # A private item is not found by the log either: no existence probe, no write.
    hidden = await client.post(
        f"/api/v1/supplements/{private.json()['id']}/log",
        json={"source": "manual", "dose": "1 tablet"},
        headers=_auth(pat),
    )
    assert hidden.status_code == 404, hidden.text
    intakes = await client.get(
        f"/families/{unit_id}/supplement-intakes",
        params={"supplement_id": private.json()["id"]},
        headers=_auth(session_token),
    )
    assert intakes.status_code == 200, intakes.text
    assert intakes.json() == []


def _la(day: datetime.date, hh: int, mm: int) -> datetime.datetime:
    """``day`` at hh:mm wall-clock in Los Angeles, as a UTC instant."""
    local = datetime.datetime.combine(
        day, datetime.time(hh, mm), tzinfo=ZoneInfo("America/Los_Angeles")
    )
    return local.astimezone(datetime.UTC)


@pytest.mark.asyncio
async def test_log_dates_the_dose_by_the_schedules_day(client, monkeypatch):
    """The public API's log (Home Assistant's "Taken" button) is a "log now" path like the app's:
    with no ``taken_on`` the dose belongs to the schedule's own day — the day its
    21:00 reminder is keyed on — not the server's UTC date, which at 21:05 in Los Angeles has
    already turned. Dating it by the UTC date left that evening's reminder up and satisfied the
    next evening's in advance."""
    session_token, unit_id, member_id = await _ctx(client, "v1dayof@example.com")
    created = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": member_id,
            "name": "Vitamin D",
            "schedule": {
                "pattern": "daily",
                "slots": [{"time": "21:00"}],
                "remind": True,
                "tz": "America/Los_Angeles",
            },
        },
        headers=_auth(session_token),
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    pat = await _mint(client, session_token, ["supplements:write"])

    def clock(now: datetime.datetime) -> None:
        monkeypatch.setattr("app.api.v1.supplements._now", lambda: now)

    d = datetime.date(2026, 9, 21)
    taken = _la(d, 21, 5)
    assert taken.date() == d + datetime.timedelta(days=1)  # the server's date is already D+1
    clock(taken)
    log = await client.post(f"/api/v1/supplements/{sid}/log", json={}, headers=_auth(pat))
    assert log.status_code == 201, log.text
    assert log.json()["taken_on"] == d.isoformat()

    # A queued log carrying its capture time lands the next morning: still dated D.
    clock(_la(d + datetime.timedelta(days=1), 8, 0))
    log = await client.post(
        f"/api/v1/supplements/{sid}/log",
        json={"source": "manual", "taken_at": taken.isoformat()},
        headers=_auth(pat),
    )
    assert log.status_code == 201, log.text
    assert log.json()["taken_on"] == d.isoformat()


@pytest.mark.asyncio
async def test_log_files_a_dose_under_the_same_day_as_the_app(client, monkeypatch):
    """Both routes date a dose with one rule: a schedule without a zone follows the dose's own
    account day, and a client clock that runs fast never files a dose under a coming day."""
    session_token, unit_id, member_id = await _ctx(client, "v1sameday@example.com")
    session = _auth(session_token)
    me = await client.patch("/me", json={"timezone": "America/Los_Angeles"}, headers=session)
    assert me.status_code == 200, me.text
    pat = _auth(await _mint(client, session_token, ["supplements:write"]))
    now = _la(datetime.date(2026, 9, 22), 0, 30)
    for route in ("app.api.supplement", "app.api.v1.supplements"):
        monkeypatch.setattr(f"{route}._now", lambda: now)

    for tz in (None, "America/Los_Angeles", "Asia/Tokyo"):
        created = await client.post(
            f"/families/{unit_id}/supplements",
            json={
                "member_id": member_id,
                "name": f"Vitamin D {tz}",
                "schedule": {"pattern": "daily", "slots": [{"time": "21:00"}], "tz": tz},
            },
            headers=session,
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        today = "2026-09-22"  # 07:30 UTC is 16:30 the same day in Tokyo
        before = "2026-09-22" if tz == "Asia/Tokyo" else "2026-09-21"
        for taken_at, day in (
            (None, today),
            (now - datetime.timedelta(hours=1), before),
            (now + datetime.timedelta(days=2), today),
        ):
            body = {} if taken_at is None else {"taken_at": taken_at.isoformat()}
            app_log = await client.post(
                f"/families/{unit_id}/supplements/{sid}/log", json=body, headers=session
            )
            v1_log = await client.post(f"/api/v1/supplements/{sid}/log", json=body, headers=pat)
            assert (app_log.status_code, v1_log.status_code) == (201, 201), v1_log.text
            assert app_log.json()["taken_on"] == v1_log.json()["taken_on"] == day, (tz, taken_at)
        # Year 1 (some clients send it for "unset") and 9999 are refused, not a 500; so is a
        # time without a zone, which no client can place on a day.
        for taken_at in ("0001-01-01T00:00:00Z", "9999-12-31T23:59:59Z", "2026-09-21T08:00:00"):
            v1_log = await client.post(
                f"/api/v1/supplements/{sid}/log", json={"taken_at": taken_at}, headers=pat
            )
            assert v1_log.status_code == 422, v1_log.text


@pytest.mark.asyncio
async def test_log_repeated_with_its_key_logs_one_dose(client, monkeypatch):
    session_token, unit_id, member_id = await _ctx(client, "v1dosekey@example.com")

    async def add(name: str, **extra) -> str:
        created = await client.post(
            f"/families/{unit_id}/supplements",
            json={"member_id": member_id, "name": name, "frequency": "daily", **extra},
            headers=_auth(session_token),
        )
        assert created.status_code == 201, created.text
        return created.json()["id"]

    sid, other = await add("Vitamin D"), await add("Iron")
    private = await add("Private med", exclude_from_processing=True)
    pat = _auth(await _mint(client, session_token, ["supplements:write"]))

    async def log(key: str, item: str = sid, status: int = 201):
        resp = await client.post(
            f"/api/v1/supplements/{item}/log",
            json={"dose": "2 tablets"},
            headers={**pat, "Idempotency-Key": key},
        )
        assert resp.status_code == status, resp.text
        return resp.json()

    async def stored() -> set[str]:
        rows = await client.get(
            f"/families/{unit_id}/supplement-intakes",
            headers=_auth(session_token),
        )
        return {row["id"] for row in rows.json()}

    first = await log("dose-key-0001")
    # The replay decrypts nothing, so a write-only token never reads stored text back.
    with monkeypatch.context() as sealed:
        sealed.setattr("app.security.boundary.FamilyCipher.decrypt", None)
        # Nor does it echo the retry's own dose, which may differ from the stored one.
        assert await log("dose-key-0001") == {**first, "dose": None}
    assert first["dose"] == "2 tablets"
    assert await stored() == {first["id"]}
    second = await log("dose-key-0002")
    assert await stored() == {first["id"], second["id"]}

    # A key already used for another item is refused, never answered with that item's dose,
    # even when the app logged it for a private one.
    await log("dose-key-0001", item=other, status=409)
    app_log = await client.post(
        f"/families/{unit_id}/supplements/{private}/log",
        json={"dose": "secret dose"},
        headers={**_auth(session_token), "Idempotency-Key": "dose-key-0003"},
    )
    assert app_log.status_code == 201, app_log.text
    refused = await log("dose-key-0003", status=409)
    assert private not in str(refused) and "secret" not in str(refused)

    # Nor is a removed dose logged again by a late retry.
    removed = await client.delete(
        f"/families/{unit_id}/supplement-intakes/{second['id']}", headers=_auth(session_token)
    )
    assert removed.status_code == 204, removed.text
    await log("dose-key-0002", status=409)
    assert await stored() == {first["id"], app_log.json()["id"]}


# --- events ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_events_create_and_list(client):
    session_token, unit_id, member_id = await _ctx(client, "events@example.com")
    pat = await _mint(client, session_token, ["write"])
    created = await client.post(
        "/api/v1/events",
        json={
            "member_id": member_id,
            "event_type": "appointment",
            "scheduled_for": "2026-08-01",
            "title": "Checkup",
        },
        headers=_auth(pat),
    )
    assert created.status_code == 201, created.text
    listed = await client.get("/api/v1/events", headers=_auth(pat))
    assert any(e["title"] == "Checkup" for e in listed.json())


@pytest.mark.asyncio
async def test_events_create_retry_with_idempotency_key_adds_one(client):
    """/api/v1 POST /events honours Idempotency-Key like the session route: a retry
    after a lost response answers with the first event instead of creating a second."""
    session_token, unit_id, member_id = await _ctx(client, "events-idem@example.com")
    pat = await _mint(client, session_token, ["write"])
    headers = {**_auth(pat), "Idempotency-Key": str(uuid.uuid4())}
    body = {
        "member_id": member_id,
        "event_type": "appointment",
        "scheduled_for": "2026-08-01",
        "title": "Dentist",
    }
    first = await client.post("/api/v1/events", json=body, headers=headers)
    assert first.status_code == 201, first.text
    retry = await client.post("/api/v1/events", json=body, headers=headers)
    assert retry.status_code == 201, retry.text
    assert retry.json()["id"] == first.json()["id"]

    listed = await client.get("/api/v1/events", headers=_auth(pat))
    assert [e["id"] for e in listed.json() if e["title"] == "Dentist"] == [first.json()["id"]]


# --- labs (read-only) --------------------------------------------------------


@pytest.mark.asyncio
async def test_labs_list(client):
    session_token, unit_id, member_id = await _ctx(client, "labs@example.com")
    created = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": member_id,
            "panel_type": "lipid",
            "panel_name": "Lipid panel",
            "collected_on": "2026-01-01",
            "results": [{"analyte": "ldl", "value": 100, "unit": "mg/dL"}],
        },
        headers=_auth(session_token),
    )
    assert created.status_code == 201, created.text
    pat = await _mint(client, session_token, ["labs:read"])
    listed = await client.get("/api/v1/labs", headers=_auth(pat))
    assert listed.status_code == 200
    assert any(p["panel_name"] == "Lipid panel" for p in listed.json())


@pytest.mark.asyncio
async def test_a_history_refusal_keeps_its_published_code_on_v1(client):
    """The v1 body for HistoryReadError matches the published HistoryReadErrorOut detail (and
    the stable ``error`` shape) instead of a stringified dict under ``validation_error``."""
    from app.schemas.read_budgets import HistoryReadErrorDetail

    session_token, _unit_id, _member_id = await _ctx(client, "labs-cursor@example.com")
    pat = await _mint(client, session_token, ["labs:read"])
    refused = await client.get(
        "/api/v1/labs", params={"cursor": "not-a-cursor"}, headers=_auth(pat)
    )
    assert refused.status_code == 422, refused.text
    body = refused.json()
    assert body["detail"]["code"] == "invalid_history_cursor"
    assert HistoryReadErrorDetail.model_validate(body["detail"])
    assert body["error"] == body["detail"]
    assert refused.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_a_vault_refusal_keeps_its_code_and_sentence_on_v1(client, monkeypatch):
    """A 428 from the key boundary answers its own code and a sentence written for a token,
    not ``error`` and a stringified dict (nor the app-facing "retry with seed")."""
    import app.api.v1.measurements as v1_measurements
    from app.security.grant_context import vault_pending_batches_exception

    session_token, unit_id, member_id = await _ctx(client, "vault-428@example.com")
    pat = await _mint(client, session_token, ["write"])

    async def refuse(**_kwargs):
        raise vault_pending_batches_exception(
            family_id=uuid.UUID(unit_id),
            message="Too many pending one-way vault batches; unlock the vault to fold them.",
        )

    monkeypatch.setattr(v1_measurements.measurement_api, "log_measurement", refuse)
    r = await client.post(
        "/api/v1/measurements",
        json={"member_id": member_id, "metric_type": "weight", "value": 70.0, "unit": "kg"},
        headers=_auth(pat),
    )
    assert r.status_code == 428, r.text
    assert r.json() == {
        "error": {
            "code": "vault_pending_batches",
            "message": (
                "Too much data added without the family key is waiting. "
                "A member opening the app clears it; do not retry in a loop."
            ),
        }
    }
    assert r.headers["cache-control"] == "no-store"
    assert "x-vault-epoch" in r.headers


# --- documents: Tier-0 metadata filter + private-download block --------------


@pytest.mark.asyncio
async def test_a_document_downloads_from_a_family_connected_to_another(client):
    from app import db
    from app.models.connection import ConnectionStatus, UnitConnection

    token, unit_id, member_id = await _ctx(client, "docs-conn@example.com")
    _, other_unit, _ = await _ctx(client, "docs-conn-other@example.com")
    async with db.SessionLocal() as session:
        session.add(
            UnitConnection(
                requester_family_id=uuid.UUID(str(unit_id)),
                addressee_family_id=uuid.UUID(str(other_unit)),
                status=ConnectionStatus.accepted,
            )
        )
        await session.commit()
    upload = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": str(member_id), "document_type": "other"},
        files={"file": ("report.txt", b"hello world", "text/plain")},
        headers=_auth(token),
    )
    assert upload.status_code == 201, upload.text
    pat = await _mint(client, token, ["documents:read"])
    r = await client.get(f"/api/v1/documents/{upload.json()[0]['id']}/content", headers=_auth(pat))
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_documents_list_and_download_and_private_block(client):
    session_token, unit_id, member_id = await _ctx(client, "docs@example.com")
    upload = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": member_id, "document_type": "other"},
        files={"file": ("report.txt", b"hello world", "text/plain")},
        headers=_auth(session_token),
    )
    assert upload.status_code == 201, upload.text
    doc_id = upload.json()[0]["id"]

    private_upload = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": member_id, "document_type": "other", "exclude_from_processing": "true"},
        files={"file": ("secret.txt", b"shh", "text/plain")},
        headers=_auth(session_token),
    )
    assert private_upload.status_code == 201, private_upload.text
    private_id = private_upload.json()[0]["id"]

    pat = await _mint(client, session_token, ["documents:read", "documents:write"])
    listed = await client.get("/api/v1/documents", headers=_auth(pat))
    ids = {d["id"] for d in listed.json()}
    assert doc_id in ids
    assert private_id not in ids

    content = await client.get(f"/api/v1/documents/{doc_id}/content", headers=_auth(pat))
    assert content.status_code == 200
    assert content.content == b"hello world"
    assert content.headers["cache-control"] == "no-store"
    # A hostile stored label never reaches the PAT download header.
    from sqlalchemy import update

    from app import db
    from app.models.document import Document
    from tests.test_output_encoding import assert_safe_disposition

    async with db.SessionLocal() as session:
        await session.execute(
            update(Document)
            .where(Document.id == uuid.UUID(doc_id))
            .values(
                filename="x" + chr(13) + chr(10) + 'X-Test: 1";' + chr(0x60A3) + ".html",
                filename_ciphertext=None,
            )
        )
        await session.commit()
    relabelled = await client.get(f"/api/v1/documents/{doc_id}/content", headers=_auth(pat))
    assert relabelled.status_code == 200
    assert relabelled.content == b"hello world"
    assert "x-test" not in relabelled.headers
    assert_safe_disposition(relabelled.headers["content-disposition"], f"{doc_id}.bin")

    blocked = await client.get(f"/api/v1/documents/{private_id}/content", headers=_auth(pat))
    assert blocked.status_code == 404

    uploaded_via_api = await client.post(
        "/api/v1/documents",
        data={"member_id": member_id, "document_type": "other"},
        files={"file": ("via_api.txt", b"api upload", "text/plain")},
        headers=_auth(pat),
    )
    assert uploaded_via_api.status_code == 201, uploaded_via_api.text
    assert uploaded_via_api.json()[0]["filename"] == "via_api.txt"


# --- rate limiting + usage metering ----------------------------------------


class _FakeAsyncRedis(CountsInWindow):
    """Minimal in-memory stand-in for the subset of redis-py's async API this
    module uses (incr/expire/get/set with nx+ex) — there's no real Redis wired
    into app.state in the SQLite test harness (lifespan never runs), so this
    exercises the rate-limit + usage-metering code paths end-to-end over HTTP."""

    def __init__(self) -> None:
        self._store: dict[str, str] = {}
        self._expiries: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        val = int(self._store.get(key, "0")) + 1
        self._store[key] = str(val)
        return val

    async def expire(self, key: str, seconds: int, *, nx: bool = False) -> bool:
        if key not in self._store or (nx and key in self._expiries):
            return False
        self._expiries[key] = seconds
        return True

    async def get(self, key: str) -> str | None:
        return self._store.get(key)

    async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self._store:
            return False
        self._store[key] = value
        if ex is None:
            self._expiries.pop(key, None)
        else:
            self._expiries[key] = ex
        return True

    async def delete(self, key: str) -> int:
        self._expiries.pop(key, None)
        return 1 if self._store.pop(key, None) is not None else 0


@pytest.fixture
def fake_redis(monkeypatch):
    """Wires a fake Redis into the MAIN app's state for the duration of a test —
    app.api.v1.state.get_v1_redis reads app.main.app.state.redis directly (see
    that module's docstring for why request.app.state doesn't work for a mount)."""
    fr = _FakeAsyncRedis()
    monkeypatch.setattr(app.state, "redis", fr, raising=False)
    yield fr
    monkeypatch.setattr(app.state, "redis", None, raising=False)


@pytest.mark.asyncio
async def test_first_pat_use_is_visible_in_list_and_live_usage(client, fake_redis, usage_clock):
    session_token, _, _ = await _ctx(client, "s08-first-use@example.com")
    created = await client.post(
        "/me/api-tokens",
        json={"name": "Usage fixture", "scopes": ["read"], "current_password": PASSWORD},
        headers=_auth(session_token),
    )
    assert created.status_code == 201
    key_id = created.json()["id"]
    assert created.json()["last_used_at"] is None
    path = f"/me/api-tokens/{key_id}/usage"
    assert (await client.get(path, headers=_auth(session_token))).json()["points"] == []
    response = await client.get("/api/v1/whoami", headers=_auth(created.json()["token"]))
    assert response.status_code == 200
    listed = (await client.get("/me/api-tokens", headers=_auth(session_token))).json()
    token = next(row for row in listed if row["id"] == key_id)
    assert token["last_used_at"] is not None
    assert token["token"] is None
    points = (await client.get(path, headers=_auth(session_token))).json()["points"]
    assert sum(point["requests"] for point in points) == 1
    assert sum(point["errors"] for point in points) == 0
    assert all(type(point[k]) is int for point in points for k in ("requests", "errors"))


@pytest.fixture
def usage_clock(monkeypatch):
    import datetime
    from unittest.mock import Mock

    import app.api.developer as developer
    import app.services.api_key as api_key

    clock = [datetime.datetime(2026, 10, 25, 12, tzinfo=datetime.UTC)]
    monkeypatch.setattr(api_key, "_now", lambda: clock[0])
    module = Mock(wraps=datetime)
    module.datetime = Mock(wraps=datetime.datetime)
    module.datetime.now.side_effect = lambda **_: clock[0]
    monkeypatch.setattr(developer, "datetime", module)
    return clock


@pytest.mark.asyncio
async def test_usage_last_use_throttle_and_redis_failure_fallback(
    client, fake_redis, usage_clock, caplog
):
    import datetime
    from types import SimpleNamespace

    from app.services.api_key import maybe_bump_last_used, record_usage, today_live_usage

    session_token, _, _ = await _ctx(client, "s08-throttle@example.com")
    created = await client.post(
        "/me/api-tokens",
        json={"name": "Usage fixture", "scopes": ["read"], "current_password": PASSWORD},
        headers=_auth(session_token),
    )
    assert created.status_code == 201
    key_id = created.json()["id"]
    pat = created.json()["token"]

    async def stamp():
        assert (await client.get("/api/v1/whoami", headers=_auth(pat))).status_code == 200
        listed = (await client.get("/me/api-tokens", headers=_auth(session_token))).json()
        return next(row["last_used_at"] for row in listed if row["id"] == key_id)

    first = await stamp()
    usage_clock[0] += datetime.timedelta(seconds=59)
    assert await stamp() == first
    await fake_redis.delete(f"apikey:lastused:{key_id}")
    usage_clock[0] += datetime.timedelta(seconds=2)
    assert await stamp() != first

    class BrokenRedis(CountsInWindow):
        async def incr(self, *_args, **_kwargs):
            raise RuntimeError("s08-secret-canary")

        get = set = expire = incr

    for redis in (None, BrokenRedis()):
        await record_usage(redis, uuid.UUID(key_id), is_error=False)
        assert await today_live_usage(redis, uuid.UUID(key_id)) == (0, 0)
        row = SimpleNamespace(id=uuid.UUID(key_id), last_used_at=None)
        await maybe_bump_last_used(redis, None, row)
        assert row.last_used_at == usage_clock[0]
    assert "s08-secret-canary" not in caplog.text
    assert pat not in caplog.text


@pytest.mark.asyncio
async def test_rate_limit_headers_and_breach(client, fake_redis, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "api_rate_per_minute", 2)
    session_token, _, _ = await _ctx(client, "ratelimit@example.com")
    pat = await _mint(client, session_token, ["read"])

    r1 = await client.get("/api/v1/whoami", headers=_auth(pat))
    assert r1.status_code == 200
    assert r1.headers["x-ratelimit-limit"] == "2"
    assert r1.headers["x-ratelimit-remaining"] == "1"

    r2 = await client.get("/api/v1/whoami", headers=_auth(pat))
    assert r2.status_code == 200
    assert r2.headers["x-ratelimit-remaining"] == "0"

    r3 = await client.get("/api/v1/whoami", headers=_auth(pat))
    assert r3.status_code == 429
    assert "retry-after" in r3.headers
    assert r3.json()["error"]["code"] == "rate_limited"


@pytest.mark.asyncio
async def test_usage_metering_and_rollup(client, fake_redis):
    from app.services.api_key import rollup_usage_for_day

    session_token, _, _ = await _ctx(client, "usagemeter@example.com")
    created = await client.post(
        "/me/api-tokens",
        json={"name": "k", "scopes": ["read"], "current_password": PASSWORD},
        headers=_auth(session_token),
    )
    pat = created.json()["token"]
    key_id = created.json()["id"]

    await client.get("/api/v1/whoami", headers=_auth(pat))
    await client.get("/api/v1/whoami", headers=_auth(pat))
    await client.get("/api/v1/nonexistent-route-triggers-404", headers=_auth(pat))

    # The Developer-page usage endpoint merges TODAY's live counters (before rollup).
    usage = await client.get(f"/me/api-tokens/{key_id}/usage", headers=_auth(session_token))
    assert usage.status_code == 200
    points = usage.json()["points"]
    assert points, "expected today's live usage to be merged in"
    assert points[-1]["requests"] >= 2

    # And the rollup cron flushes it into the durable table.
    import app.db as _db

    async with _db.SessionLocal() as session:
        import datetime as _dt

        written = await rollup_usage_for_day(
            session, fake_redis, _dt.datetime.now(tz=_dt.UTC).date()
        )
        await session.commit()
    assert written == 1


@pytest.mark.asyncio
async def test_idempotency_key_prevents_double_insert(client, fake_redis):
    session_token, unit_id, member_id = await _ctx(client, "idem@example.com")
    pat = await _mint(client, session_token, ["write"])
    headers = {**_auth(pat), "Idempotency-Key": str(uuid.uuid4())}
    body = {"member_id": member_id, "metric_type": "weight", "value": 80.0, "unit": "kg"}

    first = await client.post("/api/v1/measurements", json=body, headers=headers)
    assert first.status_code == 201
    second = await client.post("/api/v1/measurements", json=body, headers=headers)
    assert second.status_code == 201
    assert first.json()["id"] == second.json()["id"]

    listed = await client.get(
        "/api/v1/measurements", params={"metric_type": "weight"}, headers=_auth(pat)
    )
    assert sum(1 for m in listed.json() if m["value"] == 80.0) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [True, False])
async def test_a_key_reused_for_another_person_is_refused(client, fake_redis, cached):
    """Answering 201 would tell a script that the second person's reading was saved. Redis and,
    once it has forgotten the key, the database answer the same."""
    session_token, unit_id, member_id = await _ctx(client, f"idem-person-{cached}@example.com")
    other = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Robin"},
        headers=_auth(session_token),
    )
    assert other.status_code == 201, other.text
    pat = await _mint(client, session_token, ["write"])
    headers = {**_auth(pat), "Idempotency-Key": str(uuid.uuid4())}
    body = {"member_id": member_id, "metric_type": "weight", "value": 80.0, "unit": "kg"}
    first = await client.post("/api/v1/measurements", json=body, headers=headers)
    assert first.status_code == 201, first.text
    if not cached:
        for key in [k for k in fake_redis._store if k.startswith("idem:")]:
            del fake_redis._store[key]

    refused = await client.post(
        "/api/v1/measurements", json={**body, "member_id": other.json()["id"]}, headers=headers
    )
    assert refused.status_code == 409, refused.text
    assert first.json()["id"] not in refused.text
    replay = await client.post("/api/v1/measurements", json=body, headers=headers)
    assert replay.json() == {"id": first.json()["id"], "idempotent_replay": True}


@pytest.mark.asyncio
async def test_idempotency_cache_holds_no_decrypted_phi(client, fake_redis):
    """The v1 idempotency Redis cache must store only Tier-0 ids — NEVER the decrypted
    value/notes body. A replay answers with a minimal {id, idempotent_replay} marker."""
    session_token, unit_id, member_id = await _ctx(client, "idemphi@example.com")
    pat = await _mint(client, session_token, ["write"])
    headers = {**_auth(pat), "Idempotency-Key": str(uuid.uuid4())}
    body = {
        "member_id": member_id,
        "metric_type": "weight",
        "value": 83.7,
        "unit": "kg",
        "notes": "topsecretnote",
    }
    first = await client.post("/api/v1/measurements", json=body, headers=headers)
    assert first.status_code == 201, first.text
    assert first.json()["notes"] == "topsecretnote"  # normal write still returns the body

    # The decrypted value/notes must not sit in any cached idempotency entry at rest.
    idem_values = [v for k, v in fake_redis._store.items() if k.split(":")[0].startswith("idem")]
    assert idem_values, "expected an idempotency cache entry"
    for v in idem_values:
        assert "topsecretnote" not in v
        assert "83.7" not in v

    # The replay returns only the marker — no PHI leaks back through the cache.
    replay = await client.post("/api/v1/measurements", json=body, headers=headers)
    assert replay.status_code == 201
    assert replay.json().get("idempotent_replay") is True
    assert replay.json()["id"] == first.json()["id"]
    assert "notes" not in replay.json()
    assert "value" not in replay.json()


# Keep the (unused otherwise) v1 module import alive as documentation that the
# sub-app is importable standalone (import-time errors would fail collection).
assert v1_module.api_v1 is not None


@pytest.mark.asyncio
async def test_scope_catalog_matches_registry(client):
    """The mint UI renders the scope picker from GET /me/api-tokens/scopes — it must
    serve the one API_SCOPES registry (key+description), auth-required."""
    from app.services.api_scopes import API_SCOPES

    session_token, _unit_id, _self_id = await _ctx(client, "scopes-cat@example.com")
    assert (await client.get("/me/api-tokens/scopes")).status_code == 401
    res = await client.get("/me/api-tokens/scopes", headers=_auth(session_token))
    assert res.status_code == 200, res.text
    catalog = res.json()
    assert [(s["key"], s["description"]) for s in catalog] == API_SCOPES


@pytest.mark.asyncio
async def test_v1_batch_keeps_its_array_shape_under_cloud_precedence(client, monkeypatch):
    """/api/v1 calls batch_log_measurements directly. A Query() default there was
    a truthy FieldInfo, so every v1 batch answered the counted object and 500'd against its
    list[MeasurementOut] model. v1 keeps the array; the rule still drops the covered row."""
    import app.db as db
    from app.models.integration import Integration
    from app.services import device_precedence as dp

    monkeypatch.setattr(dp, "provider_enabled", lambda provider: True)  # no Oura credentials
    session_token, unit_id, member_id = await _ctx(client, "v1-precedence@example.com")
    pat = await _mint(client, session_token, ["write"])
    now = datetime.datetime.now(tz=datetime.UTC)
    connected = now - datetime.timedelta(days=3)
    async with db.SessionLocal() as session:
        session.add(
            Integration(
                family_id=uuid.UUID(unit_id),
                member_id=uuid.UUID(member_id),
                provider="oura",
                credentials_ciphertext=b"unused",
                created_at=connected,
                connected_at=connected,
                last_synced_at=now - datetime.timedelta(minutes=10),
            )
        )
        await session.commit()
    at = (now - datetime.timedelta(days=1)).isoformat()
    r = await client.post(
        "/api/v1/measurements/batch",
        json={
            "source": "health_app",
            "measurements": [
                {
                    "member_id": member_id,
                    "metric_type": "heart_rate",
                    "value": 60,
                    "unit": "bpm",
                    "measured_at": at,
                    "source_app": "Oura",
                },
                {
                    "member_id": member_id,
                    "metric_type": "heart_rate",
                    "value": 61,
                    "unit": "bpm",
                    "measured_at": at,
                    "source_app": "Samsung Health",
                },
            ],
        },
        headers=_auth(pat),
    )
    assert r.status_code == 201, r.text
    assert isinstance(r.json(), list)
    assert [m["source_app"] for m in r.json()] == ["Samsung Health"]


@pytest.mark.asyncio
async def test_registry_v1_refusal_and_alias_compatibility(client):
    token, _, mid = await _ctx(client, "v1-registry@example.com")
    pat = await _mint(client, token, ["write"])
    body = {"member_id": mid, "metric_type": "weight", "value": 70, "unit": "zzz"}
    r = await client.post("/api/v1/measurements", headers=_auth(pat), json=body)
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "measurement_unit_unsupported"
    assert r.json()["error"]["code"] == "measurement_unit_unsupported"
    r = await client.post(
        "/api/v1/measurements", headers=_auth(pat), json={**body, "unit": "Kilogrammes"}
    )
    assert r.status_code == 201 and r.json()["unit"] == "kg"
    r = await client.post(
        "/api/v1/measurements/batch?report_rejections=true",
        headers=_auth(pat),
        json={"measurements": [{**body, "unit": "lbs"}, body]},
    )
    assert r.status_code == 201
    assert r.json()["skipped_invalid"] == 1
    assert len(r.json()["measurements"]) == 1


@pytest.mark.asyncio
async def test_registry_v1_counted_receipt_idempotency_is_ids_only(client, fake_redis):
    import json

    token, _, mid = await _ctx(client, "v1-receipt-idem@example.com")
    pat = await _mint(client, token, ["write"])
    body = {
        "measurements": [
            {"member_id": mid, "metric_type": "weight", "unit": "kg", "value": 76.321},
            {"member_id": mid, "metric_type": "weight", "unit": "secret-unit", "value": 80},
        ]
    }
    headers = {**_auth(pat), "Idempotency-Key": "counted-receipt"}
    url = "/api/v1/measurements/batch?report_rejections=true"
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 201
    assert first.json()["skipped_invalid"] == 1
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == 201
    assert replay.json() == {
        "ids": [first.json()["measurements"][0]["id"]],
        "idempotent_replay": True,
    }
    cache = [json.loads(v) for k, v in fake_redis._store.items() if k.startswith("idem:")]
    assert cache and all(set(value) == {"ids"} for value in cache)


@pytest.mark.asyncio
async def test_ha_poll_has_no_zone_requirement(client):
    token, _, _ = await _ctx(client, "window-ha@example.com")
    pat = await _mint(client, token, ["measurements:read"])
    r = await client.get("/api/v1/measurements/latest", headers=_auth(pat))
    assert r.status_code == 200 and isinstance(r.json(), list)
    assert r.headers["x-measurement-time-zone"] == "UTC"
    assert r.headers["x-measurement-time-zone-source"] == "default-utc"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"start": "2026-10-16T00:00:00"},
        {"end": "2026-10-16T23:59:59"},
        {"tz": "Invalid/Zone"},
    ],
)
async def test_v1_has_the_same_typed_refusal(client, params):
    token, _, _ = await _ctx(client, "window-v1-invalid@example.com")
    pat = await _mint(client, token, ["measurements:read"])
    r = await client.get("/api/v1/measurements", params=params, headers=_auth(pat))
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == {
        "code": "measurement_window_invalid",
        "message": "Choose valid measurement dates and a time zone.",
    }


@pytest.mark.asyncio
async def test_v1_exact_and_legacy_dates(client, window_case):
    c = window_case
    pat = await _mint(client, c["token"], ["measurements:read"])
    params = dict(member_id=c["member"], start=c["date"], end=c["date"], tz=c["tz"])
    r = await client.get("/api/v1/measurements", params=params, headers=_auth(pat))
    assert r.status_code == 200, r.text
    assert [as_utc(x["measured_at"]) for x in r.json()] == c["expected"]
    assert r.headers["x-measurement-time-zone"] == c["tz"]
    del params["tz"]
    # All 52 seeded instants; old date-only callers select the complete UTC day.
    all_at = sorted(c["expected"] + [c["start"] - datetime.timedelta(microseconds=1), c["end"]])
    first = datetime.datetime.fromisoformat(c["date"]).replace(tzinfo=datetime.UTC)
    stop = first + datetime.timedelta(days=1)
    legacy = await client.get("/api/v1/measurements", params=params, headers=_auth(pat))
    assert legacy.status_code == 200, legacy.text
    assert [as_utc(x["measured_at"]) for x in legacy.json()] == [
        at for at in all_at if first <= at < stop
    ]
    assert legacy.headers["x-measurement-time-zone-source"] == "default-utc"


@pytest.mark.asyncio
@pytest.mark.parametrize("sent, private", [(None, True), ("false", False)])
async def test_an_uploaded_document_follows_private_by_default(client, sent, private):
    session_token, unit_id, member_id = await _ctx(client, "docs-default@example.com")
    changed = await client.patch(
        f"/units/{unit_id}", json={"default_private": True}, headers=_auth(session_token)
    )
    assert changed.status_code == 200, changed.text
    pat = await _mint(client, session_token, ["documents:write"])
    data = {"member_id": member_id, "document_type": "other"}
    if sent is not None:
        data["exclude_from_processing"] = sent
    uploaded = await client.post(
        "/api/v1/documents",
        data=data,
        files={"file": ("report.txt", b"hello world", "text/plain")},
        headers=_auth(pat),
    )
    if private:
        # The key holds no private keys: it is told so, and nothing is saved in the open instead.
        assert uploaded.status_code == 409, uploaded.text
        assert "can't save private documents" in uploaded.text
        listed = await client.get(f"/families/{unit_id}/documents", headers=_auth(session_token))
        assert listed.json() == []
        return
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.json()[0]["exclude_from_processing"] is False
