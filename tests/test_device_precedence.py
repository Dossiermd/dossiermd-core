from __future__ import annotations

import datetime
import json
import re
import uuid
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete, update

import app.db as db
from app.models.integration import Integration
from app.services.integration_registry import INTEGRATIONS, get_integration
from tests.connector_policy_support import configured_connectors  # noqa: F401
from tests.test_oauth_sync import _creator_user_id
from tests.test_sleep import _auth, _ctx

ROOT = Path(__file__).resolve().parent.parent
LABELS = {
    "withings": "Withings",
    "dexcom": "Dexcom",
    "oura": "Oura",
    "fitbit": "Fitbit",
    "strava": "Strava",
    "polar": "Polar",
}


@pytest.fixture(autouse=True)
def _providers_enabled(monkeypatch):
    """Tests hold no vendor credentials, and a provider the operator hasn't enabled covers
    nothing. test_a_disabled_provider_covers_nothing switches it back off."""
    from app.services import device_precedence as dp
    from app.services import oauth_health as oh

    monkeypatch.setattr(dp, "provider_enabled", lambda provider: True)
    monkeypatch.setattr(dp, "_now", now)
    monkeypatch.setattr(oh, "_now", now)


def now() -> datetime.datetime:
    return datetime.datetime(2026, 10, 9, 12, tzinfo=datetime.UTC)


def ago(days: float) -> datetime.datetime:
    return now() - datetime.timedelta(days=days)


def iso(at: datetime.datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


async def connect(
    unit: str,
    member: str,
    provider: str,
    status: str = "active",
    *,
    connected_at: datetime.datetime | None = None,
    synced_days_ago: float | None = 0.01,
    unavailable: str | None = None,
) -> uuid.UUID:
    """An Integration row as a completed pull leaves it: synced minutes ago, nothing
    unavailable. Tests override what they are about;
    synced_days_ago=None means the connection has never completed a pull."""
    connected = connected_at or ago(3)
    async with db.SessionLocal() as session:
        row = Integration(
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            provider=provider,
            status=status,
            last_error="HTTP 503: provider unavailable" if status == "error" else None,
            credentials_ciphertext=b"unused",
            created_at=connected,
            connected_at=connected,
            last_synced_at=None if synced_days_ago is None else ago(synced_days_ago),
            unavailable=unavailable,
        )
        session.add(row)
        await session.commit()
        return row.id


async def set_row(integration_id: uuid.UUID, **values: object) -> None:
    async with db.SessionLocal() as session:
        await session.execute(
            update(Integration).where(Integration.id == integration_id).values(**values)
        )
        await session.commit()


async def reconnect(integration_id: uuid.UUID, *, connected_at: datetime.datetime) -> None:
    """What phase 4's reconnect leaves: the same row, a new connected_at, the cursor and
    `unavailable` reset. created_at keeps the original connection time."""
    await set_row(integration_id, connected_at=connected_at, last_synced_at=None, unavailable=None)


async def disconnect(integration_id: uuid.UUID) -> None:
    async with db.SessionLocal() as session:
        await session.execute(delete(Integration).where(Integration.id == integration_id))
        await session.commit()


async def coverage_for(unit: str, member: str) -> dict:
    from app.services.device_precedence import cloud_coverage

    async with db.SessionLocal() as session:
        return await cloud_coverage(session, family_id=uuid.UUID(unit), member_id=uuid.UUID(member))


async def covered_kinds(unit: str, member: str, label: str) -> set[str]:
    coverage = await coverage_for(unit, member)
    return set(coverage[label].kinds) if label in coverage else set()


def test_registry_declares_six_origin_sets_and_coverage_only_on_them():
    from app.models.measurement import MetricType

    origins = {d.provider: d.device_origins for d in INTEGRATIONS if d.device_origins}
    assert origins == {key: (label,) for key, label in LABELS.items()}
    assert {d.provider for d in INTEGRATIONS if d.cloud_covers} == set(LABELS)
    assert {d.provider for d in INTEGRATIONS if d.endpoint_kinds} == set(LABELS)
    first_class = {m.value for m in MetricType} - {"other"}
    for d in INTEGRATIONS:
        for kind, (days, since) in d.cloud_covers.items():
            assert (
                kind in first_class
                or kind in {"sleep", "workouts"}
                or re.fullmatch(r"other:[a-z0-9_]+", kind)
            ), (d.key, kind)
            assert isinstance(days, int) and days >= 0, (d.key, kind, days)
            assert since is None or isinstance(since, datetime.date)
        # Every covered kind is attributed to the endpoint(s) that supply it, and nothing else.
        supplied = {kind for kinds in d.endpoint_kinds.values() for kind in kinds}
        assert supplied == set(d.cloud_covers), d.key
        assert set(d.scope_optional) <= set(d.endpoint_kinds), d.key


def test_cloud_cover_days_follow_the_fetch_windows():
    from app.services import oauth_health as oh
    from app.services.device_precedence import _RESUME_DAYS

    for provider in LABELS:
        for kind, (days, _) in get_integration(provider).cloud_covers.items():
            if (provider, kind) == ("polar", "sleep"):
                assert days == 28  # Polar sleep discovery serves the last 28 days (phase 6)
            elif (provider, kind) == ("polar", "workouts"):
                assert days == 30  # Polar lists exercises uploaded in the last 30 days
            else:
                assert days == oh._MAX_LOOKBACK_DAYS, (provider, kind)
    # Polar workouts start at the confirmed registration, never connected_at.
    assert get_integration("polar").registration_anchored == ("workouts",)
    assert {d.key for d in INTEGRATIONS if d.registration_anchored} == {"polar"}
    assert _RESUME_DAYS == {}


def test_registry_kind_floors_pin_only_new_typed_kinds():
    from app.services.integration_registry import _TYPED_KIND_SINCE

    floor = datetime.date(2026, 10, 9)
    expected = {
        ("oura", "sleep"),
        ("oura", "workouts"),
        ("strava", "workouts"),
        ("polar", "sleep"),
        ("polar", "workouts"),
    }
    actual = {
        (d.key, kind)
        for d in INTEGRATIONS
        for kind, (_, since) in d.cloud_covers.items()
        if since is not None
    }
    assert actual == expected
    for provider, kind in expected:
        assert get_integration(provider).cloud_covers[kind][1] == floor
    assert _TYPED_KIND_SINCE["polar"]["workouts"] == floor


@pytest.mark.parametrize(
    "provider,kind",
    [("oura", "sleep"), ("oura", "workouts"), ("strava", "workouts"), ("polar", "sleep")],
)
def test_new_kind_coverage_starts_no_earlier_than_connect_or_introduction(provider, kind):
    from app.services.device_precedence import _covered_starts

    connected = datetime.datetime(2026, 10, 10, 8, tzinfo=datetime.UTC)
    starts = _covered_starts(
        get_integration(provider),
        connected_at=connected,
        last_synced_at=connected,
        unavailable=None,
        last_error=None,
        now=connected,
    )
    assert starts[kind] == connected
    if provider in {"oura", "polar"}:
        assert starts["heart_rate"] == connected - datetime.timedelta(days=90)


# --- The pin: cloud_covers against what each real fetcher emits ---------------------------
# Every endpoint answers a body with every field its mapper reads, so a kind missing from the
# fetcher's output means the fetcher really doesn't emit it. Bodies come from each phase's
# committed fixtures where one exists (Oura sleep/workout: tests/fixtures/oura_v2_activity.json;
# Polar sleep/exercise: tests/test_polar_activity.py; Strava: tests/test_oauth_health.py), so the
# window is theirs (January 2024). An endpoint not in this table fails loudly; add it from that
# phase's own fetch-test fixture. Never edit cloud_covers to make this pass without reading the
# fetcher: covering a kind the cloud doesn't send drops phone data.
UNTIL = datetime.datetime(2024, 1, 20, 12, tzinfo=datetime.UTC)
SINCE = UNTIL - datetime.timedelta(days=90)
DAY = "2024-01-15"
AT = "2024-01-15T08:00:00+00:00"
AT_EPOCH = 1705305600  # 2024-01-15T08:00:00Z
OURA = json.loads((ROOT / "tests/fixtures/oura_v2_activity.json").read_text())
# Kinds a fetcher emits that must NOT cover the phone copy.
NOT_COVERED: dict[str, set[str]] = {
    # Spot pulse taken at a weigh-in or BP reading, not a watch's heart-rate series.
    "withings": {"heart_rate"},
    # Only the HRV measured during an SpO2 spot test (map_polar_spo2), not the app's HRV series.
    "polar": {"hrv"},
}
# Request paths of the scope-optional endpoints (a key ending "/" matches by containment).
SCOPE_OPTIONAL_PATHS: dict[str, set[str]] = {
    "oura": {
        "/v2/usercollection/daily_spo2",
        "/v2/usercollection/vO2_max",
        "/v2/usercollection/workout",
    },
    "fitbit": {"/hrv/date/", "/spo2/date/", "/br/date/", "/cardioscore/date/"},
}


def full_responses(provider: str) -> dict[str, object]:
    from tests.test_oauth_health import strava_activity
    from tests.test_polar_activity import exercise_body, sleep_night

    strava = strava_activity(
        start_date="2024-01-15T07:00:00Z",
        start_date_local="2024-01-15T07:00:00Z",
        utc_offset=0,
        trainer=True,  # never a route candidate, so no stream request (phase 5)
    )

    def strava_page(request: httpx.Request) -> httpx.Response:
        first = request.url.params.get("page", "1") == "1"
        return httpx.Response(200, json=[strava] if first else [])

    def oura(rows: list[dict]) -> dict[str, object]:
        return {"data": rows, "next_token": None}

    withings_types = (1, 4, 5, 6, 8, 9, 10, 11, 54, 71, 76, 77, 88, 91, 123)
    return {
        "withings": {
            "/measure": {
                "status": 0,
                "body": {
                    "more": 0,
                    "offset": 0,
                    "measuregrps": [
                        {
                            "date": AT_EPOCH,
                            "measures": [
                                {"type": t, "value": 50, "unit": 0} for t in withings_types
                            ],
                        }
                    ],
                },
            },
        },
        "dexcom": {
            "/v3/users/self/egvs": {
                "records": [{"systemTime": "2024-01-15T08:00:00", "value": 100, "unit": "mg/dL"}]
            },
        },
        "oura": {
            "/v2/usercollection/heartrate": oura([{"timestamp": AT, "bpm": 60}]),
            "/v2/usercollection/daily_activity": oura([{"day": DAY, "steps": 1000}]),
            "/v2/usercollection/daily_spo2": oura(
                [{"day": DAY, "spo2_percentage": {"average": 97}}]
            ),
            "/v2/usercollection/daily_readiness": oura(
                [{"day": DAY, "temperature_deviation": -0.1}]
            ),
            "/v2/usercollection/sleep": oura([OURA["sleep"]]),
            "/v2/usercollection/vO2_max": oura([{"day": DAY, "vo2_max": 45}]),
            "/v2/usercollection/workout": oura([OURA["workout"]]),
        },
        "fitbit": {
            "/body/log/weight/date/": {
                "weight": [{"date": DAY, "time": "08:00:00", "weight": 70, "bmi": 22}]
            },
            "/activities/steps/date/": {"activities-steps": [{"dateTime": DAY, "value": "1000"}]},
            "/activities/heart/date/": {
                "activities-heart": [{"dateTime": DAY, "value": {"restingHeartRate": 60}}]
            },
            "/hrv/date/": {"hrv": [{"dateTime": DAY, "value": {"dailyRmssd": 40}}]},
            "/spo2/date/": [{"dateTime": DAY, "value": {"avg": 97}}],
            "/br/date/": {"br": [{"dateTime": DAY, "value": {"breathingRate": 14}}]},
            "/activities/calories/date/": {
                "activities-calories": [{"dateTime": DAY, "value": "2000"}]
            },
            "/cardioscore/date/": {"cardioScore": [{"dateTime": DAY, "value": {"vo2Max": "42"}}]},
        },
        "strava": {"/api/v3/athlete/activities": strava_page},
        "polar": {
            "/v3/users/continuous-heart-rate": {
                "heart_rates": [
                    {
                        "date": DAY,
                        "heart_rate_samples": [{"sample_time": "08:00:00", "heart_rate": 60}],
                    }
                ]
            },
            "/v3/users/biosensing/spo2": [
                {
                    "test_status": "SPO2_TEST_PASSED",
                    "test_time": AT_EPOCH,
                    "blood_oxygen_percent": 97,
                    "heart_rate_variability_ms": 40,
                }
            ],
            "/v3/users/biosensing/bodytemperature": [
                {
                    "measurement_type": "TM_CORE_TEMPERATURE",
                    "start_time": "2024-01-15T08:00:00Z",
                    "samples": [
                        {"temperature_celsius": 36.6, "recording_time_delta_milliseconds": 0}
                    ],
                }
            ],
            "/v3/users/biosensing/skintemperature": [
                {
                    "sleep_date": DAY,
                    "sleep_time_skin_temperature_celsius": 33.5,
                    "deviation_from_baseline_celsius": -0.2,
                }
            ],
            # Phase 6: one sleep list call answering {"nights": [...]}.
            "/v3/users/sleep": {"nights": [sleep_night(DAY)]},
            # Summaries only; has_route is False, so no per-exercise route detail is requested.
            "/v3/exercises": [exercise_body()],
        },
    }[provider]


def vendor(
    provider: str,
    *,
    refuse: set[str] | None = None,
    refuse_all: bool = False,
    requests: list[str] | None = None,
):
    routes = full_responses(provider)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if requests is not None:
            requests.append(path)

        def matches(key: str) -> bool:
            return path == key or (key.endswith("/") and key in path)

        if refuse_all or any(matches(key) for key in refuse or ()):
            return httpx.Response(403)
        for key, answer in routes.items():
            if matches(key):
                if callable(answer):
                    return answer(request)
                return httpx.Response(200, json=answer)
        raise AssertionError(f"{provider}: endpoint not in the pin table: {request.method} {path}")

    return handler


async def pull(provider: str, monkeypatch, *, grant: dict | None = None, **options):
    from app.services import oauth_health as oh

    monkeypatch.setattr(oh, "_now", lambda: UNTIL)
    transport = httpx.MockTransport(vendor(provider, **options))
    async with httpx.AsyncClient(transport=transport) as client:
        # Use the recorded token response, including None for a grant with unknown scopes.
        grant = {"scope": oh._SCOPE[provider]} if grant is None else grant
        return await oh.fetch_readings(
            client, provider, "TOKEN", SINCE, UNTIL, scopes=oh._granted_scopes(grant)
        )


def emitted_kinds(result) -> set[str]:
    from app.services.device_precedence import SLEEP_KIND, WORKOUTS_KIND, measurement_kind

    kinds = {measurement_kind(s.metric_type, s.custom_metric) for s in result.samples}
    if result.nights:
        kinds.add(SLEEP_KIND)
    if result.workouts:
        kinds.add(WORKOUTS_KIND)
    return kinds


@pytest.mark.parametrize("provider", sorted(LABELS))
async def test_cloud_covers_match_what_each_fetcher_emits(provider, monkeypatch):
    result = await pull(provider, monkeypatch)
    assert result.failures == [] and result.unavailable == [], (result.failures, result.unavailable)
    emitted = emitted_kinds(result)
    covers = set(get_integration(provider).cloud_covers)
    # covers ⊆ emitted: never cover a kind the cloud doesn't send (that drops phone data) ...
    assert covers <= emitted, covers - emitted
    # ... and an emitted kind is left uncovered only by name (otherwise: needless duplicates).
    assert emitted - covers == NOT_COVERED.get(provider, set())


@pytest.mark.parametrize("provider", sorted(LABELS))
async def test_endpoint_names_are_the_ones_each_fetcher_records(provider, monkeypatch):
    """403 on every endpoint: the scope-optional ones land in `unavailable`, every other one
    in `failures`, under exactly the names endpoint_kinds / scope_optional declare."""
    definition = get_integration(provider)
    result = await pull(provider, monkeypatch, refuse_all=True)
    assert set(result.unavailable) == set(definition.scope_optional)
    expected_failures = set(definition.endpoint_kinds) - set(definition.scope_optional)
    assert set(result.failures) == expected_failures


@pytest.mark.parametrize("provider", sorted(SCOPE_OPTIONAL_PATHS))
async def test_scope_optional_endpoints_refused_keep_covers_within_emitted(provider, monkeypatch):
    """A grant that answers 403 on every scope-optional endpoint (a legacy Oura or Fitbit
    grant): what the coverage rules still cover is exactly what the fetcher still emits."""
    from app.services.device_precedence import _kinds_of

    definition = get_integration(provider)
    result = await pull(provider, monkeypatch, refuse=SCOPE_OPTIONAL_PATHS[provider])
    assert result.failures == []
    assert set(result.unavailable) == set(definition.scope_optional)
    still_covered = set(definition.cloud_covers) - _kinds_of(definition, result.unavailable)
    assert still_covered == emitted_kinds(result) - NOT_COVERED.get(provider, set())


def test_measurement_kind_folds_promoted_custom_series():
    from app.models.measurement import PROMOTED_CUSTOM_METRICS, MetricType
    from app.services.device_precedence import measurement_kind

    assert measurement_kind(MetricType.heart_rate, None) == "heart_rate"
    assert measurement_kind(MetricType.other, "body_fat") == "other:body_fat"
    assert measurement_kind(MetricType.other, " Body_Fat ") == "other:body_fat"
    # Android uploads Health Connect HRV / resting HR / VO2 max as other:<name>. The fold is
    # app/models/measurement.py's one map (promoted_metric_for), never a second copy.
    for name, metric in PROMOTED_CUSTOM_METRICS.items():
        assert measurement_kind(MetricType.other, name) == metric.value
    assert measurement_kind(MetricType.other, "vo2_max") == "vo2max"
    assert measurement_kind(MetricType.other, "sleep") == "other:sleep"


@pytest.mark.parametrize("status", ["active", "error", "future_status"])
async def test_coverage_holds_in_any_live_status_until_the_row_is_removed(client, status):
    _, unit, member = await _ctx(client, f"coverage-{status}@example.com")
    connected = ago(5)
    row_id = await connect(unit, member, "polar", status, connected_at=connected)
    coverage = await coverage_for(unit, member)
    assert set(coverage) == {"Polar"}
    kinds = coverage["Polar"].kinds
    # Workouts wait for a confirmed registration (tests/test_polar_workout_precedence.py).
    assert set(kinds) == set(get_integration("polar").cloud_covers) - {"workouts"}
    assert kinds["sleep"] == datetime.datetime(2026, 10, 9, tzinfo=datetime.UTC)
    assert kinds["heart_rate"] == connected - datetime.timedelta(days=90)
    await disconnect(row_id)
    assert await coverage_for(unit, member) == {}


async def test_unregistered_polar_workouts_never_cover_even_after_reconnect(client):
    """connected_at cannot prove AccessLink registration: without registration_confirmed_at, Polar
    workouts cover nothing (tests/test_polar_workout_precedence.py covers registered rows)."""
    _, unit, member = await _ctx(client, "coverage-polar-workouts@example.com")
    connected = ago(5)
    row_id = await connect(unit, member, "polar", connected_at=connected)
    kinds = (await coverage_for(unit, member))["Polar"].kinds
    assert "workouts" not in kinds
    assert kinds["heart_rate"] == connected - datetime.timedelta(days=90)
    await reconnect(row_id, connected_at=ago(1))
    assert await coverage_for(unit, member) == {}


async def test_a_discontinued_connection_contributes_no_coverage(client):
    """Contract "Fitbit stop-gap lands first": a retired legacy Fitbit row pulls nothing, so
    its phone copies must keep flowing. The constant is oauth_health's, never a second one."""
    from app.services import oauth_health as oh

    _, unit, member = await _ctx(client, "coverage-discontinued@example.com")
    await connect(unit, member, "fitbit", oh.STATUS_DISCONTINUED)
    assert await coverage_for(unit, member) == {}
    assert '"discontinued"' not in (ROOT / "app/services/device_precedence.py").read_text()


async def test_a_disabled_provider_covers_nothing(client, monkeypatch):
    from app.services import device_precedence as dp

    _, unit, member = await _ctx(client, "coverage-provider-disabled@example.com")
    await connect(unit, member, "oura")
    await connect(unit, member, "polar")
    monkeypatch.setattr(dp, "provider_enabled", lambda provider: provider == "polar")
    assert set(await coverage_for(unit, member)) == {"Polar"}


async def test_unavailable_endpoints_withhold_exactly_their_kinds(client):
    _, unit, member = await _ctx(client, "coverage-legacy-oura@example.com")
    await connect(unit, member, "oura", unavailable="daily_spo2,vO2_max,workout")
    assert await covered_kinds(unit, member, "Oura") == set(
        get_integration("oura").cloud_covers
    ) - {"oxygen_saturation", "vo2max", "workouts"}


async def test_scope_optional_kinds_wait_for_the_first_complete_pull(client):
    _, unit, member = await _ctx(client, "coverage-first-pull@example.com")
    row_id = await connect(unit, member, "oura", synced_days_ago=None)
    optional = {"oxygen_saturation", "vo2max", "workouts"}
    assert await covered_kinds(unit, member, "Oura") == set()
    await set_row(row_id, last_synced_at=ago(0.01))
    assert optional <= await covered_kinds(unit, member, "Oura")


@pytest.mark.parametrize(
    "synced_days_ago,expected",
    [
        (None, set()),  # never synced: covers nothing
        (20, {"heart_rate", "sleep"}),
        (29, {"heart_rate"}),  # past the 28-day sleep list
        (31, {"heart_rate"}),  # no registration_confirmed_at: Polar workouts are not covered
        (91, set()),  # past every backfill: suppresses nothing
    ],
)
async def test_a_stale_connection_stops_suppressing(client, synced_days_ago, expected):
    _, unit, member = await _ctx(client, f"coverage-stale-{synced_days_ago}@example.com")
    await connect(
        unit,
        member,
        "polar",
        connected_at=ago(5) if synced_days_ago is None else ago(200),
        synced_days_ago=synced_days_ago,
    )
    kinds = await covered_kinds(unit, member, "Polar")
    assert kinds & {"heart_rate", "sleep", "workouts"} == expected


async def test_coverage_scopes_family_and_member_and_ignores_noncloud_rows(client):
    _, unit, member = await _ctx(client, "scope-one@example.com")
    _, other_unit, other_member = await _ctx(client, "scope-two@example.com")
    await connect(other_unit, other_member, "oura")
    await connect(unit, member, "libreview")
    await connect(unit, member, "unknown_provider")
    assert await coverage_for(unit, member) == {}
    # A member id from another family never resolves under this family.
    assert await coverage_for(unit, other_member) == {}
    await connect(unit, member, "oura")
    # Strava is switched off in code (tests/test_strava_off.py): its row covers nothing.
    await connect(unit, member, "strava")
    coverage = await coverage_for(unit, member)
    assert set(coverage) == {"Oura"}


def test_cloud_covered_is_label_kind_and_time_bounded():
    from app.services.device_precedence import CloudCoverage, cloud_covered

    start = datetime.datetime(2026, 7, 1, tzinfo=datetime.UTC)
    coverage = {"Polar": CloudCoverage(kinds={"heart_rate": start})}

    def covered(label, kind, at):
        return cloud_covered(coverage, source_app=label, kind=kind, at=at)

    assert covered("Polar", "heart_rate", start)  # the start itself is covered
    assert covered("Polar", "heart_rate", start.replace(tzinfo=None))  # naive = UTC (SQLite)
    assert not covered("Polar", "heart_rate", start - datetime.timedelta(microseconds=1))
    assert not covered("Polar", "steps", start)  # a kind Polar never fetches
    assert not covered("Samsung Health", "heart_rate", start)
    assert not covered(None, "heart_rate", start)


async def test_a_disabled_connection_covers_nothing(client):
    _, unit, member = await _ctx(client, "coverage-disabled@example.com")
    await connect(unit, member, "polar", "disabled")
    assert await coverage_for(unit, member) == {}


async def test_an_unavailable_provider_definition_covers_nothing(client, monkeypatch):
    from app.services import device_precedence as dp

    _, unit, member = await _ctx(client, "coverage-unavailable-definition@example.com")
    await connect(unit, member, "oura")
    definition = get_integration("oura")
    monkeypatch.setattr(
        dp, "get_integration", lambda provider: replace(definition, available=False)
    )
    assert await coverage_for(unit, member) == {}


async def test_missing_operator_credentials_cover_nothing(client, monkeypatch):
    from app.config import get_settings
    from app.services import device_precedence as dp
    from app.services.oauth_health import is_enabled

    _, unit, member = await _ctx(client, "coverage-no-server-credentials@example.com")
    await connect(unit, member, "oura")
    monkeypatch.setattr(dp, "provider_enabled", is_enabled)
    monkeypatch.setattr(get_settings(), "oura_client_id", None)
    monkeypatch.setattr(get_settings(), "oura_client_secret", None)
    assert await coverage_for(unit, member) == {}


async def test_missing_connection_credentials_cover_nothing(client):
    _, unit, member = await _ctx(client, "coverage-no-grant@example.com")
    row_id = await connect(unit, member, "oura")
    await set_row(row_id, credentials_ciphertext=b"")
    assert await coverage_for(unit, member) == {}


@pytest.mark.parametrize(
    "provider,scope,missing",
    [
        ("oura", "personal daily heartrate spo2 workout heart_health", set()),
        ("oura", "personal daily heartrate", {"daily_spo2", "vO2_max", "workout"}),
        ("oura", "personal daily heartrate spo2Daily", {"vO2_max", "workout"}),
        ("oura", None, set()),
        (
            "fitbit",
            "weight heartrate activity oxygen_saturation respiratory_rate cardio_fitness",
            set(),
        ),
        ("fitbit", "weight activity", {"hrv", "spo2", "br", "cardioscore"}),
        ("fitbit", "weight activity heartrate", {"spo2", "br", "cardioscore"}),
        ("fitbit", None, set()),
    ],
)
async def test_recorded_grants_cover_only_emitted_kinds_and_skip_missing_requests(
    client, monkeypatch, provider, scope, missing
):
    """A known narrow grant must never request a missing scope (which can answer 401)."""
    from app.services import device_precedence as dp
    from app.services.device_precedence import _kinds_of

    requests = []
    result = await pull(provider, monkeypatch, grant={"scope": scope}, requests=requests)
    assert result.failures == []
    assert set(result.unavailable) == missing
    routes = set(full_responses(provider))
    optional_paths = {
        "oura": {
            "daily_spo2": "/v2/usercollection/daily_spo2",
            "vO2_max": "/v2/usercollection/vO2_max",
            "workout": "/v2/usercollection/workout",
        },
        "fitbit": {
            "hrv": "/hrv/date/",
            "spo2": "/spo2/date/",
            "br": "/br/date/",
            "cardioscore": "/cardioscore/date/",
        },
    }[provider]
    forbidden = {optional_paths[name] for name in missing}
    requested_routes = {
        route for route in routes if any(path == route or route in path for path in requests)
    }
    assert requested_routes == routes - forbidden
    assert not any(route in path for route in forbidden for path in requests)
    _, unit, member = await _ctx(client, f"coverage-grant-{provider}@example.com")
    await connect(unit, member, provider, unavailable=",".join(result.unavailable) or None)
    # fetch_readings pins historical vendor bodies; coverage uses the current injected clock.
    monkeypatch.setattr(dp, "_now", now)
    expected = set(get_integration(provider).cloud_covers) - _kinds_of(
        get_integration(provider), missing
    )
    assert await covered_kinds(unit, member, LABELS[provider]) == expected == emitted_kinds(result)


async def test_unknown_grants_use_optional_403s_as_negative_capability(client, monkeypatch):
    for provider in ("oura", "fitbit"):
        result = await pull(
            provider, monkeypatch, grant={"scope": None}, refuse=SCOPE_OPTIONAL_PATHS[provider]
        )
        assert result.failures == []
        assert set(result.unavailable) == set(get_integration(provider).scope_optional)
        _, unit, member = await _ctx(client, f"coverage-unknown-grant-{provider}@example.com")
        await connect(unit, member, provider, unavailable=",".join(result.unavailable))
        # Keep legacy Fitbit coverage before the cutoff, independent of the wall clock.
        from app.services import oauth_health as oh

        monkeypatch.setattr(oh, "_now", now)
        assert await covered_kinds(unit, member, LABELS[provider]) == emitted_kinds(result)


@pytest.mark.parametrize(
    "refresh_token,auth_error",
    [
        (None, "the connection was revoked — reconnect the provider"),
        ("RT", "oura rejected the authorization (400)"),
    ],
    ids=["required-endpoint-401", "forced-refresh-refused"],
)
async def test_partial_then_auth_failure_withholds_optional_coverage_until_complete_sync(
    client, monkeypatch, refresh_token, auth_error
):
    from app.security.principal import Principal
    from app.services import device_precedence as dp
    from app.services import oauth_health as oh
    from tests.test_oauth_sync import _make_integration

    token, unit, member = await _ctx(client, "coverage-real-partial@example.com")
    row_id = await _make_integration(
        unit,
        member,
        {
            "access_token": "AT",
            "refresh_token": refresh_token,
            "expires_at": "2999-01-01T00:00:00+00:00",
            "scope": "personal daily heartrate spo2 workout heart_health",
        },
        connected_by_user_id=await _creator_user_id(unit),
    )
    last_complete = UNTIL - datetime.timedelta(days=2)
    await set_row(
        row_id,
        connected_at=UNTIL - datetime.timedelta(days=3),
        last_synced_at=last_complete,
        unavailable="vO2_max",
    )
    monkeypatch.setattr(oh, "_now", lambda: UNTIL)
    monkeypatch.setattr(dp, "_now", lambda: UNTIL)
    all_kinds = set(get_integration("oura").cloud_covers)
    assert await covered_kinds(unit, member, "Oura") == all_kinds - {"vo2max"}
    async_client = httpx.AsyncClient
    for outcome in ("partial", "auth_failure", "complete"):
        refused = {"/v2/usercollection/daily_spo2"}
        if outcome == "partial":
            refused.add("/v2/usercollection/daily_activity")
        answer = vendor("oura", refuse=refused)

        def handler(request: httpx.Request, outcome=outcome, answer=answer) -> httpx.Response:
            if outcome == "auth_failure":
                if request.url.path == "/v2/usercollection/heartrate":
                    return httpx.Response(401)
                if request.url.path == "/oauth/token":
                    return httpx.Response(400, json={"error": "invalid_grant"})
            return answer(request)

        monkeypatch.setattr(
            oh.httpx,
            "AsyncClient",
            lambda handler=handler, **kwargs: async_client(
                transport=httpx.MockTransport(handler), **kwargs
            ),
        )
        async with db.SessionLocal() as session:
            integration = await session.get(Integration, row_id)
            await oh.sync_oauth_integration(session, integration, Principal.worker("coverage-test"))
            await session.commit()
            if outcome != "complete":
                assert integration.status == "error"
                assert integration.last_error == (
                    "partial: daily_activity" if outcome == "partial" else auth_error
                )
                assert integration.last_synced_at.replace(tzinfo=datetime.UTC) == last_complete
                assert integration.unavailable == "vO2_max"  # completed snapshot is preserved
            else:
                assert integration.status == "active" and integration.last_error is None
                assert integration.last_synced_at == UNTIL
                assert integration.unavailable == "daily_spo2"
        withheld = (
            {"oxygen_saturation", "vo2max", "workouts"}
            if outcome != "complete"
            else {"oxygen_saturation"}
        )
        assert await covered_kinds(unit, member, "Oura") == all_kinds - withheld
    rows = await client.get(
        f"/families/{unit}/measurements",
        params={"member_id": member, "start": iso(SINCE), "end": iso(UNTIL)},
        headers=_auth(token),
    )
    assert rows.status_code == 200 and rows.json()  # the sync used canonical encrypted persistence


async def test_reconnect_releases_an_old_day_for_device_reimport_after_a_long_outage(client):
    from app.services.device_precedence import upload_is_cloud_covered

    _, unit, member = await _ctx(client, "coverage-reconnect-remedy@example.com")
    row_id = await connect(unit, member, "oura", connected_at=ago(200), synced_days_ago=110)
    old_day = ago(99)

    async def skipped_on_reimport():
        async with db.SessionLocal() as session:
            return await upload_is_cloud_covered(
                session,
                family_id=uuid.UUID(unit),
                member_id=uuid.UUID(member),
                source="health_app",
                source_app="Oura",
                kind="heart_rate",
                at=old_day,
            )

    assert not await skipped_on_reimport()  # stale connections release the phone copy
    await set_row(row_id, last_synced_at=ago(0.01))
    # A cursor moved by hand records no hole; a real pull does (the test below).
    assert await skipped_on_reimport()
    await reconnect(row_id, connected_at=ago(1))
    assert not await skipped_on_reimport()  # reconnect then re-import restores the older day


@pytest.mark.parametrize("after_cutoff", [False, True])
async def test_active_recent_legacy_fitbit_stops_covering_at_the_cutoff(
    client, monkeypatch, after_cutoff
):
    from app.services import device_precedence as dp
    from app.services import oauth_health as oh

    at = oh.FITBIT_LEGACY_SHUTDOWN
    if not after_cutoff:
        at -= datetime.timedelta(microseconds=1)
    monkeypatch.setattr(dp, "_now", lambda: at)
    monkeypatch.setattr(oh, "_now", lambda: at)
    _, unit, member = await _ctx(client, f"coverage-fitbit-cutoff-{after_cutoff}@example.com")
    row_id = await connect(unit, member, "fitbit", connected_at=at - datetime.timedelta(days=1))
    await set_row(row_id, last_synced_at=at - datetime.timedelta(minutes=1))
    kinds = await covered_kinds(unit, member, "Fitbit")
    assert kinds == (set() if after_cutoff else set(get_integration("fitbit").cloud_covers))
    assert oh.fitbit_legacy_retired({}) is after_cutoff
    assert oh.fitbit_legacy_retired({"api": "fitbit"}) is after_cutoff
    assert not oh.fitbit_legacy_retired({"api": "google_health"})  # future grants stay distinct


async def test_duplicate_connection_rows_union_the_earliest_eligible_start(client):
    _, unit, member = await _ctx(client, "coverage-duplicate@example.com")
    await connect(unit, member, "oura", connected_at=ago(10), unavailable="workout")
    await connect(unit, member, "oura", connected_at=ago(1))
    kinds = (await coverage_for(unit, member))["Oura"].kinds
    assert kinds["heart_rate"] == ago(100)
    assert kinds["workouts"] == datetime.datetime(2026, 10, 9, tzinfo=datetime.UTC)


@pytest.mark.parametrize("source", ["manual", "device", "health_app"])
async def test_only_platform_uploads_are_covered(client, source):
    from app.models.measurement import ObservationSource
    from app.services.device_precedence import upload_is_cloud_covered

    _, unit, member = await _ctx(client, f"coverage-source-{source}@example.com")
    await connect(unit, member, "oura")
    async with db.SessionLocal() as session:
        assert await upload_is_cloud_covered(
            session,
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            source=ObservationSource(source),
            source_app="Oura",
            kind="heart_rate",
            at=ago(1),
        ) is (source == "health_app")


@pytest.mark.parametrize("route", ["sleep-entries", "workout-sessions"])
@pytest.mark.parametrize(
    "timed,days_after,expected", [(False, 0, 201), (False, 3, 409), (True, 0, 409)]
)
async def test_date_only_upload_requires_coverage_across_all_timezones(
    client, monkeypatch, route, timed, days_after, expected
):
    from app.services import device_precedence as dp

    clock = datetime.datetime(2026, 10, 20, 12, tzinfo=datetime.UTC)
    monkeypatch.setattr(dp, "_now", lambda: clock)
    token, unit, member = await _ctx(client, f"date-only-{route}-{timed}-{days_after}@example.com")
    registered = datetime.datetime(2026, 10, 12, 8, tzinfo=datetime.UTC)
    iid = await connect(unit, member, "polar", connected_at=registered)
    await set_row(iid, registration_confirmed_at=registered, last_synced_at=clock)
    day = registered.date() + datetime.timedelta(days=days_after)
    body = singleton(route, member, label="Polar")
    date_key, time_key = (
        ("night_of", "sleep_end") if route == "sleep-entries" else ("performed_on", "started_at")
    )
    body[date_key] = day.isoformat()
    body[time_key] = (
        datetime.datetime.combine(day, datetime.time(12), datetime.UTC).isoformat()
        if timed
        else None
    )
    response = await client.post(f"/families/{unit}/{route}", headers=_auth(token), json=body)
    assert response.status_code == expected, response.text


def test_date_only_coverage_checks_the_earliest_possible_timezone():
    from app.services.device_precedence import CloudCoverage, cloud_covered_date

    day = datetime.date(2026, 10, 12)
    earliest = datetime.datetime(2026, 10, 11, 10, tzinfo=datetime.UTC)
    for start, expected in [(earliest, True), (earliest + datetime.timedelta(seconds=1), False)]:
        coverage = {"Polar": CloudCoverage(kinds={"workouts": start})}
        assert (
            cloud_covered_date(coverage, source_app="Polar", kind="workouts", day=day) is expected
        )


COVERED_READING = {  # one kind each provider's cloud fetch covers; Strava covers no readings
    "withings": {"metric_type": "weight", "value": 70, "unit": "kg"},
    "dexcom": {"metric_type": "blood_glucose", "value": 5.5, "unit": "mmol/L"},
    "oura": {"metric_type": "heart_rate", "value": 60, "unit": "bpm"},
    "fitbit": {"metric_type": "steps", "value": 1000, "unit": "steps"},
    "polar": {"metric_type": "heart_rate", "value": 60, "unit": "bpm"},
}


def reading(member: str, *, label: str | None = "Oura", days_ago: float = 1, **changes) -> dict:
    body = {
        "member_id": member,
        "metric_type": "heart_rate",
        "value": 60,
        "unit": "bpm",
        "measured_at": iso(ago(days_ago)),
        "source": "health_app",
        "source_app": label,
    }
    body.update(changes)
    return body


async def counted(client, unit: str, headers: dict, rows: list[dict], **body):
    return await client.post(
        f"/families/{unit}/measurements/batch",
        headers=headers,
        params={"report_skipped_cloud": "true"},
        json={"measurements": rows, **body},
    )


@pytest.mark.parametrize("provider,label", LABELS.items())
async def test_batch_skips_only_covered_kinds_counts_and_resumes(client, provider, label):
    token, unit, member = await _ctx(client, f"batch-{provider}@example.com")
    h = _auth(token)
    row_id = await connect(unit, member, provider, "error")
    rows = [
        reading(member, label="Samsung Health", days_ago=2),
        reading(member, label=label, days_ago=3, source="manual"),
        reading(member, label=label, days_ago=4, source="device"),
        reading(member, label=None, days_ago=5),
        reading(member, label=label, days_ago=6, metric_type="not_a_metric"),
        reading(member, label=label, days_ago=200),  # older than every coverage start
    ]
    covered = COVERED_READING.get(provider)
    if covered:
        rows.insert(0, {**reading(member, label=label, days_ago=1, overwrite=True), **covered})
    result = await counted(client, unit, h, rows, source="health_app")
    assert result.status_code == 201, result.text
    assert result.json()["skipped_cloud"] == (1 if covered else 0)
    stored = result.json()["measurements"]
    assert len(stored) == 5  # the invalid row and the covered row are the only ones missing
    assert [r["source"] for r in stored].count("manual") == 1
    if covered:
        legacy = await client.post(
            f"/families/{unit}/measurements/batch", headers=h, json={"measurements": [rows[0]]}
        )
        assert legacy.status_code == 201 and legacy.json() == []
        await disconnect(row_id)
        resumed = await counted(client, unit, h, [rows[0]])
        assert resumed.status_code == 201
        assert resumed.json()["skipped_cloud"] == 0 and len(resumed.json()["measurements"]) == 1


async def test_discontinued_fitbit_row_lets_phone_fitbit_rows_through(client):
    """Contract "Fitbit stop-gap lands first": a retired legacy Fitbit connection suppresses
    nothing — readings, nights and workouts labelled Fitbit are all accepted."""
    from app.services import oauth_health as oh

    token, unit, member = await _ctx(client, "fitbit-discontinued@example.com")
    h = _auth(token)
    await connect(unit, member, "fitbit", oh.STATUS_DISCONTINUED)
    result = await counted(
        client,
        unit,
        h,
        [
            reading(
                member, label="Fitbit", days_ago=1, metric_type="steps", value=1000, unit="steps"
            ),
            reading(
                member,
                label="Fitbit",
                days_ago=2,
                metric_type="other",
                custom_metric="hrv",
                value=40,
                unit="ms",
            ),
        ],
    )
    assert result.status_code == 201, result.text
    assert result.json()["skipped_cloud"] == 0
    assert len(result.json()["measurements"]) == 2
    for route in ("sleep-entries", "workout-sessions"):
        kept = await client.post(
            f"/families/{unit}/{route}", headers=h, json=singleton(route, member, label="Fitbit")
        )
        assert kept.status_code == 201, (route, kept.text)


async def test_polar_steps_are_not_covered_so_phone_steps_are_kept(client):
    """Per kind. Polar's fetch never emits steps, so Polar-labelled phone steps stay."""
    token, unit, member = await _ctx(client, "polar-steps@example.com")
    h = _auth(token)
    await connect(unit, member, "polar")
    result = await counted(
        client,
        unit,
        h,
        [
            reading(
                member, label="Polar", days_ago=1, metric_type="steps", value=1000, unit="steps"
            ),
            reading(member, label="Polar", days_ago=1),  # heart_rate: covered
        ],
    )
    assert result.json()["skipped_cloud"] == 1
    assert [r["metric_type"] for r in result.json()["measurements"]] == ["steps"]


async def test_promoted_custom_hrv_from_the_phone_is_the_clouds_hrv(client):
    token, unit, member = await _ctx(client, "oura-hrv@example.com")
    await connect(unit, member, "oura")
    result = await counted(
        client,
        unit,
        _auth(token),
        [
            reading(member, metric_type="other", custom_metric="hrv", value=40, unit="ms"),
            reading(
                member, metric_type="other", custom_metric="sleep", value=7.5, unit="h", days_ago=2
            ),
        ],
    )
    assert result.json()["skipped_cloud"] == 1
    assert [r["custom_metric"] for r in result.json()["measurements"]] == ["sleep"]


async def test_reimport_after_delete_restores_history_and_uncovered_kinds(client):
    """Android resyncHealthFromScratch / iOS resyncHealthFromScratch delete every
    health_app row of the phone's source, then re-post a year. Rows the cloud never backfills
    must come back, or the re-import destroys that history for good."""
    token, unit, member = await _ctx(client, "reimport@example.com")
    h = _auth(token)
    rows = [
        reading(member, label="Polar", days_ago=120),  # before the 90-day coverage start
        reading(member, label="Polar", days_ago=10),  # covered: the cloud supplies it
        reading(member, label="Polar", days_ago=10, metric_type="steps", value=1000, unit="steps"),
        reading(
            member,
            label="Polar",
            days_ago=11,
            metric_type="other",
            custom_metric="sleep",
            value=7.5,
            unit="h",
        ),
    ]
    first = await client.post(
        f"/families/{unit}/measurements/batch", headers=h, json={"measurements": rows}
    )
    assert first.status_code == 201 and len(first.json()) == 4
    await connect(unit, member, "polar", connected_at=ago(5))
    wiped = await client.delete(
        f"/families/{unit}/measurements",
        headers=h,
        params={"member_id": member, "source": "health_app"},
    )
    assert wiped.status_code == 204
    again = await counted(client, unit, h, rows)
    assert again.status_code == 201, again.text
    assert again.json()["skipped_cloud"] == 1
    kept = {
        (r["metric_type"], r["custom_metric"], r["measured_at"][:10])
        for r in again.json()["measurements"]
    }
    assert kept == {
        ("heart_rate", None, rows[0]["measured_at"][:10]),
        ("steps", None, rows[2]["measured_at"][:10]),
        ("other", "sleep", rows[3]["measured_at"][:10]),
    }


def singleton(
    route: str, member: str, *, label: str = "Oura", days_ago: float = 0, **changes
) -> dict:
    at = ago(days_ago)
    if route == "sleep-entries":
        body = {
            "member_id": member,
            "night_of": at.date().isoformat(),
            "duration_min": 420,
            "sleep_end": iso(at),
        }
    else:
        body = {
            "member_id": member,
            "performed_on": at.date().isoformat(),
            "activity_type": "running",
            "duration_min": 30,
            "started_at": iso(at - datetime.timedelta(minutes=30)),
        }
    body.update({"source": "health_app", "source_app": label})
    body.update(changes)
    return body


async def test_reimport_singletons_respect_each_kinds_backfill(client):
    """For nights and workouts: Polar sleep reaches back 28 days; Polar exercises wait for
    a confirmed registration, which this row has not had."""
    token, unit, member = await _ctx(client, "reimport-singletons@example.com")
    h = _auth(token)
    await connect(unit, member, "polar", connected_at=ago(5))
    for route, days_ago, expected in [
        ("sleep-entries", 40, 201),  # older than connected - 28 days
        ("sleep-entries", 0, 409),
        ("workout-sessions", 20, 201),  # before the connection: Polar can't deliver it
        (
            "workout-sessions",
            2,
            201,
        ),  # no registration_confirmed_at: Polar workouts are not covered
    ]:
        result = await client.post(
            f"/families/{unit}/{route}",
            headers=h,
            json=singleton(route, member, label="Polar", days_ago=days_ago),
        )
        assert result.status_code == expected, (route, days_ago, result.text)
    withings_night = await client.post(
        f"/families/{unit}/sleep-entries",
        headers=h,
        json=singleton("sleep-entries", member, label="Withings", days_ago=3),
    )
    assert (
        withings_night.status_code == 201
    )  # no Withings connection, and Withings never fetches sleep


async def test_reconnect_moves_the_anchor_so_reimport_restores_the_gap(client):
    """Coverage starts at connected_at - backfill, and phase 4 resets connected_at on every
    reconnect. Anchored on created_at, a reconnect after a long outage would cover a gap the
    new pull can never backfill, and a re-import would lose it for good."""
    token, unit, member = await _ctx(client, "reconnect-gap@example.com")
    h = _auth(token)
    # Connected 300 days ago, stopped pulling 150 days ago, reconnected just now.
    row_id = await connect(unit, member, "polar", connected_at=ago(300), synced_days_ago=150)
    await reconnect(row_id, connected_at=ago(0.01))
    await set_row(row_id, last_synced_at=ago(0.001))
    gap = reading(member, label="Polar", days_ago=120)  # older than the new 90-day reach
    result = await counted(client, unit, h, [gap, reading(member, label="Polar", days_ago=10)])
    assert result.status_code == 201, result.text
    assert result.json()["skipped_cloud"] == 1
    assert [r["measured_at"][:10] for r in result.json()["measurements"]] == [
        gap["measured_at"][:10]
    ]


async def test_legacy_oura_grant_lets_the_kinds_it_cannot_read_through(client):
    """A grant without spo2 / heart_health / workout (`unavailable` from the last pull): the
    phone's Oura SpO2, VO2 max and workouts are the only copies, so they are kept."""
    token, unit, member = await _ctx(client, "legacy-oura-grant@example.com")
    h = _auth(token)
    await connect(unit, member, "oura", unavailable="daily_spo2,vO2_max,workout")
    result = await counted(
        client,
        unit,
        h,
        [
            reading(member, metric_type="oxygen_saturation", value=97, unit="%"),
            reading(member, metric_type="vo2max", value=45, unit="mL/kg/min", days_ago=2),
            reading(member, days_ago=3),  # heart_rate: the grant still reads it
        ],
    )
    assert result.status_code == 201, result.text
    assert result.json()["skipped_cloud"] == 1
    assert {r["metric_type"] for r in result.json()["measurements"]} == {
        "oxygen_saturation",
        "vo2max",
    }
    workout = await client.post(
        f"/families/{unit}/workout-sessions", headers=h, json=singleton("workout-sessions", member)
    )
    assert workout.status_code == 201, workout.text


async def test_scope_optional_kinds_are_accepted_until_the_first_complete_pull(client):
    token, unit, member = await _ctx(client, "first-pull-oura@example.com")
    h = _auth(token)
    row_id = await connect(unit, member, "oura", synced_days_ago=None)
    url = f"/families/{unit}/workout-sessions"
    early = await client.post(url, headers=h, json=singleton("workout-sessions", member))
    assert early.status_code == 201, early.text
    result = await counted(
        client,
        unit,
        h,
        [
            reading(member, metric_type="oxygen_saturation", value=97, unit="%", days_ago=2),
            reading(member, days_ago=3),  # no kind is covered before the first complete pull
        ],
    )
    assert result.json()["skipped_cloud"] == 0
    assert len(result.json()["measurements"]) == 2
    await set_row(row_id, last_synced_at=ago(0.01))
    late = await client.post(url, headers=h, json=singleton("workout-sessions", member, days_ago=0))
    assert late.status_code == 409, late.text


async def test_a_stale_connection_lets_phone_rows_through(client):
    token, unit, member = await _ctx(client, "stale-polar@example.com")
    h = _auth(token)
    await connect(unit, member, "polar", connected_at=ago(200), synced_days_ago=91)
    result = await counted(client, unit, h, [reading(member, label="Polar")])
    assert result.json()["skipped_cloud"] == 0
    night = await client.post(
        f"/families/{unit}/sleep-entries",
        headers=h,
        json=singleton("sleep-entries", member, label="Polar"),
    )
    assert night.status_code == 201, night.text


async def test_a_disabled_provider_lets_phone_rows_through(client, monkeypatch):
    from app.services import device_precedence as dp

    token, unit, member = await _ctx(client, "provider-off-oura@example.com")
    h = _auth(token)
    await connect(unit, member, "oura")
    monkeypatch.setattr(dp, "provider_enabled", lambda provider: False)
    result = await counted(client, unit, h, [reading(member)])
    assert result.json()["skipped_cloud"] == 0
    workout = await client.post(
        f"/families/{unit}/workout-sessions", headers=h, json=singleton("workout-sessions", member)
    )
    assert workout.status_code == 201, workout.text


SINGLETON_CASES = [
    ("sleep-entries", "oura", "Oura"),
    ("sleep-entries", "polar", "Polar"),
    ("workout-sessions", "oura", "Oura"),
    # Strava is switched off in code, so it covers nothing (test_coverage_scopes_...).
]


@pytest.mark.parametrize("route,provider,label", SINGLETON_CASES)
@pytest.mark.parametrize("status", ["active", "error"])
async def test_singletons_refuse_covered_then_resume_and_keep_other_sources(
    client, route, provider, label, status
):
    token, unit, member = await _ctx(client, f"{route}-{provider}@example.com")
    h = _auth(token)
    row_id = await connect(unit, member, provider, status)
    url = f"/families/{unit}/{route}"
    blocked = await client.post(url, headers=h, json=singleton(route, member, label=label))
    expected = (
        201 if status == "error" and provider == "oura" and route == "workout-sessions" else 409
    )
    assert blocked.status_code == expected, blocked.text
    if expected == 409:
        assert blocked.json()["detail"]["code"] == "cloud_precedence"
    # The refused night claimed nothing: another writer's night for that same date files.
    other = await client.post(url, headers=h, json=singleton(route, member, label="Apple Health"))
    assert other.status_code == 201, other.text
    for days_ago, changes in [(2, {"source": "manual"}), (3, {"source": "device"})]:
        kept = await client.post(
            url, headers=h, json=singleton(route, member, label=label, days_ago=days_ago, **changes)
        )
        assert kept.status_code == 201, kept.text
    old = await client.post(
        url, headers=h, json=singleton(route, member, label=label, days_ago=200)
    )
    assert old.status_code == 201, old.text
    await disconnect(row_id)
    resumed = await client.post(
        url, headers=h, json=singleton(route, member, label=label, days_ago=4)
    )
    assert resumed.status_code == 201, resumed.text


@pytest.mark.parametrize("route", ["sleep-entries", "workout-sessions"])
async def test_refused_key_files_after_disconnect(client, route):
    token, unit, member = await _ctx(client, f"resume-key-{route}@example.com")
    headers = {**_auth(token), "Idempotency-Key": str(uuid.uuid4())}
    row_id = await connect(unit, member, "oura")
    body = singleton(route, member)
    url = f"/families/{unit}/{route}"
    blocked = await client.post(url, headers=headers, json=body)
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "cloud_precedence"
    await disconnect(row_id)
    resumed = await client.post(url, headers=headers, json=body)
    assert resumed.status_code == 201, resumed.text


@pytest.mark.parametrize("route", ["sleep-entries", "workout-sessions"])
async def test_replay_of_a_pre_connection_upload_answers_with_its_receipt(client, route):
    """The precedence check runs AFTER reserve_idempotent, so a queued replay of an
    upload filed before the connection gets its receipt, never a cloud_precedence 409."""
    token, unit, member = await _ctx(client, f"replay-{route}@example.com")
    headers = {**_auth(token), "Idempotency-Key": str(uuid.uuid4())}
    body = singleton(route, member)
    url = f"/families/{unit}/{route}"
    original = await client.post(url, headers=headers, json=body)
    assert original.status_code == 201, original.text
    await connect(unit, member, "oura")
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == 201, replay.text
    assert replay.json() == {"id": original.json()["id"], "idempotent_replay": True}


async def test_cloud_night_yields_to_another_writers_phone_night(client):
    """A documented decision: precedence refuses only the provider's own phone night;
    it never reserves the date. If another writer's night is filed first, phase 4's
    upsert_pulled_night keeps it and skips the cloud night. No phone row is replaced."""
    from app.security.principal import Principal
    from app.services.connector_activity import PulledNight, upsert_pulled_night

    token, unit, member = await _ctx(client, "night-order@example.com")
    h = _auth(token)
    await connect(unit, member, "oura")
    wake = ago(0)
    url = f"/families/{unit}/sleep-entries"
    blocked = await client.post(url, headers=h, json=singleton("sleep-entries", member))
    assert blocked.status_code == 409
    other = await client.post(
        url, headers=h, json=singleton("sleep-entries", member, label="Samsung Health")
    )
    assert other.status_code == 201
    async with db.SessionLocal() as session:
        outcome = await upsert_pulled_night(
            session,
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            provider="oura",
            night=PulledNight(
                start=wake - datetime.timedelta(hours=8),
                end=wake,
                tz_offset_min=0,
                duration_min=420,
                stages=[],
            ),
            principal=Principal.worker("precedence-regression"),
        )
        await session.commit()
    assert outcome == "skipped"


async def test_covered_overwrite_cannot_delete_a_manual_reading(client):
    token, unit, member = await _ctx(client, "blocked-overwrite@example.com")
    h = _auth(token)
    at = iso(ago(1))
    manual = await client.post(
        f"/families/{unit}/measurements",
        headers=h,
        json=reading(member, source="manual", value=81, measured_at=at),
    )
    assert manual.status_code == 201
    await connect(unit, member, "oura")
    result = await counted(client, unit, h, [reading(member, measured_at=at, overwrite=True)])
    assert result.json() == {
        "measurements": [],
        "skipped_cloud": 1,
        "skipped_invalid": 0,
        "skipped_stored": 0,
        "rejected": [],
    }
    listed = await client.get(
        f"/families/{unit}/measurements",
        headers=h,
        params={"member_id": member, "start": iso(ago(2))},
    )
    assert [(r["id"], r["value"]) for r in listed.json()] == [(manual.json()["id"], 81)]


async def test_batch_resolves_each_member_and_inherits_only_an_omitted_source(client):
    token, unit, member = await _ctx(client, "mixed-batch@example.com")
    h = _auth(token)
    other = (
        await client.post(
            f"/families/{unit}/members", headers=h, json={"display_name": "Other person"}
        )
    ).json()["id"]
    await connect(unit, member, "oura")
    inherited = reading(member)
    inherited.pop("source")
    result = await counted(
        client,
        unit,
        h,
        [
            inherited,
            reading(other, days_ago=2),
            reading(member, source="manual", days_ago=3),
        ],
        source="health_app",
    )
    assert result.status_code == 201, result.text
    assert result.json()["skipped_cloud"] == 1
    assert [(r["member_id"], r["source"]) for r in result.json()["measurements"]] == [
        (other, "health_app"),
        (member, "manual"),
    ]


async def test_connected_label_does_not_filter_single_measurement_or_file_import(client):
    token, unit, member = await _ctx(client, "nonplatform@example.com")
    h = _auth(token)
    await connect(unit, member, "oura")
    single = await client.post(
        f"/families/{unit}/measurements", headers=h, json=reading(member, source="device")
    )
    assert single.status_code == 201, single.text
    imported = await client.post(
        f"/families/{unit}/measurements/import",
        headers=h,
        data={"member_id": member, "fmt": "csv"},
        files={
            "file": (
                "history.csv",
                f"metric,value,unit,date\nweight,72,kg,{ago(1).date().isoformat()}\n".encode(),
                "text/csv",
            )
        },
    )
    assert imported.status_code == 201, imported.text
    assert imported.json()["created"] == 1


async def test_foreign_member_and_source_are_not_hidden_by_precedence(client):
    token, unit, member = await _ctx(client, "ownership-one@example.com")
    other_token, other_unit, other_member = await _ctx(client, "ownership-two@example.com")
    await connect(other_unit, other_member, "oura")
    for route in ("sleep-entries", "workout-sessions"):
        result = await client.post(
            f"/families/{unit}/{route}", headers=_auth(token), json=singleton(route, other_member)
        )
        assert result.status_code == 404
    source = await client.post(
        f"/families/{other_unit}/health-sources",
        headers=_auth(other_token),
        json={"member_id": other_member, "kind": "apple_health", "label": "Other phone"},
    )
    assert source.status_code == 201, source.text
    result = await client.post(
        f"/families/{unit}/measurements/batch",
        headers=_auth(token),
        json={"source_id": source.json()["id"], "measurements": [reading(member)]},
    )
    assert result.status_code == 404


async def test_preconnection_device_rows_are_not_retroactively_deleted(client):
    token, unit, member = await _ctx(client, "history-preserved@example.com")
    h = _auth(token)
    first = await client.post(
        f"/families/{unit}/measurements/batch", headers=h, json={"measurements": [reading(member)]}
    )
    assert first.status_code == 201
    await connect(unit, member, "oura")
    blocked = await counted(client, unit, h, [reading(member, overwrite=True)])
    assert blocked.json() == {
        "measurements": [],
        "skipped_cloud": 1,
        "skipped_invalid": 0,
        "skipped_stored": 0,
        "rejected": [],
    }
    history = await client.get(
        f"/families/{unit}/measurements",
        headers=h,
        params={"member_id": member, "start": iso(ago(2))},
    )
    assert [r["id"] for r in history.json()] == [first.json()[0]["id"]]


async def test_direct_connector_canonical_writes_remain_eligible(client):
    from app.models.measurement import MetricType, ObservationSource
    from app.security.principal import Principal
    from app.services.connector_activity import PulledNight, upsert_pulled_night
    from app.services.exercise import create_workout_session
    from app.services.measurement import MeasurementValue, create_measurement

    _, unit, member = await _ctx(client, "canonical-pull@example.com")
    await connect(unit, member, "oura")
    principal = Principal.worker("precedence-regression")
    wake = ago(1)
    async with db.SessionLocal() as session:
        measurement = await create_measurement(
            session,
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            metric_type=MetricType.heart_rate,
            unit="bpm",
            measured_at=wake,
            reading=MeasurementValue(value=60, value2=None, notes=None),
            principal=principal,
            source=ObservationSource.device,
            source_app="Oura",
        )
        night_status = await upsert_pulled_night(
            session,
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            provider="oura",
            night=PulledNight(
                start=wake - datetime.timedelta(hours=8),
                end=wake,
                tz_offset_min=0,
                duration_min=480,
                stages=[],
            ),
            principal=principal,
        )
        workout = await create_workout_session(
            session,
            family_id=uuid.UUID(unit),
            data={
                "member_id": uuid.UUID(member),
                "performed_on": wake.date(),
                "source": "oura",
                "source_app": "Oura",
                "activity_type": "running",
                "duration_min": 35,
            },
            principal=principal,
        )
        await session.commit()
    assert night_status == "created"
    assert measurement.source_app == workout["source_app"] == "Oura"


def test_batch_route_default_is_a_real_false_for_direct_callers():
    """/api/v1 calls batch_log_measurements directly; its default must not be a FieldInfo."""
    import inspect

    from app.api.measurement import batch_log_measurements

    assert (
        inspect.signature(batch_log_measurements).parameters["report_skipped_cloud"].default
        is False
    )


@pytest.fixture(params=["client", pytest.param("pg_client", marks=pytest.mark.pg)])
def writer_client(request):
    return request.getfixturevalue(request.param)


@pytest.mark.parametrize("separate_batches", [False, True])
async def test_uncovered_equal_writers_both_persist_and_retry_separately(
    writer_client, separate_batches
):
    """Different origins are separate facts, including identical values/times.
    Neither an in-batch replacement nor a later overwrite/retry may remove the other writer."""
    client = writer_client
    at = iso(ago(1))
    token, unit, member = await _ctx(client, f"equal-writers-{uuid.uuid4()}@example.com")
    h = _auth(token)
    rows = [
        reading(member, label=label, measured_at=at, overwrite=True)
        for label in ("Apple Health", "Samsung Health")
    ]
    url = f"/families/{unit}/measurements/batch"
    for group in [rows] if not separate_batches else [[r] for r in rows]:
        result = await client.post(url, headers=h, json={"measurements": group})
        assert result.status_code == 201, result.text
    listed = await client.get(
        f"/families/{unit}/measurements", headers=h, params={"member_id": member}
    )
    assert sorted((r["source_app"], r["value"]) for r in listed.json()) == [
        ("Apple Health", 60),
        ("Samsung Health", 60),
    ]
    samsung_id = next(r["id"] for r in listed.json() if r["source_app"] == "Samsung Health")
    # Same writer corrects then retries: only its own fact changes, no duplicate on retry.
    correction = {**rows[0], "value": 72}
    for _ in range(2):
        result = await client.post(url, headers=h, json={"measurements": [correction]})
        assert result.status_code == 201, result.text
    listed = await client.get(
        f"/families/{unit}/measurements", headers=h, params={"member_id": member}
    )
    assert sorted((r["source_app"], r["value"]) for r in listed.json()) == [
        ("Apple Health", 72),
        ("Samsung Health", 60),
    ]
    assert next(r["id"] for r in listed.json() if r["source_app"] == "Samsung Health") == samsung_id


@pytest.mark.parametrize("covered_first", [False, True])
async def test_covered_and_accepted_overwrites_preserve_the_manual_fact(
    writer_client, covered_first
):
    """Filtering precedes replacement; an accepted writer cannot delete a manual fact
    even when it carries the same origin label."""
    client = writer_client
    token, unit, member = await _ctx(client, f"manual-writer-{uuid.uuid4()}@example.com")
    h = _auth(token)
    at = iso(ago(1))
    manual = await client.post(
        f"/families/{unit}/measurements",
        headers=h,
        json=reading(member, label="Samsung Health", source="manual", value=81, measured_at=at),
    )
    assert manual.status_code == 201, manual.text
    await connect(unit, member, "oura")
    rows = [
        reading(member, label=label, measured_at=at, overwrite=True)
        for label in (("Oura", "Samsung Health") if covered_first else ("Samsung Health", "Oura"))
    ]
    result = await counted(client, unit, h, rows)
    assert result.status_code == 201, result.text
    assert result.json()["skipped_cloud"] == 1
    assert [r["source_app"] for r in result.json()["measurements"]] == ["Samsung Health"]
    listed = await client.get(
        f"/families/{unit}/measurements", headers=h, params={"member_id": member}
    )
    assert sorted((r["source"], r["source_app"], r["value"]) for r in listed.json()) == [
        ("health_app", "Samsung Health", 60),
        ("manual", "Samsung Health", 81),
    ]
    assert next(r["id"] for r in listed.json() if r["source"] == "manual") == manual.json()["id"]


async def test_disabled_connection_accepts_phone_measurements_and_singletons(client):
    token, unit, member = await _ctx(client, "disabled-upload@example.com")
    h = _auth(token)
    await connect(unit, member, "oura", "disabled")
    result = await counted(client, unit, h, [reading(member)])
    assert result.status_code == 201, result.text
    assert result.json()["skipped_cloud"] == 0
    assert len(result.json()["measurements"]) == 1
    for route in ("sleep-entries", "workout-sessions"):
        result = await client.post(
            f"/families/{unit}/{route}", headers=h, json=singleton(route, member)
        )
        assert result.status_code == 201, result.text


@pytest.mark.parametrize(
    "provider,status,error",
    [
        ("oura", "active", None),
        ("polar", "error", "Polar registration failed: HTTP 403"),
        ("oura", "error", "OAuth grant revoked: HTTP 401"),
    ],
    ids=["never-synced-oura", "failed-polar-registration", "revoked-grant"],
)
async def test_never_completed_pull_accepts_every_device_kind(client, provider, status, error):
    token, unit, member = await _ctx(client, f"never-pulled-{uuid.uuid4()}@example.com")
    row_id = await connect(unit, member, provider, status, synced_days_ago=None)
    await set_row(row_id, last_error=error)
    assert await coverage_for(unit, member) == {}
    label = LABELS[provider]
    response = await counted(client, unit, _auth(token), [reading(member, label=label)])
    assert response.status_code == 201, response.text
    assert response.json()["skipped_cloud"] == 0
    assert len(response.json()["measurements"]) == 1
    for route in ("sleep-entries", "workout-sessions"):
        response = await client.post(
            f"/families/{unit}/{route}",
            headers=_auth(token),
            json=singleton(route, member, label=label, days_ago=0),
        )
        assert response.status_code == 201, response.text
    await set_row(row_id, status="active", last_synced_at=ago(0.01), last_error=None)
    response = await counted(client, unit, _auth(token), [reading(member, label=label)])
    assert response.json()["skipped_cloud"] == 1
    definition = get_integration(provider)
    # A registration-anchored kind also needs registration_confirmed_at, which this row never got.
    assert await covered_kinds(unit, member, label) == set(definition.cloud_covers) - set(
        definition.registration_anchored
    )


@pytest.mark.parametrize(
    "provider,kind",
    # Strava is switched off in code and covers nothing; its floor stays pinned by the pure
    # test_new_kind_coverage_starts_no_earlier_than_connect_or_introduction.
    [("oura", "sleep"), ("oura", "workouts"), ("polar", "sleep")],
)
async def test_new_cloud_kinds_never_cover_before_their_introduction(client, provider, kind):
    from app.services.device_precedence import cloud_covered

    token, unit, member = await _ctx(client, f"kind-floor-{uuid.uuid4()}@example.com")
    await connect(unit, member, provider, connected_at=ago(200))
    coverage = await coverage_for(unit, member)
    floor = datetime.datetime(2026, 10, 9, tzinfo=datetime.UTC)
    label = LABELS[provider]
    assert coverage[label].kinds[kind] == floor
    assert not cloud_covered(
        coverage, source_app=label, kind=kind, at=floor - datetime.timedelta(microseconds=1)
    )
    assert cloud_covered(coverage, source_app=label, kind=kind, at=floor)
    route = "sleep-entries" if kind == "sleep" else "workout-sessions"
    for day, expected in [("2026-10-08", 201), ("2026-10-09", 409)]:
        date_key = "night_of" if kind == "sleep" else "performed_on"
        response = await client.post(
            f"/families/{unit}/{route}",
            headers=_auth(token),
            json=singleton(
                route,
                member,
                label=label,
                **{
                    date_key: day,
                    "sleep_end" if kind == "sleep" else "started_at": f"{day}T12:00:00Z",
                },
            ),
        )
        assert response.status_code == expected, response.text


@pytest.mark.parametrize("separate_batches", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
async def test_phone_routes_share_writer_identity_and_preserve_other_facts(
    writer_client, separate_batches, reverse
):
    client = writer_client
    token, unit, member = await _ctx(client, f"phone-writer-{uuid.uuid4()}@example.com")
    h = _auth(token)
    at = iso(ago(1))
    rows = [
        reading(
            member,
            label="Juggluco",
            measured_at=at,
            source=source,
            value=value,
            metric_type="blood_glucose",
            unit="mmol/L",
            overwrite=True,
        )
        for source, value in [("device", 5), ("health_app", 6)]
    ]
    if reverse:
        rows.reverse()
    for source, label in [("manual", "Juggluco"), ("lab_import", "Juggluco"), ("device", "xDrip")]:
        response = await client.post(
            f"/families/{unit}/measurements",
            headers=h,
            json={**rows[0], "source": source, "source_app": label, "value": 7, "overwrite": False},
        )
        assert response.status_code == 201, response.text
    for group in [rows] if not separate_batches else [[row] for row in rows]:
        response = await counted(client, unit, h, group)
        assert response.status_code == 201, response.text
    # A retry must still replace only this app's phone family.
    response = await counted(client, unit, h, [rows[-1]])
    assert response.status_code == 201, response.text
    response = await client.get(
        f"/families/{unit}/measurements", headers=h, params={"member_id": member}
    )
    assert sorted((r["source"], r["source_app"], r["value"]) for r in response.json()) == sorted(
        [
            (rows[-1]["source"], "Juggluco", rows[-1]["value"]),
            ("manual", "Juggluco", 7),
            ("lab_import", "Juggluco", 7),
            ("device", "xDrip", 7),
        ]
    )


async def test_error_fixture_releases_optional_workout_but_keeps_required_sleep(client):
    token, unit, member = await _ctx(client, "realistic-error@example.com")
    row_id = await connect(unit, member, "oura", "error")
    async with db.SessionLocal() as session:
        row = await session.get(Integration, row_id)
        assert row.last_error
    kinds = await covered_kinds(unit, member, "Oura")
    assert "sleep" in kinds and "workouts" not in kinds
    for route, expected in [("sleep-entries", 409), ("workout-sessions", 201)]:
        response = await client.post(
            f"/families/{unit}/{route}",
            headers=_auth(token),
            json=singleton(route, member, days_ago=0),
        )
        assert response.status_code == expected, response.text


async def test_accepted_overwrite_preserves_other_writers_packed_fact(client):
    """Applies to packed primary data as well as raw rows."""
    from tests.test_batch_overwrite_chunks import _item, _packed, _post
    from tests.test_measurement_compaction import _fetch_all, _norm_ts

    token, unit, member, day = await _packed(client)
    incoming = _item(member, day, source_app="Other app", value=7.2)
    await _post(client, token, unit, [incoming])
    await _post(client, token, unit, [incoming])  # retry replaces only the new writer
    readings = await _fetch_all(client, token, unit, member)
    matching = [
        r for r in readings if _norm_ts(r["measured_at"]) == _norm_ts(incoming["measured_at"])
    ]
    assert len(readings) == 31
    assert {(r["source_app"], r["value"]) for r in matching} == {(None, 5), ("Other app", 7.2)}


@pytest.mark.parametrize("source", ["device", "health_app"])
async def test_phone_route_overwrite_collapses_same_app_in_packed_history(client, source):
    from tests.test_batch_overwrite_chunks import _item, _post
    from tests.test_measurement_compaction import _compact, _day, _fetch_all, _norm_ts

    token, unit, member = await _ctx(client, f"packed-phone-{uuid.uuid4()}@example.com")
    day = _day(45)
    items = [
        _item(
            member,
            day,
            measured_at=iso(
                datetime.datetime.combine(day, datetime.time(6, i), tzinfo=datetime.UTC)
            ),
            overwrite=False,
            source=source,
            source_app="Juggluco",
        )
        for i in range(30)
    ]
    await _post(client, token, unit, items)
    await _compact(unit)
    manual = {**items[0], "source": "manual", "value": 8}
    other = {**items[0], "source_app": "xDrip", "value": 9}
    await _post(client, token, unit, [manual, other])
    correction = {
        **items[0],
        "source": "health_app" if source == "device" else "device",
        "overwrite": True,
        "value": 6,
    }
    for _ in range(2):
        await _post(client, token, unit, [correction])
    readings = await _fetch_all(client, token, unit, member)
    assert len(readings) == 32
    matching = [
        r for r in readings if _norm_ts(r["measured_at"]) == _norm_ts(items[0]["measured_at"])
    ]
    assert {(r["source"], r["source_app"], r["value"]) for r in matching} == {
        (correction["source"], "Juggluco", 6),
        ("manual", "Juggluco", 8),
        (source, "xDrip", 9),
    }


def _pairs(text: str, decl: str, pattern: str) -> dict[str, str]:
    # Anchored on the declaration keyword, so a comment or a longer name (IOS_…) never matches.
    block = re.search(
        r"(?:val|let|const)\s+" + decl + r"\b[^=]*=\s*(?:mapOf\(|\{|\[)([\s\S]*?)(?:\)\s*$|\}|\])",
        text,
        re.M,
    )
    assert block, f"declaration {decl} missing"
    return dict(re.findall(pattern, block.group(1)))


REGISTRY_LABELS = {d.provider: d.device_origins[0] for d in INTEGRATIONS if d.device_origins}
CLIENTS = {
    "web": (ROOT / "web/src/lib/integrations.ts", r'(\w+):\s*"([^"]+)"'),
    "android": (
        ROOT / "android/app/src/main/java/com/dossiermd/ui/IntegrationsScreen.kt",
        r'"(\w+)"\s+to\s+"([^"]+)"',
    ),
    "ios": (ROOT / "ios/DossierMD/Screens/IntegrationsScreen.swift", r'"(\w+)":\s*"([^"]+)"'),
}


@pytest.mark.parametrize("platform", sorted(CLIENTS))
def test_client_precedence_copy_matches_the_registry(platform):
    path, pattern = CLIENTS[platform]
    text = path.read_text()
    labels = _pairs(text, "CLOUD_PRECEDENCE_LABELS", pattern)
    kinds = _pairs(text, "CLOUD_PRECEDENCE_KINDS", pattern)
    from app.services.oauth_health import PROVIDER_LABELS

    assert labels == REGISTRY_LABELS == PROVIDER_LABELS
    assert set(kinds) == set(REGISTRY_LABELS)
    for provider, phrase in kinds.items():
        covers = get_integration(provider).cloud_covers
        # The copy names sleep / workouts / glucose exactly when the cloud covers them.
        assert ("sleep" in phrase) == ("sleep" in covers), (platform, provider)
        assert ("workouts" in phrase) == ("workouts" in covers), (platform, provider)
        assert ("glucose" in phrase) == ("blood_glucose" in covers), (platform, provider)
        # NOT_COVERED series stay out of the copy (Withings pulse, Polar SpO2-test HRV).
        heart_rate = re.search(r"(?<!resting )heart rate", phrase) is not None
        assert heart_rate == ("heart_rate" in covers), (platform, provider)
        assert ("HRV" in phrase) == ("hrv" in covers), (platform, provider)
        assert "steps" not in phrase and "calories" not in phrase, (platform, provider)
    assert "Readings skipped meanwhile can be restored with Re-import." in text


@pytest.mark.parametrize(
    "path",
    [
        "android/app/src/main/java/com/dossiermd/health/HealthConnectManager.kt",
        "ios/DossierMD/Health/HealthKitManager.swift",
    ],
)
def test_phones_never_send_a_night_as_a_reading(path):
    """A night goes up once, as a sleep entry. The iOS HealthKit reads have no test seam, so the
    source is the pin: no custom "sleep" reading beside the entry."""
    text = (ROOT / path).read_text()
    assert "readSleepSessions" in text
    assert re.search(
        r'(?:custom\(\s*|customMetric\s*[:=]\s*)"exercise"', text
    )  # the shape is right
    assert not re.search(r'(?:custom\(\s*|customMetric\s*[:=]\s*)"sleep"', text)


def test_phone_cloud_origin_label_sets_match_the_registry():
    expected = set(REGISTRY_LABELS.values())
    kotlin = (
        ROOT / "android/app/src/main/java/com/dossiermd/health/HealthConnectManager.kt"
    ).read_text()
    swift = (ROOT / "ios/DossierMD/Health/HealthKitManager.swift").read_text()
    for text in (kotlin, swift):
        block = re.search(
            r"(?:val|let)\s+CLOUD_ORIGIN_LABELS\b[^=]*=\s*(?:setOf\(|\[)([^)\]]*)", text
        )
        assert block and set(re.findall(r'"([^"]+)"', block.group(1))) == expected
