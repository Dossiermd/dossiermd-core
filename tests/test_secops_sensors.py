"""Sensors say what they can and cannot see, and never read green over a dead source."""

import datetime
import uuid
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy import delete

from app.config import get_settings
from app.models.secops import SecopsEvent
from app.schemas.secops import SecopsSensorOut
from app.security.kms import get_kms
from app.services.secops import sensors, state
from app.services.secops.constants import CLOCK_SKEW_S, TICK_STALE_S
from app.services.secops.sensors import (
    SENSORS,
    SensorReading,
    evaluate,
    load_readings,
    stored_readings,
)
from app.services.secops.signals import SignalKind
from tests.secops_helpers import flusher_alive

NOW = datetime.datetime(2026, 11, 6, 12, 0, tzinfo=datetime.UTC)
DB_SENSORS = ("db_activity", "db_copy", "db_roles", "db_stats", "audit_deletes", "decoy")
TICK_SENSORS = ("audit_tail", "unwrap_rollup")
SKEW = datetime.timedelta(seconds=CLOCK_SKEW_S)
FULL_BASELINE = {
    "taken_at": NOW.isoformat(),
    "decoy_scans": 0,
    "audit_deletes": 0,
    "audit_live": 10,
    "role_hash": "ab" * 32,
    "views": {"activity": True, "copy": True},
}


@pytest.fixture
def settings(monkeypatch):
    configured = get_settings()
    monkeypatch.setattr(configured, "secops_enabled", True)
    return configured


async def _fresh_tick(session, *, age_seconds=60, **fields):
    at = NOW - datetime.timedelta(seconds=age_seconds)
    await state.write_tick(session, {"last_tick_at": at.isoformat(), **fields})


def _signal(kind, *, age_seconds=30):
    at = NOW - datetime.timedelta(seconds=age_seconds)
    return SecopsEvent(
        bucket=at,
        dedupe_key=uuid.uuid4().bytes * 2,
        kind=kind.value,
        category="platform",
        attrs={},
        count=1,
        first_seen_at=at,
        last_seen_at=at,
        key_id="0" * 16,
    )


class _Redis:
    def __init__(self, *, down=False):
        self.down = down

    async def ping(self):
        if self.down:
            raise ConnectionError("redis down")
        return True


def _postgres(monkeypatch, *, decoy=True):
    monkeypatch.setattr(sensors, "_on_postgres", lambda _session: True)
    # The decoy table is one an extension registers; the core alone has none.
    registered = SimpleNamespace(table="registered_decoy") if decoy else None
    monkeypatch.setattr(sensors, "decoys", lambda: registered)


def test_registry_names_what_each_sensor_cannot_see():
    assert [spec.id for spec in SENSORS] == [
        "collector",
        "client_identity",
        "http",
        "audit_tail",
        "unwrap_rollup",
        "session_reuse",
        "db_activity",
        "db_copy",
        "db_roles",
        "db_stats",
        "audit_deletes",
        "decoy",
        "feeds",
        "kms",
        "kms_tripwires",
        "mail",
        "webhook",
        "heartbeat",
    ]
    assert all(spec.label and spec.cannot_see for spec in SENSORS)


def test_registry_copy_is_the_frozen_text():
    by_id = {spec.id: spec for spec in SENSORS}
    assert by_id["collector"].label == "Signal collector"
    assert by_id["client_identity"].cannot_see == (
        "Anything behind an unverified proxy: network fields stay empty. It reads what the API "
        "records, such as sign-ins, token use and probes, not its settings: stale until the "
        "first of those, then its last reading while none arrive"
    )
    assert by_id["db_activity"].cannot_see == (
        "Application names are chosen by the client, and another role's client with an "
        "empty name is hidden, so this is best effort"
    )
    assert by_id["feeds"].cannot_see == (
        "Addresses that are not on a list. Tor is counted, never tagged"
    )
    assert by_id["heartbeat"].cannot_see == "Nothing on-host. Pair it with an external alarm"


def test_audit_deletes_cannot_see_names_the_truncate_refill():
    assert {spec.id: spec for spec in SENSORS}["audit_deletes"].cannot_see == (
        "In-place edits to audit rows, a truncate refilled before the next reading, "
        "and anything on SQLite"
    )


def test_keepalive_sensors_admit_a_dead_process_behind_a_live_sibling():
    by_id = {spec.id: spec for spec in SENSORS}

    assert by_id["collector"].cannot_see == (
        "Signals lost if a process dies between flushes, and one dead process while a "
        "sibling of the same role still reports"
    )
    assert by_id["http"].cannot_see == (
        "Requests stopped at the edge before they reach the app, and one dead API process "
        "while a sibling still reports"
    )


async def test_every_sensor_is_reported_and_fits_the_dto(db_session, settings):
    readings = await evaluate(db_session, NOW, redis=None)

    assert list(readings) == [spec.id for spec in SENSORS]
    for spec in SENSORS:
        reading = readings[spec.id]
        SecopsSensorOut(
            id=spec.id,
            label=spec.label,
            state=reading.state,
            since=reading.since,
            cannot_see=spec.cannot_see,
        )


async def test_disabled_is_off_everywhere_and_reads_nothing(monkeypatch):
    def boom():
        raise AssertionError("a disabled instance must not reach the key service")

    monkeypatch.setattr(sensors, "get_kms", boom)

    readings = await evaluate(None, NOW, redis=None)

    assert {reading.state for reading in readings.values()} == {"off"}


async def test_session_reuse_is_off_in_prepare_mode(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "session_mode", "prepare")
    await _fresh_tick(db_session)

    assert (await evaluate(db_session, NOW, redis=None))["session_reuse"].state == "off"


async def test_session_reuse_follows_the_tick_in_enforce_mode(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "session_mode", "enforce")
    assert (await evaluate(db_session, NOW, redis=None))["session_reuse"].state == "stale"

    await _fresh_tick(db_session)
    assert (await evaluate(db_session, NOW, redis=None))["session_reuse"].state == "live"


async def test_db_sensors_unsupported_on_sqlite(db_session, settings):
    await _fresh_tick(db_session)
    await state.write_baseline(db_session, FULL_BASELINE)

    readings = await evaluate(db_session, NOW, redis=None)

    assert {readings[sensor].state for sensor in DB_SENSORS} == {"unsupported"}


async def test_db_sensors_live_on_a_fresh_baseline(db_session, settings, monkeypatch):
    _postgres(monkeypatch)
    await _fresh_tick(db_session)
    await state.write_baseline(db_session, FULL_BASELINE)

    readings = await evaluate(db_session, NOW, redis=None)

    assert {readings[sensor].state for sensor in DB_SENSORS} == {"live"}


async def test_without_a_registered_decoy_the_decoy_sensor_is_off(
    db_session, settings, monkeypatch
):
    _postgres(monkeypatch, decoy=False)
    await _fresh_tick(db_session)
    await state.write_baseline(db_session, {**FULL_BASELINE, "decoy_scans": None})

    readings = await evaluate(db_session, NOW, redis=None)

    assert readings["decoy"].state == "off"
    assert {readings[sensor].state for sensor in set(DB_SENSORS) - {"decoy"}} == {"live"}


async def test_db_sensors_stale_before_any_baseline(db_session, settings, monkeypatch):
    _postgres(monkeypatch)
    await _fresh_tick(db_session)

    readings = await evaluate(db_session, NOW, redis=None)

    assert {readings[sensor].state for sensor in DB_SENSORS} == {"stale"}


async def test_db_sensors_stale_when_the_tick_stopped(db_session, settings, monkeypatch):
    _postgres(monkeypatch)
    await _fresh_tick(db_session, age_seconds=TICK_STALE_S + 1)
    await state.write_baseline(db_session, FULL_BASELINE)

    readings = await evaluate(db_session, NOW, redis=None)

    assert {readings[sensor].state for sensor in DB_SENSORS} == {"stale"}


@pytest.mark.parametrize("value", [None, 7, "not a time", {"at": "x"}])
async def test_malformed_baseline_time_is_never_healthy(db_session, settings, monkeypatch, value):
    _postgres(monkeypatch)
    await _fresh_tick(db_session)
    await state.write_baseline(db_session, {**FULL_BASELINE, "taken_at": value})

    readings = await evaluate(db_session, NOW, redis=None)

    assert {readings[sensor].state for sensor in DB_SENSORS} == {"stale"}


async def test_db_sensors_stale_when_a_fresh_tick_stopped_reading_them(
    db_session, settings, monkeypatch
):
    _postgres(monkeypatch)
    await _fresh_tick(db_session)
    at_limit = NOW - datetime.timedelta(seconds=TICK_STALE_S)
    await state.write_baseline(db_session, {**FULL_BASELINE, "taken_at": at_limit.isoformat()})
    readings = await evaluate(db_session, NOW, redis=None)
    assert {readings[sensor].state for sensor in DB_SENSORS} == {"live"}

    old = at_limit - datetime.timedelta(seconds=1)
    await state.write_baseline(db_session, {**FULL_BASELINE, "taken_at": old.isoformat()})
    readings = await evaluate(db_session, NOW, redis=None)
    assert {readings[sensor].state for sensor in DB_SENSORS} == {"stale"}


@pytest.mark.parametrize(
    ("field", "unsupported"),
    [
        ("role_hash", {"db_roles"}),
        ("decoy_scans", {"db_stats", "decoy"}),
        ("audit_deletes", {"db_stats", "audit_deletes"}),
    ],
)
async def test_unreadable_view_is_unsupported(
    db_session, settings, monkeypatch, field, unsupported
):
    _postgres(monkeypatch)
    await _fresh_tick(db_session)
    await state.write_baseline(db_session, {**FULL_BASELINE, field: None})

    readings = await evaluate(db_session, NOW, redis=None)

    assert {sensor for sensor in DB_SENSORS if readings[sensor].state == "unsupported"} == (
        unsupported
    )
    assert {readings[sensor].state for sensor in set(DB_SENSORS) - unsupported} == {"live"}


async def test_views_decide_activity_and_copy(db_session, settings, monkeypatch):
    _postgres(monkeypatch)
    await _fresh_tick(db_session)

    await state.write_baseline(
        db_session, {**FULL_BASELINE, "views": {"activity": False, "copy": True}}
    )
    readings = await evaluate(db_session, NOW, redis=None)
    assert readings["db_activity"].state == "unsupported"
    assert readings["db_copy"].state == "live"

    await state.write_baseline(
        db_session, {**FULL_BASELINE, "views": {"activity": True, "copy": False}}
    )
    readings = await evaluate(db_session, NOW, redis=None)
    assert readings["db_activity"].state == "live"
    assert readings["db_copy"].state == "unsupported"

    await state.write_baseline(
        db_session, {key: value for key, value in FULL_BASELINE.items() if key != "views"}
    )
    readings = await evaluate(db_session, NOW, redis=None)
    assert readings["db_activity"].state == "unsupported"
    assert readings["db_copy"].state == "unsupported"


async def test_malformed_views_are_never_live(db_session, settings, monkeypatch):
    _postgres(monkeypatch)
    await _fresh_tick(db_session)
    await state.write_baseline(db_session, {**FULL_BASELINE, "views": "activity"})

    readings = await evaluate(db_session, NOW, redis=None)

    assert readings["db_activity"].state == "unsupported"
    assert readings["db_copy"].state == "unsupported"


async def test_recorded_unsupported_reads_unsupported_not_stale(db_session, settings, monkeypatch):
    _postgres(monkeypatch)
    await _fresh_tick(db_session)

    await state.write_baseline(db_session, {"unsupported": True, "taken_at": NOW.isoformat()})
    readings = await evaluate(db_session, NOW, redis=None)
    assert {readings[sensor].state for sensor in DB_SENSORS} == {"unsupported"}

    old = NOW - datetime.timedelta(seconds=TICK_STALE_S + 1)
    await state.write_baseline(db_session, {"unsupported": True, "taken_at": old.isoformat()})
    readings = await evaluate(db_session, NOW, redis=None)
    assert {readings[sensor].state for sensor in DB_SENSORS} == {"unsupported"}


async def test_feeds_off_when_not_configured(db_session, settings):
    assert (await evaluate(db_session, NOW, redis=None))["feeds"].state == "off"


async def test_feeds_stale_until_every_configured_feed_is_fresh(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_feeds", ["feodo", "tor"])
    assert (await evaluate(db_session, NOW, redis=None))["feeds"].state == "stale"

    await state.write_feed(db_session, "feodo", {"fetched_at": NOW.isoformat()})
    assert (await evaluate(db_session, NOW, redis=None))["feeds"].state == "stale"

    await state.write_feed(db_session, "tor", {"fetched_at": NOW.isoformat()})
    assert (await evaluate(db_session, NOW, redis=None))["feeds"].state == "live"


async def test_feeds_stale_after_three_missed_refreshes(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_feeds", ["drop", "tor"])
    old = NOW - datetime.timedelta(hours=18, seconds=1)
    await state.write_feed(db_session, "drop", {"fetched_at": old.isoformat()})
    await state.write_feed(db_session, "tor", {"fetched_at": NOW.isoformat()})

    assert (await evaluate(db_session, NOW, redis=None))["feeds"].state == "stale"


async def test_feeds_stale_on_a_time_from_the_future(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_feeds", ["drop", "tor"])
    ahead = NOW + datetime.timedelta(seconds=CLOCK_SKEW_S + 1)
    await state.write_feed(db_session, "drop", {"fetched_at": ahead.isoformat()})
    await state.write_feed(db_session, "tor", {"fetched_at": NOW.isoformat()})

    assert (await evaluate(db_session, NOW, redis=None))["feeds"].state == "stale"


async def test_webhook_off_when_unset(db_session, settings):
    assert (await evaluate(db_session, NOW, redis=None))["webhook"].state == "off"


@pytest.mark.parametrize(
    ("url", "secret"),
    [
        ("http://hooks.example.com/x", "s" * 32),
        ("https://hooks.example.com/x", "short"),
        ("https://hooks.example.com/x", " " * 40),
    ],
)
async def test_webhook_blind_when_the_sender_would_refuse(
    db_session, settings, monkeypatch, url, secret
):
    monkeypatch.setattr(settings, "secops_webhook_url", SecretStr(url))
    monkeypatch.setattr(settings, "secops_webhook_secret", SecretStr(secret))

    assert (await evaluate(db_session, NOW, redis=None))["webhook"].state == "blind"


async def test_webhook_degraded_only_when_the_last_post_failed(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_webhook_url", SecretStr("https://hooks.example.com/x"))
    monkeypatch.setattr(settings, "secops_webhook_secret", SecretStr("s" * 32))
    earlier, later = (NOW - datetime.timedelta(minutes=9)).isoformat(), NOW.isoformat()
    assert (await evaluate(db_session, NOW, redis=None))["webhook"].state == "live"

    await state.write_notify(
        db_session, {"last_webhook_ok_at": earlier, "last_webhook_failed_at": later}
    )
    assert (await evaluate(db_session, NOW, redis=None))["webhook"].state == "degraded"

    await state.write_notify(
        db_session, {"last_webhook_ok_at": later, "last_webhook_failed_at": earlier}
    )
    assert (await evaluate(db_session, NOW, redis=None))["webhook"].state == "live"


async def test_heartbeat_follows_the_tick(db_session, settings, monkeypatch):
    assert (await evaluate(db_session, NOW, redis=None))["heartbeat"].state == "off"

    monkeypatch.setattr(settings, "secops_heartbeat_url", SecretStr("https://hc.example.com/ping"))
    assert (await evaluate(db_session, NOW, redis=None))["heartbeat"].state == "stale"

    await _fresh_tick(db_session)
    assert (await evaluate(db_session, NOW, redis=None))["heartbeat"].state == "live"


async def test_heartbeat_blind_when_the_url_is_unusable(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_heartbeat_url", SecretStr("http://hc.example.com/ping"))
    await _fresh_tick(db_session)

    assert (await evaluate(db_session, NOW, redis=None))["heartbeat"].state == "blind"


async def test_heartbeat_reads_degraded_when_the_last_ping_failed(
    db_session, settings, monkeypatch
):
    monkeypatch.setattr(settings, "secops_heartbeat_url", SecretStr("https://hc.example.com/ping"))
    earlier, later = (NOW - datetime.timedelta(minutes=9)).isoformat(), NOW.isoformat()

    await _fresh_tick(db_session, last_heartbeat_failed_at=later)
    assert (await evaluate(db_session, NOW, redis=None))["heartbeat"].state == "degraded"

    await _fresh_tick(db_session, last_heartbeat_ok_at=earlier, last_heartbeat_failed_at=later)
    assert (await evaluate(db_session, NOW, redis=None))["heartbeat"].state == "degraded"


async def test_heartbeat_recovers_on_a_newer_success(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_heartbeat_url", SecretStr("https://hc.example.com/ping"))
    earlier, later = (NOW - datetime.timedelta(minutes=9)).isoformat(), NOW.isoformat()

    await _fresh_tick(db_session, last_heartbeat_ok_at=later, last_heartbeat_failed_at=earlier)

    assert (await evaluate(db_session, NOW, redis=None))["heartbeat"].state == "live"


async def test_a_stopped_tick_outranks_a_failed_ping(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_heartbeat_url", SecretStr("https://hc.example.com/ping"))
    await _fresh_tick(
        db_session, age_seconds=TICK_STALE_S + 1, last_heartbeat_failed_at=NOW.isoformat()
    )

    assert (await evaluate(db_session, NOW, redis=None))["heartbeat"].state == "stale"


async def test_mail_off_on_the_console_backend(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "email_backend", "console")

    assert (await evaluate(db_session, NOW, redis=None))["mail"].state == "off"


async def test_mail_degraded_after_a_denial_until_a_digest_lands(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "email_backend", "smtp")
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    earlier, later = (NOW - datetime.timedelta(minutes=9)).isoformat(), NOW.isoformat()
    assert (await evaluate(db_session, NOW, redis=None))["mail"].state == "live"

    await state.write_notify(db_session, {"last_digest_at": earlier, "last_denied_at": later})
    assert (await evaluate(db_session, NOW, redis=None))["mail"].state == "degraded"

    await state.write_notify(db_session, {"last_digest_at": later, "last_denied_at": earlier})
    assert (await evaluate(db_session, NOW, redis=None))["mail"].state == "live"


async def test_mail_reads_degraded_when_the_last_digest_failed(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "email_backend", "smtp")
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    earlier, later = (NOW - datetime.timedelta(minutes=9)).isoformat(), NOW.isoformat()

    await state.write_notify(
        db_session, {"last_digest_at": earlier, "last_digest_failed_at": later}
    )
    assert (await evaluate(db_session, NOW, redis=None))["mail"].state == "degraded"

    await state.write_notify(db_session, {"last_digest_failed_at": later})
    assert (await evaluate(db_session, NOW, redis=None))["mail"].state == "degraded"

    await state.write_notify(
        db_session, {"last_digest_at": later, "last_digest_failed_at": earlier}
    )
    assert (await evaluate(db_session, NOW, redis=None))["mail"].state == "live"


async def test_mail_degraded_when_a_denial_follows_an_older_failure(
    db_session, settings, monkeypatch
):
    monkeypatch.setattr(settings, "email_backend", "smtp")
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    at = [(NOW - datetime.timedelta(minutes=minutes)).isoformat() for minutes in (9, 6, 3)]

    await state.write_notify(
        db_session,
        {"last_digest_failed_at": at[0], "last_digest_at": at[1], "last_denied_at": at[2]},
    )

    assert (await evaluate(db_session, NOW, redis=None))["mail"].state == "degraded"


FAR_FUTURE = "2031-01-01T00:00:00+00:00"


@pytest.mark.parametrize(
    ("ok", "failed", "expected"),
    [
        (FAR_FUTURE, NOW.isoformat(), "degraded"),
        (NOW.isoformat(), FAR_FUTURE, "live"),
        ((NOW + SKEW).isoformat(), NOW.isoformat(), "live"),
        ((NOW + SKEW + datetime.timedelta(seconds=1)).isoformat(), NOW.isoformat(), "degraded"),
    ],
)
async def test_heartbeat_ignores_a_stamp_from_the_future(
    db_session, settings, monkeypatch, ok, failed, expected
):
    monkeypatch.setattr(settings, "secops_heartbeat_url", SecretStr("https://hc.example.com/ping"))

    await _fresh_tick(db_session, last_heartbeat_ok_at=ok, last_heartbeat_failed_at=failed)

    assert (await evaluate(db_session, NOW, redis=None))["heartbeat"].state == expected


@pytest.mark.parametrize(
    ("notify", "expected"),
    [
        ({"last_digest_at": FAR_FUTURE, "last_digest_failed_at": NOW.isoformat()}, "degraded"),
        ({"last_digest_at": FAR_FUTURE, "last_denied_at": NOW.isoformat()}, "degraded"),
        ({"last_digest_at": NOW.isoformat(), "last_digest_failed_at": FAR_FUTURE}, "live"),
        ({"last_digest_at": NOW.isoformat(), "last_denied_at": FAR_FUTURE}, "live"),
    ],
)
async def test_mail_ignores_a_stamp_from_the_future(
    db_session, settings, monkeypatch, notify, expected
):
    monkeypatch.setattr(settings, "email_backend", "smtp")
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")

    await state.write_notify(db_session, notify)

    assert (await evaluate(db_session, NOW, redis=None))["mail"].state == expected


@pytest.mark.parametrize(
    ("ok", "failed", "expected"),
    [(FAR_FUTURE, NOW.isoformat(), "degraded"), (NOW.isoformat(), FAR_FUTURE, "live")],
)
async def test_webhook_ignores_a_stamp_from_the_future(
    db_session, settings, monkeypatch, ok, failed, expected
):
    monkeypatch.setattr(settings, "secops_webhook_url", SecretStr("https://hooks.example.com/x"))
    monkeypatch.setattr(settings, "secops_webhook_secret", SecretStr("s" * 32))

    await state.write_notify(
        db_session, {"last_webhook_ok_at": ok, "last_webhook_failed_at": failed}
    )

    assert (await evaluate(db_session, NOW, redis=None))["webhook"].state == expected


def _network_row(*, age_seconds=30, kind=SignalKind.LOGIN_SUCCESS, bucket_seconds=60):
    """A row the API wrote with a verified address: only a verified identity gets a hash."""
    row = _signal(kind, age_seconds=age_seconds)
    row.category = "account"
    row.network_hash = uuid.uuid4().bytes * 2
    row.bucket = row.last_seen_at - datetime.timedelta(seconds=bucket_seconds - 60)
    return row


async def _identity(session, *, held=None):
    if held is not None:
        await _fresh_tick(session, sensors={"client_identity": {"state": held}})
    return (await evaluate(session, NOW, redis=None))["client_identity"].state


async def test_client_identity_is_unproven_with_no_row_either_way(db_session, settings):
    """Nothing the API recorded says which: an API unverified by design must not read live."""
    assert await _identity(db_session) == "stale"


async def test_client_identity_live_from_a_verified_row_behind_the_workers_own_mode(
    db_session, settings, monkeypatch
):
    """The tick runs in the worker, which both deployments pin to `unverified_proxy`."""
    monkeypatch.setattr(settings, "client_ip_mode", "unverified_proxy")
    db_session.add(_network_row())

    assert await _identity(db_session) == "live"


async def test_client_identity_live_when_direct(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "client_ip_mode", "direct")
    db_session.add(_network_row())

    assert await _identity(db_session) == "live"


async def test_client_identity_blind_from_another_process_row(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "client_ip_mode", "unverified_proxy")
    db_session.add(_signal(SignalKind.SENSOR_IDENTITY_BLIND))

    assert await _identity(db_session) == "blind"


async def test_a_blind_report_outranks_a_verified_row(db_session, settings):
    db_session.add_all([_network_row(), _signal(SignalKind.SENSOR_IDENTITY_BLIND)])

    assert await _identity(db_session, held="live") == "blind"


@pytest.mark.parametrize("held", ["live", "blind"])
async def test_a_quiet_spell_keeps_the_last_reading(db_session, settings, held):
    """No sign-in for five minutes proves nothing, so a blind API never flips back to live."""
    assert await _identity(db_session, held=held) == held


@pytest.mark.parametrize("held", ["stale", "off", "degraded"])
async def test_a_quiet_spell_after_no_proof_stays_unproven(db_session, settings, held):
    assert await _identity(db_session, held=held) == "stale"


async def test_a_verified_row_ends_a_blind_reading(db_session, settings):
    db_session.add(_network_row())

    assert await _identity(db_session, held="blind") == "live"


async def test_an_hourly_row_seen_just_now_is_proof(db_session, settings):
    db_session.add(_network_row(kind=SignalKind.PAT_USED, bucket_seconds=3600))

    assert await _identity(db_session) == "live"


@pytest.mark.parametrize("age_seconds", [301, -CLOCK_SKEW_S - 1])
async def test_a_verified_row_outside_the_window_is_no_proof(db_session, settings, age_seconds):
    db_session.add(_network_row(age_seconds=age_seconds))

    assert await _identity(db_session, held="blind") == "blind"


async def test_collector_degraded_from_another_process_row(db_session, settings):
    db_session.add(_signal(SignalKind.SENSOR_COLLECTOR_DEGRADED))

    readings = await evaluate(db_session, NOW, redis=None)

    assert readings["collector"].state == "degraded"
    assert readings["http"].state == "degraded"


async def test_an_old_degradation_row_has_lapsed(db_session, settings):
    await flusher_alive(db_session, NOW)
    db_session.add(_signal(SignalKind.SENSOR_COLLECTOR_DEGRADED, age_seconds=301))

    readings = await evaluate(db_session, NOW, redis=None)

    assert readings["collector"].state == "live"
    assert readings["http"].state == "live"


async def test_no_keepalive_is_never_live(db_session, settings):
    readings = await evaluate(db_session, NOW, redis=None)

    assert readings["collector"].state == "degraded"
    assert readings["http"].state == "degraded"


async def test_collector_degraded_when_the_api_keepalive_stops(db_session, settings):
    dead = NOW - datetime.timedelta(seconds=301)
    at_limit = NOW - datetime.timedelta(seconds=300)

    await flusher_alive(db_session, at_limit)
    readings = await evaluate(db_session, NOW, redis=None)
    assert readings["collector"].state == "live"
    assert readings["http"].state == "live"

    await db_session.execute(delete(SecopsEvent))
    await flusher_alive(db_session, dead, roles=("api",))
    await flusher_alive(db_session, NOW, roles=("worker",))
    readings = await evaluate(db_session, NOW, redis=None)
    assert readings["collector"].state == "degraded"
    assert readings["http"].state == "degraded"

    await db_session.execute(delete(SecopsEvent))
    await flusher_alive(db_session, NOW, roles=("api",))
    await flusher_alive(db_session, dead, roles=("worker",))
    readings = await evaluate(db_session, NOW, redis=None)
    assert readings["collector"].state == "degraded"
    assert readings["http"].state == "live"


async def test_keepalive_older_than_its_hourly_bucket_start_still_counts(db_session, settings):
    last_seen = datetime.datetime(2026, 11, 6, 12, 59, 59, tzinfo=datetime.UTC)
    read_at = last_seen + datetime.timedelta(seconds=299)
    await flusher_alive(db_session, last_seen)

    readings = await evaluate(db_session, read_at, redis=None)

    assert readings["collector"].state == "live"
    assert readings["http"].state == "live"


async def test_a_keepalive_from_the_future_does_not_count(db_session, settings):
    """One process with a wrong clock must not hold the sensor live after it dies."""
    ahead = NOW + datetime.timedelta(seconds=CLOCK_SKEW_S + 1)
    await flusher_alive(db_session, ahead)

    assert (await evaluate(db_session, NOW, redis=None))["collector"].state == "degraded"


async def test_redis_outage_degrades_the_collector(db_session, settings):
    await flusher_alive(db_session, NOW)
    readings = await evaluate(db_session, NOW, redis=_Redis(down=True))

    assert readings["collector"].state == "degraded"
    assert readings["http"].state == "live"


async def test_redis_answering_leaves_the_collector_live(db_session, settings):
    await flusher_alive(db_session, NOW)

    assert (await evaluate(db_session, NOW, redis=_Redis()))["collector"].state == "live"


@pytest.mark.parametrize("sensor", TICK_SENSORS)
async def test_no_tick_ever_is_stale_never_live(db_session, settings, sensor):
    assert (await evaluate(db_session, NOW, redis=None))[sensor].state == "stale"


@pytest.mark.parametrize("sensor", TICK_SENSORS)
async def test_tick_sensors_go_stale_past_the_limit(db_session, settings, sensor):
    await _fresh_tick(db_session, age_seconds=TICK_STALE_S)
    assert (await evaluate(db_session, NOW, redis=None))[sensor].state == "live"

    await _fresh_tick(db_session, age_seconds=TICK_STALE_S + 1)
    assert (await evaluate(db_session, NOW, redis=None))[sensor].state == "stale"


@pytest.mark.parametrize("value", [None, 7, "not a time", {"at": "x"}])
async def test_malformed_tick_time_is_never_healthy(db_session, settings, value):
    await state.write_tick(db_session, {"last_tick_at": value})

    assert (await evaluate(db_session, NOW, redis=None))["audit_tail"].state == "stale"


async def test_a_tick_from_the_future_is_not_fresh(db_session, settings, monkeypatch):
    _postgres(monkeypatch)
    ahead = NOW + datetime.timedelta(days=30)
    await state.write_tick(db_session, {"last_tick_at": ahead.isoformat()})
    await state.write_baseline(db_session, {**FULL_BASELINE, "taken_at": ahead.isoformat()})

    readings = await evaluate(db_session, NOW, redis=None)

    assert {readings[sensor].state for sensor in (*TICK_SENSORS, *DB_SENSORS)} == {"stale"}


async def test_a_clock_slightly_ahead_is_still_fresh(db_session, settings, monkeypatch):
    _postgres(monkeypatch)
    ahead = NOW + datetime.timedelta(seconds=CLOCK_SKEW_S)
    await state.write_tick(db_session, {"last_tick_at": ahead.isoformat()})
    await state.write_baseline(db_session, {**FULL_BASELINE, "taken_at": ahead.isoformat()})

    readings = await evaluate(db_session, NOW, redis=None)

    assert {readings[sensor].state for sensor in (*TICK_SENSORS, *DB_SENSORS)} == {"live"}


async def test_naive_tick_time_reads_as_utc(db_session, settings):
    naive = (NOW - datetime.timedelta(seconds=60)).replace(tzinfo=None)
    await state.write_tick(db_session, {"last_tick_at": naive.isoformat()})

    assert (await evaluate(db_session, NOW, redis=None))["audit_tail"].state == "live"


async def test_kms_round_trip_blind_on_outage(db_session, settings, monkeypatch):
    assert (await evaluate(db_session, NOW, redis=None))["kms"].state == "live"

    async def boom(*_args, **_kwargs):
        raise ConnectionError("kms down")

    monkeypatch.setattr(get_kms(), "wrap_async", boom)

    assert (await evaluate(db_session, NOW, redis=None))["kms"].state == "blind"


async def test_kms_unwrap_outage_is_blind(db_session, settings, monkeypatch):
    async def boom(*_args, **_kwargs):
        raise ConnectionError("kms down")

    monkeypatch.setattr(get_kms(), "unwrap_async", boom)

    assert (await evaluate(db_session, NOW, redis=None))["kms"].state == "blind"


async def test_kms_wrong_answer_is_blind(db_session, settings, monkeypatch):
    async def wrong(*_args, **_kwargs):
        return b"\0" * 32

    monkeypatch.setattr(get_kms(), "unwrap_async", wrong)

    assert (await evaluate(db_session, NOW, redis=None))["kms"].state == "blind"


async def test_a_read_failure_propagates(settings):
    class Broken:
        async def get(self, *_args, **_kwargs):
            raise RuntimeError("database down")

        def get_bind(self):
            raise RuntimeError("database down")

    with pytest.raises(RuntimeError, match="database down"):
        await evaluate(Broken(), NOW, redis=None)


async def test_since_survives_an_unchanged_state(db_session, settings):
    held = NOW - datetime.timedelta(hours=2)
    await _fresh_tick(
        db_session,
        sensors={"audit_tail": {"state": "live", "since": held.isoformat()}},
    )

    assert (await evaluate(db_session, NOW, redis=None))["audit_tail"] == SensorReading(
        "live", held
    )


async def test_since_moves_when_the_state_changes(db_session, settings):
    held = NOW - datetime.timedelta(hours=2)
    await _fresh_tick(
        db_session,
        sensors={"audit_tail": {"state": "stale", "since": held.isoformat()}},
    )

    assert (await evaluate(db_session, NOW, redis=None))["audit_tail"] == SensorReading("live", NOW)


async def test_since_of_a_dead_tick_is_when_it_went_stale(db_session, settings, monkeypatch):
    monkeypatch.setattr(settings, "secops_heartbeat_url", SecretStr("https://hc.example.com/ping"))
    last_tick = NOW - datetime.timedelta(days=2)
    await state.write_tick(
        db_session,
        {
            "last_tick_at": last_tick.isoformat(),
            "sensors": {"audit_tail": {"state": "live", "since": last_tick.isoformat()}},
        },
    )
    went_stale = last_tick + datetime.timedelta(seconds=TICK_STALE_S)

    for read_at in (NOW, NOW + datetime.timedelta(hours=1)):
        readings = await evaluate(db_session, read_at, redis=None)
        assert readings["audit_tail"] == SensorReading("stale", went_stale)
        assert readings["heartbeat"] == SensorReading("stale", went_stale)


async def test_since_keeps_the_stored_start_of_an_outage(db_session, settings):
    held = NOW - datetime.timedelta(days=9)
    await _fresh_tick(
        db_session,
        age_seconds=2 * 86400,
        sensors={"audit_tail": {"state": "stale", "since": held.isoformat()}},
    )

    assert (await evaluate(db_session, NOW, redis=None))["audit_tail"] == SensorReading(
        "stale", held
    )


async def test_since_survives_the_largest_stored_time(db_session, settings):
    await state.write_tick(db_session, {"last_tick_at": "9999-12-31T23:59:59+00:00"})

    assert (await evaluate(db_session, NOW, redis=None))["audit_tail"] == SensorReading(
        "stale", NOW
    )


async def test_one_malformed_stored_state_cannot_stop_evaluation(db_session, settings):
    await flusher_alive(db_session, NOW)
    await state.write_tick(db_session, {"sensors": {"http": {"state": {"a": 1}}}})

    assert (await evaluate(db_session, NOW, redis=None))["http"].state == "live"


async def test_stored_readings_are_the_ticks_map(db_session, settings):
    held = NOW - datetime.timedelta(hours=2)
    await _fresh_tick(
        db_session,
        sensors={spec.id: {"state": "degraded", "since": held.isoformat()} for spec in SENSORS},
    )

    readings = await stored_readings(db_session, NOW)

    assert list(readings) == [spec.id for spec in SENSORS]
    assert set(readings.values()) == {SensorReading("degraded", held)}


async def test_stored_readings_read_stale_once_the_tick_is_stale(db_session, settings):
    last_tick = NOW - datetime.timedelta(seconds=TICK_STALE_S + 1)
    await state.write_tick(
        db_session,
        {
            "last_tick_at": last_tick.isoformat(),
            "sensors": {spec.id: {"state": "live", "since": None} for spec in SENSORS},
        },
    )
    went_stale = last_tick + datetime.timedelta(seconds=TICK_STALE_S)

    for read_at in (NOW, NOW + datetime.timedelta(hours=1)):
        readings = await stored_readings(db_session, read_at)
        assert list(readings) == [spec.id for spec in SENSORS]
        assert set(readings.values()) == {SensorReading("stale", went_stale)}


async def test_stored_readings_with_no_tick_read_stale(db_session, settings):
    readings = await stored_readings(db_session, NOW)

    assert list(readings) == [spec.id for spec in SENSORS]
    assert set(readings.values()) == {SensorReading("stale", None)}


@pytest.mark.parametrize("value", [7, "not a time", "9999-12-31T23:59:59+00:00"])
async def test_stored_readings_never_trust_a_bad_tick_time(db_session, settings, value):
    await state.write_tick(
        db_session,
        {
            "last_tick_at": value,
            "sensors": {spec.id: {"state": "live", "since": None} for spec in SENSORS},
        },
    )

    assert set((await stored_readings(db_session, NOW)).values()) == {SensorReading("stale", None)}


async def test_stored_readings_off_when_disabled():
    readings = await stored_readings(None, NOW)

    assert list(readings) == [spec.id for spec in SENSORS]
    assert set(readings.values()) == {SensorReading("off", None)}


async def test_a_sensor_missing_from_the_map_reads_stale(db_session, settings):
    await _fresh_tick(
        db_session, sensors={"collector": {"state": "live", "since": NOW.isoformat()}}
    )

    readings = await stored_readings(db_session, NOW)

    assert readings["collector"] == SensorReading("live", NOW)
    assert readings["heartbeat"] == SensorReading("stale", None)
    assert list(readings) == [spec.id for spec in SENSORS]


async def test_stored_readings_do_no_kms_round_trip(db_session, settings, monkeypatch):
    # A recorder, not a raise: `_kms_answers` swallows every Exception as the sensor's own state.
    reached = []
    probe = sensors._kms_answers

    async def recording_probe():
        reached.append("_kms_answers")
        return await probe()

    monkeypatch.setattr(sensors, "_kms_answers", recording_probe)
    monkeypatch.setattr(sensors, "get_kms", lambda: reached.append("get_kms"))
    await _fresh_tick(db_session, sensors={"kms": {"state": "live", "since": NOW.isoformat()}})

    readings = await stored_readings(db_session, NOW)

    assert reached == []
    assert readings["kms"] == SensorReading("live", NOW)


def test_is_fresh_applies_the_future_time_rule():
    skew = datetime.timedelta(seconds=CLOCK_SKEW_S)
    limit = datetime.timedelta(seconds=TICK_STALE_S)

    assert sensors.is_fresh(NOW + skew, NOW, TICK_STALE_S)
    assert sensors.is_fresh(NOW - limit, NOW, TICK_STALE_S)
    assert not sensors.is_fresh(NOW + skew + datetime.timedelta(seconds=1), NOW, TICK_STALE_S)
    assert not sensors.is_fresh(NOW - limit - datetime.timedelta(seconds=1), NOW, TICK_STALE_S)
    assert not sensors.is_fresh(None, NOW, TICK_STALE_S)


def test_load_readings_skips_what_it_cannot_trust():
    held = NOW.isoformat()

    assert load_readings(
        {
            "good": {"state": "live", "since": held},
            "no_since": {"state": "off", "since": None},
            "bad_state": {"state": "green", "since": held},
            "list_state": {"state": ["live"], "since": held},
            "dict_state": {"state": {"a": 1}, "since": held},
            "bad_shape": "live",
        }
    ) == {"good": SensorReading("live", NOW), "no_since": SensorReading("off", None)}
    assert load_readings(None) == {}


# --- The key service tripwires ---------------------------------------------------------------

SPLIT_POSTURE = {
    "split_tokens": True,
    "canaries_configured": True,
    "spread_alert_on": True,
    "spread_limit_on": False,
}
BOOT = {"boot_id": "a" * 32}
TAKEN = {"taken_at": NOW.isoformat()}
READ_OK = {"read_state": "ok", **BOOT, **TAKEN, "posture": SPLIT_POSTURE}
READ_SHARED = READ_OK | {"posture": {"split_tokens": False}}
NO_CANARY = READ_OK | {"posture": SPLIT_POSTURE | {"canaries_configured": False}}
SPREAD_ALERT_OFF = READ_OK | {"posture": SPLIT_POSTURE | {"spread_alert_on": False}}
OLD_READ = READ_OK | {"taken_at": (NOW - datetime.timedelta(seconds=TICK_STALE_S + 1)).isoformat()}


def test_tripwires_cannot_see_is_pinned():
    assert {spec.id: spec for spec in SENSORS}["kms_tripwires"].cannot_see == (
        "A sweep that picks units by their members or data, which skips every canary, when it "
        "stays below the threshold or runs under the worker's key access, including work a "
        "compromised API queues for it, and alarms in the seconds before a kms restart"
    )


@pytest.mark.parametrize(
    ("backend", "baseline", "expected"),
    [
        ("service", READ_OK, "live"),
        ("service", READ_SHARED, "degraded"),
        ("service", NO_CANARY, "degraded"),
        ("service", SPREAD_ALERT_OFF, "degraded"),
        ("service", READ_OK | {"posture": {"split_tokens": True}}, "degraded"),
        ("service", OLD_READ, "degraded"),
        ("service", {"read_state": "failed"}, "degraded"),
        ("service", READ_OK | {"read_state": "failed"}, "degraded"),
        ("service", READ_OK | {"read_state": "absent"}, "degraded"),
        ("service", {"read_state": "absent"}, "unsupported"),
        ("service", {}, "degraded"),
        ("local", {}, "unsupported"),
        ("local", READ_OK, "unsupported"),
    ],
)
async def test_tripwires_state(db_session, settings, monkeypatch, backend, baseline, expected):
    monkeypatch.setattr(settings, "kms_backend", backend)
    await state.write_kms(db_session, baseline)

    readings = await evaluate(db_session, NOW, redis=None)

    assert readings["kms_tripwires"].state == expected


async def test_tripwires_read_off_with_the_switch_off(db_session):
    await state.write_kms(db_session, READ_OK)

    readings = await evaluate(db_session, NOW, redis=None)

    assert readings["kms_tripwires"] == SensorReading("off", None)


async def test_the_kms_sensor_stays_a_pure_round_trip(db_session, settings, monkeypatch):
    """A refused report must not read as a dead key service."""

    class Answers:
        async def wrap_async(self, dek, *, aad):
            return dek

        async def unwrap_async(self, wrapped, *, aad):
            return wrapped

    monkeypatch.setattr(sensors, "get_kms", Answers)
    monkeypatch.setattr(settings, "kms_backend", "service")
    await state.write_kms(db_session, {"read_state": "failed"})

    readings = await evaluate(db_session, NOW, redis=None)

    assert readings["kms"].state == "live"
    assert readings["kms_tripwires"].state == "degraded"


async def test_a_dead_tick_reads_the_tripwires_stale(db_session, settings):
    readings = await sensors.stored_readings(db_session, NOW)

    assert readings["kms_tripwires"].state == "stale"
