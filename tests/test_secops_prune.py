"""The retention half of the secops tables."""

import secrets
from datetime import UTC, datetime, timedelta
from itertools import count
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update

from app import db
from app.config import get_settings
from app.models.secops import (
    SecopsAlert,
    SecopsBlock,
    SecopsEvent,
    SecopsMute,
    SecopsUnwrapHourly,
)
from app.services.secops import alerts, jobs, prune, pseudonym
from app.services.secops.constants import (
    ALERT_ENTITY_CLEAR_DAYS,
    ALERT_RETENTION_DAYS,
    AUTO_RESOLVE_QUIET_S,
    CONTROL_RETENTION_DAYS,
    EVENT_RETENTION_LONG_DAYS,
    EVENT_RETENTION_SHORT_DAYS,
    PRUNE_TIME_BUDGET_S,
    UNWRAP_RETENTION_DAYS,
)
from app.services.secops.prune import run_prune
from app.services.secops.signals import AUDIT_RETENTION_DAYS, SIGNALS, SignalKind

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
SHORT_KIND = SignalKind.PAT_INVALID.value
LONG_KIND = SignalKind.LOGIN_FAILED.value
AUDIT_KIND = "audit.mfa_disabled"
DRIVER_TEXT = "statement parameters the log must not carry"
pytestmark = pytest.mark.usefixtures("client")


def days_ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


def event_row(kind: str, at: datetime) -> SecopsEvent:
    return SecopsEvent(
        bucket=at,
        dedupe_key=secrets.token_bytes(32),
        kind=kind,
        category="account",
        count=1,
        first_seen_at=at,
        last_seen_at=at,
        key_id=pseudonym.key_id(),
    )


def alert_row(*, state: str = "resolved", resolved: datetime | None = None) -> SecopsAlert:
    return SecopsAlert(
        rule_id="ato.password_spray",
        category="ato",
        severity="high",
        mode="live",
        state=state,
        entity_type="account",
        entity_key=str(uuid4()),
        first_seen_at=days_ago(1000),
        last_seen_at=days_ago(1000),
        disposition="benign" if state == "resolved" else None,
        resolved_at=resolved,
        key_id=pseudonym.key_id(),
    )


def mute_row(expires_at: datetime) -> SecopsMute:
    return SecopsMute(
        rule_id="ato.password_spray",
        reason="known_test",
        created_by_admin_id=uuid4(),
        created_at=expires_at - timedelta(days=1),
        expires_at=expires_at,
        mac=b"\0" * 32,
        key_id=pseudonym.key_id(),
    )


def block_row(expires_at: datetime) -> SecopsBlock:
    return SecopsBlock(
        level="network",
        network_hash=secrets.token_bytes(32),
        created_via="cli",
        created_at=expires_at - timedelta(hours=1),
        expires_at=expires_at,
        mac=b"\0" * 32,
        key_id=pseudonym.key_id(),
    )


def unwrap_row(hour: datetime) -> SecopsUnwrapHourly:
    return SecopsUnwrapHourly(
        hour=hour, actor_type="user", actor_id=str(uuid4()), scope_ref="none", requests=1
    )


async def store(*rows: object) -> None:
    async with db.SessionLocal() as session:
        # One at a time: a batch of `secops_unwrap_hourly` cannot match its naive read-back keys.
        for row in rows:
            session.add(row)
            await session.flush()
        await session.commit()


async def row_count(model: type = SecopsEvent) -> int:
    async with db.SessionLocal() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


async def read_alert(alert_id) -> SecopsAlert:
    async with db.SessionLocal() as session:
        return await session.get_one(SecopsAlert, alert_id)


async def close_at(alert_id, resolved_at: datetime) -> None:
    async with db.SessionLocal() as session:
        await session.execute(
            update(SecopsAlert).where(SecopsAlert.id == alert_id).values(resolved_at=resolved_at)
        )
        await session.commit()


async def kinds_left() -> list[str]:
    async with db.SessionLocal() as session:
        return sorted(await session.scalars(select(SecopsEvent.kind)))


async def test_prune_runs_with_the_switch_off(monkeypatch):
    """Retention is a promise about stored rows, so a rollback must not strand them."""
    monkeypatch.setattr(get_settings(), "secops_enabled", False)
    now = datetime.now(UTC)
    await store(
        event_row(SHORT_KIND, now - timedelta(days=EVENT_RETENTION_SHORT_DAYS + 1)),
        event_row(LONG_KIND, now - timedelta(days=EVENT_RETENTION_LONG_DAYS - 1)),
    )

    counts = await jobs.secops_prune({})

    assert counts["events"] == 1
    assert await kinds_left() == [LONG_KIND]


async def test_rollback_prune_closes_and_clears_a_quiet_medium_alert(monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_enabled", False)
    now = datetime.now(UTC)
    quiet = now - timedelta(seconds=AUTO_RESOLVE_QUIET_S + 60)

    def active(severity: str) -> SecopsAlert:
        row = alert_row(state="open")
        row.severity = severity
        row.last_seen_at = quiet
        return row

    medium, high = active("medium"), active("high")
    await store(medium, high)

    await jobs.secops_prune({})

    closed = await read_alert(medium.id)
    assert (closed.state, closed.disposition) == ("resolved", "no_action")
    assert closed.entity_cleared_at is None
    left_alone = await read_alert(high.id)
    assert (left_alone.state, left_alone.resolved_at) == ("open", None)

    await close_at(medium.id, now - timedelta(days=ALERT_ENTITY_CLEAR_DAYS + 1))
    await jobs.secops_prune({})

    cleared = await read_alert(medium.id)
    assert cleared.entity_cleared_at is not None
    assert cleared.entity_key == "cleared"
    assert (await read_alert(high.id)).entity_key == high.entity_key


async def test_a_running_switch_leaves_closing_to_the_tick(monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_enabled", True)
    row = alert_row(state="open")
    row.severity = "medium"
    row.last_seen_at = datetime.now(UTC) - timedelta(seconds=AUTO_RESOLVE_QUIET_S + 60)
    await store(row)

    await jobs.secops_prune({})

    assert (await read_alert(row.id)).state == "open"


async def test_a_failing_close_still_prunes(monkeypatch, caplog):
    """Closing is the optional half: retention must hold whatever it hits."""
    monkeypatch.setattr(get_settings(), "secops_enabled", False)
    now = datetime.now(UTC)
    row = alert_row(state="open")
    row.severity = "medium"
    row.last_seen_at = now - timedelta(seconds=AUTO_RESOLVE_QUIET_S + 60)
    await store(row, event_row(SHORT_KIND, now - timedelta(days=EVENT_RETENTION_SHORT_DAYS + 1)))

    async def refuse(*_args):
        raise RuntimeError(DRIVER_TEXT)

    monkeypatch.setattr(alerts, "_system_audit", refuse)

    counts = await jobs.secops_prune({})

    assert counts["events"] == 1
    assert await kinds_left() == []
    assert (await read_alert(row.id)).state == "open"
    assert "RuntimeError" in caplog.text
    assert DRIVER_TEXT not in caplog.text


async def test_14_and_90_day_kinds():
    await store(
        event_row(SHORT_KIND, days_ago(EVENT_RETENTION_SHORT_DAYS + 1)),
        event_row(SHORT_KIND, days_ago(EVENT_RETENTION_SHORT_DAYS - 1)),
        event_row(LONG_KIND, days_ago(EVENT_RETENTION_SHORT_DAYS + 1)),
        event_row(LONG_KIND, days_ago(EVENT_RETENTION_LONG_DAYS - 1)),
        event_row(LONG_KIND, days_ago(EVENT_RETENTION_LONG_DAYS + 1)),
    )

    counts = await run_prune(now=NOW)

    assert counts["events"] == 2
    assert await kinds_left() == [LONG_KIND, LONG_KIND, SHORT_KIND]


async def test_every_catalog_kind_follows_its_own_retention():
    await store(
        *(
            event_row(kind.value, days_ago(spec.retention_days + 1))
            for kind, spec in SIGNALS.items()
        ),
        *(
            event_row(kind.value, days_ago(spec.retention_days - 1))
            for kind, spec in SIGNALS.items()
        ),
    )

    await run_prune(now=NOW)

    assert await kinds_left() == sorted(kind.value for kind in SIGNALS)


async def test_audit_kinds_keep_90():
    assert AUDIT_RETENTION_DAYS == EVENT_RETENTION_LONG_DAYS
    await store(
        event_row(AUDIT_KIND, days_ago(EVENT_RETENTION_LONG_DAYS - 1)),
        event_row(AUDIT_KIND, days_ago(EVENT_RETENTION_LONG_DAYS + 1)),
    )

    assert (await run_prune(now=NOW))["events"] == 1
    assert await kinds_left() == [AUDIT_KIND]


async def test_a_retired_kind_is_pruned_at_the_longest_retention_and_stops_nothing():
    retired = "retired.signal"
    await store(
        event_row(retired, days_ago(EVENT_RETENTION_LONG_DAYS - 1)),
        event_row(retired, days_ago(EVENT_RETENTION_LONG_DAYS + 1)),
        event_row(SHORT_KIND, days_ago(EVENT_RETENTION_SHORT_DAYS + 1)),
    )

    assert (await run_prune(now=NOW))["events"] == 2
    assert await kinds_left() == [retired]


def advancing_clock(monkeypatch):
    moments = count()
    monkeypatch.setattr(prune, "_monotonic", lambda: float(next(moments)))


async def test_time_budget_stops_early(monkeypatch):
    assert PRUNE_TIME_BUDGET_S == 45
    monkeypatch.setattr(prune, "PRUNE_BATCH", 1)
    # One clock reading to start, one for each of the five emptier tables, then events.
    monkeypatch.setattr(prune, "PRUNE_TIME_BUDGET_S", 8)
    advancing_clock(monkeypatch)
    await store(*(event_row(LONG_KIND, days_ago(100 + n)) for n in range(4)))

    counts = await run_prune(now=NOW)

    assert 0 < counts["events"] < 4
    assert await row_count() == 4 - counts["events"]


async def test_a_backlog_of_events_cannot_starve_the_clearing_of_identifiers(monkeypatch):
    # Enough budget for the first table only.
    monkeypatch.setattr(prune, "PRUNE_TIME_BUDGET_S", 2)
    advancing_clock(monkeypatch)
    await store(
        alert_row(resolved=days_ago(ALERT_ENTITY_CLEAR_DAYS + 1)),
        event_row(LONG_KIND, days_ago(100)),
    )

    counts = await run_prune(now=NOW)

    assert (counts["alerts_cleared"], counts["events"]) == (1, 0)


async def test_batches(monkeypatch):
    monkeypatch.setattr(prune, "PRUNE_BATCH", 2)
    await store(*(event_row(LONG_KIND, days_ago(100 + n)) for n in range(5)))
    sizes: list[int] = []
    real = prune._delete_batch

    async def counted(model, *args):
        rows = await real(model, *args)
        if model is SecopsEvent:
            sizes.append(len(rows))
        return rows

    monkeypatch.setattr(prune, "_delete_batch", counted)

    assert (await run_prune(now=NOW))["events"] == 5
    assert sizes == [2, 2, 1]
    assert await row_count() == 0


async def test_rows_kept_ahead_of_an_expired_row_do_not_hide_it(monkeypatch):
    monkeypatch.setattr(prune, "PRUNE_BATCH", 2)
    await store(
        event_row(LONG_KIND, days_ago(30)),
        event_row(LONG_KIND, days_ago(29)),
        event_row(LONG_KIND, days_ago(28)),
        event_row(SHORT_KIND, days_ago(27)),
    )

    assert (await run_prune(now=NOW))["events"] == 1
    assert await kinds_left() == [LONG_KIND] * 3


async def test_alert_identifiers_cleared_90_days_after_closure():
    assert ALERT_ENTITY_CLEAR_DAYS == 90
    old = alert_row(resolved=days_ago(ALERT_ENTITY_CLEAR_DAYS + 1))
    recent = alert_row(resolved=days_ago(ALERT_ENTITY_CLEAR_DAYS - 1))
    recent_key = recent.entity_key
    await store(old, recent)

    counts = await run_prune(now=NOW)

    assert counts["alerts_cleared"] == 1
    async with db.SessionLocal() as session:
        cleared = await session.get(SecopsAlert, old.id)
        kept = await session.get(SecopsAlert, recent.id)
    assert cleared is not None and kept is not None
    assert cleared.entity_key == "cleared"
    assert cleared.entity_cleared_at is not None
    assert cleared.rule_id == "ato.password_spray"
    assert cleared.resolved_at is not None
    assert cleared.disposition == "benign"
    assert kept.entity_key == recent_key
    assert kept.entity_cleared_at is None


async def test_a_second_run_clears_nothing_more():
    await store(alert_row(resolved=days_ago(ALERT_ENTITY_CLEAR_DAYS + 1)))

    assert (await run_prune(now=NOW))["alerts_cleared"] == 1
    assert (await run_prune(now=NOW + timedelta(days=1)))["alerts_cleared"] == 0


async def test_open_alert_is_never_cleared():
    rows = [
        alert_row(state=state, resolved=None) for state in ("open", "acknowledged", "suppressed")
    ]
    await store(*rows)
    keys = {row.id: row.entity_key for row in rows}

    counts = await run_prune(now=NOW)

    assert counts["alerts_cleared"] == 0
    assert counts["alerts"] == 0
    async with db.SessionLocal() as session:
        stored = await session.scalars(select(SecopsAlert))
        assert {row.id: row.entity_key for row in stored} == keys


async def test_alert_deleted_after_730():
    assert ALERT_RETENTION_DAYS == 730
    await store(
        alert_row(resolved=days_ago(ALERT_RETENTION_DAYS + 1)),
        alert_row(resolved=days_ago(ALERT_RETENTION_DAYS - 1)),
    )

    counts = await run_prune(now=NOW)

    assert counts["alerts"] == 1
    assert await row_count(SecopsAlert) == 1


async def test_mutes_blocks_730():
    assert CONTROL_RETENTION_DAYS == 730
    await store(
        mute_row(days_ago(CONTROL_RETENTION_DAYS + 1)),
        mute_row(days_ago(CONTROL_RETENTION_DAYS - 1)),
        block_row(days_ago(CONTROL_RETENTION_DAYS + 1)),
        block_row(days_ago(CONTROL_RETENTION_DAYS - 1)),
    )

    counts = await run_prune(now=NOW)

    assert (counts["mutes"], counts["blocks"]) == (1, 1)
    assert await row_count(SecopsMute) == 1
    assert await row_count(SecopsBlock) == 1


async def test_unwrap_30():
    assert UNWRAP_RETENTION_DAYS == 30
    await store(
        unwrap_row(days_ago(UNWRAP_RETENTION_DAYS + 1)),
        unwrap_row(days_ago(UNWRAP_RETENTION_DAYS - 1)),
    )

    assert (await run_prune(now=NOW))["unwrap"] == 1
    assert await row_count(SecopsUnwrapHourly) == 1


async def test_an_empty_install_prunes_nothing():
    assert set((await run_prune(now=NOW)).values()) == {0}
