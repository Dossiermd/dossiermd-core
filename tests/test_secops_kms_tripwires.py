"""The key-service tripwires: the report, its deltas, its rules and the off-host alarm."""

import ast
import asyncio
import copy
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import delete, select

from app import db
from app.config import get_settings
from app.models.instance_setting import InstanceSetting
from app.models.secops import SecopsAlert, SecopsEvent, SecopsMute
from app.security import exec_guard
from app.security.kms import ServiceKMS
from app.services.secops import (
    collector,
    detectors,
    engine,
    kms_alarm,
    kms_tripwires,
    mutes,
    notify,
    pseudonym,
    sensors,
    state,
)
from app.services.secops.detectors import TickContext, Window
from app.services.secops.engine import run_tick
from app.services.secops.kms_tripwires import KmsDeltas, Report
from app.services.secops.rules import RULE_BY_ID
from tests.secops_helpers import alerts, tick_now

pytestmark = pytest.mark.usefixtures("secops_on")

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
BOOT = "a" * 32
OTHER_BOOT = "b" * 32
CANARY = "exfil.key_canary"
SWEEP = "exfil.key_sweep"
CANARY_KIND = "kms.canary_unwrap"
SWEEP_KIND = "kms.key_sweep"
EXEC_KIND = "exec.unexpected"
TRIPWIRE_KIND = "runtime.unexpected"
KEY = "secops_kms_baseline"
WEBHOOK = "https://hooks.example.com/kms"
SECRET = "s" * 32
ALL_ON = {
    "split_tokens": True,
    "canaries_configured": True,
    "spread_alert_on": True,
    "spread_limit_on": False,
}


def raw(*, boot=BOOT, canary=None, spread=None, spread_limit=None, config=None) -> dict:
    return {
        "boot_id": boot,
        "canary": {"api": 0, "worker": 0, "app": 0, **(canary or {})},
        "spread": {"family": 0, "totp": 0, "inbound_address": 0, "other": 0, **(spread or {})},
        "spread_limit": {"family": 0, **(spread_limit or {})},
        "config": config or ALL_ON,
    }


def shared(*, boot=BOOT, canary=None) -> dict:
    return {
        "boot_id": boot,
        "canary": {"api": 0, "worker": 0, "app": 0, **(canary or {})},
        "config": {"split_tokens": False},
    }


def report(**fields) -> Report:
    return kms_tripwires.parse_report(raw(**fields))


def status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "http://kms/tripwires")
    return httpx.HTTPStatusError(
        "refused", request=request, response=httpx.Response(code, request=request)
    )


class KeyService:
    """Stands in for `ServiceKMS`, and answers the sensors' wrap probe."""

    def __init__(self):
        self.answer = raw()
        self.reads = 0

    async def tripwires_async(self):
        self.reads += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def wrap_async(self, dek, *, aad, owner_id=None):
        return dek

    async def unwrap_async(self, wrapped, *, aad, owner_id=None):
        return wrapped


@pytest.fixture
def key_service(monkeypatch):
    service = KeyService()
    monkeypatch.setattr(get_settings(), "kms_backend", "service")
    monkeypatch.setattr(kms_tripwires, "get_kms", lambda: service)
    monkeypatch.setattr(sensors, "get_kms", lambda: service)
    return service


@pytest.fixture
def webhook(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "secops_webhook_url", SecretStr(WEBHOOK))
    monkeypatch.setattr(settings, "secops_webhook_secret", SecretStr(SECRET))


async def _stored() -> dict:
    async with db.SessionLocal() as session:
        return await state.read_kms(session)


async def _store(value: dict) -> None:
    async with db.SessionLocal() as session:
        await state.write_kms(session, value)
        await session.commit()


async def _store_raw(value: object) -> None:
    async with db.SessionLocal() as session:
        session.add(InstanceSetting(key=KEY, value=value, updated_by="edited"))
        await session.commit()


async def _apply(parsed: Report, now: datetime = NOW) -> KmsDeltas:
    async with db.SessionLocal() as session:
        deltas = await kms_tripwires.apply_report(session, parsed, now)
        await session.commit()
        return deltas


async def _events(kind: str | None = None) -> list[SecopsEvent]:
    async with db.SessionLocal() as session:
        query = select(SecopsEvent).order_by(SecopsEvent.first_seen_at)
        if kind is not None:
            query = query.where(SecopsEvent.kind == kind)
        return list(await session.scalars(query))


async def _alerts(rule_id: str) -> list[SecopsAlert]:
    async with db.SessionLocal() as session:
        return await alerts(session, rule_id)


async def _ticked(rule_id: str, now: datetime = NOW) -> list[SecopsAlert]:
    result = await run_tick(now=now)
    assert result.ran and result.failed_rules == ()
    return await _alerts(rule_id)


# --- The report -----------------------------------------------------------------------------


def test_a_full_report_parses():
    parsed = report(canary={"api": 2}, spread={"totp": 1}, spread_limit={"family": 3})

    assert parsed.state == "ok"
    assert parsed.boot_id == BOOT
    assert parsed.canary == {"api": 2, "worker": 0, "app": 0}
    assert parsed.spread == {"family": 0, "totp": 1, "inbound_address": 0, "other": 0}
    assert parsed.spread_limit == {"family": 3}
    assert parsed.config == ALL_ON


def test_a_shared_token_report_parses_with_no_spread():
    parsed = kms_tripwires.parse_report(shared(canary={"app": 1}))

    assert parsed.state == "ok"
    assert parsed.spread is None
    assert parsed.spread_limit is None
    assert parsed.config == {"split_tokens": False}


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        "report",
        {},
        raw() | {"extra": 1},
        raw(boot="short"),
        raw(boot="a" * 33),
        raw(boot="A" * 32),
        raw(boot=1),
        raw(canary={"family-id": 1}),
        raw(canary={"api": -1}),
        raw(canary={"api": True}),
        raw(canary={"api": "1"}),
        raw(canary={"api": 1.5}),
        raw(spread={"sneaky": 1}),
        raw(spread_limit={"sneaky": 1}),
        raw(config=ALL_ON | {"threshold": 100}),
        raw(config={"split_tokens": True}),
        raw(config=ALL_ON | {"canaries_configured": "yes"}),
        raw(config=ALL_ON | {"split_tokens": False}),
        {key: value for key, value in raw().items() if key != "spread"},
        shared() | {"spread": {}},
        shared() | {"config": {"split_tokens": True}},
        shared() | {"config": {"split_tokens": False, "canaries_configured": True}},
    ],
)
def test_a_bad_shape_is_failed(bad):
    parsed = kms_tripwires.parse_report(bad)

    assert parsed.state == "failed"
    assert parsed.boot_id is None


async def test_the_real_client_reads_the_route(monkeypatch):
    monkeypatch.setattr(get_settings(), "kms_backend", "service")
    service = ServiceKMS(url="http://kms.test", token="t" * 40)  # noqa: S106 - a test token
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(200, json=raw(canary={"worker": 1}))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(service, "_async_client", lambda: client)
    monkeypatch.setattr(kms_tripwires, "get_kms", lambda: service)

    parsed = await kms_tripwires.read_report()

    assert seen == ["/tripwires"]
    assert parsed.canary["worker"] == 1


async def test_a_404_is_absent(key_service):
    key_service.answer = status_error(404)

    assert (await kms_tripwires.read_report()).state == "absent"


async def test_an_unread_report_always_leaves_a_log_line(key_service, caplog):
    """With the console off, this line is the only sign the off-host alarm has gone blind."""
    caplog.set_level(logging.WARNING, logger=kms_tripwires.__name__)

    key_service.answer = status_error(404)
    assert (await kms_tripwires.read_report()).state == "absent"
    key_service.answer = {"unexpected": 1}
    assert (await kms_tripwires.read_report()).state == "failed"

    lines = [record.getMessage() for record in caplog.records]
    assert lines == ["secops kms report absent", "secops kms report malformed"]


@pytest.mark.parametrize(
    "failure",
    [status_error(403), status_error(500), httpx.ConnectError("down"), ValueError("bad json")],
    ids=["403", "500", "transport", "not json"],
)
async def test_a_failed_read_is_failed_and_never_raises(key_service, failure):
    key_service.answer = failure

    assert (await kms_tripwires.read_report()).state == "failed"


async def test_a_stalled_key_service_is_failed(key_service, monkeypatch):
    monkeypatch.setattr(sensors, "PROBE_TIMEOUT_S", 0.01)

    async def stall():
        await asyncio.sleep(10)

    monkeypatch.setattr(key_service, "tripwires_async", stall)

    assert (await kms_tripwires.read_report()).state == "failed"


async def test_any_other_backend_is_unsupported_and_asks_nobody(monkeypatch):
    monkeypatch.setattr(get_settings(), "kms_backend", "local")

    def refuse():
        raise AssertionError("no backend but `service` has a report")

    monkeypatch.setattr(kms_tripwires, "get_kms", refuse)

    assert (await kms_tripwires.read_report()).state == "unsupported"


async def test_reading_the_report_opens_no_session(key_service, monkeypatch):
    def refuse():
        raise AssertionError("no session")

    monkeypatch.setattr(db, "SessionLocal", refuse)

    assert (await kms_tripwires.read_report()).state == "ok"


# --- The deltas ------------------------------------------------------------------------------


async def test_no_stored_row_owes_the_whole_report(client):
    """A key-service process starts from a known zero, unlike `pg_stat`."""
    deltas = await _apply(report(canary={"api": 2}, spread={"family": 1}))

    assert deltas == KmsDeltas(canary={"api": 2}, sweep={"family": 1}, limit_hit=frozenset())
    stored = await _stored()
    assert stored["boot_id"] == BOOT
    assert stored["canary"]["api"] == 2
    assert stored["spread"]["family"] == 1
    assert stored["taken_at"] == NOW.isoformat()
    assert stored["posture"] == ALL_ON


async def test_the_same_report_again_owes_only_what_no_rule_read(client):
    first = await _apply(report(canary={"api": 2}))
    async with db.SessionLocal() as session:
        await kms_tripwires.settle(session, set())
        await session.commit()

    second = await _apply(report(canary={"api": 2}), NOW + timedelta(minutes=1))

    assert first.canary == {"api": 2}
    assert second == KmsDeltas(canary={}, sweep={}, limit_hit=frozenset())


async def test_a_counter_moving_owes_the_difference(client):
    await _apply(report(canary={"api": 2}, spread={"family": 1}))
    async with db.SessionLocal() as session:
        await kms_tripwires.settle(session, set())
        await session.commit()

    deltas = await _apply(report(canary={"api": 5}, spread={"family": 3, "totp": 1}))

    assert deltas.canary == {"api": 3}
    assert deltas.sweep == {"family": 2, "totp": 1}


@pytest.mark.parametrize(
    "row",
    [
        {"boot_id": 1, "canary": {"api": 2}, "spread": {}, "spread_limit": {}},
        {"boot_id": BOOT, "canary": "edited", "spread": {}, "spread_limit": {}},
        {"boot_id": BOOT, "canary": {"api": -1}, "spread": {}, "spread_limit": {}},
        {"boot_id": BOOT, "canary": {"family-id": 9}, "spread": {}, "spread_limit": {}},
        {"boot_id": BOOT, "canary": {"api": 2}, "spread": [], "spread_limit": {}},
        {"boot_id": BOOT, "canary": {"api": 2}, "spread": {}, "spread_limit": True},
        {"boot_id": BOOT},
    ],
)
async def test_a_malformed_row_owes_the_whole_report(client, row):
    await _store(row)

    deltas = await _apply(report(canary={"api": 2}, spread={"other": 1}))

    assert deltas.canary == {"api": 2}
    assert deltas.sweep == {"other": 1}


NOT_AN_OBJECT = [[1], "edited", 5, None]


@pytest.mark.parametrize("value", NOT_AN_OBJECT, ids=repr)
async def test_a_row_that_is_no_object_owes_the_whole_report(client, value):
    await _store_raw(value)

    deltas = await _apply(report(canary={"api": 2}, spread={"other": 1}))

    assert deltas.canary == {"api": 2}
    assert deltas.sweep == {"other": 1}
    assert (await _stored())["boot_id"] == BOOT


@pytest.mark.parametrize("value", NOT_AN_OBJECT, ids=repr)
async def test_a_row_that_is_no_object_still_raises_the_canary(client, key_service, value):
    await _store_raw(value)
    key_service.answer = raw(canary={"api": 1})

    [alert] = await _ticked(CANARY)

    assert (alert.state, alert.notify_state) == ("open", "pending")
    assert alert.evidence["observed"] == 1


@pytest.mark.parametrize("value", NOT_AN_OBJECT, ids=repr)
async def test_a_row_that_is_no_object_cannot_stop_a_tick_with_no_reading(
    client, key_service, value
):
    await _store_raw(value)
    key_service.answer = status_error(503)

    await _ticked(CANARY)

    assert (await _stored())["read_state"] == "failed"


async def test_a_new_boot_id_starts_from_zero(client):
    await _apply(report(canary={"api": 5}, spread={"family": 4}))
    async with db.SessionLocal() as session:
        await kms_tripwires.settle(session, set())
        await session.commit()

    deltas = await _apply(report(boot=OTHER_BOOT, canary={"api": 1}))

    assert deltas.canary == {"api": 1}
    assert deltas.sweep == {}
    assert (await _stored())["boot_id"] == OTHER_BOOT


@pytest.mark.parametrize("count", [5, 7], ids=["equal", "higher"])
async def test_a_new_boot_owes_its_whole_count_even_when_it_did_not_fall(client, count):
    """A restart counts from zero, so the old boot's count says nothing about the new one's."""
    await _apply(report(canary={"api": 5}, spread={"family": 5}))
    async with db.SessionLocal() as session:
        await kms_tripwires.settle(session, set())
        await session.commit()

    deltas = await _apply(report(boot=OTHER_BOOT, canary={"api": count}, spread={"family": count}))

    assert deltas.canary == {"api": count}
    assert deltas.sweep == {"family": count}


async def test_a_restart_with_the_same_count_still_raises_the_canary(client, key_service):
    key_service.answer = raw(canary={"api": 1})
    await _ticked(CANARY)

    key_service.answer = raw(boot=OTHER_BOOT, canary={"api": 1})
    [alert] = await _ticked(CANARY, NOW + timedelta(minutes=1))

    assert [row.count for row in await _events(CANARY_KIND)] == [1, 1]
    assert alert.occurrences == 2


async def test_a_counter_below_the_baseline_owes_the_whole_counter(client):
    """The process did not restart, so a falling count means the row was edited."""
    await _apply(report(canary={"api": 1, "worker": 3}))
    async with db.SessionLocal() as session:
        await kms_tripwires.settle(session, set())
        await session.commit()
    await _store({**await _stored(), "canary": {"api": 9, "worker": 3, "app": 0}})

    deltas = await _apply(report(canary={"api": 2, "worker": 3}))

    assert deltas.canary == {"api": 2}


async def test_a_report_with_no_spread_leaves_the_spread_baseline_alone(client):
    await _apply(report(spread={"family": 4}, spread_limit={"family": 2}))
    async with db.SessionLocal() as session:
        await kms_tripwires.settle(session, set())
        await session.commit()

    deltas = await _apply(kms_tripwires.parse_report(shared(canary={"app": 1})))

    stored = await _stored()
    assert deltas == KmsDeltas(canary={"app": 1}, sweep={}, limit_hit=frozenset())
    assert stored["spread"]["family"] == 4
    assert stored["spread_limit"]["family"] == 2
    assert stored["posture"]["split_tokens"] is False


async def test_a_limit_alarm_names_its_namespace(client):
    deltas = await _apply(report(spread_limit={"family": 1}))

    assert deltas.limit_hit == frozenset({"family"})


async def test_a_failed_read_still_delivers_what_is_owed(client):
    await _apply(report(canary={"api": 2}, spread={"totp": 1}, spread_limit={"family": 1}))

    async with db.SessionLocal() as session:
        owed = await kms_tripwires.owed(session)

    assert owed == KmsDeltas(canary={"api": 2}, sweep={"totp": 1}, limit_hit=frozenset({"family"}))


async def test_nothing_stored_owes_nothing(client):
    async with db.SessionLocal() as session:
        assert await kms_tripwires.owed(session) == KmsDeltas(
            canary={}, sweep={}, limit_hit=frozenset()
        )


async def test_pending_adds_up_across_readings(client):
    await _apply(report(canary={"api": 2}))

    deltas = await _apply(report(canary={"api": 3}), NOW + timedelta(minutes=1))

    assert deltas.canary == {"api": 3}


async def test_pending_is_rebuilt_from_a_closed_key_set(client):
    await _store(
        {
            "boot_id": BOOT,
            "canary": {},
            "spread": {},
            "spread_limit": {},
            "pending": {
                "canary": {"api": 1, "sneaky": 5, "worker": -1},
                "sweep": {"family": True, "totp": 2},
                "limit_hit": ["family", "sneaky", 3, ["unhashable"]],
                "smuggled": {"a": 1},
            },
        }
    )

    deltas = await _apply(report())

    assert deltas == KmsDeltas(
        canary={"api": 1}, sweep={"totp": 2}, limit_hit=frozenset({"family"})
    )
    assert set((await _stored())["pending"]) == {"canary", "sweep", "limit_hit"}


@pytest.mark.parametrize("pending", ["edited", ["canary"], 1, {"canary": "x", "sweep": None}])
async def test_a_malformed_pending_owes_nothing_and_never_raises(client, pending):
    await _store(
        {"boot_id": BOOT, "canary": {}, "spread": {}, "spread_limit": {}, "pending": pending}
    )

    async with db.SessionLocal() as session:
        assert await kms_tripwires.owed(session) == KmsDeltas(
            canary={}, sweep={}, limit_hit=frozenset()
        )


@pytest.mark.parametrize(
    ("failed", "canary", "sweep", "limit_hit"),
    [
        (set(), {}, {}, frozenset()),
        ({CANARY}, {"api": 2}, {}, frozenset()),
        ({SWEEP}, {}, {"family": 1}, frozenset({"family"})),
        ({CANARY, SWEEP}, {"api": 2}, {"family": 1}, frozenset({"family"})),
        ({"ato.brute_force"}, {}, {}, frozenset()),
    ],
)
async def test_settle_keeps_only_a_failed_rules_delta(client, failed, canary, sweep, limit_hit):
    await _apply(report(canary={"api": 2}, spread={"family": 1}, spread_limit={"family": 1}))

    async with db.SessionLocal() as session:
        await kms_tripwires.settle(session, failed)
        await session.commit()

    async with db.SessionLocal() as session:
        owed = await kms_tripwires.owed(session)
    assert owed == KmsDeltas(canary=canary, sweep=sweep, limit_hit=limit_hit)


async def test_settling_a_row_that_was_never_written_adds_none(client):
    async with db.SessionLocal() as session:
        await kms_tripwires.settle(session, set())
        await session.commit()
        assert await session.get(InstanceSetting, KEY) is None


async def test_the_row_is_written_by_secops(client):
    await _apply(report())

    async with db.SessionLocal() as session:
        assert (await session.get(InstanceSetting, KEY)).updated_by == "secops"


async def _ticked_state(now: datetime = NOW) -> str:
    await run_tick(now=now)
    async with db.SessionLocal() as session:
        return (await sensors.stored_readings(session, now))["kms_tripwires"].state


async def test_a_tick_reads_the_sensor_live_on_split_tokens(client, key_service):
    assert await _ticked_state() == "live"


async def test_a_tick_reads_the_sensor_degraded_on_a_shared_token(client, key_service):
    key_service.answer = shared()

    assert await _ticked_state() == "degraded"


@pytest.mark.parametrize("off", ["canaries_configured", "spread_alert_on"])
async def test_a_tick_reads_the_sensor_degraded_with_nothing_to_raise(client, key_service, off):
    """With no canary or no spread alert, a sweep raises nothing, so the sensor must not read live."""
    key_service.answer = raw(config=ALL_ON | {off: False})

    assert await _ticked_state() == "degraded"


@pytest.mark.parametrize("off", ["split_tokens", "canaries_configured", "spread_alert_on"])
async def test_a_sensor_never_live_raises_no_sensor_alert(client, key_service, off):
    key_service.answer = raw(config=ALL_ON | {off: False})

    for minute in range(3):
        assert await _ticked("platform.sensor_blind", NOW + timedelta(minutes=minute)) == []


async def test_switching_the_spread_alert_off_raises_the_sensor_alert(client, key_service):
    await _ticked_state()
    key_service.answer = raw(config=ALL_ON | {"spread_alert_on": False})

    [alert] = await _ticked("platform.sensor_blind", NOW + timedelta(minutes=1))

    assert alert.evidence["observed"] == 1


@pytest.mark.parametrize("code", [403, 500])
async def test_a_tick_reads_the_sensor_degraded_on_a_refusal(client, key_service, code):
    key_service.answer = status_error(code)

    assert await _ticked_state() == "degraded"


async def test_a_404_with_no_baseline_is_unsupported(client, key_service):
    key_service.answer = status_error(404)

    assert await _ticked_state() == "unsupported"


async def test_a_404_after_a_reading_is_degraded(client, key_service):
    await _ticked_state()
    key_service.answer = status_error(404)

    assert await _ticked_state(NOW + timedelta(minutes=1)) == "degraded"


async def test_a_reading_after_a_refusal_reads_live_again(client, key_service):
    key_service.answer = status_error(403)
    await _ticked_state()
    key_service.answer = raw()

    assert await _ticked_state(NOW + timedelta(minutes=1)) == "live"


async def test_losing_the_report_raises_the_sensor_alert(client, key_service):
    await _ticked_state()
    key_service.answer = status_error(403)

    [alert] = await _ticked("platform.sensor_blind", NOW + timedelta(minutes=1))

    assert alert.evidence["observed"] >= 1


async def test_a_refusal_keeps_the_baseline_and_writes_once(client, key_service, monkeypatch):
    await _ticked_state()
    baseline = await _stored()
    key_service.answer = status_error(403)
    writes = []
    real = state.write_kms

    async def recorded(session, value):
        writes.append(value)
        await real(session, value)

    monkeypatch.setattr(state, "write_kms", recorded)
    for minute in (1, 2):
        await run_tick(now=NOW + timedelta(minutes=minute))

    assert len(writes) == 1
    stored = await _stored()
    assert stored["read_state"] == "failed"
    assert {key: stored[key] for key in ("boot_id", "canary", "taken_at")} == {
        key: baseline[key] for key in ("boot_id", "canary", "taken_at")
    }


# --- The event rows --------------------------------------------------------------------------


async def test_event_rows_carry_the_delta_and_nothing_else(client):
    await _apply(
        report(canary={"api": 2, "worker": 1}, spread={"totp": 3}, spread_limit={"family": 1})
    )

    rows = await _events()
    held = sorted((row.kind, sorted(row.attrs.items()), row.count) for row in rows)
    assert held == [
        (CANARY_KIND, [("caller", "api")], 2),
        (CANARY_KIND, [("caller", "worker")], 1),
        (SWEEP_KIND, [("limit_hit", 0), ("namespace", "totp")], 3),
        (SWEEP_KIND, [("limit_hit", 1), ("namespace", "family")], 1),
    ]
    for row in rows:
        assert row.category == "platform"
        assert (row.user_id, row.admin_id, row.subject_hash) == (None, None, None)
        assert (row.network_hash, row.coarse_hash) == (None, None)
        assert (row.token_hash, row.target_hash, row.source_audit_id) == (None, None, None)


async def test_the_same_cumulative_count_lands_one_row(client):
    """A row edited to replay a delta must not mint a second row in the same minute."""
    await _apply(report(canary={"api": 2}))
    await _store({**await _stored(), "canary": {"api": 0, "worker": 0, "app": 0}})

    await _apply(report(canary={"api": 2}))

    assert [row.count for row in await _events(CANARY_KIND)] == [2]


async def test_no_delta_writes_no_row(client):
    await _apply(report())

    assert await _events() == []


# --- The canary rule -------------------------------------------------------------------------


def _context(kms: KmsDeltas | None) -> TickContext:
    return TickContext(db=None, sensors={}, previous_sensors={}, now=NOW, kms=kms)


async def _detect(rule_id: str, kms: KmsDeltas | None):
    rule = RULE_BY_ID[rule_id]
    window = Window(NOW - timedelta(seconds=rule.window_seconds), NOW)
    async with db.SessionLocal() as session:
        return await detectors.detect(session, rule, window, _context(kms))


async def test_key_canary_fires(client, key_service):
    key_service.answer = raw(canary={"api": 2})

    [alert] = await _ticked(CANARY)

    assert (alert.entity_type, alert.entity_key) == ("instance", "instance")
    assert alert.severity == "critical"
    assert alert.evidence["observed"] == 2
    assert alert.notify_state == "pending"


async def test_key_canary_near_miss(client, key_service):
    """A report the last reading already covered is not a new unwrap."""
    key_service.answer = raw(canary={"worker": 1})
    await _ticked(CANARY)

    [alert] = await _ticked(CANARY, NOW + timedelta(minutes=1))

    assert alert.occurrences == 1


async def test_key_canary_is_quiet_on_a_clean_report(client, key_service):
    assert await _ticked(CANARY) == []


@pytest.mark.parametrize(
    ("canary", "severity"),
    [
        ({"worker": 2}, "high"),
        ({"api": 1}, "critical"),
        ({"app": 1}, "critical"),
        ({"worker": 4, "api": 1}, "critical"),
    ],
)
async def test_a_canary_is_high_only_when_every_unwrap_is_the_workers(
    client, key_service, canary, severity
):
    key_service.answer = raw(canary=canary)

    [alert] = await _ticked(CANARY)

    assert alert.severity == severity


async def test_a_canary_behind_a_shared_token_reads_critical(client, key_service):
    key_service.answer = shared(canary={"app": 1})

    [alert] = await _ticked(CANARY)

    assert alert.severity == "critical"


async def test_the_canary_ignores_a_context_without_deltas(client):
    assert await _detect(CANARY, None) == []
    assert await _detect(CANARY, KmsDeltas({}, {}, frozenset())) == []


async def test_the_canary_never_reads_event_rows(client):
    """Database write is the attacker this alarm exists for, so a row decides nothing."""
    await _apply(report(canary={"api": 2}, spread={"family": 1}))
    assert await _events() != []

    assert await _detect(CANARY, KmsDeltas({}, {}, frozenset())) == []

    async with db.SessionLocal() as session:
        await session.execute(delete(SecopsEvent))
        await session.commit()
    deltas = KmsDeltas({"api": 2}, {"family": 1}, frozenset())
    assert [fire.observed for fire in await _detect(CANARY, deltas)] == [2]


async def test_a_canary_fire_ignores_a_zero_entry(client):
    fires = await _detect(CANARY, KmsDeltas({"worker": 1, "api": 0}, {}, frozenset()))

    assert [fire.severity for fire in fires] == ["high"]


# --- The exec guard --------------------------------------------------------------------------


@pytest.fixture
def bound_exec(monkeypatch):
    monkeypatch.setattr(exec_guard, "_report", exec_guard._bind("api"))


@pytest.mark.usefixtures("bound_exec")
async def test_a_stored_exec_row_holds_no_path_and_no_argv(client):
    secret = "hunter2-do-not-store"  # noqa: S105 - the value the test looks for
    exec_guard._hook(
        "subprocess.Popen",
        (f"/tmp/{secret}/curl", ["curl", f"--data={secret}"]),  # noqa: S108
    )
    exec_guard._hook("os.exec", (b"/opt/x/python3.14", ["python3.14", "-c", secret], {}))
    exec_guard._hook("os.exec", (object(), [secret], {}))
    await tick_now()

    rows = await _events(EXEC_KIND)
    assert sorted((row.attrs["event"], row.attrs["binary_class"]) for row in rows) == [
        ("os.exec", "interpreter"),
        ("os.exec", "other"),
        ("subprocess.Popen", "fetcher"),
    ]
    for row in rows:
        assert set(row.attrs) == {"role", "event", "binary_class"}
        assert row.attrs["role"] == "api"
        assert (row.network_hash, row.target_hash, row.token_hash) == (None, None, None)
        assert secret not in str(row.attrs)


@pytest.mark.usefixtures("bound_exec")
async def test_the_switch_off_keeps_the_exec_path_out_of_the_buffer(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_enabled", False)

    exec_guard._hook("os.system", (b"true",))

    assert collector.swap_buffer() == []


# --- The tick --------------------------------------------------------------------------------


def _failing(monkeypatch, rule_id: str) -> None:
    real = detectors.detect

    async def detect(session, rule, window, context):
        if rule.id == rule_id:
            raise RuntimeError("rule down")
        return await real(session, rule, window, context)

    monkeypatch.setattr(detectors, "detect", detect)


async def test_the_stage_reads_the_network_before_any_session(client, key_service, monkeypatch):
    order = []
    real_factory, real_read = db.SessionLocal, kms_tripwires.read_report

    def factory():
        order.append("session")
        return real_factory()

    async def read():
        order.append("read")
        return await real_read()

    monkeypatch.setattr(db, "SessionLocal", factory)
    monkeypatch.setattr(kms_tripwires, "read_report", read)

    await engine._read_the_key_service(NOW)

    assert order[:2] == ["read", "session"]


@pytest.mark.parametrize("target", ["apply_report", "owed"])
async def test_the_stage_never_raises(client, key_service, monkeypatch, target):
    async def down(*_args):
        raise RuntimeError("database down")

    monkeypatch.setattr(kms_tripwires, target, down)
    key_service.answer = raw() if target == "apply_report" else status_error(500)

    assert await engine._read_the_key_service(NOW) is None


async def test_a_tick_survives_a_broken_stage(client, key_service, monkeypatch):
    async def down(*_args):
        raise RuntimeError("database down")

    monkeypatch.setattr(kms_tripwires, "apply_report", down)

    result = await run_tick(now=NOW)

    assert result.ran and result.failed_rules == ()


async def test_a_delivered_delta_does_not_fire_twice_on_sqlite(client, key_service):
    """SQLite has no database deltas, and settling must not hang off them."""
    key_service.answer = raw(canary={"api": 1})
    await _ticked(CANARY)

    [alert] = await _ticked(CANARY, NOW + timedelta(minutes=1))

    assert alert.occurrences == 1
    assert (await _stored())["pending"]["canary"] == {}


async def test_a_rule_failure_keeps_the_delta(client, key_service, monkeypatch):
    key_service.answer = raw(canary={"api": 1})
    with monkeypatch.context() as patched:
        _failing(patched, CANARY)
        result = await run_tick(now=NOW)
    assert result.failed_rules == (CANARY,)
    assert await _alerts(CANARY) == []
    assert (await _stored())["pending"]["canary"] == {"api": 1}

    [alert] = await _ticked(CANARY, NOW + timedelta(minutes=1))

    assert alert.evidence["observed"] == 1
    assert (await _stored())["pending"]["canary"] == {}


async def test_a_killed_tick_redelivers_without_a_second_alert(client, key_service, monkeypatch):
    key_service.answer = raw(canary={"api": 1})

    async def killed(_failed):
        raise asyncio.CancelledError

    with monkeypatch.context() as patched:
        patched.setattr(engine, "_settle_the_key_service", killed)
        with pytest.raises(asyncio.CancelledError):
            await run_tick(now=NOW)
    assert (await _stored())["pending"]["canary"] == {"api": 1}

    [alert] = await _ticked(CANARY, NOW + timedelta(minutes=1))

    assert alert.occurrences == 2
    assert alert.evidence["observed"] == 1
    assert (await _stored())["pending"]["canary"] == {}
    assert len(await _events(CANARY_KIND)) == 1


async def test_a_failed_read_still_fires_on_a_killed_ticks_delta(client, key_service, monkeypatch):
    key_service.answer = raw(canary={"api": 1})

    async def killed(*_args):
        raise asyncio.CancelledError

    with monkeypatch.context() as patched:
        patched.setattr(engine, "_read_the_sensors", killed)
        with pytest.raises(asyncio.CancelledError):
            await run_tick(now=NOW)
    key_service.answer = status_error(503)

    [alert] = await _ticked(CANARY, NOW + timedelta(minutes=1))

    assert alert.evidence["observed"] == 1


async def _closed_by_a_person(rule_id: str, at: datetime) -> None:
    async with db.SessionLocal() as session:
        for row in await alerts(session, rule_id):
            row.state = "resolved"
            row.disposition = "no_action"
            row.resolved_at = at
            row.resolved_by_admin_id = uuid4()
        await session.commit()


async def closure_keeps_only_that_rules_delta(
    key_service, monkeypatch, rule_id: str, field: str, owed: dict
) -> None:
    """`evidence_until` is the tick's start, so a closure while it runs swallows a fresh delta."""
    key_service.answer = raw(canary={"api": 1}, spread={"family": 1})
    await _ticked(rule_id)
    key_service.answer = raw(canary={"api": 2}, spread={"family": 2})
    later = NOW + timedelta(minutes=1)
    real = detectors.detect

    async def detect(session, rule, window, context):
        if rule.id == rule_id:
            await _closed_by_a_person(rule_id, later + timedelta(seconds=3))
        return await real(session, rule, window, context)

    with monkeypatch.context() as patched:
        patched.setattr(detectors, "detect", detect)
        result = await run_tick(now=later)

    assert result.failed_rules == ()
    assert [row.state for row in await _alerts(rule_id)] == ["resolved"]
    stored = await _stored()
    assert stored["pending"] == {
        "canary": owed if field == "canary" else {},
        "sweep": owed if field == "sweep" else {},
        "limit_hit": [],
    }

    rows = await _ticked(rule_id, later + timedelta(minutes=1))

    assert [(row.state, row.evidence["observed"]) for row in rows] == [
        ("resolved", 1),
        ("open", 1),
    ]
    assert (await _stored())["pending"][field] == {}


async def test_a_closure_during_the_tick_keeps_only_the_canarys_delta(
    client, key_service, monkeypatch
):
    await closure_keeps_only_that_rules_delta(
        key_service, monkeypatch, CANARY, "canary", {"api": 1}
    )


async def test_a_closure_ahead_of_the_workers_clock_delays_the_fire_and_never_loses_it(
    client, key_service
):
    key_service.answer = raw(canary={"api": 1})
    await _ticked(CANARY)
    key_service.answer = raw(canary={"api": 2})
    closed = NOW + timedelta(seconds=150)
    await _closed_by_a_person(CANARY, closed)

    await _ticked(CANARY, NOW + timedelta(seconds=60))
    assert (await _stored())["pending"]["canary"] == {"api": 1}
    await _ticked(CANARY, closed)
    assert (await _stored())["pending"]["canary"] == {"api": 1}

    rows = await _ticked(CANARY, closed + timedelta(seconds=60))

    assert [row.state for row in rows] == ["resolved", "open"]
    assert (await _stored())["pending"]["canary"] == {}


async def test_a_second_replica_cannot_raise_it_twice(client, key_service):
    class Redis:
        def __init__(self):
            self.held = False

        async def set(self, _key, _value, *, nx, ex):
            taken, self.held = not self.held, True
            return taken

        async def delete(self, _key):
            self.held = False

        async def ping(self):
            return True

    key_service.answer = raw(canary={"api": 1})
    redis = Redis()
    redis.held = True
    assert (await run_tick(now=NOW, redis=redis)).ran is False
    assert key_service.reads == 0

    redis.held = False
    await run_tick(now=NOW, redis=redis)
    await run_tick(now=NOW + timedelta(seconds=30), redis=redis)

    [alert] = await _alerts(CANARY)
    assert alert.occurrences == 1
    assert len(await _events(CANARY_KIND)) == 1


async def test_a_mute_cannot_silence_the_canary(client, key_service):
    row = SecopsMute(
        id=uuid4(),
        rule_id=CANARY,
        reason="noisy_rule",
        created_by_admin_id=uuid4(),
        created_at=NOW - timedelta(hours=1),
        expires_at=NOW + timedelta(days=1),
        key_id=pseudonym.key_id(),
    )
    row.mac = pseudonym.mac(mutes._payload(row))
    async with db.SessionLocal() as session:
        session.add(row)
        await session.commit()
    key_service.answer = raw(canary={"api": 1})

    [alert] = await _ticked(CANARY)

    assert (alert.state, alert.notify_state) == ("open", "pending")


async def test_a_tick_with_any_other_backend_stays_quiet(client):
    await _ticked(CANARY)

    assert await _stored() == {}
    assert await _events(CANARY_KIND) == []


# --- The wider tripwire ----------------------------------------------------------------------


SECRET_HOST = "collect.attacker.example"


async def test_before_start_up_ends_nothing_is_judged(client, monkeypatch):
    monkeypatch.setattr(exec_guard, "_report_sign", exec_guard._bind_signs("api"))
    exec_guard._hook("open", ("/proc/self/environ", "r", 0))
    exec_guard._hook("socket.getaddrinfo", (SECRET_HOST, 443, 0, 1, 0))
    await tick_now()

    assert await _events(TRIPWIRE_KIND) == []


# --- The off-host alarm ----------------------------------------------------------------------


class Posts:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.bodies: list[dict] = []

    async def __call__(self, payload):
        self.bodies.append(payload)
        return self.answers.pop(0) if self.answers else True


@pytest.fixture
def posts(monkeypatch):
    sent = Posts()
    monkeypatch.setattr(notify, "post_webhook", sent)
    return sent


@pytest.fixture
def no_stores(monkeypatch):
    """A double that raises on any use: the off-host path needs neither store."""

    class Refuses:
        def __getattr__(self, name):
            raise AssertionError(f"touched {name}")

        def __call__(self, *_args, **_kwargs):
            raise AssertionError("touched a store")

    monkeypatch.setattr(db, "SessionLocal", Refuses())
    monkeypatch.setattr(db, "engine", Refuses())
    monkeypatch.setattr(state, "_read", Refuses())
    monkeypatch.setattr(state, "_write", Refuses())
    monkeypatch.setattr(Redis, "from_url", Refuses())
    monkeypatch.setattr(Redis, "execute_command", Refuses())


@pytest.mark.usefixtures("no_stores")
def test_the_store_doubles_refuse_any_use():
    with pytest.raises(AssertionError):
        db.SessionLocal()
    with pytest.raises(AssertionError):
        Redis.from_url("redis://localhost")
    with pytest.raises(AssertionError):
        Redis.execute_command(object(), "PING")


@pytest.mark.usefixtures("no_stores", "webhook")
async def test_the_real_sender_delivers_with_no_store(key_service, monkeypatch):
    bodies = []

    def answer(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200)

    def client(url, addresses, **kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.setattr(notify, "pinned_client", client)
    monkeypatch.setattr(notify, "validate_public_url", lambda url: ("203.0.113.5",))
    key_service.answer = raw(canary={"api": 1})
    cursor = kms_alarm.Cursor()

    await kms_alarm.check(cursor)

    assert [body["canary"] for body in bodies] == [{"api": 1}]
    assert cursor.canary == key_service.answer["canary"]


@pytest.mark.usefixtures("no_stores", "webhook")
async def test_a_delta_posts_with_the_switch_off(key_service, posts, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_enabled", False)
    key_service.answer = raw(canary={"api": 2}, spread={"family": 1}, spread_limit={"family": 1})

    await kms_alarm.check(kms_alarm.Cursor())

    assert posts.bodies == [
        {
            "source": "dossiermd-kms",
            "region": get_settings().auth_region,
            "boot_id": BOOT,
            "canary": {"api": 2},
            "spread": {"family": 1},
            "spread_limit": {"family": 1},
        }
    ]


@pytest.mark.usefixtures("no_stores", "webhook")
async def test_a_clean_report_posts_nothing(key_service, posts):
    await kms_alarm.check(kms_alarm.Cursor())

    assert posts.bodies == []


@pytest.mark.usefixtures("no_stores", "webhook")
async def test_a_delivered_delta_is_not_posted_again(key_service, posts):
    key_service.answer = raw(canary={"worker": 1})
    cursor = kms_alarm.Cursor()

    await kms_alarm.check(cursor)
    await kms_alarm.check(cursor)

    assert len(posts.bodies) == 1


@pytest.mark.usefixtures("no_stores", "webhook")
async def test_a_failed_post_retries_and_a_later_pass_delivers(key_service, monkeypatch):
    sent = Posts(False, True)
    monkeypatch.setattr(notify, "post_webhook", sent)
    key_service.answer = raw(canary={"api": 1})
    cursor = kms_alarm.Cursor()

    await kms_alarm.check(cursor)
    key_service.answer = raw(canary={"api": 3})
    await kms_alarm.check(cursor)
    await kms_alarm.check(cursor)

    assert [body["canary"] for body in sent.bodies] == [{"api": 1}, {"api": 3}]


@pytest.mark.usefixtures("no_stores", "webhook")
async def test_a_delivered_post_is_followed_by_only_what_moved(key_service, posts):
    key_service.answer = raw(canary={"api": 1}, spread={"family": 2}, spread_limit={"family": 1})
    cursor = kms_alarm.Cursor()
    await kms_alarm.check(cursor)

    key_service.answer = raw(
        canary={"api": 3}, spread={"family": 2, "totp": 1}, spread_limit={"family": 1}
    )
    await kms_alarm.check(cursor)

    assert len(posts.bodies) == 2
    assert posts.bodies[1]["canary"] == {"api": 2}
    assert posts.bodies[1]["spread"] == {"totp": 1}
    assert posts.bodies[1]["spread_limit"] == {}


@pytest.mark.usefixtures("no_stores", "webhook")
async def test_a_new_boot_id_resets_the_cursor(key_service, posts):
    key_service.answer = raw(canary={"api": 5})
    cursor = kms_alarm.Cursor()
    await kms_alarm.check(cursor)

    key_service.answer = raw(boot=OTHER_BOOT, canary={"api": 1})
    await kms_alarm.check(cursor)

    assert posts.bodies[1]["canary"] == {"api": 1}
    assert posts.bodies[1]["boot_id"] == OTHER_BOOT


@pytest.mark.usefixtures("no_stores", "webhook")
async def test_a_shared_token_report_still_pages(key_service, posts):
    key_service.answer = shared(canary={"app": 1})

    await kms_alarm.check(kms_alarm.Cursor())

    assert posts.bodies[0]["canary"] == {"app": 1}
    assert posts.bodies[0]["spread"] == {}


@pytest.mark.usefixtures("no_stores", "webhook")
@pytest.mark.parametrize("answer", [status_error(403), status_error(404), httpx.ConnectError("x")])
async def test_an_unread_report_posts_nothing(key_service, posts, answer):
    key_service.answer = answer

    await kms_alarm.check(kms_alarm.Cursor())

    assert posts.bodies == []


@pytest.mark.usefixtures("no_stores", "webhook")
@pytest.mark.parametrize("answer", [status_error(503), status_error(404), raw(boot="short")])
async def test_an_unread_pass_leaves_a_used_cursor_alone(key_service, posts, answer):
    key_service.answer = raw(boot=OTHER_BOOT, canary={"api": 2}, spread={"family": 1})
    cursor = kms_alarm.Cursor()
    await kms_alarm.check(cursor)
    held = copy.deepcopy(cursor)

    key_service.answer = answer
    await kms_alarm.check(cursor)
    assert cursor == held

    key_service.answer = raw(boot=OTHER_BOOT, canary={"api": 2}, spread={"family": 1})
    await kms_alarm.check(cursor)
    assert len(posts.bodies) == 1


@pytest.mark.usefixtures("webhook")
async def test_the_payload_holds_no_identifier(key_service, posts):
    key_service.answer = raw(canary={"worker": 1})

    await kms_alarm.check(kms_alarm.Cursor())

    [body] = posts.bodies
    assert set(body) == {"source", "region", "boot_id", "canary", "spread", "spread_limit"}
    assert set(body["canary"]) <= {"api", "worker", "app"}
    assert set(body["spread"]) <= {"family", "totp", "inbound_address", "other"}


@pytest.mark.usefixtures("no_stores", "webhook")
async def test_the_payload_names_the_installation_region(key_service, posts, monkeypatch):
    """Regions may share one receiver, which must know whose key service to look at."""
    monkeypatch.setattr(get_settings(), "auth_region", "staging-eu")
    key_service.answer = raw(canary={"api": 1})

    await kms_alarm.check(kms_alarm.Cursor())

    assert posts.bodies[0]["region"] == "staging-eu"


@pytest.mark.usefixtures("no_stores", "webhook")
async def test_the_loop_outlives_a_failed_pass(key_service, monkeypatch):
    monkeypatch.setattr(kms_alarm, "KMS_ALARM_INTERVAL_S", 0)
    passes = []

    async def check(_cursor):
        passes.append(1)
        if len(passes) == 1:
            raise RuntimeError("one bad pass")
        if len(passes) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(kms_alarm, "check", check)

    with pytest.raises(asyncio.CancelledError):
        await kms_alarm.run_loop()

    assert len(passes) == 3


@pytest.mark.usefixtures("webhook")
async def test_it_starts_with_the_switch_off(key_service, posts, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_enabled", False)

    task = kms_alarm.start("worker")
    assert task is not None
    await asyncio.sleep(0)
    await kms_alarm.stop(task)

    assert task.cancelled()


@pytest.mark.usefixtures("webhook")
async def test_it_does_not_start_on_any_other_backend(monkeypatch):
    monkeypatch.setattr(get_settings(), "kms_backend", "local")

    assert kms_alarm.start("worker") is None


@pytest.mark.parametrize(
    ("url", "secret"),
    [("", SECRET), ("http://hooks.example.com/kms", SECRET), (WEBHOOK, "short"), (WEBHOOK, "")],
)
async def test_it_does_not_start_without_a_usable_webhook(key_service, monkeypatch, url, secret):
    settings = get_settings()
    monkeypatch.setattr(settings, "secops_webhook_url", SecretStr(url))
    monkeypatch.setattr(settings, "secops_webhook_secret", SecretStr(secret))

    assert kms_alarm.start("worker") is None


async def test_stop_tolerates_no_task():
    await kms_alarm.stop(None)


def test_the_alarm_module_names_no_store_itself():
    """Its own statements only. `kms_tripwires` and `notify` import both stores' clients without
    opening either, which the `no_stores` tests pin at run time."""
    tree = ast.parse((ROOT / "app/services/secops/kms_alarm.py").read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported |= {f"{node.module}.{alias.name}" for alias in node.names}
        elif isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
    for name in imported:
        assert not name.startswith(("sqlalchemy", "redis", "arq", "app.db", "app.models")), name
        assert name not in ("app.db", "app.services.secops.state"), name
    source = (ROOT / "app/services/secops/kms_alarm.py").read_text()
    assert "SessionLocal" not in source
    assert "session" not in source.lower()


async def test_the_worker_hosts_the_alarm(monkeypatch):
    from app.worker import main as worker

    started = []
    stopped = []

    async def stop(task):
        stopped.append(task)

    monkeypatch.setattr(kms_alarm, "start", lambda role: started.append(role) or "task")
    monkeypatch.setattr(kms_alarm, "stop", stop)
    source = (ROOT / "app/services/secops/flusher.py").read_text()
    assert "kms_alarm" not in source, "the flusher stops at the switch; the alarm must not"

    await worker.on_shutdown({"kms_alarm": "task"})
    assert stopped == ["task"]

    tree = ast.parse((ROOT / "app/worker/main.py").read_text())
    startup = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "on_startup"
    )
    assert any(
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "start"
        and getattr(call.func.value, "id", "") == "kms_alarm"
        for call in ast.walk(startup)
    )
