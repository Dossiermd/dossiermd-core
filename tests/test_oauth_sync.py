"""DB-backed sync_oauth_integration hardening (direct connector stability lessons):
rotated-refresh-token persistence on any failure path, the incremental lookback overlap,
and the forced-refresh retry on a 401."""

from __future__ import annotations

import datetime
import uuid
from dataclasses import replace

import httpx
import pytest

import app.db as _appdb
from app.models.integration import Integration
from app.security.principal import Principal
from app.services import oauth_health as oh
from app.services.connector_activity import upsert_pulled_workout
from tests.account_acceptance import valid_acceptance
from tests.connector_policy_support import configured_connectors  # noqa: F401


@pytest.fixture(autouse=True)
def available_test_strava(monkeypatch):
    """Retained Strava execution tests run Strava the way a self-hoster with their own Strava
    app does: listed in DM_ENABLE_SWITCHED_OFF_CONNECTORS, with its credentials set."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "enable_switched_off_connectors", ["strava"])


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> tuple[str, str, str]:
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    me = (await client.get("/me", headers=_auth(token))).json()
    unit_id = me["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _creator_user_id(unit_id, *, session=None) -> uuid.UUID:
    from sqlalchemy import select

    from app.models.family import Membership, Role

    query = select(Membership.user_id).where(
        Membership.family_id == uuid.UUID(str(unit_id)), Membership.role == Role.owner
    )
    if session is not None:
        return (await session.scalars(query)).one()
    async with _appdb.SessionLocal() as session:
        return (await session.scalars(query)).one()


async def _make_integration(
    unit_id: str,
    self_id: str,
    bundle: dict,
    provider: str = "oura",
    *,
    connected_by_user_id: uuid.UUID | None,
) -> uuid.UUID:
    p = Principal.worker("test")
    async with _appdb.SessionLocal() as s:
        if provider == "polar":
            from sqlalchemy import select

            from app.models.feature_flag import FeatureFlag

            if (
                await s.scalar(select(FeatureFlag).where(FeatureFlag.key == "integration_polar"))
                is None
            ):
                s.add(FeatureFlag(key="integration_polar", default_enabled=True))
        integ = Integration(
            connected_by_user_id=connected_by_user_id,
            family_id=uuid.UUID(unit_id),
            member_id=uuid.UUID(self_id),
            provider=provider,
            status="active",
            credentials_ciphertext=b"",
        )
        s.add(integ)
        await s.flush()
        await oh.store_bundle(s, integ, bundle, p)
        await s.commit()
        return integ.id


@pytest.mark.asyncio
async def test_rotated_refresh_token_persisted_even_when_fetch_crashes(client, monkeypatch):
    """The data-loss bug: a refresh ROTATES the token (old one dies), then a non-OAuthError in
    the mapper must NOT strand the new token — else the connection is permanently bricked."""
    _t, unit_id, self_id = await _register(client, "rot@example.com")
    integ_id = await _make_integration(
        unit_id,
        self_id,
        {"access_token": "AT", "refresh_token": "OLD", "expires_at": 0},
        connected_by_user_id=await _creator_user_id(unit_id),
    )

    async def fake_ensure_fresh(_client, _provider, bundle):
        return {**bundle, "access_token": "AT2", "refresh_token": "NEW"}  # rotation

    async def fake_fetch(_client, _provider, _token, _since, _until, *, scopes=None):
        raise ValueError("mapper boom")  # non-OAuthError → generic except path

    monkeypatch.setattr(oh, "ensure_fresh", fake_ensure_fresh)
    monkeypatch.setattr(oh, "fetch_readings", fake_fetch)

    p = Principal.worker("test")
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        n = await oh.sync_oauth_integration(s, integ, p)
        await s.commit()
    assert n == 0

    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        stored = await oh._load_bundle(s, integ, p)
        assert integ.status == "error"
    assert stored["refresh_token"] == "NEW"  # the rotated token survived the crash


@pytest.mark.asyncio
async def test_sync_uses_lookback_overlap(client, monkeypatch):
    """The incremental window starts BEFORE last_synced_at (overlap) so back-dated provider
    writes aren't missed."""
    _t, unit_id, self_id = await _register(client, "overlap@example.com")
    # Recent (within the 90-day cap) so the overlap dominates, not the far-past clamp.
    last = (datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=5)).replace(
        microsecond=0
    )
    integ_id = await _make_integration(
        unit_id,
        self_id,
        {"access_token": "AT", "refresh_token": "RT", "expires_at": 9_999_999_999},
        connected_by_user_id=await _creator_user_id(unit_id),
    )
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        integ.last_synced_at = last
        await s.commit()

    captured: dict = {}

    async def fake_ensure_fresh(_client, _provider, bundle):
        return bundle

    async def fake_fetch(_client, _provider, _token, since, until, *, scopes=None):
        captured["since"] = since
        return oh.FetchResult([], [])

    monkeypatch.setattr(oh, "ensure_fresh", fake_ensure_fresh)
    monkeypatch.setattr(oh, "fetch_readings", fake_fetch)

    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        await oh.sync_oauth_integration(s, integ, Principal.worker("test"))
        await s.commit()

    # since = last_synced_at - overlap, not exactly last_synced_at.
    assert captured["since"] == last - datetime.timedelta(days=oh._SYNC_OVERLAP_DAYS)


@pytest.mark.asyncio
async def test_sync_refreshes_and_retries_on_401(client, monkeypatch):
    """A 401 from the data endpoint (token our clock thought valid) triggers one forced refresh
    + retry instead of immediately erroring the connection."""
    _t, unit_id, self_id = await _register(client, "retry401@example.com")
    integ_id = await _make_integration(
        unit_id,
        self_id,
        {"access_token": "AT", "refresh_token": "RT", "expires_at": 9_999_999_999},
        connected_by_user_id=await _creator_user_id(unit_id),
    )
    calls = {"fetch": 0, "refresh": 0}

    async def fake_ensure_fresh(_client, _provider, bundle):
        return bundle

    async def fake_refresh(_client, _provider, _rt, x_user_id=None):
        calls["refresh"] += 1
        return {"access_token": "AT2", "refresh_token": "RT2", "expires_at": 9_999_999_999}

    async def fake_fetch(_client, _provider, token, _since, _until, *, scopes=None):
        calls["fetch"] += 1
        if token == "AT":
            raise oh.OAuthUnauthorized("401")  # first token rejected
        return oh.FetchResult([], [])  # after refresh, succeeds

    monkeypatch.setattr(oh, "ensure_fresh", fake_ensure_fresh)
    monkeypatch.setattr(oh, "refresh_tokens", fake_refresh)
    monkeypatch.setattr(oh, "fetch_readings", fake_fetch)

    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        await oh.sync_oauth_integration(s, integ, Principal.worker("test"))
        await s.commit()

    assert calls["refresh"] == 1 and calls["fetch"] == 2
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        assert integ.status == "active"
        stored = await oh._load_bundle(s, integ, Principal.worker("test"))
        assert stored["refresh_token"] == "RT2"  # the refreshed token was persisted


def test_strava_sport_mapping_and_stream_zip():
    assert oh.map_strava_sport("TrailRun") == "running"
    assert oh.map_strava_sport("GravelRide") == "cycling"
    assert oh.map_strava_sport("Pickleball") == "sport"  # unmapped sport → sport
    assert oh.map_strava_sport(None) == "other"
    pts = oh._strava_points(
        {
            "latlng": {"data": [[51.5, -0.1], [51.5001, -0.1001]]},
            "time": {"data": [0, 10]},
            "altitude": {"data": [30.0, 31.0]},
            "heartrate": {"data": [120, 121]},
        },
        1_000_000.0,
    )
    assert len(pts) == 2
    assert pts[1] == {"lat": 51.5001, "lng": -0.1001, "t": 1_000_010.0, "ele": 31.0, "hr": 121}


@pytest.mark.parametrize(
    "stream_body",
    [
        pytest.param(
            {
                "latlng": {"data": [[51.5, -0.1], [51.5001, -0.1001]]},
                "time": {"data": [0, 10**400]},
            },
            id="timestamp-overflow",
        ),
        pytest.param(
            {
                "latlng": {"data": [[51.5, -0.1], [51.5001, -0.1001]]},
                "altitude": {"data": [0, 10**400]},
            },
            id="altitude-overflow",
        ),
        pytest.param([], id="list-body"),
        pytest.param("invalid", id="string-body"),
        pytest.param({"latlng": []}, id="non-dict-stream"),
        pytest.param({"latlng": {"data": {}}}, id="non-list-data"),
        pytest.param({"altitude": {"data": None}}, id="null-data"),
    ],
)
async def test_strava_malformed_stream_imports_route_less_and_advances_cursor(
    client, monkeypatch, stream_body
):
    import httpx

    token, unit, member = await _register(client, "strava-malformed-stream@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": "2999-01-01T00:00:00+00:00"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    until = datetime.datetime(2026, 10, 5, 12, tzinfo=datetime.UTC)
    last = until - datetime.timedelta(days=5)
    start = until - datetime.timedelta(days=1)
    monkeypatch.setattr(oh, "_now", lambda: until)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        integration.last_synced_at = last
        await session.commit()
    streams = []

    def handler(request):
        if request.url.path.endswith("/streams"):
            streams.append(request.url.path)
            return httpx.Response(200, json=stream_body)
        return httpx.Response(
            200,
            json=[
                {
                    "id": i,
                    "start_date": (start + datetime.timedelta(seconds=i)).isoformat(),
                    "elapsed_time": 60,
                    "sport_type": "Run",
                    "map": {"summary_polyline": "abc"},
                }
                for i in (1, 2)
            ],
        )

    real_fetch = oh.fetch_readings
    real_enrich = oh._enrich_strava_routes

    async def fetch(_client, provider, token, since, end, *, scopes=None):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock:
            return await real_fetch(mock, provider, token, since, end, scopes=scopes)

    async def enrich(session, integration, _client, token, result, pending, listed_since, **kwargs):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock:
            return await real_enrich(
                session, integration, mock, token, result, pending, listed_since, **kwargs
            )

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    monkeypatch.setattr(oh, "_enrich_strava_routes", enrich)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        assert await oh.sync_oauth_integration(session, integration, Principal.worker("test")) == 2
        assert integration.status == "active" and integration.last_error is None
        assert integration.last_synced_at == until and integration.reading_count == 2
        await session.commit()
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        assert integration.last_synced_at.replace(tzinfo=datetime.UTC) == until
        assert integration.status == "active" and integration.last_error is None
    response = await client.get(
        f"/families/{unit}/workout-sessions", params={"member_id": member}, headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    workouts = response.json()
    assert len(workouts) == 2
    assert all(w["source"] == "strava" and w["has_route"] is False for w in workouts)
    assert streams == ["/api/v3/activities/2/streams"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("packed", "empty", "matching_source"),
    [(True, False, False), (False, False, False), (True, True, False), (True, False, True)],
    ids=["packed-lookback", "routine", "empty-lookback", "matching-source-spy-control"],
)
async def test_sync_dedups_packed_lookback_without_extra_unwrap(
    client, monkeypatch, packed, empty, matching_source
):
    from sqlalchemy import func, select

    from app.models.audit import AuditAction, AuditLog
    from app.models.measurement import MeasurementChunk, MetricType, ObservationSource
    from app.services import connector_ingest
    from app.services.health_import import ImportedSample
    from tests.test_measurement_compaction import _at, _compact, _counts, _day, _seed_device_days

    token, unit_id, self_id = await _register(client, "oauth-packed@example.com")
    day = _day(45)
    await _seed_device_days(client, token, unit_id, self_id, days=[day])
    response = await client.post(
        f"/families/{unit_id}/measurements/batch",
        headers=_auth(token),
        json={
            "source": "health_app",
            "measurements": [
                {
                    "member_id": self_id,
                    "metric_type": "heart_rate",
                    "unit": "bpm",
                    "value": 70.0,
                    "measured_at": _at(day, 6, i),
                }
                for i in range(30)
            ],
        },
    )
    assert response.status_code == 201, response.text
    await _compact(unit_id)
    assert await _counts(unit_id) == (0, 2)
    async with _appdb.SessionLocal() as s:
        assert await s.scalar(
            select(MeasurementChunk.id).where(
                MeasurementChunk.metric_type == MetricType.blood_glucose
            )
        )
    integ_id = await _make_integration(
        unit_id,
        self_id,
        {"access_token": "AT", "expires_at": 9_999_999_999},
        connected_by_user_id=await _creator_user_id(unit_id),
    )
    if matching_source:
        from app.services.connector_ingest import ensure_pull_source

        # Control: an owned overlapping chunk MUST be decrypted for exact dedup.
        # An observer on an uncalled import binding would miss this real read.
        async with _appdb.SessionLocal() as s:
            source = await ensure_pull_source(
                s, family_id=uuid.UUID(unit_id), member_id=uuid.UUID(self_id), provider="oura"
            )
            chunk = await s.scalar(
                select(MeasurementChunk).where(
                    MeasurementChunk.family_id == uuid.UUID(unit_id),
                    MeasurementChunk.metric_type == MetricType.blood_glucose,
                )
            )
            chunk.source = ObservationSource.device
            chunk.source_id = source.id
            chunk.source_app = "Oura"
            matching_chunk_id = chunk.id
            await s.commit()
    recent = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(hours=1)
    samples = [ImportedSample(MetricType.blood_glucose, 6.0, None, "mmol/L", recent, None, None)]
    if packed:
        # Only the matching source can suppress a direct point at the exact timestamp.
        at = datetime.datetime.fromisoformat(_at(day, 6))
        if matching_source:
            samples.append(
                ImportedSample(MetricType.blood_glucose, 5.0, None, "mmol/L", at, None, None)
            )
        at += datetime.timedelta(seconds=20)
        samples.append(
            ImportedSample(MetricType.blood_glucose, 5.0, None, "mmol/L", at, None, None)
        )
    if empty:
        samples = []

    async def fake_ensure_fresh(_client, _provider, bundle):
        return bundle

    async def fake_fetch(_client, _provider, _token, _since, _until, *, scopes=None):
        return oh.FetchResult(samples, [])

    monkeypatch.setattr(oh, "ensure_fresh", fake_ensure_fresh)
    monkeypatch.setattr(oh, "fetch_readings", fake_fetch)
    exploded = []
    explode_chunk = connector_ingest.explode_chunk

    def record_explode(cipher, chunk):
        exploded.append(chunk.id)
        return explode_chunk(cipher, chunk)

    monkeypatch.setattr(connector_ingest, "explode_chunk", record_explode)
    principal = Principal.worker("oauth-chunk-test")
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        from app.services.profile_sync import lock_profile_families

        await lock_profile_families(
            s, source_family_ids={integ.family_id}, acting_user_id=integ.connected_by_user_id
        )
        if not packed:
            integ.last_synced_at = recent
        integ.status = "error"
        integ.last_error = "previous error"
        created = await oh.sync_oauth_integration(s, integ, principal)
        await s.commit()
        assert integ.status == "active"
        assert integ.last_error is None
        assert integ.last_synced_at is not None
        assert integ.reading_count == created
        unwraps = await s.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.action == AuditAction.key_unwrap,
                AuditLog.actor_id == principal.actor_id,
            )
        )
    assert created == (0 if empty else 2 if packed else 1)
    assert await _counts(unit_id) == (created, 2)
    # Source-scoped dedup excludes both unrelated glucose and heart-rate chunks
    # before decryption, even when a timestamp overlaps the incoming pull.
    assert exploded == ([matching_chunk_id] if matching_source else [])
    # Read, fresh-generation recheck and store are separate credential accesses;
    # non-empty pulls add ONE shared measurement boundary.
    assert unwraps == (3 if empty else 4)
    import json

    from app.models.measurement import Measurement
    from app.security.boundary import open_family_cipher

    async with _appdb.SessionLocal() as session:
        if matching_source:
            saved_times = await session.scalars(
                select(Measurement.measured_at).where(Measurement.family_id == uuid.UUID(unit_id))
            )
            # Keep the :20 point between packed samples; dedup only the exact :00.
            assert {stamp.replace(tzinfo=datetime.UTC) for stamp in saved_times} == {
                recent,
                at,
            }
        async with open_family_cipher(
            session, uuid.UUID(unit_id), Principal.worker("test"), reason="canonical OAuth test"
        ) as cipher:
            for row in await session.scalars(
                select(Measurement).where(Measurement.family_id == uuid.UUID(unit_id))
            ):
                assert row.canonical_status == "ready" and row.canonical_version == 1
                pair = json.loads(
                    cipher.decrypt_str(
                        row.canonical_value_ciphertext,
                        context=row.canonical_aad_context("canonical_value_ciphertext"),
                    )
                )
                assert pair["value"] in (5, 6)


# Tests derive every instant from the one constant, so a moved date needs no test edits.
_SHUTDOWN = oh.FITBIT_LEGACY_SHUTDOWN
_LEGACY = {"access_token": "AT", "refresh_token": "RT", "expires_at": "2099-01-01T00:00:00+00:00"}


def _fitbit_creds(monkeypatch, configured: bool = True):
    creds = ("id", "secret") if configured else (None, None)
    monkeypatch.setattr(oh, "_credentials", lambda p: creds if p == "fitbit" else (None, None))


def _at(monkeypatch, when: datetime.datetime):
    monkeypatch.setattr(oh, "_now", lambda: when)


def _network_reached(monkeypatch):
    async def reached(*_a, **_k):
        raise oh.OAuthError("reached network")

    monkeypatch.setattr(oh, "ensure_fresh", reached)


@pytest.mark.asyncio
async def test_legacy_fitbit_after_shutdown_is_discontinued_without_network(client, monkeypatch):
    """Regression: from the shutdown the legacy Fitbit Web API is off. A sync must not hit it or
    error-loop; it keeps the readings and the cursor and wipes the dead tokens."""
    _t, unit_id, self_id = await _register(client, "fb-off@example.com")
    integ_id = await _make_integration(
        unit_id,
        self_id,
        _LEGACY,
        provider="fitbit",
        connected_by_user_id=await _creator_user_id(unit_id),
    )
    last = _SHUTDOWN - datetime.timedelta(days=10)
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        integ.last_synced_at = last
        integ.reading_count = 7
        await s.commit()
    _at(monkeypatch, _SHUTDOWN)
    _network_reached(monkeypatch)

    p = Principal.worker("test")
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        assert await oh.sync_oauth_integration(s, integ, p) == 0
        await s.commit()
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        assert integ.status == oh.STATUS_DISCONTINUED == "discontinued"
        assert integ.last_error == oh.FITBIT_DISCONTINUED_MESSAGE
        assert integ.last_synced_at.replace(tzinfo=datetime.UTC) == last
        assert integ.reading_count == 7
        bundle = await oh._load_bundle(s, integ, p)
        # Wiped, and still read as legacy: "{}" carries no "api" marker.
        assert bundle == {} and oh.fitbit_legacy_retired(bundle)


@pytest.mark.asyncio
async def test_legacy_fitbit_one_second_before_shutdown_still_syncs(client, monkeypatch):
    _t, unit_id, self_id = await _register(client, "fb-on@example.com")
    integ_id = await _make_integration(
        unit_id,
        self_id,
        _LEGACY,
        provider="fitbit",
        connected_by_user_id=await _creator_user_id(unit_id),
    )
    _at(monkeypatch, _SHUTDOWN - datetime.timedelta(seconds=1))
    _network_reached(monkeypatch)
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        await oh.sync_oauth_integration(s, integ, Principal.worker("test"))
        # Assert before commit: attributes expire on commit and an async lazy load would fail.
        assert integ.status == "error" and integ.last_error == "reached network"


@pytest.mark.asyncio
async def test_other_providers_ignore_the_fitbit_shutdown(client, monkeypatch):
    _t, unit_id, self_id = await _register(client, "oura-on@example.com")
    integ_id = await _make_integration(
        unit_id,
        self_id,
        _LEGACY,
        provider="oura",
        connected_by_user_id=await _creator_user_id(unit_id),
    )
    _at(monkeypatch, _SHUTDOWN + datetime.timedelta(days=1))
    _network_reached(monkeypatch)
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        await oh.sync_oauth_integration(s, integ, Principal.worker("test"))
        assert integ.last_error == "reached network"


def test_fitbit_retirement_predicates_and_registry_copy(monkeypatch):
    from app.services.integration_registry import get_integration

    _at(monkeypatch, _SHUTDOWN - datetime.timedelta(microseconds=1))
    assert not oh.fitbit_connect_retired()
    assert not oh.fitbit_legacy_retired({"access_token": "x"})
    _at(monkeypatch, _SHUTDOWN)
    assert oh.fitbit_connect_retired()
    assert oh.fitbit_legacy_retired({"access_token": "x"})
    assert not oh.fitbit_legacy_retired({"access_token": "x", "api": "google_health"})
    assert len(oh.FITBIT_DISCONTINUED_MESSAGE) <= 300  # Integration.last_error is String(300)
    fitbit = get_integration("fitbit")
    assert fitbit is not None
    assert "turned off on 30 October 2026" in fitbit.description


@pytest.mark.asyncio
async def test_worker_skips_discontinued_rows(client, monkeypatch):
    import app.worker.main as worker

    monkeypatch.setattr(worker, "SessionLocal", _appdb.SessionLocal)
    _fitbit_creds(monkeypatch)
    _at(monkeypatch, _SHUTDOWN)
    _t, unit_id, self_id = await _register(client, "fb-worker@example.com")
    integ_id = await _make_integration(
        unit_id,
        self_id,
        _LEGACY,
        provider="fitbit",
        connected_by_user_id=await _creator_user_id(unit_id),
    )
    async with _appdb.SessionLocal() as s:
        (await s.get(Integration, integ_id)).status = oh.STATUS_DISCONTINUED
        await s.commit()
    called: list[object] = []

    async def spy(*a, **_k):
        called.append(a)
        return 0

    monkeypatch.setattr(worker, "sync_integration", spy)
    assert await worker.sync_one_integration({}, str(integ_id)) == 0
    monkeypatch.setattr(worker, "sync_one_integration", spy)
    await worker.integrations_sync({"redis": None})
    assert called == []


@pytest.mark.asyncio
@pytest.mark.parametrize("offset_s", [-1, 0])
async def test_worker_pauses_unconfigured_fitbit_before_credentials(client, monkeypatch, offset_s):
    """Current config denial precedes credential reads, including legacy retirement inspection."""
    import app.worker.main as worker

    monkeypatch.setattr(worker, "SessionLocal", _appdb.SessionLocal)
    _fitbit_creds(monkeypatch, configured=False)
    _at(monkeypatch, _SHUTDOWN + datetime.timedelta(seconds=offset_s))
    _network_reached(monkeypatch)
    _t, unit_id, self_id = await _register(client, f"fb-nokeys{offset_s + 1}@example.com")
    integ_id = await _make_integration(
        unit_id,
        self_id,
        _LEGACY,
        provider="fitbit",
        connected_by_user_id=await _creator_user_id(unit_id),
    )

    assert await worker.sync_one_integration({}, str(integ_id)) == 0
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        assert integ.status == "disabled"
        assert integ.last_error == "policy_denied"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, offset_s, configured, expected",
    [(1, -1, True, 200), (2, 0, True, 410), (3, 0, False, 404)],
)
async def test_fitbit_connect_is_gone_after_shutdown(
    client, monkeypatch, case, offset_s, configured, expected
):
    """Configured retirement is 410; config denial retains the policy-unavailable 404."""
    _fitbit_creds(monkeypatch, configured=configured)
    _at(monkeypatch, _SHUTDOWN + datetime.timedelta(seconds=offset_s))
    token, unit_id, self_id = await _register(client, f"fb-connect{case}@example.com")
    r = await client.get(
        f"/families/{unit_id}/integrations/oauth/fitbit/authorize",
        params={"member_id": self_id},
        headers=_auth(token),
    )
    assert r.status_code == expected, r.text
    if expected == 410:
        assert r.json()["detail"] == oh.FITBIT_CONNECT_UNAVAILABLE
        done = await client.post(
            f"/families/{unit_id}/integrations/oauth/fitbit/complete",
            json={"member_id": self_id, "code": "c", "state": "s"},
            headers=_auth(token),
        )
        assert done.status_code == 410, done.text


@pytest.mark.asyncio
async def test_flagged_off_fitbit_connect_stays_404_after_shutdown(client, monkeypatch):
    """The feature-flag convention wins: a flagged-off integration looks absent (404), not gone."""
    import app.api.integrations as integrations_api

    async def off(*_a, **_k):
        return False

    monkeypatch.setattr(integrations_api, "integration_enabled_for", off)
    _fitbit_creds(monkeypatch)
    _at(monkeypatch, _SHUTDOWN)
    token, unit_id, self_id = await _register(client, "fb-flag-off@example.com")
    r = await client.get(
        f"/families/{unit_id}/integrations/oauth/fitbit/authorize",
        params={"member_id": self_id},
        headers=_auth(token),
    )
    assert r.status_code == 404, r.text
    done = await client.post(
        f"/families/{unit_id}/integrations/oauth/fitbit/complete",
        json={"member_id": self_id, "code": "c", "state": "s"},
        headers=_auth(token),
    )
    assert done.status_code == 404, done.text


@pytest.mark.parametrize("provider", ["withings", "oura", "fitbit", "dexcom", "polar"])
async def test_partial_pull_holds_cursor_then_replays_idempotently(client, monkeypatch, provider):
    from app.models.measurement import MetricType
    from app.services.health_import import ImportedSample

    _, unit, member = await _register(client, f"partial-{provider}@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "x_user_id": 42},
        provider,
        connected_by_user_id=await _creator_user_id(unit),
    )
    # Pinned before the 2026-10-30 Fitbit cutoff: on the real clock the stop-gap would mark
    # the legacy Fitbit row discontinued instead of syncing it.
    until = datetime.datetime(2026, 10, 5, 12, tzinfo=datetime.UTC)
    last = until - datetime.timedelta(days=5)
    monkeypatch.setattr(oh, "_now", lambda: until)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        integration.last_synced_at = last
        await session.commit()
    calls = []
    partial = True

    async def fresh(client, provider, bundle):
        return bundle

    async def register(client, token, member_id, *, expected_provider_user_id):
        assert expected_provider_user_id == 42
        return "registered"

    async def fetch(client, provider, token, since, end, *, scopes=None):
        calls.append((since, end))
        return oh.FetchResult(
            [ImportedSample(MetricType.heart_rate, 60, None, "bpm", until, None, None)],
            ["broken"] if partial else [],
        )

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "register_polar_user", register)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        assert await oh.sync_oauth_integration(session, integration, Principal.worker("test")) == 1
        assert integration.last_synced_at.replace(tzinfo=datetime.UTC) == last
        assert integration.status == "error" and integration.last_error == "partial: broken"
        await session.commit()
    partial = False
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        assert await oh.sync_oauth_integration(session, integration, Principal.worker("test")) == 0
        assert integration.last_synced_at == until
        assert integration.reading_count == 1 and integration.last_error is None
        await session.commit()
    assert calls == [(last - datetime.timedelta(days=2), until)] * 2


@pytest.mark.parametrize(
    "provider,name", [("withings", "measure"), ("fitbit", "activities/steps"), ("dexcom", "egvs")]
)
@pytest.mark.parametrize("body", [{"unexpected": "shape"}, {}], ids=["unexpected", "empty-object"])
async def test_malformed_legacy_response_holds_cursor(client, monkeypatch, provider, name, body):
    import httpx

    _, unit, member = await _register(client, f"malformed-{provider}@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": "2999-01-01T00:00:00+00:00"},
        provider,
        connected_by_user_id=await _creator_user_id(unit),
    )
    until = datetime.datetime(2026, 10, 5, 12, tzinfo=datetime.UTC)  # before the Fitbit cutoff
    last = until - datetime.timedelta(days=5)
    monkeypatch.setattr(oh, "_now", lambda: until)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        integration.last_synced_at = last
        await session.commit()

    def handler(request):
        if provider == "fitbit" and "/activities/steps/" not in request.url.path:
            return httpx.Response(204)
        return httpx.Response(200, json=body)

    real_fetch = oh.fetch_readings

    async def fetch(_client, provider_key, token, since, end, *, scopes=None):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock:
            return await real_fetch(mock, provider_key, token, since, end, scopes=scopes)

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        assert await oh.sync_oauth_integration(session, integration, Principal.worker("test")) == 0
        assert integration.status == "error" and integration.last_error == f"partial: {name}"
        assert integration.last_synced_at.replace(tzinfo=datetime.UTC) == last
        assert integration.reading_count == 0
        await session.commit()


@pytest.mark.parametrize(
    "provider,status,content,error",
    [
        ("withings", 200, b'{"unexpected":"shape"}', "partial: measure"),
        ("withings", 200, b"{}", "partial: measure"),
        ("fitbit", 200, b'{"unexpected":"shape"}', "partial: activities/steps"),
        ("fitbit", 200, b"{}", "partial: activities/steps"),
        ("dexcom", 200, b'{"unexpected":"shape"}', "partial: egvs"),
        ("dexcom", 200, b"{}", "partial: egvs"),
        ("withings", 500, b"", "partial: measure"),
        (
            "withings",
            200,
            b'{"status":0,"body":{"measuregrps":[],"more":1,"offset":5}}',
            "partial: measure",
        ),
        ("withings", 204, b"", None),
        ("withings", 200, b"", None),
    ],
    ids=[
        "withings-unexpected",
        "withings-empty-object",
        "fitbit-unexpected",
        "fitbit-empty-object",
        "dexcom-unexpected",
        "dexcom-empty-object",
        "withings-server-error",
        "withings-repeated-offset",
        "withings-204",
        "withings-empty-body",
    ],
)
async def test_populated_legacy_pull_retains_samples_and_classifies_later_response(
    client, monkeypatch, provider, status, content, error
):
    import httpx

    token, unit, member = await _register(client, f"later-{provider}@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": "2999-01-01T00:00:00+00:00"},
        provider,
        connected_by_user_id=await _creator_user_id(unit),
    )
    until = datetime.datetime(2026, 10, 5, 12, tzinfo=datetime.UTC)  # before the Fitbit cutoff
    last = until - datetime.timedelta(days=35)
    start = last - datetime.timedelta(days=2)
    monkeypatch.setattr(oh, "_now", lambda: until)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        integration.last_synced_at = last
        await session.commit()
    calls = []
    body, value = {
        "withings": (
            {
                "status": 0,
                "body": {
                    "measuregrps": [
                        {
                            "date": int(start.timestamp()),
                            "measures": [{"type": 1, "value": 72000, "unit": -3}],
                        }
                    ],
                    "more": 1,
                    "offset": 5,
                },
            },
            72,
        ),
        "fitbit": (
            {"activities-steps": [{"dateTime": start.date().isoformat(), "value": "123"}]},
            123,
        ),
        "dexcom": (
            {"records": [{"systemTime": start.isoformat(), "value": 110, "unit": "mg/dL"}]},
            110,
        ),
    }[provider]

    def handler(request):
        if provider == "fitbit" and "/activities/steps/" not in request.url.path:
            return httpx.Response(204)
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(200, json=body)
        return httpx.Response(status, content=content)

    real_fetch = oh.fetch_readings

    async def fetch(_client, provider_key, access_token, since, end, *, scopes=None):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock:
            return await real_fetch(mock, provider_key, access_token, since, end, scopes=scopes)

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        assert await oh.sync_oauth_integration(session, integration, Principal.worker("test")) == 1
        assert integration.status == ("error" if error else "active")
        assert integration.last_error == error
        assert integration.last_synced_at.replace(tzinfo=datetime.UTC) == (last if error else until)
        assert integration.reading_count == 1
        await session.commit()
    assert len(calls) == 2
    response = await client.get(
        f"/families/{unit}/measurements",
        params={"member_id": member, "start": start.date().isoformat()},
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    assert [row["value"] for row in response.json()] == [value]


@pytest.mark.parametrize(
    ("provider", "denied"),
    [
        ("oura", ["vO2_max"]),  # a grant without `heart_health`
        ("fitbit", ["hrv", "spo2", "br", "cardioscore"]),  # an old-scope Fitbit grant
    ],
)
async def test_narrow_grant_403_is_unavailable_and_advances_the_cursor(
    client, monkeypatch, provider, denied
):
    import httpx

    _, unit, member = await _register(client, f"narrow-{provider}@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "refresh_token": "RT", "expires_at": "2999-01-01T00:00:00+00:00"},
        provider,
        connected_by_user_id=await _creator_user_id(unit),
    )
    until = datetime.datetime(2026, 10, 5, 12, tzinfo=datetime.UTC)  # before the Fitbit cutoff
    monkeypatch.setattr(oh, "_now", lambda: until)

    def handler(request):
        if any(f"/{name}" in request.url.path for name in denied):
            return httpx.Response(403, json={})
        if provider == "oura":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(204)

    real_fetch = oh.fetch_readings
    seen = []

    async def fetch(_client, provider_key, token, since, end, *, scopes=None):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock:
            result = await real_fetch(mock, provider_key, token, since, end, scopes=scopes)
        seen.append(result)
        return result

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        await oh.sync_oauth_integration(session, integration, Principal.worker("test"))
        assert integration.status == "active" and integration.last_error is None
        assert integration.last_synced_at == until
        await session.commit()
    assert (seen[0].failures, seen[0].unavailable) == ([], denied)


async def test_a_refused_persist_batch_holds_the_cursor(client, monkeypatch):
    from app.models.measurement import MetricType
    from app.services import connector_ingest
    from app.services.health_import import ImportedSample

    _, unit, member = await _register(client, "refused-batch@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": "2999-01-01T00:00:00+00:00"},
        connected_by_user_id=await _creator_user_id(unit),
    )

    async def fetch(_client, _provider, _token, _since, until, *, scopes=None):
        return oh.FetchResult(
            [ImportedSample(MetricType.heart_rate, 60, None, "bpm", until, None, None)], []
        )

    async def persist(session, **kwargs):
        return connector_ingest.PulledCounts(created=0, refused=1)

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    monkeypatch.setattr(connector_ingest, "persist_pulled_samples", persist)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        await oh.sync_oauth_integration(session, integration, Principal.worker("test"))
        assert integration.status == "error" and integration.last_error == "partial: persist"
        assert integration.last_synced_at is None
        await session.commit()


async def test_a_conflicting_stored_reading_never_holds_the_cursor(client, monkeypatch):
    from sqlalchemy import select

    from app.models.measurement import Measurement, MetricType
    from app.services.health_import import ImportedSample

    _, unit, member = await _register(client, "stored-conflict@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": "2999-01-01T00:00:00+00:00"},
        connected_by_user_id=await _creator_user_id(unit),
    )
    at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=2)
    pulled = [("kg", 70.0, at)]

    async def fetch(_client, _provider, _token, _since, until, *, scopes=None):
        return oh.FetchResult(
            [ImportedSample(MetricType.weight, v, None, u, t, None, None) for u, v, t in pulled],
            [],
        )

    monkeypatch.setattr(oh, "fetch_readings", fetch)

    async def sync():
        async with _appdb.SessionLocal() as session:
            integration = await session.get(Integration, integration_id)
            await oh.sync_oauth_integration(session, integration, Principal.worker("test"))
            await session.commit()
            return integration.status, integration.last_error, integration.last_synced_at

    first = (await sync())[2]
    pulled[:] = [("lb", 154.0, at), ("lb", 155.0, at + datetime.timedelta(hours=1))]
    status, error, synced = await sync()
    assert (status, error) == ("active", None) and synced > first
    async with _appdb.SessionLocal() as session:
        units = await session.scalars(select(Measurement.unit).order_by(Measurement.measured_at))
        assert units.all() == ["kg", "lb"]


@pytest.mark.parametrize(("refreshed_user", "registers"), [("999", []), ("1000", [1000])])
async def test_polar_receipt_survives_a_string_x_user_id_refresh(
    client, monkeypatch, refreshed_user, registers
):
    _, unit, member = await _register(client, f"polar-receipt-{refreshed_user}@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {
            "access_token": "AT",
            "refresh_token": "RT",
            "x_user_id": "999",
            "polar_registered_user_id": 999,
        },
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    registrations = []

    async def fresh(client, provider, bundle):
        return {"access_token": "AT2", "refresh_token": "RT2", "x_user_id": refreshed_user}

    async def register(client, token, member_id, *, expected_provider_user_id):
        registrations.append(expected_provider_user_id)
        return "registered"

    async def fetch(client, provider, token, since, until, *, scopes=None):
        return oh.FetchResult([], [])

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "register_polar_user", register)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        assert await oh.sync_oauth_integration(session, integration, Principal.worker("test")) == 0
        assert integration.status == "active"
        await session.commit()
    assert registrations == registers
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        bundle = await oh._load_bundle(session, integration, Principal.worker("test"))
    assert bundle["polar_registered_user_id"] == int(refreshed_user)


async def test_polar_empty_first_pull_registers_once_and_refresh_preserves_identity(
    client, monkeypatch
):
    _, unit, member = await _register(client, "polar-forced@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {
            "access_token": "AT",
            "refresh_token": "RT",
            "x_user_id": 42,
        },
        "polar",
        connected_by_user_id=await _creator_user_id(unit),
    )
    registrations, fetches, refreshes = [], [], []

    async def fresh(client, provider, bundle):
        return bundle

    async def register(client, token, member_id, *, expected_provider_user_id):
        registrations.append((token, expected_provider_user_id))
        return "registered"

    async def fetch(client, provider, token, since, until, *, scopes=None):
        fetches.append(token)
        if len(fetches) == 2:
            raise oh.OAuthUnauthorized("401")
        return oh.FetchResult([], [])

    async def refresh(client, provider, token, x_user_id=None):
        refreshes.append(x_user_id)
        return {"access_token": "AT2", "refresh_token": "RT2", "x_user_id": x_user_id}

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "register_polar_user", register)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    monkeypatch.setattr(oh, "refresh_tokens", refresh)
    for _ in range(2):
        async with _appdb.SessionLocal() as session:
            integration = await session.get(Integration, integration_id)
            assert (
                await oh.sync_oauth_integration(session, integration, Principal.worker("test")) == 0
            )
            assert integration.status == "active" and integration.last_synced_at is not None
            await session.commit()
    assert registrations == [("AT", 42)]
    assert refreshes == [42]
    assert fetches == ["AT", "AT", "AT2"]
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        bundle = await oh._load_bundle(session, integration, Principal.worker("test"))
        assert bundle["x_user_id"] == bundle["polar_registered_user_id"] == 42


async def test_recorded_scopes_skip_ungranted_endpoints_and_survive_a_refresh(client, monkeypatch):
    import httpx

    _, unit, member = await _register(client, "scoped-oura@example.com")
    granted = "personal daily heartrate spo2Daily"  # an Oura grant without heart_health
    integration_id = await _make_integration(
        unit,
        member,
        {
            "access_token": "AT",
            "refresh_token": "RT",
            "expires_at": 0,
            "scope": granted,
        },
        "oura",
        connected_by_user_id=await _creator_user_id(unit),
    )
    until = datetime.datetime(2026, 10, 5, 12, tzinfo=datetime.UTC)
    monkeypatch.setattr(oh, "_now", lambda: until)
    paths, budgets = [], []

    async def fresh(_client, _provider, _bundle):
        # A refresh response that doesn't echo `scope` keeps the recorded grant.
        return {
            "access_token": "AT2",
            "refresh_token": "RT2",
            "expires_at": "2999-01-01T00:00:00+00:00",
        }

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={"data": []})

    real_fetch = oh.fetch_readings

    async def fetch(_client, provider_key, token, since, end, *, scopes=None):
        budgets.append(oh._retry_sleep_left.get())
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock:
            return await real_fetch(mock, provider_key, token, since, end, scopes=scopes)

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        await oh.sync_oauth_integration(session, integration, Principal.worker("test"))
        assert integration.status == "active" and integration.last_synced_at == until
        bundle = await oh._load_bundle(session, integration, Principal.worker("test"))
        await session.commit()
    assert bundle["access_token"] == "AT2" and bundle["scope"] == granted
    assert paths and not any(p.endswith("/vO2_max") for p in paths)
    # One retry-sleep budget per sync, cleared afterwards.
    assert budgets == [[float(oh.RATE_LIMIT_MAX_WAIT_S)]]
    assert oh._retry_sleep_left.get() is None


async def test_sync_corrections_signal_changes_without_incrementing_counts(client, monkeypatch):
    from sqlalchemy import select

    from app.models.measurement import HealthDataSource, MetricType
    from app.services.health_import import ImportedSample

    token, unit, member = await _register(client, "sync-correction@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": "2999-01-01T00:00:00+00:00"},
        connected_by_user_id=await _creator_user_id(unit),
    )
    until = datetime.datetime(2026, 10, 5, 12, tzinfo=datetime.UTC)
    monkeypatch.setattr(oh, "_now", lambda: until)
    value = 60

    async def fetch(_client, _provider, _token, _since, end, *, scopes=None):
        return oh.FetchResult(
            [ImportedSample(MetricType.heart_rate, value, None, "bpm", end, None, None)], []
        )

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    for value in (60, 70):
        async with _appdb.SessionLocal() as session:
            integration = await session.get(Integration, integration_id)
            assert (
                await oh.sync_oauth_integration(session, integration, Principal.worker("test")) == 1
            )
            assert integration.reading_count == 1
            assert integration.status == "active" and integration.last_synced_at == until
            source = await session.scalar(
                select(HealthDataSource).where(HealthDataSource.external_id == "server_pull:oura")
            )
            assert source.reading_count == 1
            await session.commit()
        response = await client.get(
            f"/families/{unit}/measurements",
            params={"member_id": member, "start": "2026-10-01"},
            headers=_auth(token),
        )
        assert response.status_code == 200, response.text
        assert [row["value"] for row in response.json()] == [value]


async def test_sync_persist_failure_rolls_back_writes_and_keeps_rotated_tokens(client, monkeypatch):
    from app.services import connector_ingest

    _, unit, member = await _register(client, "persist-crash@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "refresh_token": "RT"},
        connected_by_user_id=await _creator_user_id(unit),
    )
    last = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        integration.last_synced_at = last
        integration.reading_count = 7
        await session.commit()

    async def fresh(_client, _provider, _bundle):
        return {"access_token": "AT2", "refresh_token": "RT2"}

    async def fetch(_client, _provider, _token, _since, _until, *, scopes=None):
        return oh.FetchResult([], [])

    async def persist(session, *, integration, **kwargs):
        integration.reading_count = 99
        await session.flush()
        raise oh.OAuthError("persist failed")

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    monkeypatch.setattr(connector_ingest, "persist_pulled_samples", persist)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        assert await oh.sync_oauth_integration(session, integration, Principal.worker("test")) == 0
        assert integration.status == "error"
        assert integration.last_error == "persist failed"
        assert integration.last_synced_at.replace(tzinfo=datetime.UTC) == last
        assert integration.reading_count == 7
        await session.commit()
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        bundle = await oh._load_bundle(session, integration, Principal.worker("test"))
        assert bundle == {"access_token": "AT2", "refresh_token": "RT2"}
    assert oh._retry_sleep_left.get() is None


@pytest.mark.parametrize("partial", [True, False])
async def test_sync_last_error_is_clipped_and_retry_budget_is_reset(client, monkeypatch, partial):
    _, unit, member = await _register(client, f"clip-{partial}@example.com")
    integration_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": "2999-01-01T00:00:00+00:00"},
        connected_by_user_id=await _creator_user_id(unit),
    )

    async def fetch(_client, _provider, _token, _since, _until, *, scopes=None):
        if partial:
            return oh.FetchResult([], ["x" * 500])
        raise oh.OAuthError("x" * 500)

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        assert await oh.sync_oauth_integration(session, integration, Principal.worker("test")) == 0
        assert integration.status == "error" and integration.last_synced_at is None
        assert integration.last_error == (("partial: " if partial else "") + "x" * 500)[:300]
        await session.commit()
    assert oh._retry_sleep_left.get() is None


def _utc(value):
    """API datetimes: SQLite hands back naive values for DateTime(timezone=True) columns
    (see the same note in oauth_health), Postgres aware ones. Compare in UTC."""
    parsed = (
        datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if isinstance(value, str)
        else value
    )
    return parsed.replace(tzinfo=datetime.UTC) if parsed.tzinfo is None else parsed


def pulled_strava(identity=1, **changes):
    return oh.map_strava_workout(
        {
            "id": identity,
            "sport_type": "Ride",
            "name": "Ride",
            "start_date": "2026-10-04T23:30:00Z",
            "utc_offset": 7200,
            "elapsed_time": 3600,
            "moving_time": 1800,
            "distance": 12000,
            "total_elevation_gain": 180,
            "average_heartrate": 140,
            "max_heartrate": 160,
            **changes,
        }
    )


async def _upsert(unit, member, provider, workout):
    async with _appdb.SessionLocal() as s:
        outcome = await upsert_pulled_workout(
            s,
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            provider=provider,
            workout=workout,
            principal=Principal.worker("test"),
        )
        await s.commit()
    return outcome


@pytest.mark.asyncio
async def test_strava_same_start_ids_vendor_edit_and_local_day(client):
    token, unit, member = await _register(client, "strava-id@example.com")
    assert await _upsert(unit, member, "strava", pulled_strava(1)) == "created"
    assert await _upsert(unit, member, "strava", pulled_strava(2)) == "created"
    assert await _upsert(unit, member, "strava", pulled_strava(2)) == "unchanged"
    edited = pulled_strava(1, name="Edited ride", distance=15000, start_date="2026-10-04T23:40:00Z")
    assert await _upsert(unit, member, "strava", edited) == "updated"
    rows = (await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))).json()
    assert sorted(r["external_id"] for r in rows) == ["strava:1", "strava:2"]
    row = next(r for r in rows if r["external_id"] == "strava:1")
    assert row["title"] == "Edited ride" and row["source_app"] == "Strava"
    assert row["performed_on"] == "2026-10-05"
    assert _utc(row["started_at"]) == datetime.datetime(2026, 10, 4, 23, 40, tzinfo=datetime.UTC)
    assert row["total_distance_m"] == 15000 and not row["has_route"]
    assert (row["avg_hr"], row["max_hr"], row["calories"]) == (140, 160, None)
    assert row["elapsed_seconds"] == 3600 and row["tz_offset_min"] == 120


@pytest.mark.asyncio
@pytest.mark.parametrize("moving, minutes", [(1800, 30), (1830, 30.5), (0, 0)])
async def test_strava_duration_is_vendor_moving_time_other_providers_elapsed(
    client, moving, minutes
):
    token, unit, member = await _register(client, "strava-duration@example.com")
    await _upsert(unit, member, "strava", pulled_strava(1, moving_time=moving))
    await _upsert(unit, member, "oura", replace(pulled_strava(2), external_id="oura:2"))
    rows = {
        r["external_id"]: r
        for r in (
            await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))
        ).json()
    }
    assert (
        rows["strava:1"]["duration_min"] == minutes and rows["strava:1"]["moving_seconds"] == moving
    )
    assert rows["strava:1"]["elapsed_seconds"] == 3600
    assert rows["oura:2"]["duration_min"] == 60


@pytest.mark.asyncio
async def test_strava_missing_vendor_moving_keeps_route_estimate_and_no_duration(client):
    token, unit, member = await _register(client, "strava-estimate@example.com")
    w = replace(
        pulled_strava(moving_time=None),
        route_points=[
            {"lat": 51.5, "lng": -0.1, "t": 1000},
            {"lat": 51.501, "lng": -0.1, "t": 1060},
        ],
    )
    await _upsert(unit, member, "strava", w)
    row = (await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))).json()[0]
    assert row["moving_seconds"] == 60  # route-derived; the clients label it an estimate
    assert row["duration_min"] is None


def strava_summary(identity, start, *, polyline="enc", trainer=False, manual=False):
    return {
        "id": identity,
        "name": f"Ride {identity}",
        "sport_type": "Ride",
        "start_date": start.isoformat().replace("+00:00", "Z"),
        "utc_offset": 0,
        "elapsed_time": 3600,
        "moving_time": 3000,
        "distance": 10000.0,
        "map": {"summary_polyline": polyline},
        "trainer": trainer,
        "manual": manual,
    }


GPS_STREAM = (200, {"latlng": {"data": [[51.5, -0.1], [51.501, -0.1]]}, "time": {"data": [0, 60]}})
NO_LATLNG = (200, {"time": {"data": [0, 60]}, "heartrate": {"data": [120, 121]}})


def _stream_handler(streams, calls):
    def handler(request):
        calls.append(request.url.path)
        status, body = streams[int(request.url.path.split("/")[-2])]
        return httpx.Response(status, json=body)

    return handler


def _epoch(value):
    return int(value.timestamp())


async def _enrich(
    unit,
    member,
    integ_id,
    activities,
    streams,
    pending=None,
    listed_since=datetime.datetime(2026, 9, 1, tzinfo=datetime.UTC),
    *,
    list_failed=False,
):
    calls = []
    fetched = oh._StravaFetch(samples=[], failures=["activities"] if list_failed else [])
    for a in activities:
        w = oh.map_strava_workout(a)
        fetched.workouts.append(w)
        if oh._strava_gps_hint(a):
            fetched.gps.add(w.external_id)
    async with (
        _appdb.SessionLocal() as s,
        httpx.AsyncClient(
            transport=httpx.MockTransport(_stream_handler(streams, calls))
        ) as network,
    ):
        integ = await s.get(Integration, integ_id)
        nxt = await oh._enrich_strava_routes(
            s, integ, network, "AT", fetched, pending or {}, listed_since
        )
    return fetched, nxt, calls


@pytest.mark.asyncio
async def test_enrichment_uses_hints_and_treats_no_track_as_terminal(client):
    _, unit, member = await _register(client, "strava-enrich-hints@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    t = datetime.datetime(2026, 10, 1, 8, tzinfo=datetime.UTC)
    activities = [
        strava_summary(1, t),  # GPS, track
        strava_summary(2, t, polyline="", trainer=True),  # indoor trainer
        strava_summary(3, t, polyline=""),  # no polyline
        strava_summary(4, t, manual=True),  # manual entry
        strava_summary(5, t),  # GPS hint, no latlng stream
        strava_summary(6, t),  # GPS hint, 404
        strava_summary(7, t),  # GPS hint, empty body
        strava_summary(8, t) | {"sport_type": "VirtualRide"},  # virtual world
    ]
    streams = {i: GPS_STREAM for i in (2, 3, 4, 8)} | {
        1: GPS_STREAM,
        5: NO_LATLNG,
        6: (404, {"message": "Record Not Found"}),
        7: (200, {}),
    }
    fetched, nxt, calls = await _enrich(unit, member, integ_id, activities, streams)
    assert sorted(calls) == sorted(f"/api/v3/activities/{i}/streams" for i in (1, 5, 6, 7))
    assert fetched.failures == []
    # Terminal no-route answers leave nothing pending; the fetched route waits for its row.
    assert nxt == {"strava:1": (_epoch(t), 0)}
    routed = {w.external_id: w.route_points is not None for w in fetched.workouts}
    assert routed == {f"strava:{i}": i == 1 for i in range(1, 9)}


@pytest.mark.asyncio
async def test_enrichment_skips_stored_rows_and_retries_only_pending(client):
    _, unit, member = await _register(client, "strava-enrich-stored@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    t = datetime.datetime(2026, 10, 1, 8, tzinfo=datetime.UTC)
    for identity in (1, 2):  # stored without a route
        await _upsert(unit, member, "strava", oh.map_strava_workout(strava_summary(identity, t)))
    streams = {1: GPS_STREAM, 2: GPS_STREAM, 3: GPS_STREAM}
    activities = [strava_summary(i, t) for i in (1, 2, 3)]
    fetched, nxt, calls = await _enrich(
        unit, member, integ_id, activities, streams, pending={"strava:2": (_epoch(t), 0)}
    )
    assert sorted(calls) == ["/api/v3/activities/2/streams", "/api/v3/activities/3/streams"]
    assert nxt == {"strava:2": (_epoch(t), 0), "strava:3": (_epoch(t), 0)}


@pytest.mark.asyncio
async def test_enrichment_budget_defers_to_pending_without_failing(client, monkeypatch):
    _, unit, member = await _register(client, "strava-enrich-budget@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    monkeypatch.setattr(oh, "_STRAVA_MAX_ROUTE_FETCHES", 1)
    t = datetime.datetime(2026, 10, 1, 8, tzinfo=datetime.UTC)
    starts = {i: _epoch(t + datetime.timedelta(hours=i)) for i in (1, 2, 3)}
    activities = [strava_summary(i, t + datetime.timedelta(hours=i)) for i in (1, 2, 3)]
    fetched, nxt, calls = await _enrich(
        unit, member, integ_id, activities, {i: GPS_STREAM for i in (1, 2, 3)}
    )
    assert calls == ["/api/v3/activities/3/streams"]  # newest first
    assert fetched.failures == []
    assert nxt == {
        "strava:1": (starts[1], 0),
        "strava:2": (starts[2], 0),
        "strava:3": (starts[3], 0),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error,spent",
    [
        ((503, {}), 1),
        # The app-wide rate limit is not the activity's fault: it stops enrichment but never
        # counts toward the activity's three failed attempts, so it can't make a route terminal.
        ((429, {"message": "Rate Limit Exceeded"}), 0),
    ],
)
async def test_enrichment_stops_at_first_transient_error_without_failing(client, error, spent):
    """A stream error must never be a cursor-holding failure: that meant a permanent
    "partial" status and a 90-day replay every 15 minutes (contract: enrichment never holds
    the cursor)."""
    _, unit, member = await _register(client, f"strava-enrich-stop-{error[0]}@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    t = datetime.datetime(2026, 10, 1, 8, tzinfo=datetime.UTC)
    starts = {i: _epoch(t + datetime.timedelta(hours=i)) for i in (1, 2, 3)}
    activities = [strava_summary(i, t + datetime.timedelta(hours=i)) for i in (1, 2, 3)]
    streams = {3: error, 2: GPS_STREAM, 1: GPS_STREAM}
    fetched, nxt, calls = await _enrich(unit, member, integ_id, activities, streams)
    assert calls == ["/api/v3/activities/3/streams"]
    assert fetched.failures == []
    assert nxt == {
        "strava:1": (starts[1], 0),
        "strava:2": (starts[2], 0),
        "strava:3": (starts[3], spent),
    }


@pytest.mark.asyncio
async def test_enrichment_rate_limit_never_makes_a_route_terminal(client):
    _, unit, member = await _register(client, "strava-enrich-rate-limit@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    t = datetime.datetime(2026, 10, 1, 8, tzinfo=datetime.UTC)
    fetched, nxt, calls = await _enrich(
        unit,
        member,
        integ_id,
        [strava_summary(1, t)],
        {1: (429, {"message": "Rate Limit Exceeded"})},
        pending={"strava:1": (_epoch(t), 2)},
    )
    assert calls == ["/api/v3/activities/1/streams"]
    assert fetched.failures == [] and nxt == {"strava:1": (_epoch(t), 2)}  # still pending


@pytest.mark.asyncio
async def test_enrichment_gives_a_route_up_after_its_last_request(client):
    _, unit, member = await _register(client, "strava-enrich-give-up@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    t = datetime.datetime(2026, 10, 1, 8, tzinfo=datetime.UTC)
    fetched, nxt, calls = await _enrich(
        unit,
        member,
        integ_id,
        [strava_summary(1, t)],
        {1: (503, {})},
        pending={"strava:1": (_epoch(t), 2)},
    )
    assert calls == ["/api/v3/activities/1/streams"]
    assert fetched.failures == [] and nxt == {}  # third failed attempt spent: terminal


@pytest.mark.asyncio
async def test_enrichment_keeps_unreached_pending_and_drops_vanished_ones(client):
    _, unit, member = await _register(client, "strava-enrich-carry@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    t = datetime.datetime(2026, 10, 1, 8, tzinfo=datetime.UTC)
    listed_since = t - datetime.timedelta(days=30)
    early = _epoch(t - datetime.timedelta(days=40))  # before the list window: not reached
    gone = _epoch(t - datetime.timedelta(days=1))  # inside it, but the list didn't return it
    pending = {"strava:50": (early, 1), "strava:51": (gone, 0)}
    _, nxt, calls = await _enrich(unit, member, integ_id, [], {}, pending, listed_since)
    assert calls == [] and nxt == {"strava:50": (early, 1)}  # strava:51 was deleted at Strava
    # A failed list confirms nothing: every entry it didn't return is kept.
    _, nxt, _ = await _enrich(
        unit, member, integ_id, [], {}, pending, listed_since, list_failed=True
    )
    assert nxt == pending


@pytest.mark.asyncio
async def test_enrichment_401_propagates(client):
    _, unit, member = await _register(client, "strava-enrich-401@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    t = datetime.datetime(2026, 10, 1, 8, tzinfo=datetime.UTC)
    with pytest.raises(oh.OAuthUnauthorized):
        await _enrich(unit, member, integ_id, [strava_summary(1, t)], {1: (401, {})})


@pytest.mark.asyncio
async def test_enrichment_flags_a_truncated_track(client, monkeypatch):
    _, unit, member = await _register(client, "strava-enrich-cap@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    monkeypatch.setattr(oh, "MAX_ROUTE_POINTS", 3)
    t = datetime.datetime(2026, 10, 1, 8, tzinfo=datetime.UTC)
    long_track = (
        200,
        {
            "latlng": {"data": [[51.5 + i * 1e-4, -0.1] for i in range(5)]},
            "time": {"data": list(range(5))},
        },
    )
    fetched, _, _ = await _enrich(unit, member, integ_id, [strava_summary(1, t)], {1: long_track})
    w = fetched.workouts[0]
    assert w.route_truncated is True and len(w.route_points) == 3


def test_pending_memory_prunes_caps_and_widens_only_to_the_next_five(monkeypatch):
    until = datetime.datetime(2026, 10, 6, tzinfo=datetime.UTC)
    old = _epoch(until - datetime.timedelta(days=91))
    recent = _epoch(until - datetime.timedelta(days=30))
    bundle = {
        "strava_route_pending": {
            "strava:1": [old, 0],
            "strava:2": [recent, 2],
            "strava:3": [recent, 3],  # every failed attempt spent
            "bad": [recent, 0],
            "strava:4": "x",
            "strava:5": [True, 0],
            "strava:6": [recent],
        }
    }
    assert oh._strava_pending(bundle, until) == {"strava:2": (recent, 2)}
    assert oh._strava_pending({"strava_route_pending": ["x"]}, until) == {}
    since = until - datetime.timedelta(days=2)
    assert oh._strava_list_since(since, until, {}) == since
    day = 86400
    seven = {f"strava:{i}": (recent - i * day, 0) for i in range(1, 8)}
    # Seven pending: the list reaches only the oldest of the five newest (strava:5).
    assert oh._strava_list_since(since, until, seven) == datetime.datetime.fromtimestamp(
        recent - 5 * day - 1, datetime.UTC
    )
    floor = until - datetime.timedelta(days=90)
    assert oh._strava_list_since(since, until, {"strava:1": (old, 0)}) == floor
    monkeypatch.setattr(oh, "_STRAVA_PENDING_CAP", 2)
    target: dict = {}
    oh._set_strava_pending(target, {"strava:1": (1, 0), "strava:2": (3, 1), "strava:3": (2, 0)})
    assert target == {"strava_route_pending": {"strava:2": [3, 1], "strava:3": [2, 0]}}
    oh._set_strava_pending(target, {})
    assert target == {}


@pytest.mark.asyncio
async def test_pending_entries_leave_once_their_row_has_a_route(client):
    _, unit, member = await _register(client, "strava-pending-confirm@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    t = datetime.datetime(2026, 10, 1, 8, tzinfo=datetime.UTC)
    routed = replace(
        oh.map_strava_workout(strava_summary(1, t)),
        route_points=[{"lat": 51.5, "lng": -0.1, "t": 0}, {"lat": 51.501, "lng": -0.1, "t": 60}],
    )
    await _upsert(unit, member, "strava", routed)
    await _upsert(unit, member, "strava", oh.map_strava_workout(strava_summary(2, t)))
    pending = {f"strava:{i}": (_epoch(t), 1) for i in (1, 2, 3)}  # 3: never stored
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        kept = await oh._drop_routed_pending(s, integ, pending)
    assert kept == {"strava:2": (_epoch(t), 1), "strava:3": (_epoch(t), 1)}


@pytest.mark.parametrize("status", [204, 200, 404], ids=["204", "empty-body", "404"])
async def test_strava_empty_stream_keeps_enrichment_enabled(client, status):
    _, unit, member = await _register(client, "strava-empty-stream@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    # Phase 5 enriches newest first; keep activity 1 as the first request.
    activities = [strava_summary(i, start - datetime.timedelta(seconds=i)) for i in (1, 2)]
    fetched, _, calls = await _enrich(
        unit, member, integ_id, activities, {1: (status, None), 2: GPS_STREAM}
    )
    assert len(fetched.workouts) == 2
    assert fetched.workouts[0].route_points is None
    assert len(fetched.workouts[1].route_points) == 2
    assert fetched.failures == []
    assert calls == ["/api/v3/activities/1/streams", "/api/v3/activities/2/streams"]


@pytest.mark.asyncio
async def test_enrichment_last_attempt_survives_rolled_back_upsert_then_drops_routed(
    client, monkeypatch
):
    from sqlalchemy import select
    from sqlalchemy.exc import SQLAlchemyError

    from app.models.exercise import WorkoutSession

    _, unit, member = await _register(client, "strava-enrich-rollback@example.com")
    start = datetime.datetime(2026, 10, 1, 8, tzinfo=datetime.UTC)
    until = datetime.datetime(2026, 10, 6, 12, tzinfo=datetime.UTC)
    since = until - datetime.timedelta(days=2)
    summary = strava_summary(1, start)
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "strava_route_pending": {"strava:1": [_epoch(start), 2]}},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    await _upsert(unit, member, "strava", oh.map_strava_workout(summary))
    calls, list_bounds = [], []
    principal = Principal.worker("test")

    def handler(request):
        if request.url.path.endswith("/streams"):
            calls.append(request.url.path)
            return httpx.Response(GPS_STREAM[0], json=GPS_STREAM[1])
        assert request.url.path == "/api/v3/athlete/activities"
        after, before = (int(request.url.params[key]) for key in ("after", "before"))
        list_bounds.append(after)
        return httpx.Response(200, json=[summary] if after < _epoch(start) < before else [])

    async def sync_round():
        # sync_oauth_integration uses these helpers. Exercise their real
        # fetch/bundle/persist boundary here without changing that orchestration early.
        async with (
            _appdb.SessionLocal() as session,
            httpx.AsyncClient(transport=httpx.MockTransport(handler)) as network,
        ):
            integration = await session.get(Integration, integ_id)
            bundle = await oh._load_bundle(session, integration, principal)
            pending = await oh._drop_routed_pending(
                session, integration, oh._strava_pending(bundle, until)
            )
            listed_since = oh._strava_list_since(since, until, pending)
            fetched = await oh._fetch_strava(network, "AT", listed_since, until)
            pending = await oh._enrich_strava_routes(
                session, integration, network, "AT", fetched, pending, listed_since
            )
            oh._set_strava_pending(bundle, pending)
            await oh.store_bundle(session, integration, bundle, principal)
            _, counts = await oh._persist_pulled_activities(
                session,
                integration=integration,
                principal=principal,
                result=fetched,
                since=since,
            )
            await session.commit()
        # Read through a new session to prove pending memory survived the DB round-trip.
        async with _appdb.SessionLocal() as session:
            integration = await session.get(Integration, integ_id)
            bundle = await oh._load_bundle(session, integration, principal)
        return fetched, counts, bundle

    real_upsert = oh.upsert_pulled_workout

    async def rolled_back_upsert(*args, **kwargs):
        outcome = await real_upsert(*args, **kwargs)
        assert outcome == "updated"
        await args[0].flush()
        raise SQLAlchemyError("force rollback after attaching the route")

    with monkeypatch.context() as patch:
        patch.setattr(oh, "upsert_pulled_workout", rolled_back_upsert)
        fetched, counts, bundle = await sync_round()
    assert fetched.workouts[0].route_points is not None
    assert fetched.failures == ["workouts:persist"] and counts.updated == 0
    assert bundle["strava_route_pending"] == {"strava:1": [_epoch(start), 2]}

    async with _appdb.SessionLocal() as session:
        stored = await session.scalar(
            select(WorkoutSession).where(WorkoutSession.member_id == uuid.UUID(member))
        )
        assert stored.has_route is False

    fetched, counts, bundle = await sync_round()
    assert fetched.failures == [] and counts.updated == 1
    assert bundle["strava_route_pending"] == {"strava:1": [_epoch(start), 2]}
    async with _appdb.SessionLocal() as session:
        stored = await session.scalar(
            select(WorkoutSession).where(WorkoutSession.member_id == uuid.UUID(member))
        )
        assert stored.has_route is True

    fetched, counts, bundle = await sync_round()
    assert fetched.failures == [] and counts.updated == 0
    assert "strava_route_pending" not in bundle
    assert calls == ["/api/v3/activities/1/streams", "/api/v3/activities/1/streams"]
    assert list_bounds == [_epoch(start) - 1, _epoch(start) - 1, _epoch(since)]


def _strava_network(monkeypatch, handler):
    """Route the sync's own httpx.AsyncClient through a MockTransport."""
    real = httpx.AsyncClient
    monkeypatch.setattr(
        oh.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )


def _strava_api(activities, streams, calls, lists=None, *, stream_token=None):
    def handler(request):
        if request.url.path == "/api/v3/athlete/activities":
            after, before = int(request.url.params["after"]), int(request.url.params["before"])
            if lists is not None:
                lists.append(after)
            page = int(request.url.params["page"])
            inside = [a for a in activities if after < _utc(a["start_date"]).timestamp() < before]
            return httpx.Response(200, json=inside[(page - 1) * 100 : page * 100])
        calls.append(request.url.path)
        if stream_token and request.headers["Authorization"] != f"Bearer {stream_token}":
            return httpx.Response(401, json={"message": "Authorization Error"})
        status, body = streams[int(request.url.path.split("/")[-2])]
        return httpx.Response(status, json=body)

    return handler


async def _sync(integ_id, now, monkeypatch):
    async def fresh(client, provider, bundle):
        return bundle

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "_now", lambda: now)
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        changed = await oh.sync_oauth_integration(s, integ, Principal.worker("test"))
        await s.commit()
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        bundle = await oh._load_bundle(s, integ, Principal.worker("test"))
        return changed, integ, bundle


@pytest.mark.asyncio
async def test_strava_sync_creates_workout_sessions_and_dedups(client, monkeypatch):
    token, unit, member = await _register(client, "strava@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "refresh_token": "RT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    started = datetime.datetime(2026, 7, 20, 6, 30, tzinfo=datetime.UTC)
    points = [
        {"lat": 51.44 + i * 1e-4, "lng": -0.27, "t": started.timestamp() + i * 10, "ele": 30.0}
        for i in range(5)
    ]
    w = replace(
        pulled_strava(
            42,
            sport_type="Run",
            name="Morning Run",
            start_date=started.isoformat(),
            utc_offset=0,
            elapsed_time=2400,
            moving_time=2400,
        ),
        route_points=points,
    )

    async def fetch(client, provider, token, since, until, *, scopes=None):
        assert provider == "strava" and since <= w.start < until
        return oh.FetchResult(samples=[], failures=[], workouts=[w])

    async def enrich(session, integration, client, token, result, pending, listed_since, **kwargs):
        assert [x.external_id for x in result.workouts] == ["strava:42"]
        return {}

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    monkeypatch.setattr(oh, "_enrich_strava_routes", enrich)
    now = started + datetime.timedelta(days=1)
    # create → identical replay writes nothing → a vendor edit updates the same row
    for expected, edit in ((1, False), (0, False), (1, True)):
        if edit:
            w = replace(
                w,
                title="Edited Run",
                start=started + datetime.timedelta(minutes=10),
                end=w.end + datetime.timedelta(minutes=10),
                route_points=None,
            )
        changed, integ, _ = await _sync(integ_id, now, monkeypatch)
        assert changed == expected
        assert integ.reading_count == 1 and integ.status == "active"
    sessions = (
        await client.get(
            f"/families/{unit}/workout-sessions",
            params={"member_id": member, "start": "2026-07-01"},
            headers=_auth(token),
        )
    ).json()
    assert len(sessions) == 1
    row = sessions[0]
    assert row["source"] == "strava" and row["source_app"] == "Strava"
    assert row["external_id"] == "strava:42" and row["title"] == "Edited Run"
    assert row["activity_type"] == "running" and row["performed_on"] == "2026-07-20"
    assert row["has_route"] is True  # a route-less replay keeps the stored track
    assert _utc(row["started_at"]) == w.start  # naive on SQLite, aware on Postgres
    route = await client.get(
        f"/families/{unit}/workout-sessions/{row['id']}/route", headers=_auth(token)
    )
    assert route.status_code == 200 and len(route.json()["points"]) == 5


@pytest.mark.asyncio
async def test_indoor_activity_never_holds_the_sync_or_costs_a_later_request(client, monkeypatch):
    """Regression: indoor/manual/GPS-less activities used to be stream failures — a permanent
    'partial' status, a frozen cursor and requests burnt every 15 minutes."""
    token, unit, member = await _register(client, "strava-indoor@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": 9999999999},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    now = datetime.datetime(2026, 10, 6, 12, tzinfo=datetime.UTC)
    day = now - datetime.timedelta(days=1)
    activities = [
        strava_summary(1, day),
        strava_summary(2, day, polyline="", trainer=True),
        strava_summary(3, day, manual=True),
        strava_summary(4, day),
        strava_summary(5, day),
    ]
    streams = {
        1: GPS_STREAM,
        2: GPS_STREAM,
        3: GPS_STREAM,
        4: NO_LATLNG,
        5: (404, {"message": "Record Not Found"}),
    }
    calls: list[str] = []
    _strava_network(monkeypatch, _strava_api(activities, streams, calls))
    _, integ, _ = await _sync(integ_id, now, monkeypatch)
    assert sorted(calls) == [f"/api/v3/activities/{i}/streams" for i in (1, 4, 5)]
    assert integ.status == "active" and integ.last_error is None
    assert _utc(integ.last_synced_at) == now
    calls.clear()
    _, integ, _ = await _sync(integ_id, now + datetime.timedelta(minutes=15), monkeypatch)
    assert calls == []  # nothing is re-requested on the next sync
    assert integ.status == "active"
    rows = (await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))).json()
    assert {r["external_id"]: r["has_route"] for r in rows} == {
        f"strava:{i}": i == 1 for i in range(1, 6)
    }


@pytest.mark.asyncio
async def test_budget_overflow_is_pending_not_partial_and_reached_later(client, monkeypatch):
    token, unit, member = await _register(client, "strava-pending@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": 9999999999},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    monkeypatch.setattr(oh, "_STRAVA_MAX_ROUTE_FETCHES", 1)
    now = datetime.datetime(2026, 10, 6, 12, tzinfo=datetime.UTC)
    starts = {i: now - datetime.timedelta(days=11 - i) for i in (1, 2, 3)}  # 10, 9, 8 days ago
    s = {i: int(start.timestamp()) for i, start in starts.items()}
    activities = [strava_summary(i, starts[i]) for i in (1, 2, 3)]
    calls: list[str] = []
    lists: list[int] = []
    _strava_network(
        monkeypatch, _strava_api(activities, {i: GPS_STREAM for i in (1, 2, 3)}, calls, lists)
    )
    _, integ, bundle = await _sync(integ_id, now, monkeypatch)
    assert calls == ["/api/v3/activities/3/streams"]
    assert integ.status == "active" and _utc(integ.last_synced_at) == now
    # 1 and 2 were deferred by the budget; 3's route waits for its stored row to confirm it.
    assert bundle["strava_route_pending"] == {
        "strava:1": [s[1], 0],
        "strava:2": [s[2], 0],
        "strava:3": [s[3], 0],
    }
    # Five days later the normal window (cursor - 2 days) no longer reaches them.
    later = now + datetime.timedelta(days=5)
    calls.clear()
    lists.clear()
    _, integ, bundle = await _sync(integ_id, later, monkeypatch)
    assert lists == [s[2] - 1]  # budget one reaches only the newest pending (3 was dropped)
    assert calls == ["/api/v3/activities/2/streams"]
    assert bundle["strava_route_pending"] == {"strava:1": [s[1], 0], "strava:2": [s[2], 0]}
    calls.clear()
    _, integ, bundle = await _sync(integ_id, later + datetime.timedelta(minutes=15), monkeypatch)
    assert calls == ["/api/v3/activities/1/streams"]
    assert bundle["strava_route_pending"] == {"strava:1": [s[1], 0]}
    calls.clear()
    _, integ, bundle = await _sync(integ_id, later + datetime.timedelta(minutes=30), monkeypatch)
    assert calls == [] and "strava_route_pending" not in bundle
    rows = (await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))).json()
    assert all(r["has_route"] for r in rows) and len(rows) == 3


@pytest.mark.asyncio
async def test_widened_window_reaches_only_the_next_five_pending_and_replays_no_stored_row(
    client, monkeypatch
):
    """Regression: a pending route used to widen the list to the OLDEST pending activity and
    re-upsert every stored session in between, on every sync while anything was pending."""
    token, unit, member = await _register(client, "strava-widen@example.com")
    now = datetime.datetime(2026, 10, 6, 12, tzinfo=datetime.UTC)
    starts = {i: now - datetime.timedelta(days=60 - i) for i in range(1, 8)}  # 59..53 days ago
    starts |= {100 + i: now - datetime.timedelta(days=50 - i) for i in range(10)}  # 50..41
    s = {i: int(start.timestamp()) for i, start in starts.items()}
    activities = [
        strava_summary(i, start, polyline="enc" if i < 100 else "") for i, start in starts.items()
    ]
    for a in activities:  # all stored already, route-less
        await _upsert(unit, member, "strava", oh.map_strava_workout(a))
    integ_id = await _make_integration(
        unit,
        member,
        {
            "access_token": "AT",
            "expires_at": 9999999999,
            "strava_route_pending": {f"strava:{i}": [s[i], 0] for i in range(1, 8)},
        },
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    async with _appdb.SessionLocal() as session:  # the cursor is an hour old
        integ = await session.get(Integration, integ_id)
        integ.last_synced_at = now - datetime.timedelta(hours=1)
        await session.commit()
    upserted: list[str] = []
    real_upsert = oh.upsert_pulled_workout

    async def counting_upsert(*args, **kwargs):
        upserted.append(kwargs["workout"].external_id)
        return await real_upsert(*args, **kwargs)

    monkeypatch.setattr(oh, "upsert_pulled_workout", counting_upsert)
    calls: list[str] = []
    lists: list[int] = []
    streams = {i: GPS_STREAM for i in range(1, 8)}
    _strava_network(monkeypatch, _strava_api(activities, streams, calls, lists))
    _, integ, bundle = await _sync(integ_id, now, monkeypatch)
    # Reached only the oldest of the five newest pending (strava:3), not strava:1.
    assert lists == [s[3] - 1]
    assert sorted(calls) == sorted(f"/api/v3/activities/{i}/streams" for i in range(3, 8))
    # Phase 4's Tier-0 pre-skip replays only the rows that gained a route: none of the ten
    # stored sessions the widened list re-read is upserted again.
    assert sorted(upserted) == [f"strava:{i}" for i in range(3, 8)]
    assert integ.status == "active" and _utc(integ.last_synced_at) == now
    # Unreached entries keep their place; fetched ones wait for their rows to confirm them.
    assert bundle["strava_route_pending"] == {f"strava:{i}": [s[i], 0] for i in range(1, 8)}
    calls.clear()
    lists.clear()
    upserted.clear()
    _, integ, bundle = await _sync(integ_id, now + datetime.timedelta(minutes=15), monkeypatch)
    assert lists == [s[1] - 1]
    assert sorted(calls) == ["/api/v3/activities/1/streams", "/api/v3/activities/2/streams"]
    assert sorted(upserted) == ["strava:1", "strava:2"]


@pytest.mark.asyncio
async def test_transient_stream_failure_never_holds_the_cursor_and_retries_from_pending(
    client, monkeypatch
):
    """A transient stream error leaves the sync complete and the route pending (contract:
    route enrichment never holds the cursor; the pending memory retries it)."""
    token, unit, member = await _register(client, "strava-transient@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": 9999999999},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    now = datetime.datetime(2026, 10, 6, 12, tzinfo=datetime.UTC)
    starts = {i: now - datetime.timedelta(hours=10 - i) for i in (1, 2)}
    activities = [strava_summary(i, starts[i]) for i in (1, 2)]
    streams = {1: GPS_STREAM, 2: (503, {})}
    calls: list[str] = []
    _strava_network(monkeypatch, _strava_api(activities, streams, calls))
    _, integ, bundle = await _sync(integ_id, now, monkeypatch)
    assert calls == ["/api/v3/activities/2/streams"]  # stopped after the first error
    assert integ.status == "active" and integ.last_error is None
    assert _utc(integ.last_synced_at) == now  # cursor advanced
    assert bundle["strava_route_pending"] == {
        "strava:1": [int(starts[1].timestamp()), 0],
        "strava:2": [int(starts[2].timestamp()), 1],
    }
    streams[2] = GPS_STREAM
    calls.clear()
    _, integ, _ = await _sync(integ_id, now + datetime.timedelta(minutes=15), monkeypatch)
    assert sorted(calls) == ["/api/v3/activities/1/streams", "/api/v3/activities/2/streams"]
    assert integ.status == "active"
    rows = (await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))).json()
    assert all(r["has_route"] for r in rows) and len(rows) == 2


@pytest.mark.asyncio
async def test_a_route_that_keeps_failing_turns_terminal_after_three_requests(client, monkeypatch):
    token, unit, member = await _register(client, "strava-give-up@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": 9999999999},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    now = datetime.datetime(2026, 10, 6, 12, tzinfo=datetime.UTC)
    activities = [strava_summary(1, now - datetime.timedelta(days=5))]
    calls: list[str] = []
    _strava_network(monkeypatch, _strava_api(activities, {1: (503, {})}, calls))
    for n in range(4):
        when = now + datetime.timedelta(minutes=15 * n)
        _, integ, bundle = await _sync(integ_id, when, monkeypatch)
        assert integ.status == "active"  # enrichment never holds the cursor
    assert calls == ["/api/v3/activities/1/streams"] * 3
    assert "strava_route_pending" not in bundle
    rows = (await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))).json()
    assert len(rows) == 1 and rows[0]["has_route"] is False


@pytest.mark.asyncio
async def test_stream_401_refreshes_once_and_pending_survives_refresh(client, monkeypatch):
    _, unit, member = await _register(client, "strava-401@example.com")
    now = datetime.datetime(2026, 10, 6, 12, tzinfo=datetime.UTC)
    old = int((now - datetime.timedelta(days=20)).timestamp())
    integ_id = await _make_integration(
        unit,
        member,
        {
            "access_token": "AT",
            "refresh_token": "RT",
            "expires_at": 9999999999,
            "strava_route_pending": {"strava:9": [old, 0]},
        },
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    monkeypatch.setattr(oh, "_STRAVA_MAX_ROUTE_FETCHES", 1)
    activities = [
        strava_summary(1, now - datetime.timedelta(hours=2)),
        strava_summary(9, datetime.datetime.fromtimestamp(old, datetime.UTC)),
    ]
    refreshes = []

    async def refresh(client, provider, refresh_token, x_user_id=None):
        refreshes.append(refresh_token)
        return {"access_token": "AT2", "refresh_token": "RT2", "expires_at": 9999999999}

    monkeypatch.setattr(oh, "refresh_tokens", refresh)
    calls: list[str] = []
    _strava_network(
        monkeypatch,
        _strava_api(activities, {1: GPS_STREAM, 9: GPS_STREAM}, calls, stream_token="AT2"),
    )
    _, integ, bundle = await _sync(integ_id, now, monkeypatch)
    assert refreshes == ["RT"] and integ.status == "active"
    assert bundle["refresh_token"] == "RT2"
    # Budget 1: strava:1 got the request; neither its success nor the refused 401 counts
    # toward the failed-attempt cap. The refreshed bundle kept strava:9 pending.
    assert bundle["strava_route_pending"] == {
        "strava:9": [old, 0],
        "strava:1": [int((now - datetime.timedelta(hours=2)).timestamp()), 0],
    }


@pytest.mark.asyncio
async def test_legacy_identityless_row_is_adopted_not_duplicated(client, monkeypatch):
    from app.services.exercise import create_workout_session

    token, unit, member = await _register(client, "strava-legacy@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": 9999999999},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    now = datetime.datetime(2026, 10, 6, 12, tzinfo=datetime.UTC)
    start = now - datetime.timedelta(hours=5)
    edited = now - datetime.timedelta(hours=3)
    # What the pre-phase-5 importer wrote (ended_at = start + elapsed). The second row's end
    # was edited by the patient, so it no longer proves it is the same activity.
    for at, ended, title in (
        (start, start + datetime.timedelta(hours=1), "Old title"),
        (edited, edited + datetime.timedelta(minutes=65), "Edited end"),
    ):
        async with _appdb.SessionLocal() as s:
            await create_workout_session(
                s,
                family_id=uuid.UUID(unit),
                data={
                    "member_id": uuid.UUID(member),
                    "performed_on": at.date(),
                    "activity_type": "cycling",
                    "status": "completed",
                    "started_at": at,
                    "ended_at": ended,
                    "source": "strava",
                    "title": title,
                    "notes": "my knee hurt",
                    "exercises": [],
                },
                principal=Principal.worker("test"),
            )
            await s.commit()
    calls: list[str] = []
    listed = [strava_summary(1, start, polyline=""), strava_summary(2, edited, polyline="")]
    _strava_network(monkeypatch, _strava_api(listed, {}, calls))
    await _sync(integ_id, now, monkeypatch)
    rows = (await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))).json()
    by_title = {r["title"]: r for r in rows}
    assert sorted(by_title) == ["Edited end", "Ride 1", "Ride 2"]
    adopted = by_title["Ride 1"]
    assert adopted["external_id"] == "strava:1" and adopted["source_app"] == "Strava"
    assert adopted["notes"] == "my knee hurt"
    # Same start second, different end: not adopted. The accepted duplicate is tracked as an issue.
    assert by_title["Edited end"]["external_id"] is None
    assert by_title["Ride 2"]["external_id"] == "strava:2"


@pytest.mark.asyncio
@pytest.mark.parametrize("edited_column", ["started_at", "ended_at"])
async def test_legacy_span_edited_during_enrichment_is_not_adopted(
    client, monkeypatch, edited_column
):
    """A patient edit after matching must survive adoption and the subsequent upsert."""
    from app.services.exercise import create_workout_session

    token, unit, member = await _register(client, "strava-legacy-edit@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": 9999999999},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    now = datetime.datetime(2026, 10, 6, 12, tzinfo=datetime.UTC)
    start = now - datetime.timedelta(hours=5)
    end = start + datetime.timedelta(hours=1)
    data = {
        "member_id": uuid.UUID(member),
        "performed_on": start.date(),
        "activity_type": "cycling",
        "status": "completed",
        "started_at": start,
        "ended_at": end,
        "source": "strava",
        "title": "Legacy ride",
        "notes": "keep this note",
        "exercises": [],
    }
    async with _appdb.SessionLocal() as session:
        row = await create_workout_session(
            session, family_id=uuid.UUID(unit), data=data, principal=Principal.worker("test")
        )
        row_id = row["id"]
        await session.commit()
    _strava_network(monkeypatch, _strava_api([strava_summary(1, start, polyline="")], {}, []))
    real_enrich = oh._enrich_strava_routes
    edited = (start if edited_column == "started_at" else end) + datetime.timedelta(minutes=5)

    async def enrich(
        session, integration, http_client, access_token, result, pending, listed_since, **kwargs
    ):
        response = await client.put(
            f"/families/{unit}/workout-sessions/{row_id}",
            json={
                **data,
                "member_id": member,
                "performed_on": start.date().isoformat(),
                "started_at": start.isoformat(),
                "ended_at": end.isoformat(),
                edited_column: edited.isoformat(),
            },
            headers=_auth(token),
        )
        assert response.status_code == 200, response.text
        return await real_enrich(
            session, integration, http_client, access_token, result, pending, listed_since, **kwargs
        )

    monkeypatch.setattr(oh, "_enrich_strava_routes", enrich)
    changed, integration, _ = await _sync(integ_id, now, monkeypatch)
    rows = (await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))).json()
    legacy = next(r for r in rows if r["id"] == str(row_id))
    assert legacy["external_id"] is None
    assert _utc(legacy[edited_column]) == edited
    assert legacy["title"] == "Legacy ride" and legacy["notes"] == "keep this note"
    assert len(rows) == 2  # the pulled activity follows the brief's unmatched import path
    imported = next(r for r in rows if r["id"] != str(row_id))
    assert imported["external_id"] == "strava:1"
    assert _utc(imported["started_at"]) == start and _utc(imported["ended_at"]) == end
    assert changed == 1 and integration.reading_count == 1
    assert integration.status == "active" and integration.last_error is None
    assert _utc(integration.last_synced_at) == now


@pytest.mark.asyncio
async def test_strava_persistence_crash_restores_integration_state(client, monkeypatch):
    """Phase 1's except path refreshes the integration: a half-applied persistence step must
    not leak counters or a cursor into the committed row."""
    _, unit, member = await _register(client, "strava-crash@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": 9999999999},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    before = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with _appdb.SessionLocal() as s:
        integ = await s.get(Integration, integ_id)
        integ.last_synced_at = before
        await s.commit()

    async def fetch(client, provider, token, since, until, *, scopes=None):
        return oh.FetchResult(samples=[], failures=[], workouts=[pulled_strava(1)])

    async def enrich(session, integration, client, token, result, pending, listed_since, **kwargs):
        return {}

    async def boom(session, **kwargs):  # whatever keywords phase 4's signature takes
        kwargs["integration"].reading_count += 5
        raise RuntimeError("persist crash")

    monkeypatch.setattr(oh, "fetch_readings", fetch)
    monkeypatch.setattr(oh, "_enrich_strava_routes", enrich)
    monkeypatch.setattr(oh, "_persist_pulled_activities", boom)
    changed, integ, _ = await _sync(
        integ_id, datetime.datetime(2026, 10, 6, tzinfo=datetime.UTC), monkeypatch
    )
    assert changed == 0 and integ.reading_count == 0
    assert integ.status == "error" and integ.last_error == "unexpected error during sync"
    assert _utc(integ.last_synced_at) == before


@pytest.mark.asyncio
async def test_strava_sync_records_its_workout_resources(client, monkeypatch):
    """The Strava branch hands its changed workouts to the post-commit publisher through
    phase 4's record_sync_resources; a replay invalidates only `integrations`."""
    _, unit, member = await _register(client, "strava-resources@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "expires_at": 9999999999},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    now = datetime.datetime(2026, 10, 6, 12, tzinfo=datetime.UTC)
    activities = [strava_summary(1, now - datetime.timedelta(hours=3), polyline="")]
    _strava_network(monkeypatch, _strava_api(activities, {}, []))

    async def fresh(client, provider, bundle):
        return bundle

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "_now", lambda: now)
    for expected in (("workouts", "integrations"), ("integrations",)):
        async with _appdb.SessionLocal() as s:
            integ = await s.get(Integration, integ_id)
            changed = await oh.sync_oauth_integration(s, integ, Principal.worker("test"))
            assert oh.sync_resources(integ, changed) == expected
            await s.commit()


async def test_strava_stream_error_degrades_to_route_less_and_stops_enrichment(client):
    """Keep phase 1's first-error stop and route-less, cursor-safe stream behavior."""
    _, unit, member = await _register(client, "strava-stream-error@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    fetched, _, calls = await _enrich(
        unit,
        member,
        integ_id,
        [strava_summary(i, start) for i in (1, 2)],
        {1: (500, {}), 2: GPS_STREAM},
    )
    assert [w.route_points for w in fetched.workouts] == [None, None]
    assert fetched.failures == []
    assert calls == ["/api/v3/activities/1/streams"]


async def test_strava_stream_401_still_propagates(client):
    _, unit, member = await _register(client, "strava-stream-unauthorized@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT"},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    with pytest.raises(oh.OAuthUnauthorized):
        await _enrich(unit, member, integ_id, [strava_summary(1, start)], {1: (401, {})})


async def test_strava_adoption_db_failure_holds_cursor_and_retry_adopts(client, monkeypatch):
    """A real NOT NULL failure during adoption must roll back only its savepoint."""
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.models.exercise import WorkoutSession
    from app.services.exercise import create_workout_session

    token, unit, member = await _register(client, "strava-adoption-failure@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "refresh_token": "RT", "expires_at": 0},
        "strava",
        connected_by_user_id=await _creator_user_id(unit),
    )
    now = datetime.datetime(2026, 10, 6, 12, tzinfo=datetime.UTC)
    before = now - datetime.timedelta(days=1)
    start = now - datetime.timedelta(hours=5)
    async with _appdb.SessionLocal() as session:
        integration = await session.get(Integration, integ_id)
        integration.last_synced_at = before
        row = await create_workout_session(
            session,
            family_id=uuid.UUID(unit),
            data={
                "member_id": uuid.UUID(member),
                "performed_on": start.date(),
                "activity_type": "cycling",
                "status": "completed",
                "started_at": start,
                "ended_at": start + datetime.timedelta(hours=1),
                "source": "strava",
                "title": "Legacy ride",
                "notes": "keep this note",
                "exercises": [],
            },
            principal=Principal.worker("test"),
        )
        row_id = row["id"]
        await session.commit()
    calls = []
    activities = [strava_summary(1, start), strava_summary(2, start + datetime.timedelta(hours=1))]
    _strava_network(
        monkeypatch, _strava_api(activities, {2: GPS_STREAM}, calls, stream_token="AT2")
    )

    async def refresh(client, provider, refresh_token, x_user_id=None):
        assert refresh_token == "RT"
        return {"access_token": "AT2", "refresh_token": "RT2", "expires_at": 9999999999}

    monkeypatch.setattr(oh, "refresh_tokens", refresh)
    corrupted = []

    def fail_adoption_update(orm_execute_state):
        if (
            orm_execute_state.is_update
            and orm_execute_state.bind_mapper is not None
            and orm_execute_state.bind_mapper.class_ is WorkoutSession
        ):
            # Force an actual IntegrityError on the explicit adoption UPDATE.
            orm_execute_state.statement = orm_execute_state.statement.values(member_id=None)
            corrupted.append(row_id)

    event.listen(Session, "do_orm_execute", fail_adoption_update)
    try:
        # _sync freezes ensure_fresh; the stream's 401 triggers a real forced token refresh.
        changed, integration, bundle = await _sync(integ_id, now, monkeypatch)
    finally:
        event.remove(Session, "do_orm_execute", fail_adoption_update)
    assert corrupted == [row_id]
    assert changed == 1 and integration.reading_count == 1
    assert integration.status == "error" and integration.last_error == "partial: workouts:persist"
    assert _utc(integration.last_synced_at) == before
    assert bundle["refresh_token"] == "RT2"
    assert bundle["strava_route_pending"] == {
        "strava:2": [int((start + datetime.timedelta(hours=1)).timestamp()), 0]
    }
    rows = (await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))).json()
    assert len(rows) == 2
    legacy = next(r for r in rows if r["id"] == str(row_id))
    assert legacy["external_id"] is None and legacy["notes"] == "keep this note"
    calls.clear()
    changed, integration, bundle = await _sync(
        integ_id, now + datetime.timedelta(minutes=15), monkeypatch
    )
    assert changed == 1 and integration.reading_count == 1
    assert integration.status == "active" and integration.last_error is None
    assert _utc(integration.last_synced_at) == now + datetime.timedelta(minutes=15)
    assert calls == [] and "strava_route_pending" not in bundle
    rows = (await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))).json()
    assert len(rows) == 2
    adopted = next(r for r in rows if r["id"] == str(row_id))
    assert adopted["external_id"] == "strava:1" and adopted["source_app"] == "Strava"
    assert adopted["notes"] == "keep this note"


class _LockAcrossIo:
    """Tracks which sessions hold the family crypto lock (taken, and not yet ended by a commit
    or rollback) and records every stand-in vendor call made while one still does. SQLite runs
    the lock as a no-op, so this proves the ORDER; the PostgreSQL twin proves the schedule
    (tests/test_pg_sleep_semantics_repair.py)."""

    def __init__(self, monkeypatch, *modules):
        from sqlalchemy.ext.asyncio import AsyncSession

        self.held: set[int] = set()
        self.events: list[str] = []
        self.violations: list[str] = []
        tracker = self
        for module in modules:
            real_lock = module.acquire_family_crypto_lock

            async def lock(session, family_id, *, blocking=False, _real=real_lock):
                tracker.held.add(id(session.sync_session))
                tracker.events.append("lock")
                return await _real(session, family_id, blocking=blocking)

            monkeypatch.setattr(module, "acquire_family_crypto_lock", lock)
        for name in ("commit", "rollback"):
            real_end = getattr(AsyncSession, name)

            async def end(session, _real=real_end, _name=name):
                await _real(session)
                tracker.held.discard(id(session.sync_session))
                tracker.events.append(_name)

            monkeypatch.setattr(AsyncSession, name, end)

    def io(self, name: str) -> None:
        self.events.append(name)
        if self.held:
            self.violations.append(name)

    def vendor_calls(self) -> list[str]:
        return [e for e in self.events if e not in ("lock", "commit", "rollback")]


@pytest.mark.parametrize("path", ["refresh", "polar_registration", "retry_after_401"])
async def test_sync_never_calls_a_vendor_while_holding_the_family_lock(client, monkeypatch, path):
    """Refreshed tokens and the Polar registration commit in their own short
    transaction, so the lock every sleep read waits on is never held across vendor I/O; the
    post-pull writes still take it first."""
    provider = "polar" if path == "polar_registration" else "oura"
    _, unit, member = await _register(client, f"lock-io-{path}@example.com")
    integ_id = await _make_integration(
        unit,
        member,
        {"access_token": "AT", "refresh_token": "RT", "x_user_id": 42},
        provider,
        connected_by_user_id=await _creator_user_id(unit),
    )
    tracker = _LockAcrossIo(monkeypatch, oh)

    async def fresh(_client, _provider, bundle):
        tracker.io("ensure_fresh")
        if path == "refresh":
            return {**bundle, "access_token": "AT2", "refresh_token": "RT2"}
        return bundle

    async def refresh(_client, _provider, _refresh_token, _user_id=None):
        tracker.io("refresh_tokens")
        return {"access_token": "AT2", "refresh_token": "RT2", "x_user_id": 42}

    async def register(_client, _token, _member_id, *, expected_provider_user_id):
        tracker.io("register_polar_user")
        return "registered"

    async def fetch(_client, _provider, token, _since, _until, *, scopes=None):
        tracker.io(f"fetch:{token}")
        if path == "retry_after_401" and token == "AT":
            raise oh.OAuthUnauthorized("401")
        return oh.FetchResult([], [])

    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "refresh_tokens", refresh)
    monkeypatch.setattr(oh, "register_polar_user", register)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    async with _appdb.SessionLocal() as s:
        integration = await s.get(Integration, integ_id)
        await oh.sync_oauth_integration(s, integration, Principal.worker("test"))
        assert integration.status == "active", integration.last_error
        await s.commit()
    assert tracker.violations == [], tracker.events
    assert (
        tracker.vendor_calls()
        == {
            "refresh": ["ensure_fresh", "fetch:AT2"],
            "polar_registration": ["ensure_fresh", "register_polar_user", "fetch:AT"],
            "retry_after_401": ["ensure_fresh", "fetch:AT", "refresh_tokens", "fetch:AT2"],
        }[path]
    )
    last_call = max(i for i, e in enumerate(tracker.events) if e.startswith("fetch:"))
    assert "lock" in tracker.events[last_call:], tracker.events  # post-pull writes still lock
    async with _appdb.SessionLocal() as s:
        integration = await s.get(Integration, integ_id)
        bundle = await oh._load_bundle(s, integration, Principal.worker("test"))
    if path == "polar_registration":
        assert bundle["polar_registered_user_id"] == 42
        assert integration.registration_confirmed_at is not None
    else:
        assert bundle["access_token"] == "AT2" and bundle["refresh_token"] == "RT2"


async def test_oauth_complete_releases_its_family_lock_before_the_inline_pull(client, monkeypatch):
    """The reconnect takes the family lock to seal the new grant; its inline sync commits that
    grant before the first vendor round trip instead of holding the lock across the pull."""
    from unittest.mock import AsyncMock

    from app.api import integrations as api

    token, unit, member = await _register(client, "lock-io-complete@example.com")
    monkeypatch.setattr(oh, "is_enabled", lambda key: key == "oura")
    monkeypatch.setattr(api, "integration_enabled_for", AsyncMock(return_value=True))
    tracker = _LockAcrossIo(monkeypatch, oh, api)

    async def exchange(_client, _provider, _code, *, native=False):
        tracker.io("exchange_code")
        return {"access_token": "grant"}

    async def fresh(_client, _provider, bundle):
        tracker.io("ensure_fresh")
        return bundle

    async def fetch(_client, _provider, token, _since, _until, *, scopes=None):
        tracker.io(f"fetch:{token}")
        return oh.FetchResult([], [])

    monkeypatch.setattr(oh, "exchange_code", exchange)
    monkeypatch.setattr(oh, "ensure_fresh", fresh)
    monkeypatch.setattr(oh, "fetch_readings", fetch)
    state = oh.sign_state("oura", uuid.UUID(unit), uuid.UUID(member))
    response = await client.post(
        f"/families/{unit}/integrations/oauth/oura/complete",
        headers=_auth(token),
        json={"code": "code", "state": state, "member_id": member},
    )
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "active"
    assert tracker.violations == [], tracker.events
    assert tracker.vendor_calls() == ["exchange_code", "ensure_fresh", "fetch:grant"]
