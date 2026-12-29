"""The account-takeover rules and what an alert may carry."""

from __future__ import annotations

import asyncio
import datetime
import json
import uuid

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from app import db
from app.audit.log import audit_subject_key, record_audit
from app.config import get_settings
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.secops import SecopsAlert, SecopsEvent, SecopsMute
from app.models.user import User
from app.observability.metrics import METRICS
from app.services.email import MailResult, drain_spawned_emails
from app.services.secops import audit_rules as detection
from app.services.secops import jobs, notify
from app.worker.main import WorkerSettings
from tests.account_takeover_support import _register, account
from tests.test_auth_step_up import MemoryRedis

NOW = datetime.datetime(2026, 11, 7, 12, 0, tzinfo=datetime.UTC)
EMAIL = "watched@example.com"
WEBHOOK = "https://hooks.example.com/services/T/B/secret-path"


class Hook:
    """What the shared signed delivery was given; its transport is tested in test_secops_notify."""

    def __init__(self) -> None:
        self.payloads: list[dict] = []
        self.delivers = True

    async def post(self, payload) -> bool:
        self.payloads.append(payload)
        return self.delivers

    @property
    def alerts(self) -> list[dict]:
        return [
            {"rule": alert["rule"], "count": alert["count"]}
            for payload in self.payloads
            for alert in payload["alerts"]
        ]


@pytest.fixture
def webhook(monkeypatch) -> Hook:
    hook = Hook()
    monkeypatch.setattr(notify, "post_webhook", hook.post)
    monkeypatch.setattr(get_settings(), "secops_webhook_url", SecretStr(WEBHOOK))
    return hook


async def _rows(
    count: int,
    action: AuditAction = AuditAction.login_failed,
    *,
    actor: str = "anonymous",
    ip: str | None = None,
    subjects: bool = True,
    age_minutes: float = 1,
) -> None:
    async with db.SessionLocal() as session:
        for index in range(count):
            row = await record_audit(
                session,
                actor_type=ActorType.system if actor == "anonymous" else ActorType.user,
                actor_id=actor,
                action=action,
                subject_key=audit_subject_key(f"s{index}@example.com") if subjects else None,
            )
            row.ip = ip
            row.created_at = NOW - datetime.timedelta(minutes=age_minutes)
            row.updated_at = row.created_at
        await session.commit()


async def _run(redis=None) -> int:
    return await detection.run_audit_rules(db.SessionLocal, redis, now=NOW)


async def _alerts() -> list[AuditLog]:
    async with db.SessionLocal() as session:
        return list(
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.security_alert)
            )
        )


async def _user_id() -> str:
    return str((await account(EMAIL)).id)


async def test_account_failures_fires_at_ten_for_one_user(client, webhook, mail):
    await _register(client, EMAIL, "watch-dev-001")
    user_id = await _user_id()
    await _rows(9, actor=user_id, subjects=False)
    assert await _run() == 0
    assert await _alerts() == []

    await _rows(1, actor=user_id, subjects=False)
    assert await _run() == 1
    assert [row.reason for row in await _alerts()] == ["rule=account_failures"]
    assert webhook.alerts == [{"rule": "account_failures", "count": 10}]
    await mail.flush()
    alerts = [m for m in mail.to(EMAIL) if "sign-in attempts" in m["subject"].lower()]
    assert len(alerts) == 1


async def test_account_failures_ignores_rows_outside_its_window(client, webhook):
    await _register(client, EMAIL, "watch-dev-002")
    await _rows(10, actor=await _user_id(), subjects=False, age_minutes=16)
    assert await _run() == 0


async def test_anonymous_failures_are_not_an_account(client, webhook):
    await _rows(12, subjects=False)
    assert await _run() == 0


async def test_ip_stuffing_needs_twenty_distinct_subjects_from_one_address(client, webhook):
    await _rows(19, ip="203.0.113.77")
    assert await _run() == 0
    await _rows(1, ip="203.0.113.77")  # a repeat of a subject already counted
    assert await _run() == 0

    async with db.SessionLocal() as session:
        row = await record_audit(
            session,
            actor_type=ActorType.system,
            actor_id="anonymous",
            action=AuditAction.login_failed,
            subject_key=audit_subject_key("twentieth@example.com"),
        )
        row.ip = "203.0.113.77"
        row.created_at = NOW - datetime.timedelta(minutes=1)
        await session.commit()
    assert await _run() == 1
    assert webhook.alerts == [{"rule": "ip_stuffing", "count": 20}]


async def _spread(ips: list[str]) -> None:
    """One failed sign-in for a different address from each IP."""
    async with db.SessionLocal() as session:
        for index, ip in enumerate(ips):
            row = await record_audit(
                session,
                actor_type=ActorType.system,
                actor_id="anonymous",
                action=AuditAction.login_failed,
                subject_key=audit_subject_key(f"spread{index}@example.com"),
            )
            row.ip = ip
            row.created_at = NOW - datetime.timedelta(minutes=1)
        await session.commit()


async def test_ip_stuffing_counts_an_ipv6_64_as_one_network(client, webhook):
    # The limiter budgets a /64 as one client, so rotating inside it must not evade the rule.
    await _spread([f"2001:db8:1234:5678::{index + 1:x}" for index in range(20)])
    assert await _run() == 1
    assert webhook.alerts == [{"rule": "ip_stuffing", "count": 20}]


async def test_ip_stuffing_keeps_separate_networks_apart(client, webhook):
    await _spread(
        [f"2001:db8:1234:5678::{index + 1:x}" for index in range(10)]
        + [f"2001:db8:1234:5679::{index + 1:x}" for index in range(10)]
    )
    await _spread([f"203.0.113.{index % 2 + 1}" for index in range(20)])
    assert await _run() == 0


async def test_ip_stuffing_reads_a_bounded_number_of_rows(client, webhook, monkeypatch):
    monkeypatch.setattr(detection, "STUFFING_ROW_CAP", 10)
    await _rows(20, ip="203.0.113.77")
    assert await _run() == 0


async def test_service_failures_fires_at_the_floor_and_not_below(client, webhook):
    await _rows(49, subjects=False)
    assert await _run() == 0
    await _rows(1, subjects=False)
    assert await _run() == 1
    assert [row.reason for row in await _alerts()] == ["rule=service_failures"]


async def test_service_failures_follows_a_busy_baseline(client, webhook):
    # 1,440 rows over the prior day is 10 per 10 minutes, so the bar is 50: the floor exactly.
    # 2,880 is 20 per 10 minutes, so the bar is 100.
    await _rows(2880, subjects=False, age_minutes=120)
    await _rows(99, subjects=False)
    assert await _run() == 0
    await _rows(1, subjects=False)
    assert await _run() == 1


async def test_reset_spike_uses_the_same_formula_over_its_own_action(client, webhook):
    await _rows(49, AuditAction.password_reset_requested, subjects=False)
    assert await _run() == 0
    await _rows(1, AuditAction.password_reset_requested, subjects=False)
    assert await _run() == 1
    assert [row.reason for row in await _alerts()] == ["rule=reset_spike"]


async def test_a_hold_refusal_alerts_the_operator_and_the_user(client, webhook, mail):
    await _register(client, EMAIL, "watch-dev-003")
    await _rows(1, AuditAction.security_hold_refused, actor=await _user_id(), subjects=False)
    assert await _run() == 1
    assert [row.reason for row in await _alerts()] == ["rule=sensitive_on_new_device"]
    assert webhook.alerts == [{"rule": "sensitive_on_new_device", "count": 1}]
    await mail.flush()
    assert any("new device" in m["text"] for m in mail.to(EMAIL))


async def test_an_old_hold_refusal_is_left_alone(client, webhook):
    await _rows(1, AuditAction.security_hold_refused, actor=str(uuid.uuid4()), age_minutes=30)
    assert await _run() == 0


async def test_cool_down_suppresses_a_repeat_for_an_hour(client, webhook, mail):
    await _register(client, EMAIL, "watch-dev-004")
    redis = MemoryRedis()
    await _rows(10, actor=await _user_id(), subjects=False)
    assert await _run(redis) == 1
    assert await _run(redis) == 0
    assert len(webhook.payloads) == 1
    assert len(await _alerts()) == 1
    assert list(redis.expirations.values()).count(3600) == 1


async def test_the_owner_hears_about_failures_at_most_once_a_day(client, webhook, mail):
    # Anyone who knows the address can keep the failures going; the operator still hears hourly.
    await _register(client, EMAIL, "watch-dev-008")
    redis = MemoryRedis()
    await _rows(10, actor=await _user_id(), subjects=False)
    assert await _run(redis) == 1
    for key in [k for k in redis.values if k.startswith("security_alert:account_failures:")]:
        await redis.delete(key)  # the hour has passed
    assert await _run(redis) == 1
    assert len(await _alerts()) == 2
    assert len(webhook.payloads) == 2
    await mail.flush()
    alerts = [m for m in mail.to(EMAIL) if "sign-in attempts" in m["subject"].lower()]
    assert len(alerts) == 1
    assert 86400 in redis.expirations.values()


async def test_cool_down_keys_hold_no_raw_address(client, webhook):
    redis = MemoryRedis()
    await _rows(20, ip="203.0.113.77")
    assert await _run(redis) == 1
    assert not any("203.0.113" in key for key in redis.values)


async def test_cool_down_is_per_key(client, webhook):
    redis = MemoryRedis()
    await _rows(20, ip="203.0.113.77")
    await _rows(20, ip="198.51.100.5")
    assert await _run(redis) == 2


async def test_no_redis_suppresses_nothing(client, webhook):
    await _rows(50, subjects=False)
    assert await _run() == 1
    assert await _run() == 1
    assert len(webhook.payloads) == 2


async def test_a_redis_outage_suppresses_nothing(client, webhook):
    class Down:
        async def set(self, *_, **__):
            raise ConnectionError("redis down")

        async def delete(self, *_):
            raise ConnectionError("redis down")

    await _rows(50, subjects=False)
    assert await _run(Down()) == 1
    assert len(webhook.payloads) == 1


async def test_a_webhook_failure_is_counted_and_the_job_carries_on(client, webhook, mail):
    await _register(client, EMAIL, "watch-dev-005")
    webhook.delivers = False
    before = METRICS.counters.get("security_alert_failed", 0)
    await _rows(10, actor=await _user_id(), subjects=False)
    await _rows(1, AuditAction.password_reset_requested, subjects=False)
    assert await _run() == 1
    assert METRICS.counters.get("security_alert_failed", 0) == before + 1
    assert len(await _alerts()) == 1
    await mail.flush()
    assert mail.to(EMAIL)


async def test_one_broken_rule_leaves_the_others_running(client, webhook, monkeypatch):
    async def broken(*_):
        raise RuntimeError("bad rule")

    monkeypatch.setitem(detection._RULES, "account_failures", broken)
    await _rows(50, subjects=False)
    assert await _run() == 1
    assert [row.reason for row in await _alerts()] == ["rule=service_failures"]


async def test_the_operator_mailbox_gets_the_same_text(client, mail, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_alert_emails", ["ops@example.org"])
    await _rows(50, subjects=False)
    assert await _run() == 1
    await mail.flush()
    assert "rule=service_failures" in mail.to("ops@example.org")[0]["text"]


async def test_with_no_channel_an_alert_is_still_an_audit_row(client):
    await _rows(50, subjects=False)
    assert await _run() == 1
    assert len(await _alerts()) == 1


async def test_the_webhook_message_has_the_shape_of_the_consoles_own_alerts(client, webhook):
    # One receiver reads both, so every field of notify._payload is here too.
    await _rows(50, subjects=False)
    assert await _run() == 1
    [payload] = webhook.payloads
    assert set(notify._payload([])) <= set(payload)
    assert (payload["count"], payload["high"], payload["critical"], payload["more"]) == (1, 1, 0, 0)
    assert payload["alerts"][0]["severity"] == "high" and payload["alerts"][0]["title"]
    assert set(detection._TITLES) == set(detection._RULES)


async def test_an_interrupted_run_has_already_sent_the_earlier_rules(client, webhook, monkeypatch):
    # The cool-down is spent, so nothing would send them again for an hour.
    async def interrupted(*_):
        raise asyncio.CancelledError

    monkeypatch.setitem(detection._RULES, "reset_spike", interrupted)
    await _rows(50, subjects=False)
    with pytest.raises(asyncio.CancelledError):
        await _run()
    await asyncio.sleep(0)
    assert webhook.alerts == [{"rule": "service_failures", "count": 50}]


async def test_a_run_cut_off_inside_a_rule_still_reports_what_it_raised(
    client, webhook, monkeypatch
):
    alert = detection._alert
    raised = []

    async def second_hangs(*args) -> bool:
        if raised:
            raise asyncio.CancelledError
        raised.append(args[2])
        return await alert(*args)

    monkeypatch.setattr(detection, "_alert", second_hangs)
    for _ in range(2):
        await _rows(10, actor=str(uuid.uuid4()), subjects=False)
    with pytest.raises(asyncio.CancelledError):
        await _run()
    await drain_spawned_emails(timeout=5)
    assert webhook.alerts == [{"rule": "account_failures", "count": 10}]


async def test_a_stopping_worker_waits_for_an_alert_webhook(client, monkeypatch):
    posting, release, posted = asyncio.Event(), asyncio.Event(), []

    async def slow(payload) -> bool:
        posting.set()
        await release.wait()
        posted.append(payload["alerts"][0]["rule"])
        return True

    monkeypatch.setattr(notify, "try_webhook", slow)
    await _rows(50, subjects=False)
    run = asyncio.create_task(_run())
    await asyncio.wait_for(posting.wait(), timeout=20)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    release.set()
    await drain_spawned_emails(timeout=5)
    assert posted == ["service_failures"]


async def test_the_operator_hears_even_when_the_owners_mail_cannot_be_made(
    client, webhook, monkeypatch
):
    async def broken(*_, **__):
        raise RuntimeError("no mail")

    monkeypatch.setattr(detection, "queue_email", broken)
    await _register(client, EMAIL, "watch-dev-010")
    before = METRICS.counters.get("security_alert_failed", 0)
    await _rows(10, actor=await _user_id(), subjects=False)
    assert await _run() == 1
    assert webhook.alerts == [{"rule": "account_failures", "count": 10}]
    assert METRICS.counters.get("security_alert_failed", 0) == before + 1


async def test_a_mail_that_did_not_go_out_is_counted(client, monkeypatch):
    intents = []

    async def refused(intent, **_):
        intents.append(intent)
        return MailResult("suppressed")

    monkeypatch.setattr(detection, "send_email", refused)
    before = METRICS.counters.get("security_alert_failed", 0)
    await detection._mail_operator("ops@example.org", "text")
    assert METRICS.counters.get("security_alert_failed", 0) == before + 1
    # Neither the small pool of mail to account owners, nor the one the digests need.
    assert intents[0].purpose == "takeover_alert"


async def test_a_dead_webhook_does_not_hold_back_the_next_rules(client, webhook, monkeypatch):
    released = asyncio.Event()

    async def hangs(_):
        await released.wait()
        return False

    async def last(*_):
        released.set()
        return []

    monkeypatch.setattr(notify, "post_webhook", hangs)
    monkeypatch.setitem(detection._RULES, "reset_spike", last)
    await _rows(50, subjects=False)
    assert await asyncio.wait_for(_run(), timeout=20) == 1


async def test_a_slow_run_stops_inside_its_lock_and_the_next_one_finishes(
    client, webhook, monkeypatch
):
    """Each alert takes 20 s here. The run used to go on past the lock, over the next run."""
    clock = [1000.0]
    monkeypatch.setattr(detection, "_clock", lambda: clock[0])
    alert = detection._alert

    async def slow(*args) -> bool:
        clock[0] += 20
        return await alert(*args)

    monkeypatch.setattr(detection, "_alert", slow)
    for _ in range(4):
        await _rows(10, actor=str(uuid.uuid4()), subjects=False)
    await _rows(1, AuditAction.security_hold_refused, actor=str(uuid.uuid4()))
    redis = MemoryRedis()

    async def run() -> tuple[int, float]:
        started = clock[0]
        return await _run(redis), clock[0] - started

    assert await run() == (3, 60)  # 60 s with the alert that was under way, of a 120 s lock
    assert len(webhook.alerts) == 3
    assert detection.LOCK_KEY not in redis.values

    monkeypatch.setattr(detection, "_alert", alert)
    assert await run() == (2, 0)
    assert len(webhook.alerts) == 5
    assert {row["rule"] for row in webhook.alerts} == {
        "account_failures",
        "sensitive_on_new_device",
    }


def test_the_job_ends_before_its_lock():
    job = next(j for j in WorkerSettings.cron_jobs if j.name == "cron:secops_audit_rules")
    assert detection.RUN_BUDGET_SECONDS < 60
    assert job.timeout_s == detection.JOB_TIMEOUT_SECONDS < detection.LOCK_SECONDS


async def test_messages_carry_no_account_address_or_network(client, webhook, mail, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_alert_emails", ["ops@example.org"])
    await _register(client, EMAIL, "watch-dev-006")
    await _rows(10, actor=await _user_id(), ip="203.0.113.77", subjects=False)
    await _rows(1, AuditAction.security_hold_refused, actor=await _user_id(), subjects=False)
    await _rows(20, ip="198.51.100.5")
    assert await _run() >= 3
    await mail.flush()
    rules = [payload["alerts"][0]["rule"] for payload in webhook.payloads]
    assert len(rules) == len(set(rules)) >= 3  # one message for each rule
    texts = [json.dumps(webhook.payloads), *(m["text"] for m in mail.to("ops@example.org"))]
    assert len(texts) == len(rules) + 1
    for text in texts:
        assert "@" not in text and EMAIL.split("@")[0] not in text
        assert await _user_id() not in text
        assert "198.51.100" not in text and "203.0.113" not in text


async def test_an_inactive_or_missing_user_gets_no_mail(client, webhook, mail):
    await _register(client, EMAIL, "watch-dev-007")
    user_id = await _user_id()
    async with db.SessionLocal() as session:
        row = await session.get(User, uuid.UUID(user_id))
        row.is_active = False
        await session.commit()
    await mail.flush()
    before = len(mail.to(EMAIL))
    await _rows(10, actor=user_id, subjects=False)
    await _rows(10, actor=str(uuid.uuid4()), subjects=False)
    assert await _run() == 2
    await mail.flush()
    assert len(mail.to(EMAIL)) == before


async def test_a_malformed_actor_cannot_stop_the_rule(client, webhook):
    await _rows(10, actor="not-a-uuid", subjects=False)
    assert await _run() == 1


async def test_group_results_are_capped(client, webhook, monkeypatch):
    monkeypatch.setattr(detection, "GROUP_CAP", 2)
    for octet in range(1, 6):
        await _rows(20, ip=f"203.0.113.{octet}")
    await _run()
    assert [row.reason for row in await _alerts()].count("rule=ip_stuffing") == 2


async def test_a_held_lock_skips_the_run(client, webhook):
    redis = MemoryRedis()
    await redis.set(detection.LOCK_KEY, "1")
    await _rows(50, subjects=False)
    assert await _run(redis) == 0


async def test_the_rules_run_with_security_operations_off(client, webhook):
    """And they store nothing in its tables, which hold no personal data while it is off."""
    assert get_settings().secops_enabled is False
    async with db.SessionLocal() as session:
        for _ in range(50):
            await record_audit(
                session,
                actor_type=ActorType.system,
                actor_id="anonymous",
                action=AuditAction.login_failed,
            )
        await session.commit()
    assert await jobs.secops_audit_rules({}) == 1
    async with db.SessionLocal() as session:
        for table in (SecopsAlert, SecopsEvent):
            assert await session.scalar(select(func.count()).select_from(table)) == 0


async def test_a_mute_or_closure_does_not_silence_the_owner(client, webhook, mail):
    await _register(client, EMAIL, "watch-dev-009")
    async with db.SessionLocal() as session:
        session.add(
            SecopsMute(
                rule_id="ato.brute_force",
                reason="noisy_rule",
                created_by_admin_id=uuid.uuid4(),
                created_at=NOW - datetime.timedelta(days=1),
                expires_at=NOW + datetime.timedelta(days=1),
                mac=b"0" * 32,
                key_id="k",
            )
        )
        await session.commit()
    await _rows(10, actor=await _user_id(), subjects=False)
    assert await _run() == 1
    await mail.flush()
    assert [m for m in mail.to(EMAIL) if "sign-in attempts" in m["subject"].lower()]


async def test_the_listed_mailboxes_hear_and_other_operators_do_not(client, mail, monkeypatch):
    asked = []
    monkeypatch.setattr(notify, "recipients", asked.append)
    monkeypatch.setattr(get_settings(), "secops_alert_emails", ["a@example.org", "b@example.org"])
    await _rows(50, subjects=False)
    assert await _run() == 1
    await mail.flush()
    assert mail.to("a@example.org") and mail.to("b@example.org")
    assert asked == []


@pytest.mark.pg
async def test_the_signal_scan_uses_its_partial_index(pg_client):
    from sqlalchemy import text
    from sqlalchemy.dialects import postgresql

    statement = detection.signal_count_statement(
        AuditAction.login_failed, since=NOW - datetime.timedelta(minutes=10)
    ).compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    async with db.SessionLocal() as session:
        # An almost empty table costs every index alike. Rolled back with the transaction.
        await session.execute(text("DROP INDEX IF EXISTS ix_audit_logs_created_at"))
        await session.execute(text("DROP INDEX IF EXISTS ix_audit_logs_action"))
        # The account-activity partial index ties on an empty table, and so does the action and
        # time index on one that other tests filled, so the planner's pick between them is
        # arbitrary; the first one's own plan is pinned in test_security_activity.
        await session.execute(text("DROP INDEX IF EXISTS ix_audit_logs_actor_security"))
        await session.execute(text("DROP INDEX IF EXISTS ix_audit_logs_action_created"))
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = await session.scalars(text(f"EXPLAIN {statement}"))
        assert "ix_audit_logs_security_signal" in "\n".join(plan)
        await session.rollback()
