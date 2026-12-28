"""Mutes, time-limited, MACed, and never able to hide what they must not."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import SecretStr, ValidationError
from sqlalchemy import event, select, update

from app.config import get_settings
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.secops import SecopsAlert, SecopsMute
from app.schemas.secops import SecopsMuteRequest
from app.services.secops import mutes, pseudonym
from app.services.secops.alerts import Fire, auto_resolve, promote_unmuted, record_fires
from app.services.secops.constants import ALERTS_PER_RULE_PER_TICK, MUTE_MAX_DAYS
from app.services.secops.mutes import (
    active_for,
    bad_macs,
    create_mute,
    end_mute,
    expire_due,
    is_enforced,
)
from app.services.secops.rules import RULE_BY_ID
from tests.secops_helpers import alerts

NOW = datetime(2026, 11, 6, 12, 0, 5, 123456, tzinfo=UTC)
KEY = str(uuid4())
HIGH = RULE_BY_ID["ato.second_factor_burst"]  # live, high
MEDIUM = RULE_BY_ID["ato.brute_force"]  # live, medium
NETWORK = RULE_BY_ID["ato.credential_stuffing"]  # live, high, network
ONE_SHOT = RULE_BY_ID["ato.refresh_reuse"]  # live, high, threshold 1


def fire(rule=HIGH, *, at=NOW, key=KEY, severity=None):
    return Fire(
        rule_id=rule.id,
        entity_type=rule.entity_type,
        entity_key=key,
        observed=8,
        evidence_until=at,
        severity=severity,
    )


async def mute(session, rule_id=HIGH.id, *, entity_type=None, entity_key=None, days=7, admin=None):
    return await create_mute(
        session,
        mute_id=uuid4(),
        rule_id=rule_id,
        entity_type=entity_type,
        entity_key=entity_key,
        days=days,
        reason="noisy_rule",
        admin_id=admin or uuid4(),
        now=NOW,
    )


def loading_count(session):
    """Counts the rows a call really loads, so a skip in Python is not mistaken for a bound."""
    loaded: list[object] = []
    session.expunge_all()
    event.listen(session.sync_session, "loaded_as_persistent", lambda _s, row: loaded.append(row))
    return loaded


async def stored(session, row):
    """Reads the row back, because SQLite hands times back naive and the MAC must not care."""
    await session.commit()
    return await session.scalar(
        select(SecopsMute).where(SecopsMute.id == row.id).execution_options(populate_existing=True)
    )


async def refused(call) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        await call
    return caught.value


async def test_muted_fire_is_suppressed(db_session):
    await mute(db_session)

    await record_fires(db_session, HIGH, [fire()], NOW)

    row = (await alerts(db_session, HIGH.id))[0]
    assert row.state == "suppressed"
    assert row.notify_state == "none"

    audit = await db_session.scalar(
        select(AuditLog).where(AuditLog.action == AuditAction.secops_alert_transition)
    )
    assert audit.reason == "suppressed"
    assert audit.resource == str(row.id)
    assert audit.actor_type == ActorType.system


async def test_a_muted_key_keeps_its_suppressed_row(db_session):
    await mute(db_session)
    await record_fires(db_session, HIGH, [fire()], NOW)

    later = NOW + timedelta(days=2)
    await record_fires(db_session, HIGH, [fire(at=later)], later)

    rows = await alerts(db_session, HIGH.id)
    assert len(rows) == 1
    assert rows[0].state == "suppressed"
    assert rows[0].occurrences == 2
    assert rows[0].notify_state == "none"


async def test_an_entity_mute_covers_only_its_entity(db_session):
    other = str(uuid4())
    await mute(db_session, entity_type="account", entity_key=KEY)

    await record_fires(db_session, HIGH, [fire(), fire(key=other)], NOW)

    states = {row.entity_key: row.state for row in await alerts(db_session, HIGH.id)}
    assert states == {KEY: "suppressed", other: "open"}


async def test_mute_leaves_an_open_alert_alone(db_session):
    await record_fires(db_session, HIGH, [fire()], NOW)
    row = (await alerts(db_session, HIGH.id))[0]
    row.notify_state = "sent"
    await mute(db_session)

    later = NOW + timedelta(days=2)
    await record_fires(db_session, HIGH, [fire(at=later)], later)

    assert row.state == "open"
    assert row.occurrences == 2
    assert row.notify_state == "sent"


async def test_a_rise_under_a_mute_is_announced_once_the_mute_ends(db_session):
    await record_fires(db_session, HIGH, [fire()], NOW)
    row = (await alerts(db_session, HIGH.id))[0]
    row.notify_state = "sent"
    lifted = await mute(db_session)

    risen = NOW + timedelta(minutes=5)
    await record_fires(db_session, HIGH, [fire(at=risen, severity="critical")], risen)
    assert row.severity == "high"
    assert row.notify_state == "sent"

    await end_mute(db_session, lifted.id, reason="lifted", now=risen)
    after = risen + timedelta(minutes=1)
    await record_fires(db_session, HIGH, [fire(at=after, severity="critical")], after)

    assert row.severity == "critical"
    assert row.notify_state == "pending"


async def test_a_suppressed_alert_keeps_the_highest_severity_it_saw(db_session):
    await mute(db_session, days=1)
    await record_fires(db_session, HIGH, [fire()], NOW)

    after = NOW + timedelta(days=1)
    risen = after - timedelta(minutes=1)
    await record_fires(db_session, HIGH, [fire(at=risen, severity="critical")], risen)

    assert (await alerts(db_session, HIGH.id))[0].severity == "critical"


async def test_an_entity_muted_key_past_the_cap_opens_no_summary(db_session):
    muted = f"{999:064x}"
    await mute(db_session, NETWORK.id, entity_type="network", entity_key=muted)
    fires = [fire(NETWORK, key=f"{i:064x}") for i in range(ALERTS_PER_RULE_PER_TICK)]

    recorded = await record_fires(db_session, NETWORK, [*fires, fire(NETWORK, key=muted)], NOW)

    rows = await alerts(db_session, NETWORK.id)
    assert recorded == ALERTS_PER_RULE_PER_TICK
    assert len(rows) == ALERTS_PER_RULE_PER_TICK
    assert all(row.entity_key not in ("summary", muted) for row in rows)


async def test_muted_keys_do_not_inflate_a_summary(db_session):
    muted = f"{999:064x}"
    await mute(db_session, NETWORK.id, entity_type="network", entity_key=muted)
    fires = [fire(NETWORK, key=f"{i:064x}") for i in range(ALERTS_PER_RULE_PER_TICK + 3)]

    await record_fires(db_session, NETWORK, [*fires, fire(NETWORK, key=muted)], NOW)

    rows = await alerts(db_session, NETWORK.id)
    summary = next(row for row in rows if row.entity_key == "summary")
    assert summary.evidence["observed"] == 3
    assert summary.state == "open"


async def test_expiry_promotes_once(db_session):
    await mute(db_session, days=1)
    await record_fires(db_session, HIGH, [fire()], NOW)

    still_firing = NOW + timedelta(days=1)
    last_muted = still_firing - timedelta(minutes=1)
    await record_fires(db_session, HIGH, [fire(at=last_muted)], last_muted)
    assert await expire_due(db_session, still_firing) == 1
    assert await promote_unmuted(db_session, still_firing) == 1
    await db_session.flush()

    row = (await alerts(db_session, HIGH.id))[0]
    assert row.state == "open"
    assert row.notify_state == "pending"

    row.notify_state = "sent"
    assert await promote_unmuted(db_session, still_firing + timedelta(minutes=1)) == 0
    assert row.notify_state == "sent"

    audit = await db_session.scalar(
        select(AuditLog).where(
            AuditLog.action == AuditAction.secops_alert_transition,
            AuditLog.reason == "promoted",
        )
    )
    assert audit.resource == str(row.id)
    assert audit.actor_type == ActorType.system


@pytest.mark.parametrize(
    ("rule", "notify_state"),
    [(ONE_SHOT, "pending"), (MEDIUM, "none")],
    ids=["high", "medium"],
)
async def test_an_unmuted_fire_on_a_stale_suppressed_row_opens_it(db_session, rule, notify_state):
    """A tick gap hands a one-shot rule evidence older than the promotion sweep's reach."""
    lifted = await mute(db_session, rule.id)
    await record_fires(db_session, rule, [fire(rule)], NOW)
    await end_mute(db_session, lifted.id, reason="lifted", now=NOW + timedelta(hours=1))

    after_a_gap = NOW + timedelta(days=3)
    evidence = after_a_gap - timedelta(seconds=rule.window_seconds + 31)
    assert await record_fires(db_session, rule, [fire(rule, at=evidence)], after_a_gap) == 1
    await db_session.flush()

    row = (await alerts(db_session, rule.id))[0]
    assert row.state == "open"
    assert row.notify_state == notify_state
    assert await promote_unmuted(db_session, after_a_gap) == 0

    row.notify_state = "sent"
    again = after_a_gap + timedelta(minutes=1)
    await record_fires(db_session, rule, [fire(rule, at=again)], again)
    assert row.notify_state == "sent"

    promoted = await db_session.scalars(
        select(AuditLog).where(
            AuditLog.action == AuditAction.secops_alert_transition,
            AuditLog.reason == "promoted",
        )
    )
    assert [audit.resource for audit in promoted] == [str(row.id)]


async def test_a_suppressed_alert_gone_quiet_is_not_promoted(db_session):
    await mute(db_session, days=1)
    await record_fires(db_session, HIGH, [fire()], NOW)

    after = NOW + timedelta(days=1)
    await expire_due(db_session, after)

    assert await promote_unmuted(db_session, after) == 0
    assert (await alerts(db_session, HIGH.id))[0].state == "suppressed"


async def test_a_live_mute_holds_promotion(db_session):
    await mute(db_session)
    await record_fires(db_session, HIGH, [fire()], NOW)

    assert await promote_unmuted(db_session, NOW) == 0


async def test_promotion_never_loads_a_row_out_of_reach(db_session):
    """Rotation during a mute adds rows; a scan that keeps loading them ends the tick."""
    await record_fires(db_session, NETWORK, [fire(NETWORK)], NOW)
    row = (await alerts(db_session, NETWORK.id))[0]
    row.state = "suppressed"
    await db_session.commit()

    loaded = loading_count(db_session)
    out_of_reach = NOW + timedelta(seconds=NETWORK.window_seconds + 31)

    assert await promote_unmuted(db_session, out_of_reach) == 0
    assert loaded == []


async def test_a_rule_mute_spares_loading_the_rows_it_covers(db_session):
    await mute(db_session, NETWORK.id)
    fires = [fire(NETWORK, key=f"{i:064x}") for i in range(3)]
    await record_fires(db_session, NETWORK, fires, NOW)
    await db_session.commit()

    loaded = loading_count(db_session)

    assert await promote_unmuted(db_session, NOW) == 0
    assert [row for row in loaded if isinstance(row, SecopsAlert)] == []


async def test_an_entity_mute_holds_only_its_own_row_back(db_session):
    other = str(uuid4())
    await mute(db_session, entity_type="account", entity_key=KEY)
    lifted = await mute(db_session)
    await record_fires(db_session, HIGH, [fire(), fire(key=other)], NOW)
    await end_mute(db_session, lifted.id, reason="lifted", now=NOW)

    assert await promote_unmuted(db_session, NOW) == 1

    states = {row.entity_key: row.state for row in await alerts(db_session, HIGH.id)}
    assert states == {KEY: "suppressed", other: "open"}


async def test_a_quiet_suppressed_alert_of_any_severity_closes_after_14_days(db_session):
    await mute(db_session, days=1)
    await record_fires(db_session, HIGH, [fire()], NOW)
    row = (await alerts(db_session, HIGH.id))[0]

    assert await auto_resolve(db_session, NOW + timedelta(days=13)) == 0
    assert await auto_resolve(db_session, NOW + timedelta(days=14)) == 1

    assert row.state == "resolved"
    assert row.disposition == "no_action"
    assert row.resolved_by_admin_id is None


async def test_a_mute_does_not_keep_a_quiet_row_active(db_session):
    await mute(db_session, days=MUTE_MAX_DAYS)
    await record_fires(db_session, HIGH, [fire()], NOW)
    row = (await alerts(db_session, HIGH.id))[0]

    assert await auto_resolve(db_session, NOW + timedelta(days=14)) == 1
    assert row.state == "resolved"

    later = NOW + timedelta(days=15)
    await record_fires(db_session, HIGH, [fire(at=later)], later)
    assert [item.state for item in await alerts(db_session, HIGH.id)] == ["resolved", "suppressed"]


async def test_a_promoted_medium_opens_without_mail(db_session):
    await mute(db_session, MEDIUM.id, days=1)
    await record_fires(db_session, MEDIUM, [fire(MEDIUM)], NOW)

    after = NOW + timedelta(days=1)
    last_muted = after - timedelta(minutes=1)
    await record_fires(db_session, MEDIUM, [fire(MEDIUM, at=last_muted)], last_muted)
    await expire_due(db_session, after)

    assert await promote_unmuted(db_session, after) == 1
    row = (await alerts(db_session, MEDIUM.id))[0]
    assert row.state == "open"
    assert row.notify_state == "none"


async def test_unmutable_rule_refused(db_session):
    for rule_id in ("exfil.family_key_request", "platform.key_integrity"):
        error = await refused(mute(db_session, rule_id))
        assert (error.status_code, error.detail) == (409, "rule_unmutable")

    error = await refused(
        mute(db_session, "insider.privileged_change", entity_type="operator", entity_key=KEY)
    )
    assert (error.status_code, error.detail) == (409, "entity_unmutable")

    error = await refused(mute(db_session, "insider.privileged_change"))
    assert (error.status_code, error.detail) == (409, "rule_unmutable")


async def test_entity_mute_of_an_instance_rule_is_refused(db_session):
    error = await refused(
        mute(db_session, "exfil.family_key_request", entity_type="instance", entity_key="instance")
    )
    assert (error.status_code, error.detail) == (409, "rule_unmutable")

    error = await refused(
        mute(db_session, "platform.key_integrity", entity_type="instance", entity_key="summary")
    )
    assert (error.status_code, error.detail) == (409, "rule_unmutable")


async def test_unknown_rule_refused(db_session):
    error = await refused(mute(db_session, "ato.no_such_rule"))
    assert (error.status_code, error.detail) == (404, "rule_not_found")


async def test_mute_over_30_days_refused(db_session):
    error = await refused(mute(db_session, days=MUTE_MAX_DAYS + 1))
    assert (error.status_code, error.detail) == (422, "mute_too_long")
    with pytest.raises(ValidationError):
        SecopsMuteRequest(target=uuid4(), rule_id=HIGH.id, days=31, reason="noisy_rule")

    assert await mute(db_session, days=MUTE_MAX_DAYS)
    assert not (await db_session.scalars(select(SecopsMute))).all()[1:]


async def test_create_mute_stamps_the_row_and_audits(db_session):
    admin = uuid4()
    row = await mute(db_session, entity_type="account", entity_key=KEY, days=3, admin=admin)
    await db_session.flush()

    assert row.created_at == NOW
    assert row.expires_at == NOW + timedelta(days=3)
    assert row.created_by_admin_id == admin
    assert row.reason == "noisy_rule"

    audit = await db_session.scalar(
        select(AuditLog).where(AuditLog.action == AuditAction.secops_mute_create)
    )
    assert audit.reason == "entity"
    assert audit.resource == str(row.id)
    assert audit.actor_type == ActorType.admin
    assert audit.actor_id == str(admin)


async def test_a_retry_on_the_same_target_is_the_same_mute(db_session):
    mute_id = uuid4()
    arguments = {
        "mute_id": mute_id,
        "rule_id": HIGH.id,
        "entity_type": None,
        "entity_key": None,
        "days": 7,
        "reason": "noisy_rule",
        "admin_id": uuid4(),
        "now": NOW,
    }
    first = await create_mute(db_session, **arguments)
    await db_session.flush()

    assert await create_mute(db_session, **arguments) is first
    assert len((await db_session.scalars(select(SecopsMute))).all()) == 1


async def test_a_mac_survives_being_read_back(db_session):
    row = await stored(db_session, await mute(db_session, entity_type="account", entity_key=KEY))

    assert is_enforced(row)
    assert await bad_macs(db_session) == 0


async def test_mute_macs_stay_out_of_the_event_key_domain():
    row = SecopsMute(
        id=uuid4(),
        rule_id=HIGH.id,
        created_by_admin_id=uuid4(),
        created_at=NOW,
        expires_at=NOW,
    )

    assert mutes._payload(row).startswith(b"mute|")


async def test_bad_mac_is_ignored(db_session):
    row = await mute(db_session)
    row.mac = bytes([row.mac[0] ^ 1]) + row.mac[1:]
    await db_session.flush()

    assert await active_for(db_session, HIGH.id, "account", KEY, NOW) is None
    assert await bad_macs(db_session) == 1

    await record_fires(db_session, HIGH, [fire()], NOW)
    assert (await alerts(db_session, HIGH.id))[0].state == "open"


EDITS = {
    "id": uuid4(),
    "rule_id": MEDIUM.id,
    "entity_type": "token",
    "entity_key": str(uuid4()),
    "created_by_admin_id": uuid4(),
    "created_at": NOW - timedelta(seconds=1),
    "expires_at": NOW + timedelta(days=365),
}


async def test_every_maced_field_has_a_tamper_case(db_session):
    row = await mute(db_session, entity_type="account", entity_key=KEY)

    assert len(mutes._fields(row)) == len(EDITS)


@pytest.mark.parametrize("field", EDITS)
async def test_an_edited_mute_fails_its_mac(db_session, field):
    row = await mute(db_session, entity_type="account", entity_key=KEY, days=1)
    setattr(row, field, EDITS[field])
    await db_session.flush()

    assert not is_enforced(row)
    assert await bad_macs(db_session) == 1


async def test_rotated_secret_mute_is_ignored_without_tamper(db_session, monkeypatch):
    row = await mute(db_session)
    await db_session.flush()
    monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr("rotated-" * 8))

    assert await active_for(db_session, HIGH.id, "account", KEY, NOW) is None
    assert await bad_macs(db_session) == 0
    assert not is_enforced(row)


async def lifted(session, *, reason="lifted"):
    row = await mute(session)
    await end_mute(session, row.id, reason=reason, now=NOW)
    return await stored(session, row)


async def edited(session, row, **values):
    await session.execute(update(SecopsMute).where(SecopsMute.id == row.id).values(**values))
    return await stored(session, row)


async def test_reviving_a_lifted_mute_is_tamper(db_session):
    row = await edited(db_session, await lifted(db_session), ended_at=None, end_reason=None)

    assert row.ended_at is None
    assert not is_enforced(row)
    assert await bad_macs(db_session) == 1
    assert await active_for(db_session, HIGH.id, "account", KEY, NOW) is None


@pytest.mark.parametrize(
    "values",
    [{"ended_at": NOW + timedelta(days=9)}, {"end_reason": "expired"}],
    ids=["ended_at", "end_reason"],
)
async def test_editing_an_end_time_is_tamper(db_session, values):
    await edited(db_session, await lifted(db_session), **values)

    assert await bad_macs(db_session) == 1


async def test_bad_macs_reads_the_table_and_not_the_session(db_session):
    row = await lifted(db_session)
    assert await bad_macs(db_session) == 0

    await db_session.execute(
        update(SecopsMute)
        .where(SecopsMute.id == row.id)
        .values(ended_at=None, end_reason=None)
        .execution_options(synchronize_session=False)
    )

    assert await bad_macs(db_session) == 1


async def test_a_lifted_mute_under_the_current_key_verifies(db_session):
    row = await lifted(db_session)

    assert row.mac != pseudonym.mac(mutes._payload(row))
    assert await bad_macs(db_session) == 0


async def test_a_swept_mute_verifies_too(db_session):
    row = await mute(db_session, days=1)

    assert await expire_due(db_session, NOW + timedelta(days=1)) == 1
    await stored(db_session, row)

    assert row.end_reason == "expired"
    assert await bad_macs(db_session) == 0


async def test_a_lifted_mac_stays_out_of_the_event_key_domain(db_session):
    row = await lifted(db_session)

    assert mutes._ended_payload(row, NOW).startswith(b"mute-ended|")


async def test_a_row_under_an_old_key_is_left_alone_when_it_ends(db_session, monkeypatch):
    row = await mute(db_session)
    await db_session.flush()
    before = (row.key_id, row.mac)
    monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr("rotated-" * 8))

    await end_mute(db_session, row.id, reason="lifted", now=NOW)
    await stored(db_session, row)

    assert (row.key_id, row.mac) == before
    assert await bad_macs(db_session) == 0


async def test_rolling_the_secret_back_is_not_tamper(db_session, monkeypatch):
    row = await mute(db_session)
    await db_session.flush()
    original = get_settings().jwt_secret
    monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr("rotated-" * 8))
    await end_mute(db_session, row.id, reason="lifted", now=NOW)
    await stored(db_session, row)
    monkeypatch.setattr(get_settings(), "jwt_secret", original)

    assert await bad_macs(db_session) == 0

    await edited(db_session, row, expires_at=NOW + timedelta(days=9))

    assert await bad_macs(db_session) == 1


async def test_a_mute_ended_by_sql_silences_nothing_and_reads_clean(db_session):
    row = await mute(db_session)
    await stored(db_session, row)

    await edited(db_session, row, ended_at=NOW, end_reason="lifted")

    assert await active_for(db_session, HIGH.id, "account", KEY, NOW) is None
    assert await bad_macs(db_session) == 0


async def test_a_replayed_mac_revives_a_lift_only_until_its_original_expiry(db_session):
    row = await mute(db_session, days=7)
    saved = (await stored(db_session, row)).mac
    await end_mute(db_session, row.id, reason="lifted", now=NOW)
    await stored(db_session, row)

    row = await edited(db_session, row, ended_at=None, end_reason=None, mac=saved)

    assert is_enforced(row)
    assert await bad_macs(db_session) == 0
    assert await active_for(db_session, HIGH.id, "account", KEY, NOW) is not None
    assert await active_for(db_session, HIGH.id, "account", KEY, NOW + timedelta(days=7)) is None


async def test_ending_a_tampered_mute_does_not_launder_it(db_session):
    row = await mute(db_session, days=1)
    await edited(db_session, row, expires_at=NOW + timedelta(days=2))
    assert await bad_macs(db_session) == 1

    assert await expire_due(db_session, NOW + timedelta(days=3)) == 1
    await stored(db_session, row)

    assert row.ended_at is not None
    assert await bad_macs(db_session) == 1


async def test_a_mute_past_its_time_stops_before_the_sweep_runs(db_session):
    await mute(db_session, days=1)

    assert await active_for(db_session, HIGH.id, "account", KEY, NOW) is not None
    assert await active_for(db_session, HIGH.id, "account", KEY, NOW + timedelta(days=1)) is None


async def test_an_ended_mute_stops_at_once(db_session):
    row = await mute(db_session)

    await end_mute(db_session, row.id, reason="lifted", now=NOW)

    assert await active_for(db_session, HIGH.id, "account", KEY, NOW) is None


async def test_end_mute_records_who_lifted_it(db_session):
    admin = uuid4()
    row = await mute(db_session)

    ended = await end_mute(db_session, row.id, reason="lifted", now=NOW, admin_id=admin)
    await db_session.flush()

    assert ended.end_reason == "lifted"
    assert ended.ended_at == NOW
    audit = await db_session.scalar(
        select(AuditLog).where(AuditLog.action == AuditAction.secops_mute_end)
    )
    assert audit.reason == "lifted"
    assert audit.resource == str(row.id)
    assert audit.actor_type == ActorType.admin
    assert audit.actor_id == str(admin)


async def test_ending_a_mute_twice_or_one_that_never_was_is_not_found(db_session):
    row = await mute(db_session)
    await end_mute(db_session, row.id, reason="lifted", now=NOW)

    for mute_id in (row.id, uuid4()):
        error = await refused(end_mute(db_session, mute_id, reason="lifted", now=NOW))
        assert (error.status_code, error.detail) == (404, "mute_not_found")


async def test_creator_removed_expires_mute(db_session):
    creator = AdminUser(
        email="removed@example.invalid",
        password_hash="x",
        display_name="Removed",
        role=AdminRole.super_admin,
        is_active=False,
    )
    db_session.add(creator)
    await db_session.flush()
    row = await mute(db_session, admin=creator.id)

    assert await expire_due(db_session, NOW) == 1
    await db_session.flush()

    assert row.end_reason == "creator_removed"
    assert row.ended_at == NOW
    audit = await db_session.scalar(
        select(AuditLog).where(AuditLog.action == AuditAction.secops_mute_end)
    )
    assert audit.reason == "creator_removed"
    assert audit.actor_type == ActorType.system


async def test_a_deleted_creator_expires_the_mute_too(db_session):
    row = await mute(db_session)  # no admin_users row carries this id

    assert await expire_due(db_session, NOW) == 1

    assert row.end_reason == "creator_removed"


async def test_a_demoted_creator_expires_the_mute(db_session):
    """Only a super_admin may mute, so a demotion mid-incident must not leave their mutes on."""
    creator = AdminUser(
        email="demoted@example.invalid",
        password_hash="x",
        display_name="Demoted",
        role=AdminRole.support,
    )
    db_session.add(creator)
    await db_session.flush()
    row = await mute(db_session, admin=creator.id)

    assert await expire_due(db_session, NOW) == 1

    assert row.end_reason == "creator_removed"


async def test_an_active_creator_keeps_the_mute_until_its_time(db_session):
    creator = AdminUser(
        email="here@example.invalid",
        password_hash="x",
        display_name="Here",
        role=AdminRole.super_admin,
    )
    db_session.add(creator)
    await db_session.flush()
    row = await mute(db_session, admin=creator.id, days=1)

    assert await expire_due(db_session, NOW) == 0
    assert row.ended_at is None

    after = NOW + timedelta(days=1)
    assert await expire_due(db_session, after) == 1
    assert row.end_reason == "expired"
    assert await expire_due(db_session, after) == 0


# --- Unmutable holds where alerts are written ----------------------------------------------------

FAMILY_KEY = RULE_BY_ID["exfil.family_key_request"]  # critical, live, unmutable
AUDIT_TAMPER = RULE_BY_ID["insider.audit_tamper"]  # unmutable, entity unmutable


async def forged(session, rule, *, entity_type=None, entity_key=None):
    """A row `create_mute` refuses, MACed correctly: the MAC key sits beside the api's secrets."""
    row = SecopsMute(
        id=uuid4(),
        rule_id=rule.id,
        entity_type=entity_type,
        entity_key=entity_key,
        reason="noisy_rule",
        created_by_admin_id=uuid4(),
        created_at=NOW - timedelta(hours=1),
        expires_at=NOW + timedelta(days=7),
        key_id=pseudonym.key_id(),
    )
    row.mac = pseudonym.mac(mutes._payload(row))
    session.add(row)
    await session.flush()
    assert is_enforced(row)
    return row


async def test_a_macd_whole_rule_mute_leaves_an_unmutable_fire_open(db_session):
    await forged(db_session, FAMILY_KEY)
    instance = Fire(FAMILY_KEY.id, "instance", "instance", 1, NOW)

    assert await record_fires(db_session, FAMILY_KEY, [instance], NOW) == 1

    [row] = await alerts(db_session, FAMILY_KEY.id)
    assert (row.state, row.notify_state) == ("open", "pending")


async def test_a_macd_instance_mute_leaves_an_unmutable_fire_open(db_session):
    await forged(db_session, FAMILY_KEY, entity_type="instance", entity_key="instance")
    instance = Fire(FAMILY_KEY.id, "instance", "instance", 1, NOW)

    await record_fires(db_session, FAMILY_KEY, [instance], NOW)

    [row] = await alerts(db_session, FAMILY_KEY.id)
    assert (row.state, row.notify_state) == ("open", "pending")


async def test_a_macd_entity_mute_on_an_entity_unmutable_rule_is_ignored(db_session):
    operator = str(uuid4())
    await forged(db_session, AUDIT_TAMPER, entity_type="operator", entity_key=operator)

    muted = await mutes.rule_mutes(db_session, AUDIT_TAMPER, NOW)

    assert not muted.covers("operator", operator)


async def test_a_mutable_rule_still_honours_its_mutes(db_session):
    await mute(db_session)

    muted = await mutes.rule_mutes(db_session, HIGH, NOW)

    assert muted.whole_rule


@pytest.mark.parametrize("key", ["totp", "inbound_address", "other", "instance"])
def test_a_namespace_is_an_instance_key_the_request_takes(key):
    body = SecopsMuteRequest(
        target=uuid4(),
        rule_id="exfil.key_sweep",
        entity_type="instance",
        entity_key=key,
        days=1,
        reason="noisy_rule",
    )

    assert body.entity_key == key


def test_any_other_instance_key_is_refused():
    with pytest.raises(ValueError):
        SecopsMuteRequest(
            target=uuid4(),
            rule_id="exfil.key_sweep",
            entity_type="instance",
            entity_key="anything",
            days=1,
            reason="noisy_rule",
        )
