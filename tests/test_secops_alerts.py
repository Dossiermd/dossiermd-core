"""The alert lifecycle."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError

from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.secops import SecopsAlert
from app.services.secops.alerts import (
    Fire,
    TransitionFields,
    auto_resolve,
    record_fires,
    transition,
)
from app.services.secops.constants import (
    ALERT_ACTIVE_ROWS_PER_RULE,
    ALERTS_PER_RULE_PER_TICK,
    CLOCK_SKEW_S,
)
from app.services.secops.mutes import create_mute
from app.services.secops.rules import RULE_BY_ID
from tests.secops_helpers import alerts

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
KEY = str(uuid4())
BRUTE_FORCE = RULE_BY_ID["ato.brute_force"]  # medium, live
SECOND_FACTOR = RULE_BY_ID["ato.second_factor_burst"]  # high, live
STUFFING = RULE_BY_ID["ato.credential_stuffing"]  # high, live, network
RECOVERY = RULE_BY_ID["ato.recovery_used"]  # medium, live, one-shot
FAMILY_KEY = RULE_BY_ID["exfil.family_key_request"]  # critical, exfil
OPERATOR = RULE_BY_ID["insider.privileged_change"]  # high, live, operator
# Shapes no basic-tier rule has: every one of them runs live, and none reads the database.
SHADOW = replace(SECOND_FACTOR, mode="shadow")  # high, shadow
DATABASE = replace(FAMILY_KEY, category="database")  # critical, database
EXFIL = replace(SECOND_FACTOR, category="exfil", window_seconds=86400)  # high, exfil, 24 h


def fire_at(item, at):
    return replace(item, evidence_until=at)


def fire(rule, *, at=NOW, key=KEY, severity=None, entity_type=None, observed=12):
    return Fire(
        rule_id=rule.id,
        entity_type=entity_type or rule.entity_type,
        entity_key=key,
        observed=observed,
        evidence_until=at,
        severity=severity,
    )


async def fired(session, rule, *, at=NOW, key=KEY, **kwargs):
    await record_fires(session, rule, [fire(rule, at=at, key=key, **kwargs)], at)
    await session.flush()
    rows = await alerts(session, rule.id)
    return [row for row in rows if row.entity_key == key][-1]


async def resolve(session, alert, at, *, admin=None, **fields):
    fields.setdefault("disposition", "benign")
    return await transition(
        session,
        alert,
        action="resolve",
        actor_admin_id=admin or uuid4(),
        fields=TransitionFields(**fields),
        now=at,
    )


async def refused(call) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        await call
    return caught.value


async def audit_trail(session, alert):
    await session.flush()
    rows = await session.scalars(
        select(AuditLog).where(
            AuditLog.action == AuditAction.secops_alert_transition,
            AuditLog.resource == str(alert.id),
        )
    )
    return [(row.reason, row.actor_type) for row in rows]


async def test_one_entity_firing_for_30_days_is_one_row(db_session):
    for day in range(30):
        at = NOW + timedelta(days=day)
        await record_fires(db_session, BRUTE_FORCE, [fire(BRUTE_FORCE, at=at)], at)

    rows = await alerts(db_session, BRUTE_FORCE.id)
    assert len(rows) == 1
    assert rows[0].occurrences == 30
    assert rows[0].state == "open"
    assert rows[0].last_seen_at.replace(tzinfo=UTC) == NOW + timedelta(days=29)


async def test_new_row_carries_the_closed_evidence_and_the_key_id(db_session):
    row = await fired(db_session, STUFFING, at=NOW.replace(microsecond=7))

    assert row.evidence == {
        "observed": 12,
        "threshold": STUFFING.threshold,
        "window_seconds": STUFFING.window_seconds,
    }
    assert row.category == "ato"
    assert row.mode == "live"
    assert len(row.key_id) == 16
    assert row.first_seen_at.microsecond == 0


async def test_shadow_rule_records_and_never_notifies(db_session):
    row = await fired(db_session, SHADOW, key="instance")
    assert row.mode == "shadow"
    assert row.state == "open"
    assert row.notify_state == "none"

    row = await fired(db_session, SHADOW, key="instance", at=NOW + timedelta(hours=30))
    assert row.notify_state == "none"


async def test_live_high_is_pending(db_session):
    assert (await fired(db_session, SECOND_FACTOR)).notify_state == "pending"


async def test_medium_never_notifies(db_session):
    row = await fired(db_session, BRUTE_FORCE)
    assert row.notify_state == "none"

    row = await fired(db_session, BRUTE_FORCE, at=NOW + timedelta(hours=30))
    assert row.notify_state == "none"


async def test_cap_folds_into_one_summary(db_session):
    first = [fire(STUFFING, key=f"{i:064x}") for i in range(40)]
    assert await record_fires(db_session, STUFFING, first, NOW) == 40

    rows = await alerts(db_session, STUFFING.id)
    summaries = [row for row in rows if row.entity_key == "summary"]
    assert len(rows) == ALERTS_PER_RULE_PER_TICK + 1
    assert len(summaries) == 1
    assert summaries[0].entity_type == "instance"
    assert summaries[0].evidence["observed"] == 40 - ALERTS_PER_RULE_PER_TICK
    assert summaries[0].notify_state == "pending"

    later = NOW + timedelta(minutes=1)
    second = [fire(STUFFING, key=f"{i + 100:064x}", at=later) for i in range(40)]
    await record_fires(db_session, STUFFING, second, later)

    rows = await alerts(db_session, STUFFING.id)
    summaries = [row for row in rows if row.entity_key == "summary"]
    assert len(rows) == 2 * ALERTS_PER_RULE_PER_TICK + 1
    assert len(summaries) == 1
    assert summaries[0].occurrences == 2


async def seat_active_rows(session, rule, count=ALERT_ACTIVE_ROWS_PER_RULE, state="open"):
    session.add_all(
        SecopsAlert(
            rule_id=rule.id,
            category=rule.category,
            severity=rule.severity,
            mode=rule.mode,
            state=state,
            entity_type=rule.entity_type,
            entity_key=f"{index:064x}",
            occurrences=1,
            first_seen_at=NOW,
            last_seen_at=NOW,
            evidence={},
            notify_state="none",
            key_id="0" * 16,
        )
        for index in range(count)
    )
    await session.flush()


async def test_active_rows_stop_at_the_ceiling(db_session):
    await seat_active_rows(db_session, STUFFING)
    later = NOW + timedelta(minutes=1)
    known, fresh = f"{0:064x}", f"{1_000_000:064x}"

    recorded = await record_fires(
        db_session,
        STUFFING,
        [fire(STUFFING, key=fresh, at=later), fire(STUFFING, key=known, at=later)],
        later,
    )

    rows = {row.entity_key: row for row in await alerts(db_session, STUFFING.id)}
    assert recorded == 2
    assert fresh not in rows
    assert rows[known].occurrences == 2
    assert rows["summary"].entity_type == "instance"
    assert rows["summary"].evidence["observed"] == 1
    assert len(rows) == ALERT_ACTIVE_ROWS_PER_RULE + 1


async def test_a_summary_past_the_ceiling_only_counts_up(db_session):
    await seat_active_rows(db_session, STUFFING)

    for minute in (1, 2):
        later = NOW + timedelta(minutes=minute)
        fires = [fire(STUFFING, key=f"{1_000_000 + minute + i:064x}", at=later) for i in range(3)]
        await record_fires(db_session, STUFFING, fires, later)

    rows = await alerts(db_session, STUFFING.id)
    summary = next(row for row in rows if row.entity_key == "summary")
    assert len(rows) == ALERT_ACTIVE_ROWS_PER_RULE + 1
    assert summary.occurrences == 2


async def test_one_batch_cannot_overrun_the_ceiling(db_session):
    await seat_active_rows(db_session, STUFFING, ALERT_ACTIVE_ROWS_PER_RULE - 2)
    later = NOW + timedelta(minutes=1)
    fires = [fire(STUFFING, key=f"{1_000_000 + i:064x}", at=later) for i in range(5)]

    assert await record_fires(db_session, STUFFING, fires, later) == 5

    rows = await alerts(db_session, STUFFING.id)
    summary = next(row for row in rows if row.entity_key == "summary")
    assert summary.evidence["observed"] == 3
    assert len(rows) == ALERT_ACTIVE_ROWS_PER_RULE + 1


async def test_the_ceiling_counts_one_rule(db_session):
    await seat_active_rows(db_session, SECOND_FACTOR)

    await record_fires(db_session, STUFFING, [fire(STUFFING)], NOW)

    assert [row.entity_key for row in await alerts(db_session, STUFFING.id)] == [KEY]


async def test_the_ceiling_counts_active_rows_only(db_session):
    await seat_active_rows(db_session, STUFFING, state="resolved")

    await record_fires(db_session, STUFFING, [fire(STUFFING)], NOW)

    keys = {row.entity_key for row in await alerts(db_session, STUFFING.id)}
    assert KEY in keys
    assert "summary" not in keys


async def test_a_muted_key_past_the_ceiling_lands_on_no_row(db_session):
    await seat_active_rows(db_session, STUFFING, state="suppressed")
    await create_mute(
        db_session,
        mute_id=uuid4(),
        rule_id=STUFFING.id,
        entity_type="network",
        entity_key=KEY,
        days=1,
        reason="noisy_rule",
        admin_id=uuid4(),
        now=NOW,
    )

    assert await record_fires(db_session, STUFFING, [fire(STUFFING)], NOW) == 0

    keys = {row.entity_key for row in await alerts(db_session, STUFFING.id)}
    assert KEY not in keys
    assert "summary" not in keys


async def test_refires_of_known_entities_do_not_use_the_cap(db_session):
    known = [fire(STUFFING, key=f"{i:064x}") for i in range(ALERTS_PER_RULE_PER_TICK)]
    await record_fires(db_session, STUFFING, known, NOW)

    later = NOW + timedelta(minutes=1)
    fresh = fire(STUFFING, key=f"{999:064x}", at=later)
    await record_fires(db_session, STUFFING, [*known, fresh], later)

    rows = await alerts(db_session, STUFFING.id)
    assert len(rows) == ALERTS_PER_RULE_PER_TICK + 1
    assert all(row.entity_key != "summary" for row in rows)


async def test_refire_renotifies_on_severity_rise_and_after_24h_gap(db_session):
    row = await fired(db_session, SECOND_FACTOR)
    row.notify_state = "sent"

    same_day = NOW + timedelta(hours=23)
    row = await fired(db_session, SECOND_FACTOR, at=same_day)
    assert row.notify_state == "sent"
    assert row.occurrences == 2

    risen = same_day + timedelta(minutes=1)
    row = await fired(db_session, SECOND_FACTOR, at=risen, severity="critical")
    assert row.severity == "critical"
    assert row.notify_state == "pending"

    row.notify_state = "sent"
    acknowledged = await transition(
        db_session,
        row,
        action="acknowledge",
        actor_admin_id=uuid4(),
        fields=TransitionFields(),
        now=risen,
    )
    assert acknowledged.state == "acknowledged"

    within = risen + timedelta(hours=1)
    row = await fired(db_session, SECOND_FACTOR, at=within)
    assert row.state == "acknowledged"
    assert row.notify_state == "sent"

    row = await fired(db_session, SECOND_FACTOR, at=within + timedelta(hours=24))
    assert row.state == "open"
    assert row.notify_state == "pending"
    assert row.severity == "critical"


async def test_severity_rise_reopens_an_acknowledged_alert(db_session):
    row = await fired(db_session, SECOND_FACTOR)
    await transition(
        db_session,
        row,
        action="acknowledge",
        actor_admin_id=uuid4(),
        fields=TransitionFields(),
        now=NOW,
    )

    row = await fired(db_session, SECOND_FACTOR, severity="critical")
    assert row.state == "open"


async def test_a_refire_that_reopens_an_acknowledged_alert_is_audited_as_system(db_session):
    row = await fired(db_session, SECOND_FACTOR)
    await transition(
        db_session,
        row,
        action="acknowledge",
        actor_admin_id=uuid4(),
        fields=TransitionFields(),
        now=NOW,
    )

    row = await fired(db_session, SECOND_FACTOR, at=NOW + timedelta(hours=25))

    assert row.state == "open"
    assert await audit_trail(db_session, row) == [
        ("acknowledged", ActorType.admin),
        ("reopened", ActorType.system),
    ]


async def test_a_refire_of_an_open_alert_writes_no_transition(db_session):
    row = await fired(db_session, SECOND_FACTOR)

    row = await fired(db_session, SECOND_FACTOR, at=NOW + timedelta(hours=25))

    assert await audit_trail(db_session, row) == []


async def test_a_fire_the_table_refuses_raises_instead_of_vanishing(db_session):
    """Only the unique index means a lost race; anything else is a detector fault."""
    bad = fire(SECOND_FACTOR, entity_type="user")

    with pytest.raises(IntegrityError):
        await record_fires(db_session, SECOND_FACTOR, [bad], NOW)


async def test_one_key_twice_in_a_tick_lands_on_one_row(db_session):
    assert await record_fires(db_session, BRUTE_FORCE, [fire(BRUTE_FORCE)] * 2, NOW) == 2

    rows = await alerts(db_session, BRUTE_FORCE.id)
    assert [row.occurrences for row in rows] == [1]


async def test_only_newer_evidence_counts_an_occurrence(db_session):
    """A rescan of evidence the row already holds is no new fire: fires_30d must not count ticks."""
    row = await fired(db_session, EXFIL)

    for minute in range(1, 4):
        tick = NOW + timedelta(minutes=minute)
        assert await record_fires(db_session, EXFIL, [fire(EXFIL, at=NOW)], tick) == 1
    late = NOW - timedelta(minutes=5)
    assert await record_fires(db_session, EXFIL, [fire(EXFIL, at=late)], NOW) == 1
    assert row.occurrences == 1

    newer = NOW + timedelta(seconds=1)
    await record_fires(db_session, EXFIL, [fire(EXFIL, at=newer)], newer)
    assert row.occurrences == 2


async def test_older_evidence_cannot_rewind_last_seen_at(db_session):
    later = NOW + timedelta(hours=1)
    row = await fired(db_session, RECOVERY, at=later)

    await record_fires(db_session, RECOVERY, [fire(RECOVERY, at=NOW)], later)

    assert row.last_seen_at.replace(tzinfo=UTC) == later


async def test_a_refire_takes_the_rules_current_mode(db_session):
    """A promoted rule's open row must leave shadow, or Overview's attention counts miss it."""
    row = await fired(db_session, BRUTE_FORCE)
    row.mode = "shadow"

    later = NOW + timedelta(minutes=1)
    await record_fires(db_session, BRUTE_FORCE, [fire(BRUTE_FORCE, at=later)], later)

    assert row.mode == "live"


async def test_a_summary_takes_the_highest_folded_severity(db_session):
    seated = [fire(STUFFING, key=f"{i:064x}") for i in range(ALERTS_PER_RULE_PER_TICK)]
    folded = [
        fire(STUFFING, key=f"{100:064x}", severity="medium"),
        fire(STUFFING, key=f"{101:064x}", severity="critical"),
        fire(STUFFING, key=f"{102:064x}"),
    ]

    await record_fires(db_session, STUFFING, [*seated, *folded], NOW)

    rows = {row.entity_key: row for row in await alerts(db_session, STUFFING.id)}
    assert rows["summary"].severity == "critical"


async def test_a_cooldown_follows_only_a_low_or_medium_closure(db_session):
    """A false close of a high alert must not swallow the medium fire that follows it."""
    row = await fired(db_session, SECOND_FACTOR)
    await resolve(db_session, row, NOW)

    ten = NOW + timedelta(minutes=10)
    medium = fire(SECOND_FACTOR, at=ten, severity="medium")
    assert await record_fires(db_session, SECOND_FACTOR, [medium], ten) == 1

    rows = await alerts(db_session, SECOND_FACTOR.id)
    assert [item.state for item in rows] == ["resolved", "open"]


async def test_recorded_lists_merge_across_stale_drawers(db_session):
    """Two drawers loaded before either wrote: the second must not erase the first's record."""
    row = await fired(db_session, SECOND_FACTOR)

    await transition(
        db_session,
        row,
        action="acknowledge",
        actor_admin_id=uuid4(),
        fields=TransitionFields(
            actions_taken=["blocked_network"], checks_performed=["reviewed_signins"]
        ),
        now=NOW,
    )
    await resolve(
        db_session,
        row,
        NOW,
        actions_taken=["contacted_user"],
        checks_performed=["reviewed_audit"],
    )

    assert row.actions_taken == ["blocked_network", "contacted_user"]
    assert row.checks_performed == ["reviewed_audit", "reviewed_signins"]


async def test_the_same_key_under_another_entity_type_is_another_alert(db_session):
    fires = [fire(STUFFING, key="ab" * 32), fire(STUFFING, key="ab" * 32, entity_type="coarse")]

    await record_fires(db_session, STUFFING, fires, NOW)

    rows = await alerts(db_session, STUFFING.id)
    assert sorted(row.entity_type for row in rows) == ["coarse", "network"]


async def test_fires_past_the_cap_cost_no_statements_of_their_own(db_session):
    """Rotating networks must not buy work: an over-cap key repeats every tick of its window."""
    fires = [fire(STUFFING, key=f"{i:064x}") for i in range(2000)]
    statements: list[str] = []

    def count(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    engine = db_session.sync_session.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        assert await record_fires(db_session, STUFFING, fires, NOW) == 2000
        await db_session.flush()
        first_tick = len(statements)
        statements.clear()

        later = NOW + timedelta(minutes=1)
        await record_fires(db_session, STUFFING, [fire_at(item, later) for item in fires], later)
        await db_session.flush()
    finally:
        event.remove(engine, "before_cursor_execute", count)

    assert first_tick < 150
    assert len(statements) < 150
    assert len(await alerts(db_session, STUFFING.id)) == 2 * ALERTS_PER_RULE_PER_TICK + 1


async def test_a_long_window_rescanning_old_evidence_is_no_quiet_gap(db_session):
    """A 24-hour rule refires every tick on one event: the clock that counts is the evidence's."""
    row = await fired(db_session, EXFIL)
    row.notify_state = "sent"

    rescan = NOW + timedelta(hours=26)
    await record_fires(db_session, EXFIL, [fire(EXFIL, at=NOW)], rescan)
    await db_session.flush()

    assert row.notify_state == "sent"
    assert row.last_seen_at.replace(tzinfo=UTC) == NOW


async def test_cooldown_after_closure(db_session):
    row = await fired(db_session, BRUTE_FORCE)
    await resolve(db_session, row, NOW)

    thirty = NOW + timedelta(minutes=30)
    assert await record_fires(db_session, BRUTE_FORCE, [fire(BRUTE_FORCE, at=thirty)], thirty) == 0
    assert len(await alerts(db_session, BRUTE_FORCE.id)) == 1

    sixty_one = NOW + timedelta(minutes=61)
    await record_fires(db_session, BRUTE_FORCE, [fire(BRUTE_FORCE, at=sixty_one)], sixty_one)
    rows = await alerts(db_session, BRUTE_FORCE.id)
    assert len(rows) == 2
    assert rows[-1].state == "open"


async def test_a_cooldown_does_not_hold_back_an_escalated_fire(db_session):
    row = await fired(db_session, BRUTE_FORCE)
    await resolve(db_session, row, NOW)

    ten = NOW + timedelta(minutes=10)
    escalated = fire(BRUTE_FORCE, at=ten, severity="critical")
    assert await record_fires(db_session, BRUTE_FORCE, [escalated], ten) == 1

    rows = await alerts(db_session, BRUTE_FORCE.id)
    assert rows[-1].severity == "critical"
    assert rows[-1].state == "open"


async def test_a_cooldown_does_not_cost_a_one_shot_rule_its_event(db_session):
    """The event leaves a 300-second window long before an hour's cooldown ends."""
    row = await fired(db_session, RECOVERY)
    await resolve(db_session, row, NOW)

    ten = NOW + timedelta(minutes=10)
    assert await record_fires(db_session, RECOVERY, [fire(RECOVERY, at=ten)], ten) == 1

    assert [item.state for item in await alerts(db_session, RECOVERY.id)] == ["resolved", "open"]


async def test_a_one_shot_rule_still_keeps_judged_evidence_closed(db_session):
    row = await fired(db_session, RECOVERY)
    await resolve(db_session, row, NOW + timedelta(minutes=1))

    later = NOW + timedelta(minutes=2)
    assert await record_fires(db_session, RECOVERY, [fire(RECOVERY)], later) == 0


async def test_a_system_close_swallows_nothing(db_session):
    """Nobody judged an auto-closed alert, so it neither hides evidence nor starts a cooldown."""
    await fired(db_session, BRUTE_FORCE)
    closed_at = NOW + timedelta(days=14)
    assert await auto_resolve(db_session, closed_at) == 1

    before = fire(BRUTE_FORCE, at=closed_at - timedelta(seconds=30))
    assert await record_fires(db_session, BRUTE_FORCE, [before], closed_at) == 1
    assert [row.state for row in await alerts(db_session, BRUTE_FORCE.id)] == ["resolved", "open"]


async def test_a_system_close_starts_no_cooldown(db_session):
    await fired(db_session, BRUTE_FORCE)
    closed_at = NOW + timedelta(days=14)
    await auto_resolve(db_session, closed_at)

    ten = closed_at + timedelta(minutes=10)
    assert await record_fires(db_session, BRUTE_FORCE, [fire(BRUTE_FORCE, at=ten)], ten) == 1


async def test_a_later_auto_close_does_not_undo_an_operators_judgment(db_session):
    judged_at = NOW + timedelta(minutes=5)
    await resolve(db_session, await fired(db_session, BRUTE_FORCE), judged_at)
    second = NOW + timedelta(minutes=70)
    await record_fires(db_session, BRUTE_FORCE, [fire(BRUTE_FORCE, at=second)], second)
    await auto_resolve(db_session, second + timedelta(days=14))

    late = second + timedelta(days=14, minutes=1)
    assert await record_fires(db_session, BRUTE_FORCE, [fire(BRUTE_FORCE)], late) == 0


async def test_close_then_same_evidence_does_not_refire(db_session):
    row = await fired(db_session, SECOND_FACTOR)
    closed_at = NOW + timedelta(minutes=5)
    await resolve(db_session, row, closed_at)

    a_minute_on = closed_at + timedelta(minutes=1)
    assert await record_fires(db_session, SECOND_FACTOR, [fire(SECOND_FACTOR)], a_minute_on) == 0
    on_the_close = fire(SECOND_FACTOR, at=closed_at)
    assert await record_fires(db_session, SECOND_FACTOR, [on_the_close], a_minute_on) == 0

    assert len(await alerts(db_session, SECOND_FACTOR.id)) == 1


async def test_close_then_new_evidence_refires_at_once(db_session):
    row = await fired(db_session, SECOND_FACTOR)
    closed_at = NOW + timedelta(minutes=5)
    await resolve(db_session, row, closed_at)

    newer = closed_at + timedelta(seconds=1)
    await record_fires(db_session, SECOND_FACTOR, [fire(SECOND_FACTOR, at=newer)], newer)

    rows = await alerts(db_session, SECOND_FACTOR.id)
    assert [item.state for item in rows] == ["resolved", "open"]
    assert rows[-1].notify_state == "pending"


async def test_closing_high_needs_disposition(db_session):
    row = await fired(db_session, SECOND_FACTOR)

    error = await refused(
        transition(
            db_session,
            row,
            action="resolve",
            actor_admin_id=uuid4(),
            fields=TransitionFields(),
            now=NOW,
        )
    )
    assert (error.status_code, error.detail) == (422, "disposition_required")
    assert row.state == "open"

    medium = await fired(db_session, BRUTE_FORCE)
    closed = await resolve(db_session, medium, NOW, disposition=None)
    assert closed.state == "resolved"


@pytest.mark.parametrize("rule", [DATABASE, EXFIL], ids=["database", "exfil"])
async def test_closing_critical_data_needs_breach_assessment(db_session, rule):
    row = await fired(db_session, rule, key="instance", severity="critical")

    error = await refused(resolve(db_session, row, NOW))
    assert (error.status_code, error.detail) == (422, "breach_assessment_required")
    assert row.state == "open"

    closed = await resolve(db_session, row, NOW, breach_assessment="not_a_breach")
    assert closed.state == "resolved"


async def test_breach_assessment_is_only_for_critical_data(db_session):
    critical_account = await fired(db_session, SECOND_FACTOR, severity="critical")
    assert (await resolve(db_session, critical_account, NOW)).state == "resolved"

    high_data = await fired(db_session, EXFIL, key=str(uuid4()))
    assert (await resolve(db_session, high_data, NOW)).state == "resolved"


async def test_suspected_breach_stamps_aware_at(db_session):
    row = await fired(db_session, DATABASE, key="instance")
    at = NOW + timedelta(minutes=3)

    closed = await resolve(db_session, row, at, breach_assessment="suspected")
    assert closed.breach_assessment == "suspected"
    assert closed.breach_aware_at == at

    other = await fired(db_session, DATABASE, key="another")
    closed = await resolve(db_session, other, at, breach_assessment="not_a_breach")
    assert closed.breach_aware_at is None


async def test_awareness_stays_at_the_first_moment_across_a_reopen(db_session):
    """Art. 33 runs from first awareness: a second close must not restart the 72 hours."""
    row = await fired(db_session, DATABASE, key="instance")
    await resolve(db_session, row, NOW, breach_assessment="suspected")
    await transition(
        db_session,
        row,
        action="reopen",
        actor_admin_id=uuid4(),
        fields=TransitionFields(),
        now=NOW + timedelta(hours=1),
    )

    closed = await resolve(db_session, row, NOW + timedelta(hours=2), breach_assessment="confirmed")

    assert closed.breach_assessment == "confirmed"
    assert closed.breach_aware_at.replace(tzinfo=UTC) == NOW


async def test_not_a_breach_keeps_the_first_awareness(db_session):
    """Reassessing after "not a breach" still counts from the moment first suspected."""
    row = await fired(db_session, DATABASE, key="instance")
    await resolve(db_session, row, NOW, breach_assessment="suspected")

    for hours, assessment in ((2, "not_a_breach"), (71, "confirmed")):
        await transition(
            db_session,
            row,
            action="reopen",
            actor_admin_id=uuid4(),
            fields=TransitionFields(),
            now=NOW + timedelta(hours=hours - 1),
        )
        closed = await resolve(
            db_session, row, NOW + timedelta(hours=hours), breach_assessment=assessment
        )
        assert closed.breach_assessment == assessment
        assert closed.breach_aware_at.replace(tzinfo=UTC) == NOW


async def test_operator_cannot_transition_alert_about_themselves(db_session):
    admin = uuid4()
    row = await fired(db_session, OPERATOR, key=str(admin))

    for action in ("acknowledge", "assign", "resolve"):
        error = await refused(
            transition(
                db_session,
                row,
                action=action,
                actor_admin_id=admin,
                fields=TransitionFields(disposition="benign"),
                now=NOW,
            )
        )
        assert (error.status_code, error.detail) == (403, "own_alert_refused")

    done = await transition(
        db_session,
        row,
        action="acknowledge",
        actor_admin_id=uuid4(),
        fields=TransitionFields(),
        now=NOW,
    )
    assert done.state == "acknowledged"


async def test_an_alert_cannot_be_assigned_to_the_operator_it_names(db_session):
    named = uuid4()
    row = await fired(db_session, OPERATOR, key=str(named))

    error = await refused(
        transition(
            db_session,
            row,
            action="assign",
            actor_admin_id=uuid4(),
            fields=TransitionFields(assignee_admin_id=named),
            now=NOW,
        )
    )
    assert (error.status_code, error.detail) == (403, "own_alert_refused")
    assert row.assignee_admin_id is None


async def test_assign_sets_and_clears_the_assignee(db_session):
    row = await fired(db_session, SECOND_FACTOR)
    assignee = uuid4()

    await transition(
        db_session,
        row,
        action="assign",
        actor_admin_id=uuid4(),
        fields=TransitionFields(assignee_admin_id=assignee),
        now=NOW,
    )
    assert row.assignee_admin_id == assignee
    assert row.state == "open"

    await transition(
        db_session,
        row,
        action="assign",
        actor_admin_id=uuid4(),
        fields=TransitionFields(),
        now=NOW,
    )
    assert row.assignee_admin_id is None


@pytest.mark.parametrize(
    ("resolved", "action"),
    [(False, "reopen"), (True, "acknowledge"), (True, "assign"), (True, "resolve")],
)
async def test_a_transition_from_the_wrong_state_is_refused(db_session, resolved, action):
    row = await fired(db_session, SECOND_FACTOR)
    if resolved:
        await resolve(db_session, row, NOW)

    error = await refused(
        transition(
            db_session,
            row,
            action=action,
            actor_admin_id=uuid4(),
            fields=TransitionFields(disposition="benign"),
            now=NOW,
        )
    )
    assert (error.status_code, error.detail) == (409, "invalid_transition")


async def test_reopen_clears_the_closure(db_session):
    row = await fired(db_session, SECOND_FACTOR)
    await resolve(db_session, row, NOW)

    reopened = await transition(
        db_session,
        row,
        action="reopen",
        actor_admin_id=uuid4(),
        fields=TransitionFields(),
        now=NOW,
    )

    assert reopened.state == "open"
    assert reopened.resolved_at is None
    assert reopened.resolved_by_admin_id is None
    assert reopened.disposition is None


async def test_reopen_beside_a_newer_active_alert_is_refused(db_session):
    """The partial unique index allows one active row per key, so this must not be a 500."""
    row = await fired(db_session, SECOND_FACTOR)
    await resolve(db_session, row, NOW)
    newer = NOW + timedelta(minutes=1)
    await record_fires(db_session, SECOND_FACTOR, [fire(SECOND_FACTOR, at=newer)], newer)

    error = await refused(
        transition(
            db_session,
            row,
            action="reopen",
            actor_admin_id=uuid4(),
            fields=TransitionFields(),
            now=newer,
        )
    )

    assert (error.status_code, error.detail) == (409, "invalid_transition")
    await db_session.refresh(row)
    assert row.state == "resolved"


async def test_a_reopened_quiet_alert_is_not_auto_closed_at_once(db_session):
    row = await fired(db_session, BRUTE_FORCE)
    await resolve(db_session, row, NOW)
    months_on = NOW + timedelta(days=60)
    await transition(
        db_session,
        row,
        action="reopen",
        actor_admin_id=uuid4(),
        fields=TransitionFields(),
        now=months_on,
    )

    assert await auto_resolve(db_session, months_on + timedelta(minutes=1)) == 0
    assert row.state == "open"


async def test_closing_an_alert_cannot_stop_it_leaving_the_host(db_session):
    """a rogue operator inside the 15-minute batch must not cancel the off-host send."""
    row = await fired(db_session, SECOND_FACTOR)
    assert row.notify_state == "pending"

    await resolve(db_session, row, NOW)

    assert row.state == "resolved"
    assert row.notify_state == "pending"


async def test_resolving_keeps_an_earlier_delivery_outcome(db_session):
    row = await fired(db_session, SECOND_FACTOR)
    row.notify_state = "uncertain"

    await resolve(db_session, row, NOW)

    assert row.notify_state == "uncertain"


async def test_auto_resolve_after_14_quiet_days_for_low_and_medium_only(db_session):
    medium = await fired(db_session, BRUTE_FORCE)
    high = await fired(db_session, SECOND_FACTOR)
    fresh = await fired(db_session, BRUTE_FORCE, key=str(uuid4()), at=NOW + timedelta(days=10))

    assert await auto_resolve(db_session, NOW + timedelta(days=14) - timedelta(seconds=1)) == 0
    assert await auto_resolve(db_session, NOW + timedelta(days=14)) == 1
    await db_session.flush()

    assert medium.state == "resolved"
    assert medium.disposition == "no_action"
    assert medium.resolved_by_admin_id is None
    assert medium.resolved_at.replace(tzinfo=UTC) == NOW + timedelta(days=14)
    assert high.state == "open"
    assert fresh.state == "open"

    audit = await db_session.scalar(
        select(AuditLog).where(
            AuditLog.action == AuditAction.secops_alert_transition,
            AuditLog.resource == str(medium.id),
        )
    )
    assert audit.reason == "auto_resolved"
    assert audit.actor_type == ActorType.system


async def test_transitions_audit_with_fixed_reasons(db_session):
    admin = uuid4()
    row = await fired(db_session, SECOND_FACTOR)
    fields = TransitionFields(disposition="contained", assignee_admin_id=uuid4())

    for action in ("acknowledge", "assign", "resolve", "reopen"):
        await transition(
            db_session, row, action=action, actor_admin_id=admin, fields=fields, now=NOW
        )
    await db_session.flush()

    rows = (
        await db_session.scalars(
            select(AuditLog)
            .where(AuditLog.action == AuditAction.secops_alert_transition)
            .order_by(AuditLog.created_at)
        )
    ).all()
    assert sorted(item.reason for item in rows) == [
        "acknowledged",
        "assigned",
        "reopened",
        "resolved",
    ]
    assert {item.resource for item in rows} == {str(row.id)}
    assert {item.actor_type for item in rows} == {ActorType.admin}
    assert {item.actor_id for item in rows} == {str(admin)}


async def test_external_ref_and_lists_persist(db_session):
    row = await fired(db_session, SECOND_FACTOR)

    await transition(
        db_session,
        row,
        action="acknowledge",
        actor_admin_id=uuid4(),
        fields=TransitionFields(external_ref="SEC-1042", checks_performed=["reviewed_audit"]),
        now=NOW,
    )
    closed = await resolve(
        db_session,
        row,
        NOW,
        disposition="contained",
        actions_taken=["blocked_network", "secured_account"],
    )
    await db_session.commit()

    stored = await db_session.scalar(
        select(SecopsAlert)
        .where(SecopsAlert.id == closed.id)
        .execution_options(populate_existing=True)
    )
    assert stored.external_ref == "SEC-1042"
    assert stored.actions_taken == ["blocked_network", "secured_account"]
    assert stored.checks_performed == ["reviewed_audit"]
    assert stored.disposition == "contained"


async def test_annotate_merges_checks_and_leaves_the_state(db_session):
    """The agent's one direct write besides acknowledge."""
    row = await fired(db_session, SECOND_FACTOR)
    for state in ("open", "acknowledged", "suppressed"):
        row.state = state
        await transition(
            db_session,
            row,
            action="annotate",
            actor_admin_id=uuid4(),
            fields=TransitionFields(checks_performed=["reviewed_signins"]),
            now=NOW,
        )
        assert row.state == state
    await transition(
        db_session,
        row,
        action="annotate",
        actor_admin_id=uuid4(),
        fields=TransitionFields(checks_performed=["reviewed_audit", "reviewed_signins"]),
        now=NOW,
    )
    assert row.checks_performed == ["reviewed_audit", "reviewed_signins"]
    assert [reason for reason, _ in await audit_trail(db_session, row)] == ["annotated"] * 4


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"assignee_admin_id": uuid4()},
        {"disposition": "benign"},
        {"actions_taken": ["blocked_network"]},
        {"external_ref": "OPS-12"},
        {"breach_assessment": "suspected"},
    ],
)
async def test_annotate_refuses_any_other_field(db_session, fields):
    row = await fired(db_session, SECOND_FACTOR)
    checks = ["reviewed_audit"] if fields else []
    error = await refused(
        transition(
            db_session,
            row,
            action="annotate",
            actor_admin_id=uuid4(),
            fields=TransitionFields(checks_performed=checks, **fields),
            now=NOW,
        )
    )
    assert (error.status_code, error.detail) == (422, "annotate_fields")
    assert row.checks_performed == [] and row.actions_taken == []


async def test_annotate_refuses_a_closed_alert(db_session):
    row = await fired(db_session, BRUTE_FORCE)
    await resolve(db_session, row, NOW)
    error = await refused(
        transition(
            db_session,
            row,
            action="annotate",
            actor_admin_id=uuid4(),
            fields=TransitionFields(checks_performed=["reviewed_audit"]),
            now=NOW,
        )
    )
    assert (error.status_code, error.detail) == (409, "invalid_transition")


# --- A closure dated ahead of the clock ------------------------------------------------------------


async def test_a_closure_dated_2099_does_not_swallow_a_fire(db_session):
    row = await fired(db_session, BRUTE_FORCE)
    await resolve(db_session, row, datetime(2099, 1, 1, tzinfo=UTC))

    later = NOW + timedelta(minutes=1)
    assert await record_fires(db_session, BRUTE_FORCE, [fire(BRUTE_FORCE, at=later)], later) == 1

    rows = await alerts(db_session, BRUTE_FORCE.id)
    assert [item.state for item in rows] == ["resolved", "open"]


async def test_a_closure_dated_2099_does_not_shadow_a_real_one(db_session):
    """Sorted last, it would hide the closure that does judge this evidence."""
    real = await fired(db_session, BRUTE_FORCE)
    await resolve(db_session, real, NOW + timedelta(minutes=5))
    future = await fired(db_session, BRUTE_FORCE, at=NOW + timedelta(hours=2))
    await resolve(db_session, future, datetime(2099, 1, 1, tzinfo=UTC))

    judged = NOW + timedelta(minutes=1)
    tick = NOW + timedelta(minutes=10)
    assert await record_fires(db_session, BRUTE_FORCE, [fire(BRUTE_FORCE, at=judged)], tick) == 0


async def test_a_closure_inside_the_clock_skew_still_counts(db_session):
    row = await fired(db_session, BRUTE_FORCE)
    await resolve(db_session, row, NOW + timedelta(seconds=CLOCK_SKEW_S - 1))

    assert await record_fires(db_session, BRUTE_FORCE, [fire(BRUTE_FORCE, at=NOW)], NOW) == 0
