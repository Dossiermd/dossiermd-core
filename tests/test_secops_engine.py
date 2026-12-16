"""The tick: its order, its single flight, and what one failing part must not take down."""

import ast
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import select, text, update

from app import db
from app.audit.log import record_audit
from app.config import get_settings
from app.extensions import decoys
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.secops import (
    SecopsAlert,
    SecopsEvent,
    SecopsMute,
    SecopsUnwrapHourly,
)
from app.models.user import User
from app.security import boundary
from app.services import audit_retention
from app.services.secops import alerts as alert_service
from app.services.secops import (
    db_sensors,
    deadman,
    detectors,
    engine,
    flusher,
    kms_tripwires,
    mutes,
    pseudonym,
    rediscovery,
    sensors,
    state,
)
from app.services.secops.alerts import Fire, TransitionFields
from app.services.secops.constants import (
    REDISCOVERY_LOOKBACK_S,
    TICK_LOCK_KEY,
    TICK_WINDOW_LAG_S,
)
from app.services.secops.db_sensors import DbDeltas, DbReadings
from app.services.secops.detectors import Window, common
from app.services.secops.engine import TickResult, run_tick
from app.services.secops.rules import RULE_BY_ID, RULES
from tests.secops_helpers import alerts

pytestmark = pytest.mark.usefixtures("secops_on")

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
LOGIN_SUCCESS = "login.success"
RECOVERY = "recovery.used"
AUDIT_TAMPER = "insider.audit_tamper"
ONE_SHOT = RULE_BY_ID["ato.recovery_used"]
SPIKE = RULE_BY_ID["ato.brute_force"]
HEARTBEAT_URL = "https://beat.example.com/ping"
NETWORK_A = b"\xaa" * 32
NETWORK_B = b"\xbb" * 32
NETWORK_C = b"\xdd" * 32
TOKEN = b"\xcc" * 32


def _seconds(count: float) -> timedelta:
    return timedelta(seconds=count)


def _event(kind, at, **columns):
    columns.setdefault("attrs", {})
    columns.setdefault("key_id", pseudonym.key_id())
    return SecopsEvent(
        bucket=columns.pop("bucket", at.replace(second=0, microsecond=0)),
        dedupe_key=uuid4().bytes * 2,
        kind=kind,
        category=columns.pop("category", "account"),
        count=columns.pop("count", 1),
        first_seen_at=columns.pop("first_seen_at", at.replace(microsecond=0)),
        last_seen_at=at,
        **columns,
    )


def _user() -> User:
    return User(email=f"{uuid4().hex}@example.com", password_hash="unused", display_name="Test")


async def _add(*rows) -> None:
    async with db.SessionLocal() as session:
        session.add_all(rows)
        await session.commit()


async def _user_id() -> UUID:
    user = _user()
    await _add(user)
    return user.id


async def _tick_state() -> dict:
    async with db.SessionLocal() as session:
        return await state.read_tick(session)


async def _alerts(rule_id: str) -> list[SecopsAlert]:
    async with db.SessionLocal() as session:
        return await alerts(session, rule_id)


class LockRedis:
    def __init__(self, *, held: bool = False) -> None:
        self.held = held
        self.calls: list[dict] = []

    async def set(self, key, value, *, nx, ex):
        self.calls.append({"key": key, "nx": nx, "ex": ex})
        if self.held:
            return None
        self.held = True
        return True

    async def delete(self, key):
        self.held = False

    async def ping(self):
        return True


@pytest.fixture
def heartbeat_url(monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_heartbeat_url", SecretStr(HEARTBEAT_URL))


def _spy(monkeypatch, module, name: str, order: list[str], label: str) -> None:
    real = getattr(module, name)

    async def recorded(*args, **kwargs):
        if not order or order[-1] != label:
            order.append(label)
        return await real(*args, **kwargs)

    monkeypatch.setattr(module, name, recorded)


def _detected(monkeypatch) -> list[tuple]:
    """Records what the engine hands each rule, and then runs it for real."""
    real = detectors.detect
    seen: list[tuple] = []

    async def recorded(session, rule, window, context):
        seen.append((rule, window, context))
        return await real(session, rule, window, context)

    monkeypatch.setattr(detectors, "detect", recorded)
    return seen


def _readings(*, decoy_live: int) -> DbReadings:
    return DbReadings(
        unsupported=False,
        activity_visible=True,
        copy_visible=True,
        stats_visible=True,
        unknown_apps=(),
        copy_out=0,
        role_hash="roles",
        decoy_scans=0,
        decoy_live=decoy_live,
        audit_deletes=0,
        audit_live=0,
    )


# --- Order and flight ------------------------------------------------------------------------


@pytest.mark.usefixtures("heartbeat_url")
async def test_order_of_stages(client, monkeypatch):
    order: list[str] = []
    _spy(monkeypatch, flusher, "flush_now", order, "flush")
    _spy(monkeypatch, rediscovery, "rediscover_audit", order, "rediscovery")
    _spy(monkeypatch, rediscovery, "roll_up_unwraps", order, "rollup")
    _spy(monkeypatch, rediscovery, "sweep_erased", order, "erased sweep")
    _spy(monkeypatch, db_sensors, "read_catalogs", order, "db sensors")
    _spy(monkeypatch, kms_tripwires, "read_report", order, "key service")
    _spy(monkeypatch, sensors, "evaluate", order, "sensor state")
    _spy(monkeypatch, detectors, "detect", order, "rules")
    _spy(monkeypatch, kms_tripwires, "settle", order, "key service settled")
    _spy(monkeypatch, mutes, "expire_due", order, "mute expiry")
    _spy(monkeypatch, alert_service, "promote_unmuted", order, "promotion")
    _spy(monkeypatch, alert_service, "auto_resolve", order, "auto resolve")

    async def heartbeat():
        order.append("heartbeat")
        return True

    result = await run_tick(now=NOW, heartbeat=heartbeat)

    assert result.ran
    assert order == [
        "flush",
        "rediscovery",
        "rollup",
        "erased sweep",
        "db sensors",
        "key service",
        "sensor state",
        "rules",
        "key service settled",
        "mute expiry",
        "promotion",
        "auto resolve",
        "heartbeat",
    ]


async def test_single_flight(client, monkeypatch):
    seen = _detected(monkeypatch)
    held = LockRedis(held=True)

    assert await run_tick(now=NOW, redis=held) == TickResult(ran=False, fires=0, failed_rules=())
    assert seen == []
    assert await _tick_state() == {}

    free = LockRedis()
    assert (await run_tick(now=NOW, redis=free)).ran
    assert free.calls == [{"key": TICK_LOCK_KEY, "nx": True, "ex": 90}]
    assert (await run_tick(now=NOW + _seconds(60), redis=None)).ran


async def test_the_lock_is_released_for_the_next_minute(client):
    redis = LockRedis()
    assert (await run_tick(now=NOW, redis=redis)).ran
    assert (await run_tick(now=NOW + _seconds(60), redis=redis)).ran


async def test_a_failed_stage_releases_the_lock(client, monkeypatch):
    async def fails(_session, _now):
        raise RuntimeError("stage")

    monkeypatch.setattr(rediscovery, "rediscover_audit", fails)
    redis = LockRedis()
    with pytest.raises(RuntimeError):
        await run_tick(now=NOW, redis=redis)
    assert redis.held is False


async def test_a_failed_release_does_not_fail_the_tick(client):
    class StuckLock(LockRedis):
        async def delete(self, key):
            raise OSError("redis went away")

    assert (await run_tick(now=NOW, redis=StuckLock())).ran


async def test_a_failed_flush_does_not_stop_the_tick(client, monkeypatch):
    seen = _detected(monkeypatch)

    async def fails(*, redis=None, session_factory=None):
        raise TimeoutError

    monkeypatch.setattr(flusher, "flush_now", fails)
    assert (await run_tick(now=NOW)).ran
    assert seen


async def test_the_real_redis_reaches_the_flush_and_the_sensors(client, monkeypatch):
    handed: dict[str, object] = {}
    real_flush, real_evaluate = flusher.flush_now, sensors.evaluate

    async def flush(*, redis=None, session_factory=None):
        handed["flush"] = redis
        return await real_flush(redis=redis, session_factory=session_factory)

    async def evaluate(session, now, *, redis):
        handed["sensors"] = redis
        return await real_evaluate(session, now, redis=redis)

    monkeypatch.setattr(flusher, "flush_now", flush)
    monkeypatch.setattr(sensors, "evaluate", evaluate)
    redis = LockRedis()
    await run_tick(now=NOW, redis=redis)
    assert handed == {"flush": redis, "sensors": redis}


# --- Rules -------------------------------------------------------------------------------------


async def test_failing_rule_records_itself_and_others_run(client, monkeypatch):
    user_id = await _user_id()
    await _add(_event(RECOVERY, NOW - _seconds(60), user_id=user_id))

    async def explodes(_session, _rule, _window, _context):
        raise RuntimeError("detector")

    monkeypatch.setitem(detectors.CUSTOM, "platform.key_integrity", explodes)
    result = await run_tick(now=NOW)

    assert result.failed_rules == ("platform.key_integrity",)
    assert result.fires == 1
    assert (await _tick_state())["rule_failures"] == {"platform.key_integrity": NOW.isoformat()}
    assert [row.entity_key for row in await _alerts(ONE_SHOT.id)] == [str(user_id)]


async def test_a_fire_the_table_refuses_fails_only_that_rule(client, monkeypatch):
    user_id = await _user_id()
    await _add(_event(RECOVERY, NOW - _seconds(60), user_id=user_id))

    async def refused(_session, rule, _window, _context):
        return [
            Fire(
                rule_id=rule.id,
                entity_type="not-a-type",
                entity_key="x",
                observed=1,
                evidence_until=NOW,
            )
        ]

    monkeypatch.setitem(detectors.CUSTOM, "platform.key_integrity", refused)
    result = await run_tick(now=NOW)

    assert result.failed_rules == ("platform.key_integrity",)
    assert await _alerts("platform.key_integrity") == []
    assert len(await _alerts(ONE_SHOT.id)) == 1


async def test_rule_failure_stays_on_record_after_the_rule_recovers(client, monkeypatch):
    async def explodes(_session, _rule, _window, _context):
        raise RuntimeError("detector")

    with monkeypatch.context() as patched:
        patched.setitem(detectors.CUSTOM, "platform.key_integrity", explodes)
        await run_tick(now=NOW)
    result = await run_tick(now=NOW + _seconds(60))

    assert result.failed_rules == ()
    assert (await _tick_state())["rule_failures"] == {"platform.key_integrity": NOW.isoformat()}


async def test_window_ends_30_seconds_before_now(client, monkeypatch):
    seen = _detected(monkeypatch)
    await run_tick(now=NOW)

    assert TICK_WINDOW_LAG_S == 30
    assert {window.end for _, window, _ in seen} == {NOW - _seconds(30)}
    for rule, window, _ in seen:
        assert window.start == window.end - _seconds(rule.window_seconds)


async def test_an_event_inside_the_lag_waits_for_the_next_tick(client):
    user_id = await _user_id()
    await _add(_event(RECOVERY, NOW - _seconds(5), user_id=user_id))

    assert await _alerts(ONE_SHOT.id) == [] and (await run_tick(now=NOW)).fires == 0
    assert (await run_tick(now=NOW + _seconds(60))).fires == 1


@pytest.mark.pg
async def test_statement_timeout_per_rule(pg_client, secops_pg_clean, monkeypatch):
    real = detectors.detect
    timeouts: list[str] = []

    async def spied(session, rule, window, context):
        timeouts.append(await session.scalar(text("SHOW statement_timeout")))
        return await real(session, rule, window, context)

    monkeypatch.setattr(detectors, "detect", spied)
    result = await run_tick(now=datetime.now(UTC))

    assert result.ran and result.failed_rules == ()
    assert len(timeouts) == sum(not rule.requires_enforce for rule in RULES)
    assert set(timeouts) == {"10s"}


async def test_rule_with_requires_enforce_skipped_in_prepare(client, monkeypatch):
    seen = _detected(monkeypatch)
    monkeypatch.setattr(get_settings(), "session_mode", "prepare")
    await run_tick(now=NOW)
    prepared = {rule.id for rule, _, _ in seen}
    assert "ato.refresh_reuse" not in prepared
    assert prepared == {rule.id for rule in RULES} - {"ato.refresh_reuse"}

    seen.clear()
    monkeypatch.setattr(get_settings(), "session_mode", "enforce")
    await run_tick(now=NOW + _seconds(60))
    assert {rule.id for rule, _, _ in seen} == {rule.id for rule in RULES}


async def test_the_test_rule_is_never_run(client, monkeypatch):
    seen = _detected(monkeypatch)
    await run_tick(now=NOW)
    assert "secops.test" not in {rule.id for rule, _, _ in seen}


async def test_never_opens_a_family_cipher(client, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("the detector never reads content")

    monkeypatch.setattr(boundary, "open_family_cipher", forbidden)
    user_id = await _user_id()
    await _add(_event(RECOVERY, NOW - _seconds(60), user_id=user_id))

    result = await run_tick(now=NOW)

    assert result == TickResult(ran=True, fires=1, failed_rules=())


def _cipher_reach(source: str) -> set[str]:
    """What in this source names the crypto boundary, however it was imported."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import | ast.ImportFrom):
            names |= {alias.name for alias in node.names}
            names.add(getattr(node, "module", None) or "")
        elif isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    return names & {"open_family_cipher", "boundary", "app.security.boundary"}


@pytest.mark.parametrize(
    "source",
    [
        "from app.security.boundary import open_family_cipher",
        "from app.security.boundary import open_family_cipher as reader",
        "from app.security import boundary",
        "from app.security import (\n    boundary as crypto,\n)",
        "import app.security.boundary",
        "def read(module):\n    return module.open_family_cipher",
    ],
)
def test_the_cipher_gate_sees_every_way_of_reaching_it(source):
    assert _cipher_reach(source)


def test_no_secops_module_reaches_a_family_cipher():
    package = Path(detectors.__file__).parent.parent
    modules = sorted(package.rglob("*.py"))

    assert package / "detectors" / "threshold.py" in modules
    assert {
        str(path.relative_to(package)): reach
        for path in modules
        if (reach := _cipher_reach(path.read_text()))
    } == {}


async def test_fires_counts_what_landed_on_an_alert(client):
    user_id = await _user_id()
    await _add(_event(RECOVERY, NOW - _seconds(60), user_id=user_id))
    assert (await run_tick(now=NOW)).fires == 1
    assert (await run_tick(now=NOW + _seconds(60))).fires == 1
    [row] = await _alerts(ONE_SHOT.id)
    # A rescan of the same evidence is no new occurrence.
    assert row.occurrences == 1


# --- State ---------------------------------------------------------------------------------


async def test_writes_tick_state_and_first_tick(client, monkeypatch):
    async def policy(_session):
        return {"routine_days": 91, "days": 366, "security_days": 731, "exempt_security": False}

    monkeypatch.setattr(audit_retention, "get_audit_retention", policy)
    later = NOW + _seconds(60)

    await run_tick(now=NOW)
    first = await _tick_state()
    await run_tick(now=later)
    second = await _tick_state()

    assert first["first_tick_at"] == NOW.isoformat()
    assert first["last_tick_at"] == NOW.isoformat()
    assert first["last_window_end"] == (NOW - _seconds(30)).isoformat()
    assert first["version"] == 1
    assert second["first_tick_at"] == NOW.isoformat()
    assert second["last_tick_at"] == later.isoformat()
    assert second["last_window_end"] == (later - _seconds(30)).isoformat()
    assert second["retention_windows"] == {"routine_days": 91, "days": 366, "security_days": 731}
    assert second["rule_failures"] == {}
    assert second["sensors"].keys() == {spec.id for spec in sensors.SENSORS}
    audit_tail = second["sensors"]["audit_tail"]
    assert audit_tail["state"] == "live"
    assert datetime.fromisoformat(audit_tail["since"]) == later


async def test_retention_windows_are_the_real_policy(client):
    await run_tick(now=NOW)
    async with db.SessionLocal() as session:
        policy = await audit_retention.get_audit_retention(session)
    assert (await _tick_state())["retention_windows"] == {
        key: policy[key] for key in ("routine_days", "days", "security_days")
    }


async def test_an_unreadable_retention_policy_keeps_the_last_windows(client, monkeypatch):
    await run_tick(now=NOW)
    stored = (await _tick_state())["retention_windows"]

    async def unreadable(_session):
        raise audit_retention.AuditRetentionPolicyError("audit_retention_policy_unavailable")

    monkeypatch.setattr(audit_retention, "get_audit_retention", unreadable)
    assert (await run_tick(now=NOW + _seconds(60))).ran
    assert (await _tick_state())["retention_windows"] == stored


async def test_context_carries_the_last_tick_as_previous_sensors(client, monkeypatch):
    seen = _detected(monkeypatch)
    await run_tick(now=NOW)
    first_context = seen[0][2]
    assert first_context.previous_sensors == {}
    assert first_context.now == NOW
    assert first_context.sensors["audit_tail"].state == "stale"

    seen.clear()
    await run_tick(now=NOW + _seconds(60))
    second_context = seen[0][2]
    assert second_context.previous_sensors["audit_tail"].state == "stale"
    assert second_context.sensors["audit_tail"].state == "live"


@pytest.mark.parametrize(
    ("beat", "written", "absent"),
    [
        (True, "last_heartbeat_ok_at", "last_heartbeat_failed_at"),
        (False, "last_heartbeat_failed_at", "last_heartbeat_ok_at"),
    ],
)
@pytest.mark.usefixtures("heartbeat_url")
async def test_heartbeat_outcome_is_stored(client, beat, written, absent):
    async def heartbeat():
        return beat

    await run_tick(now=NOW, heartbeat=heartbeat)
    stored = await _tick_state()
    assert stored[written] == NOW.isoformat()
    assert absent not in stored


@pytest.mark.usefixtures("heartbeat_url")
async def test_a_raising_heartbeat_is_a_failed_one(client):
    async def heartbeat():
        raise OSError("no route")

    assert (await run_tick(now=NOW, heartbeat=heartbeat)).ran
    assert (await _tick_state())["last_heartbeat_failed_at"] == NOW.isoformat()


async def test_no_heartbeat_configured_writes_neither_time(client):
    assert get_settings().secops_heartbeat_url.get_secret_value() == ""

    await run_tick(now=NOW, heartbeat=deadman.ping_heartbeat)

    stored = await _tick_state()
    assert "last_heartbeat_ok_at" not in stored and "last_heartbeat_failed_at" not in stored


async def test_an_unusable_heartbeat_url_is_a_failed_ping(client, monkeypatch):
    plain = SecretStr("http://beat.example.com/ping")
    monkeypatch.setattr(get_settings(), "secops_heartbeat_url", plain)

    await run_tick(now=NOW, heartbeat=deadman.ping_heartbeat)

    assert (await _tick_state())["last_heartbeat_failed_at"] == NOW.isoformat()


@pytest.mark.usefixtures("heartbeat_url")
async def test_heartbeat_times_outlive_a_tick_without_one(client):
    async def heartbeat():
        return True

    await run_tick(now=NOW, heartbeat=heartbeat)
    await run_tick(now=NOW + _seconds(60))
    assert (await _tick_state())["last_heartbeat_ok_at"] == NOW.isoformat()


# --- Mutes and closure -----------------------------------------------------------------------


async def _suppressed_alert(rule_id: str, *, last_seen: datetime) -> None:
    rule = RULE_BY_ID[rule_id]
    await _add(
        SecopsAlert(
            rule_id=rule.id,
            category=rule.category,
            severity=rule.severity,
            mode=rule.mode,
            state="suppressed",
            entity_type=rule.entity_type,
            entity_key="ab" * 32,
            occurrences=1,
            first_seen_at=last_seen.replace(microsecond=0),
            last_seen_at=last_seen,
            evidence={},
            notify_state="none",
            key_id=pseudonym.key_id(),
        )
    )


async def test_mute_expiry_and_promotion_run_each_tick(client):
    rule_id = "exfil.link_enumeration"
    admin = AdminUser(
        email="owner@example.com",
        password_hash="unused",
        display_name="Owner",
        role=AdminRole.super_admin,
    )
    await _add(admin)
    async with db.SessionLocal() as session:
        await mutes.create_mute(
            session,
            mute_id=uuid4(),
            rule_id=rule_id,
            entity_type=None,
            entity_key=None,
            days=1,
            reason="noisy_rule",
            admin_id=admin.id,
            now=NOW,
        )
        await session.commit()
    expired = NOW + timedelta(days=1, seconds=1)
    await _suppressed_alert(rule_id, last_seen=expired - _seconds(60))

    result = await run_tick(now=expired)

    assert result.failed_rules == ()
    [alert] = await _alerts(rule_id)
    assert (alert.state, alert.notify_state) == ("open", "pending")
    async with db.SessionLocal() as session:
        mute = await session.scalar(select(SecopsMute))
    assert mute.end_reason == "expired"
    assert mutes.as_utc(mute.ended_at) == expired


async def test_auto_resolve_runs_each_tick(client):
    await _suppressed_alert(SPIKE.id, last_seen=NOW - timedelta(days=15))
    async with db.SessionLocal() as session:
        row = await session.scalar(select(SecopsAlert))
        row.state = "open"
        await session.commit()

    await run_tick(now=NOW)

    [alert] = await _alerts(SPIKE.id)
    assert (alert.state, alert.disposition) == ("resolved", "no_action")


# --- Database stage ----------------------------------------------------------------------------


async def test_deltas_reach_the_rules(client, monkeypatch):
    seen = _detected(monkeypatch)

    async def stubbed(_session, _now):
        return _readings(decoy_live=5)

    monkeypatch.setattr(db_sensors, "read_catalogs", stubbed)
    await run_tick(now=NOW)
    assert isinstance(seen[0][2].db, DbDeltas)


async def test_a_sibling_swallowed_on_old_evidence_leaves_a_landed_delta_settled(
    client, monkeypatch
):
    """Holding the delta would refire it, and reopen it once closed."""

    async def stubbed(_session, _now):
        return _readings(decoy_live=5)

    async def close(rule_type, at):
        async with db.SessionLocal() as session:
            for row in await alerts(session, AUDIT_TAMPER):
                if row.entity_type == rule_type and row.state != "resolved":
                    row.state, row.disposition = "resolved", "no_action"
                    row.resolved_at, row.resolved_by_admin_id = at, uuid4()
            await session.commit()

    monkeypatch.setattr(db_sensors, "read_catalogs", stubbed)
    await run_tick(now=NOW)
    prune = _event(
        "audit.audit_prune_request", NOW + _seconds(30), category="operator", admin_id=uuid4()
    )
    await _add(prune)
    await run_tick(now=NOW + _seconds(60))
    await close("operator", NOW + _seconds(70))
    async with db.SessionLocal() as session:
        stored = await state.read_baseline(session)
        await state.write_baseline(session, {**stored, "pending": {"unexplained_deletes": 3}})
        await session.commit()

    await run_tick(now=NOW + _seconds(120))

    async with db.SessionLocal() as session:
        assert (await state.read_baseline(session))["pending"] == {}
    [delta] = [row for row in await _alerts(AUDIT_TAMPER) if row.entity_type == "instance"]
    assert (delta.state, delta.occurrences) == ("open", 1)

    await close("instance", NOW + _seconds(125))
    await run_tick(now=NOW + _seconds(180))
    await run_tick(now=NOW + _seconds(240))

    rows = await _alerts(AUDIT_TAMPER)
    assert [row.state for row in rows if row.entity_type == "instance"] == ["resolved"]
    assert [row.state for row in rows if row.entity_type == "operator"] == ["resolved"]


async def test_unsupported_db_gives_no_context(client, monkeypatch):
    seen = _detected(monkeypatch)

    await run_tick(now=NOW)

    assert seen and {context.db for _, _, context in seen} == {None}
    async with db.SessionLocal() as session:
        registered = decoys()
        if registered is not None:  # nothing is planted in an extension's decoy table
            planted = text(f"SELECT count(*) FROM {registered.table}")  # noqa: S608
            assert await session.scalar(planted) == 0
        baseline = await state.read_baseline(session)
    assert baseline["unsupported"] is True
    assert baseline["taken_at"] == NOW.isoformat()


# --- Tick gaps -----------------------------------------------------------------------------


async def test_one_shot_evidence_survives_a_tick_gap(client, monkeypatch):
    await run_tick(now=NOW)
    user_id = await _user_id()
    back = NOW + timedelta(hours=2)
    hour = (back - _seconds(5400)).replace(minute=0, second=0, microsecond=0)
    await _add(
        _event(RECOVERY, back - _seconds(360), user_id=user_id),
        SecopsUnwrapHourly(
            hour=hour,
            actor_type="worker",
            actor_id="cli",
            scope_ref="none",
            requests=1,
            updated_at=back,
        ),
    )
    read: list[common.UnwrapRow] = []

    async def unwraps(session, rule, window, _context):
        read.extend(await common.unwrap_requests(session, window))
        return []

    monkeypatch.setitem(detectors.CUSTOM, "insider.cli_unwrap", unwraps)
    seen = _detected(monkeypatch)

    await run_tick(now=back)

    assert [row.entity_key for row in await _alerts(ONE_SHOT.id)] == [str(user_id)]
    assert [(row.actor_id, row.requests) for row in read] == [("cli", 1)]
    windows = {rule.id: window for rule, window, _ in seen}
    assert windows[ONE_SHOT.id].start == NOW - _seconds(30)
    assert windows["insider.cli_unwrap"].start == NOW - _seconds(30)


async def test_a_retention_read_fault_keeps_the_stored_windows(client, monkeypatch):
    await run_tick(now=NOW)
    stored = (await _tick_state())["retention_windows"]

    async def unreadable(_session):
        raise audit_retention.AuditRetentionPolicyError

    monkeypatch.setattr(audit_retention, "get_audit_retention", unreadable)
    await run_tick(now=NOW + _seconds(60))

    assert (await _tick_state())["retention_windows"] == stored


async def test_retention_windows_are_read_before_rediscovery(client, monkeypatch):
    order: list[str] = []
    real_windows = engine._retention_windows
    real_audit = engine._read_the_audit_log

    async def windows():
        order.append("windows")
        return await real_windows()

    async def audit_log(now):
        order.append("audit log")
        return await real_audit(now)

    monkeypatch.setattr(engine, "_retention_windows", windows)
    monkeypatch.setattr(engine, "_read_the_audit_log", audit_log)

    await run_tick(now=NOW)

    assert order == ["windows", "audit log"]


async def test_one_shot_widening_stops_at_the_rediscovery_lookback(client, monkeypatch):
    await run_tick(now=NOW)
    seen = _detected(monkeypatch)
    back = NOW + timedelta(days=2)

    await run_tick(now=back)

    windows = {rule.id: window for rule, window, _ in seen}
    end = back - _seconds(30)
    assert windows[ONE_SHOT.id].start == end - _seconds(REDISCOVERY_LOOKBACK_S)


async def test_first_tick_has_no_widening(client, monkeypatch):
    seen = _detected(monkeypatch)
    await run_tick(now=NOW)
    window = {rule.id: window for rule, window, _ in seen}[ONE_SHOT.id]
    assert window.start == NOW - _seconds(30 + ONE_SHOT.window_seconds)


async def test_a_counted_rule_keeps_its_fixed_window(client, monkeypatch):
    await run_tick(now=NOW)
    seen = _detected(monkeypatch)
    back = NOW + timedelta(hours=2)

    await run_tick(now=back)

    window = {rule.id: window for rule, window, _ in seen}[SPIKE.id]
    assert window.start == back - _seconds(30 + SPIKE.window_seconds)


async def test_widening_does_not_refire_closed_evidence(client):
    user_id = await _user_id()
    admin_id = uuid4()
    # One row spanning the tick: seen before the window closed, and still reading after it.
    await _add(
        _event(
            RECOVERY,
            NOW + _seconds(10),
            user_id=user_id,
            first_seen_at=NOW - _seconds(40),
            bucket=NOW - _seconds(60),
        )
    )
    assert (await run_tick(now=NOW)).fires == 1
    async with db.SessionLocal() as session:
        row = await session.scalar(select(SecopsAlert))
        await alert_service.transition(
            session,
            row,
            action="resolve",
            actor_admin_id=admin_id,
            fields=TransitionFields(),
            now=NOW + _seconds(60),
        )
        await session.commit()

    result = await run_tick(now=NOW + timedelta(hours=2))

    assert result.fires == 0
    [alert] = await _alerts(ONE_SHOT.id)
    assert alert.state == "resolved"
    assert alert.occurrences == 1


async def _audit_at(action: AuditAction, at: datetime, actor_type: ActorType, actor: str) -> None:
    resource = str(uuid4())
    async with db.SessionLocal() as session:
        await record_audit(
            session,
            actor_type=actor_type,
            actor_id=actor,
            action=action,
            family_id=None,
            resource=resource,
            reason=None,
        )
        await session.flush()
        await session.execute(
            update(AuditLog).where(AuditLog.resource == resource).values(created_at=at)
        )
        await session.commit()


def _shrink_batch(monkeypatch, size: int) -> None:
    monkeypatch.setattr(rediscovery, "REDISCOVERY_BATCH", size)
    monkeypatch.setattr(engine, "REDISCOVERY_BATCH", size)


async def test_one_shot_evidence_survives_a_rediscovery_backlog(client, monkeypatch):
    rule_id = "insider.operator_session_reuse"
    await run_tick(now=NOW)
    _shrink_batch(monkeypatch, 3)
    held = (NOW - _seconds(30)).isoformat()
    for minute in range(5):
        await _audit_at(
            AuditAction.document_malware_blocked,
            NOW + timedelta(minutes=10 + minute),
            ActorType.user,
            str(uuid4()),
        )
    await _audit_at(
        AuditAction.session_reuse, NOW + timedelta(minutes=60), ActorType.admin, str(uuid4())
    )
    back = NOW + timedelta(minutes=90)

    await run_tick(now=back)
    assert (await _tick_state())["last_window_end"] == held
    assert await _alerts(rule_id) == []

    await run_tick(now=back + _seconds(60))
    assert (await _tick_state())["last_window_end"] == held
    assert len(await _alerts(rule_id)) == 1

    drained = back + _seconds(120)
    await run_tick(now=drained)
    assert (await _tick_state())["last_window_end"] == (drained - _seconds(30)).isoformat()


async def test_a_backlog_on_the_first_tick_holds_from_that_tick(client, monkeypatch):
    _shrink_batch(monkeypatch, 1)
    for minute in range(3):
        await _audit_at(
            AuditAction.document_malware_blocked,
            NOW - _seconds(600 - minute),
            ActorType.user,
            str(uuid4()),
        )
    await run_tick(now=NOW)
    assert (await _tick_state())["last_window_end"] == (NOW - _seconds(30)).isoformat()

    await run_tick(now=NOW + _seconds(60))
    assert (await _tick_state())["last_window_end"] == (NOW - _seconds(30)).isoformat()


def _failing(monkeypatch, *rule_ids: str) -> None:
    real = detectors.detect

    async def detect(session, rule, window, context):
        if rule.id in rule_ids:
            raise TimeoutError
        return await real(session, rule, window, context)

    monkeypatch.setattr(detectors, "detect", detect)


async def test_a_failed_one_shot_rule_keeps_its_window_until_it_runs(client, monkeypatch):
    await run_tick(now=NOW)
    user_id = await _user_id()
    await _add(_event(RECOVERY, NOW + _seconds(30), user_id=user_id))
    failing_from = NOW + _seconds(60)
    held = (failing_from - _seconds(30 + ONE_SHOT.window_seconds)).isoformat()

    with monkeypatch.context() as patched:
        _failing(patched, ONE_SHOT.id)
        for minute in range(1, 8):
            result = await run_tick(now=NOW + timedelta(minutes=minute))
            assert result.failed_rules == (ONE_SHOT.id,)
    assert (await _tick_state())["rule_window_holds"] == {ONE_SHOT.id: held}
    assert await _alerts(ONE_SHOT.id) == []

    result = await run_tick(now=NOW + timedelta(minutes=8))

    assert result.failed_rules == ()
    assert [row.entity_key for row in await _alerts(ONE_SHOT.id)] == [str(user_id)]
    assert (await _tick_state())["rule_window_holds"] == {}


async def test_a_failed_counted_rule_holds_nothing(client, monkeypatch):
    _failing(monkeypatch, SPIKE.id)
    assert (await run_tick(now=NOW)).failed_rules == (SPIKE.id,)
    assert (await _tick_state())["rule_window_holds"] == {}


async def test_a_held_window_stops_at_the_rediscovery_lookback(client, monkeypatch):
    with monkeypatch.context() as patched:
        _failing(patched, ONE_SHOT.id)
        await run_tick(now=NOW)
    seen = _detected(monkeypatch)
    back = NOW + timedelta(hours=4)

    await run_tick(now=back)

    windows = {rule.id: window for rule, window, _ in seen}
    assert windows[ONE_SHOT.id].start == back - _seconds(30 + REDISCOVERY_LOOKBACK_S)


async def test_a_rule_skipped_in_prepare_gives_up_its_hold(client, monkeypatch):
    rule_id = "ato.refresh_reuse"
    monkeypatch.setattr(get_settings(), "session_mode", "enforce")
    with monkeypatch.context() as patched:
        _failing(patched, rule_id)
        await run_tick(now=NOW)
    assert rule_id in (await _tick_state())["rule_window_holds"]

    monkeypatch.setattr(get_settings(), "session_mode", "prepare")
    await run_tick(now=NOW + _seconds(60))

    assert (await _tick_state())["rule_window_holds"] == {}


# --- Erasure ------------------------------------------------------------------------------------


def _landing_after_the_sweep(monkeypatch, row: SecopsEvent) -> None:
    real = sensors.evaluate

    async def evaluate(session, now, *, redis):
        await _add(row)
        return await real(session, now, redis=redis)

    monkeypatch.setattr(sensors, "evaluate", evaluate)


async def test_a_row_landing_after_the_sweep_mints_no_alert_for_an_erased_user(client, monkeypatch):
    gone = uuid4()
    with monkeypatch.context() as patched:
        _landing_after_the_sweep(patched, _event(RECOVERY, NOW - _seconds(60), user_id=gone))
        result = await run_tick(now=NOW)
    await run_tick(now=NOW + _seconds(60))

    assert result.fires == 0
    assert await _alerts(ONE_SHOT.id) == []
    async with db.SessionLocal() as session:
        assert (await session.scalar(select(SecopsEvent))).user_id is None


async def test_a_row_landing_after_the_sweep_still_fires_for_a_living_user(client, monkeypatch):
    user_id = await _user_id()
    _landing_after_the_sweep(monkeypatch, _event(RECOVERY, NOW - _seconds(60), user_id=user_id))

    assert (await run_tick(now=NOW)).fires == 1
    assert [row.entity_key for row in await _alerts(ONE_SHOT.id)] == [str(user_id)]


# --- Shared reads ----------------------------------------------------------------------------


def _hour_window() -> Window:
    return Window(start=NOW - timedelta(hours=1), end=NOW)


async def test_first_seen_networks_by_user_and_by_token(client):
    user_id, other_user = await _user_id(), await _user_id()
    inside = NOW - timedelta(minutes=30)
    later = NOW - timedelta(minutes=10)
    earlier = NOW - timedelta(days=30)
    await _add(
        _event(LOGIN_SUCCESS, later, user_id=user_id, network_hash=NETWORK_A),
        _event(LOGIN_SUCCESS, inside, user_id=user_id, network_hash=NETWORK_A),
        _event(LOGIN_SUCCESS, later, user_id=user_id, network_hash=NETWORK_B),
        _event(LOGIN_SUCCESS, earlier, user_id=user_id, network_hash=NETWORK_B),
        _event(LOGIN_SUCCESS, later, user_id=user_id, network_hash=NETWORK_C),
        _event(LOGIN_SUCCESS, earlier, user_id=user_id, network_hash=NETWORK_C),
        # Another principal on the network proves nothing about this one.
        _event(LOGIN_SUCCESS, earlier, user_id=other_user, network_hash=NETWORK_A),
        _event("pat.used", later, token_hash=TOKEN, network_hash=NETWORK_B),
        _event("pat.used", earlier, token_hash=TOKEN, network_hash=NETWORK_A),
        _event("pat.used", later, token_hash=TOKEN, network_hash=NETWORK_A),
    )
    window = _hour_window()

    async with db.SessionLocal() as session:
        by_user = await common.first_seen_networks(
            session, window=window, kinds=(LOGIN_SUCCESS,), user_id=user_id
        )
        by_token = await common.first_seen_networks(
            session, window=window, kinds=("pat.used",), token_hash=TOKEN
        )

    assert {key: value.replace(tzinfo=UTC) for key, value in by_user.items()} == {
        NETWORK_A: inside.replace(microsecond=0)
    }
    assert list(by_token) == [NETWORK_B]


async def test_first_seen_networks_needs_exactly_one_principal(client):
    async with db.SessionLocal() as session:
        with pytest.raises(ValueError):
            await common.first_seen_networks(session, window=_hour_window(), kinds=(LOGIN_SUCCESS,))
        with pytest.raises(ValueError):
            await common.first_seen_networks(
                session,
                window=_hour_window(),
                kinds=(LOGIN_SUCCESS,),
                user_id=uuid4(),
                token_hash=TOKEN,
            )


async def test_a_failed_attempt_never_makes_a_network_known(client):
    user_id = await _user_id()
    await _add(
        _event("login.failed", NOW - timedelta(days=2), user_id=user_id, network_hash=NETWORK_A),
        _event(LOGIN_SUCCESS, NOW - _seconds(600), user_id=user_id, network_hash=NETWORK_A),
    )
    async with db.SessionLocal() as session:
        seen = await common.first_seen_networks(
            session, window=_hour_window(), kinds=(LOGIN_SUCCESS,), user_id=user_id
        )
    assert list(seen) == [NETWORK_A]


async def test_first_seen_reads_ignore_a_rotated_key(client):
    user_id = await _user_id()
    at = NOW - _seconds(600)
    await _add(
        _event(LOGIN_SUCCESS, at, user_id=user_id, network_hash=NETWORK_A),
        _event(
            LOGIN_SUCCESS,
            NOW - timedelta(days=2),
            user_id=user_id,
            network_hash=NETWORK_A,
            key_id="0" * 16,
        ),
        _event(LOGIN_SUCCESS, at, user_id=user_id, network_hash=NETWORK_B, key_id="0" * 16),
    )
    async with db.SessionLocal() as session:
        seen = await common.first_seen_networks(
            session, window=_hour_window(), kinds=(LOGIN_SUCCESS,), user_id=user_id
        )
    assert list(seen) == [NETWORK_A]


async def test_new_device_logins_reads_only_new_devices_in_the_window(client):
    user_id = await _user_id()
    at = NOW - _seconds(600)
    await _add(
        _event(
            LOGIN_SUCCESS,
            at,
            user_id=user_id,
            network_hash=NETWORK_A,
            coarse_hash=NETWORK_B,
            attrs={"new_device": 1},
        ),
        _event(LOGIN_SUCCESS, at, user_id=user_id, attrs={"new_device": 0}),
        _event(LOGIN_SUCCESS, at, user_id=user_id, attrs={"new_device": 1}, key_id="0" * 16),
        _event(LOGIN_SUCCESS, NOW - timedelta(days=1), user_id=user_id, attrs={"new_device": 1}),
    )
    async with db.SessionLocal() as session:
        [row] = await common.new_device_logins(session, _hour_window())
    assert (row.user_id, row.network_hash, row.coarse_hash) == (user_id, NETWORK_A, NETWORK_B)
    assert row.first_seen_at.replace(tzinfo=UTC) == at.replace(microsecond=0)


async def test_unwrap_requests_reads_every_hour_the_window_touches(client):
    window = Window(start=NOW - _seconds(5400), end=NOW - _seconds(60))

    def row(hour: datetime, requests: int) -> SecopsUnwrapHourly:
        return SecopsUnwrapHourly(
            hour=hour,
            actor_type="user",
            actor_id=str(uuid4()),
            scope_ref="none",
            requests=requests,
            updated_at=NOW,
        )

    await _add(
        row(NOW - timedelta(hours=2), 1),
        row(NOW - timedelta(hours=1), 2),
        row(NOW, 3),
    )
    async with db.SessionLocal() as session:
        found = await common.unwrap_requests(session, window)
    assert [item.requests for item in found] == [1, 2]


async def test_one_tick_reads_the_key_service_once(client, monkeypatch):
    reads: list[int] = []
    real_read = kms_tripwires.read_report

    async def read():
        reads.append(1)
        return await real_read()

    monkeypatch.setattr(kms_tripwires, "read_report", read)

    await run_tick(now=NOW)

    assert len(reads) == 1
