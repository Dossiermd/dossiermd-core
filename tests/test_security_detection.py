"""The account-takeover rules and what an alert may carry."""

from __future__ import annotations

import datetime
import uuid

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app import db
from app.audit.log import audit_subject_key, record_audit
from app.config import get_settings
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.user import User
from app.observability.metrics import METRICS
from app.services import security_detection as detection
from tests.account_takeover_support import _register, account
from tests.test_auth_step_up import MemoryRedis

NOW = datetime.datetime(2026, 11, 7, 12, 0, tzinfo=datetime.UTC)
EMAIL = "watched@example.com"
WEBHOOK = "https://hooks.example.com/services/T/B/secret-path"


class FakeResponse:
    status_code = 200

    def raise_for_status(self) -> None:
        return None


class FakeHttp:
    """Stands in for the pinned httpx client and records what it was built with."""

    built: list[dict] = []
    posts: list[dict] = []
    fail = False

    def __init__(self, url, addresses, **kwargs) -> None:
        FakeHttp.built.append({"url": url, "addresses": addresses, **kwargs})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        return None

    async def post(self, url, *, json):
        if FakeHttp.fail:
            raise ConnectionError("hook down")
        FakeHttp.posts.append({"url": url, "json": json})
        return FakeResponse()


@pytest.fixture
def webhook(monkeypatch):
    FakeHttp.built, FakeHttp.posts, FakeHttp.fail = [], [], False
    monkeypatch.setattr(detection, "pinned_client", FakeHttp)
    monkeypatch.setattr(detection, "validate_public_url", lambda url: ("203.0.113.5",))
    monkeypatch.setattr(get_settings(), "security_alert_webhook_url", SecretStr(WEBHOOK))
    return FakeHttp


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
    return await detection.run_security_detection(db.SessionLocal, redis, now=NOW)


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
    assert "rule=account_failures" in webhook.posts[0]["json"]["text"]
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
    text = webhook.posts[0]["json"]["text"]
    assert "rule=ip_stuffing" in text
    assert "203.0.113.0/24" in text
    assert "203.0.113.77" not in text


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
    text = webhook.posts[0]["json"]["text"]
    assert "rule=ip_stuffing" in text and "count=20" in text
    assert "2001:db8:1234::/48" in text
    assert "5678" not in text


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


@pytest.mark.parametrize(
    "ip,masked",
    [
        ("203.0.113.77", "203.0.113.0/24"),
        ("2001:db8:1234:5678::1", "2001:db8:1234::/48"),
        ("not an address", "unknown"),
    ],
)
def test_addresses_are_masked_in_alert_text(ip, masked):
    assert detection.masked_ip(ip) == masked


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
    assert "rule=sensitive_on_new_device" in webhook.posts[0]["json"]["text"]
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
    assert len(webhook.posts) == 1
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
    assert len(webhook.posts) == 2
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
    assert len(webhook.posts) == 2


async def test_a_redis_outage_suppresses_nothing(client, webhook):
    class Down:
        async def set(self, *_, **__):
            raise ConnectionError("redis down")

        async def delete(self, *_):
            raise ConnectionError("redis down")

    await _rows(50, subjects=False)
    assert await _run(Down()) == 1
    assert len(webhook.posts) == 1


async def test_a_webhook_failure_is_counted_and_the_job_carries_on(client, webhook, mail):
    await _register(client, EMAIL, "watch-dev-005")
    webhook.fail = True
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


async def test_the_webhook_is_validated_with_redirects_off_and_a_short_timeout(
    client, webhook, monkeypatch
):
    seen = []
    monkeypatch.setattr(detection, "validate_public_url", seen.append)
    await _rows(50, subjects=False)
    assert await _run() == 1
    assert seen == [WEBHOOK]
    # pinned_client connects only to the checked address and keeps redirects off.
    assert webhook.built[0]["url"] == WEBHOOK
    assert webhook.built[0]["timeout"] <= 5


async def test_a_private_webhook_address_is_refused_and_counted(client, webhook, monkeypatch):
    def refuse(url):
        raise ValueError("non-public")

    monkeypatch.setattr(detection, "validate_public_url", refuse)
    before = METRICS.counters.get("security_alert_failed", 0)
    await _rows(50, subjects=False)
    assert await _run() == 1
    assert webhook.posts == []
    assert METRICS.counters.get("security_alert_failed", 0) == before + 1


async def test_the_operator_mailbox_gets_the_same_text(client, mail, monkeypatch):
    monkeypatch.setattr(get_settings(), "security_alert_email", "ops@example.org")
    await _rows(50, subjects=False)
    assert await _run() == 1
    await mail.flush()
    assert "rule=service_failures" in mail.to("ops@example.org")[0]["text"]


async def test_with_no_channel_an_alert_is_still_an_audit_row(client):
    await _rows(50, subjects=False)
    assert await _run() == 1
    assert len(await _alerts()) == 1


async def test_alert_text_carries_no_address_name_or_full_ip(client, webhook, mail, monkeypatch):
    monkeypatch.setattr(get_settings(), "security_alert_email", "ops@example.org")
    await _register(client, EMAIL, "watch-dev-006")
    await _rows(10, actor=await _user_id(), ip="203.0.113.77", subjects=False)
    await _rows(1, AuditAction.security_hold_refused, actor=await _user_id(), subjects=False)
    await _rows(20, ip="198.51.100.5")
    assert await _run() >= 3
    await mail.flush()
    bodies = [post["json"]["text"] for post in webhook.posts]
    bodies += [m["text"] for m in mail.to("ops@example.org")]
    assert len(bodies) >= 6
    for text in bodies:
        assert "@" not in text
        assert EMAIL.split("@")[0] not in text
        assert "198.51.100.5" not in text and "203.0.113.77" not in text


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
        # The account-activity partial index ties on an empty table, so the planner's
        # pick between the two is arbitrary; its own plan is pinned in test_security_activity.
        await session.execute(text("DROP INDEX IF EXISTS ix_audit_logs_actor_security"))
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = await session.scalars(text(f"EXPLAIN {statement}"))
        assert "ix_audit_logs_security_signal" in "\n".join(plan)
        await session.rollback()
