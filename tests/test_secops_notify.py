"""Alert delivery, one digest per recipient, and a signed webhook."""

import ast
import asyncio
import hashlib
import hmac
import json
import logging
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db
from app.config import get_settings
from app.models.admin_user import AdminRole, AdminUser
from app.models.instance_setting import InstanceSetting
from app.models.secops import SecopsAlert
from app.services import email_budgets
from app.services.email import MailResult
from app.services.secops import notify, pseudonym, state
from app.services.secops.alerts import Fire, record_fires
from app.services.secops.constants import (
    FIRST_RUN_SUPPRESS_S,
    HIGH_BATCH_S,
    MAIL_ALERTS_LISTED,
    RESTORE_PAUSE_S,
    WEBHOOK_RETRIES,
)
from app.services.secops.rules import RULE_BY_ID, RULES
from tests.conftest import _sqlite_engine

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
OPERATOR = "ops@example.test"
SECOND_OPERATOR = "second@example.test"
HOOK = "https://hooks.example.test/secops/capability-in-the-path"
SECRET = "s" * 32
CRITICAL = RULE_BY_ID["exfil.key_canary"]
HIGH = RULE_BY_ID["ato.second_factor_burst"]
MEDIUM = RULE_BY_ID["ato.brute_force"]
# Every basic-tier rule runs live: a rule an operator has not promoted yet stands in.
SHADOW = replace(HIGH, mode="shadow")


class Postbox:
    """Answers `send_email`, so a test can script what the relay said per recipient."""

    def __init__(self):
        self.default = "sent"
        self.answers = {}
        self.sent = []
        self.during = None

    async def send(self, intent, subject, text):
        self.sent.append({"intent": intent, "subject": subject, "text": text})
        if self.during is not None:
            await self.during()
        return MailResult(self.answers.get(intent.to, self.default))


class Remote:
    def __init__(self, *statuses):
        self.statuses = list(statuses) or [200]
        self.requests = []
        self.clients = []

    def handle(self, request):
        self.requests.append(request)
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if isinstance(status, Exception):
            raise status
        return httpx.Response(status, headers={"location": "https://elsewhere.example.test/"})


@pytest_asyncio.fixture
async def factory(monkeypatch):
    engine = await _sqlite_engine()
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker)
    monkeypatch.setattr(get_settings(), "secops_alert_emails", [OPERATOR])
    monkeypatch.setattr(email_budgets, "_console_store", email_budgets.MemoryBudgetStore())
    async with sessionmaker() as session:
        await state.write_tick(session, {"first_tick_at": (NOW - timedelta(days=2)).isoformat()})
        await session.commit()
    yield sessionmaker
    await engine.dispose()


@pytest.fixture
def postbox(monkeypatch):
    box = Postbox()
    monkeypatch.setattr(notify, "send_email", box.send)
    monkeypatch.setattr(notify, "email_delivery_configured", lambda: True)
    return box


@pytest.fixture
def smtp(monkeypatch, mail):
    """The real `send_email`, its real dedupe included, as if a relay were configured."""
    monkeypatch.setattr(notify, "email_delivery_configured", lambda: True)
    return mail


def webhook_answers(monkeypatch, *statuses):
    remote = Remote(*statuses)

    def client(url, addresses, **kwargs):
        remote.clients.append({"url": url, "addresses": addresses, **kwargs})
        return httpx.AsyncClient(transport=httpx.MockTransport(remote.handle), **kwargs)

    monkeypatch.setattr(notify, "pinned_client", client)
    monkeypatch.setattr(notify, "validate_public_url", lambda url: ("203.0.113.5",))
    monkeypatch.setattr(get_settings(), "secops_webhook_url", SecretStr(HOOK))
    monkeypatch.setattr(get_settings(), "secops_webhook_secret", SecretStr(SECRET))
    return remote


async def seed(
    factory,
    rule,
    *,
    seen=NOW - timedelta(seconds=60),
    notify_state="pending",
    entity_type=None,
    key=None,
    **fields,
):
    row = SecopsAlert(
        rule_id=rule.id,
        category=rule.category,
        severity=fields.pop("severity", rule.severity),
        mode=fields.pop("mode", rule.mode),
        state=fields.pop("state", "open"),
        entity_type=entity_type or rule.entity_type,
        entity_key=key or str(uuid4()),
        first_seen_at=seen,
        last_seen_at=seen,
        notify_state=notify_state,
        key_id=pseudonym.key_id(),
        **fields,
    )
    async with factory() as session:
        session.add(row)
        await session.commit()
    return row.id


async def stored(factory, alert_id):
    async with factory() as session:
        return await session.get(SecopsAlert, alert_id)


async def notify_row(factory):
    async with factory() as session:
        return await state.read_notify(session)


async def test_two_hundred_alerts_one_mail_per_recipient_and_none_lost(
    factory, postbox, monkeypatch
):
    monkeypatch.setattr(get_settings(), "secops_alert_emails", [OPERATOR, SECOND_OPERATOR])
    ids = [await seed(factory, CRITICAL) for _ in range(200)]

    result = await notify.run_notify(now=NOW)

    assert sorted(mail["intent"].to for mail in postbox.sent) == [OPERATOR, SECOND_OPERATOR]
    assert result == notify.NotifyResult(alerts=200, mails=2)
    for alert_id in ids:
        row = await stored(factory, alert_id)
        assert row.notify_state == "sent"
        assert row.notified_severity == "critical"
        assert row.notified_at is not None
    mail = postbox.sent[0]
    assert mail["subject"] == "[DossierMD] 200 security alert(s): 200 critical, 0 high"
    assert mail["text"].count(CRITICAL.title) == MAIL_ALERTS_LISTED
    assert f"{200 - MAIL_ALERTS_LISTED} more" in mail["text"]
    assert mail["text"].rstrip().endswith(get_settings().admin_console_origin + "/security/alerts")


async def test_digest_lists_critical_before_high(factory, postbox):
    await seed(factory, HIGH, seen=NOW - timedelta(hours=1))
    await seed(factory, CRITICAL)

    await notify.run_notify(now=NOW)

    text = postbox.sent[0]["text"]
    assert text.index(CRITICAL.title) < text.index(HIGH.title)
    assert postbox.sent[0]["subject"].endswith("2 security alert(s): 1 critical, 1 high")


async def test_critical_sends_next_minute_high_batches_to_15(factory, postbox):
    first_seen = NOW - timedelta(seconds=60)
    high = await seed(factory, HIGH, seen=first_seen)

    assert await notify.run_notify(now=NOW) == notify.NotifyResult(alerts=0, mails=0)
    almost = first_seen + timedelta(seconds=HIGH_BATCH_S - 1)
    await notify.run_notify(now=almost)
    assert postbox.sent == []
    assert (await stored(factory, high)).notify_state == "pending"

    await notify.run_notify(now=first_seen + timedelta(seconds=HIGH_BATCH_S))
    assert len(postbox.sent) == 1
    assert (await stored(factory, high)).notify_state == "sent"


async def test_a_critical_takes_a_young_high_with_it(factory, postbox):
    high = await seed(factory, HIGH)
    critical = await seed(factory, CRITICAL)

    await notify.run_notify(now=NOW)

    assert len(postbox.sent) == 1
    assert (await stored(factory, high)).notify_state == "sent"
    assert (await stored(factory, critical)).notify_state == "sent"


async def test_a_high_that_keeps_firing_still_reaches_the_batch(factory, postbox):
    first_seen = NOW - timedelta(seconds=HIGH_BATCH_S)
    await seed(factory, HIGH, seen=first_seen)
    async with factory() as session:
        await session.execute(update(SecopsAlert).values(last_seen_at=NOW))
        await session.commit()

    await notify.run_notify(now=NOW)

    assert len(postbox.sent) == 1


async def test_medium_and_low_never_mail(factory, postbox):
    async with factory() as session:
        fire = Fire(MEDIUM.id, MEDIUM.entity_type, str(uuid4()), 12, NOW)
        await record_fires(session, MEDIUM, [fire], NOW)
        await session.commit()
    # No path sets these pending today, so a stray one is proof of the job's own check.
    stray = [await seed(factory, MEDIUM), await seed(factory, MEDIUM, severity="low")]

    await notify.run_notify(now=NOW + timedelta(hours=1))

    assert postbox.sent == []
    assert [(await stored(factory, alert)).notify_state for alert in stray] == ["none", "none"]
    async with factory() as session:
        states = await session.scalars(select(SecopsAlert.notify_state))
        assert set(states) == {"none"}


async def test_shadow_never_mails(factory, postbox):
    async with factory() as session:
        fire = Fire(SHADOW.id, SHADOW.entity_type, str(uuid4()), 12, NOW)
        await record_fires(session, SHADOW, [fire], NOW)
        await session.commit()
    stray = await seed(factory, CRITICAL, mode="shadow")

    await notify.run_notify(now=NOW + timedelta(hours=1))

    assert postbox.sent == []
    assert (await stored(factory, stray)).notify_state == "none"


async def test_mail_carries_no_identifier(factory, postbox, monkeypatch):
    monkeypatch.setattr(notify, "MAIL_ALERTS_LISTED", len(RULES) + 3)
    account = str(uuid4())
    network = "ab" * 32
    token = "cd" * 32
    await seed(factory, CRITICAL, entity_type="account", key=account)
    await seed(factory, HIGH, entity_type="network", key=network)
    await seed(factory, HIGH, entity_type="token", key=token)
    for rule in RULES:
        await seed(factory, rule, severity="critical", mode="live")

    await notify.run_notify(now=NOW)

    mail = postbox.sent[0]
    content = mail["subject"] + "\n" + mail["text"]
    assert account not in content and network not in content and token not in content
    assert re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", content) is None
    assert re.search(r"[0-9a-f]{16}", content) is None
    assert "net-" not in content
    assert mail["intent"].user_id is None and mail["intent"].family_id is None


async def test_recipients_are_admins_plus_env_deduped(factory, monkeypatch):
    monkeypatch.setattr(
        get_settings(), "secops_alert_emails", ["boss@example.test", "env@example.test"]
    )
    people = [
        ("Boss@Example.test", AdminRole.super_admin, True),
        ("admin@example.test", AdminRole.admin, True),
        ("support@example.test", AdminRole.support, True),
        ("gone@example.test", AdminRole.super_admin, False),
    ]
    async with factory() as session:
        for email, role, active in people:
            session.add(
                AdminUser(
                    email=email, password_hash="x", display_name="x", role=role, is_active=active
                )
            )
        await session.commit()

        found = await notify.recipients(session)

    assert sorted(address.casefold() for address in found) == [
        "admin@example.test",
        "boss@example.test",
        "env@example.test",
    ]


async def test_env_recipient_survives_empty_operators(factory, postbox):
    await seed(factory, CRITICAL)

    await notify.run_notify(now=NOW)

    assert [mail["intent"].to for mail in postbox.sent] == [OPERATOR]


async def test_denial_stays_pending_and_records_posture(factory, postbox):
    alert = await seed(factory, CRITICAL)
    postbox.default = "suppressed"

    await notify.run_notify(now=NOW)

    row = await stored(factory, alert)
    assert row.notify_state == "pending" and row.notified_at is None
    assert (await notify_row(factory))["last_denied_at"] == NOW.isoformat()

    postbox.default = "sent"
    await notify.run_notify(now=NOW + timedelta(minutes=1))

    assert (await stored(factory, alert)).notify_state == "sent"


async def test_uncertain_is_shown_and_not_counted_as_notified(factory, postbox):
    alert = await seed(factory, CRITICAL)
    postbox.default = "uncertain"

    result = await notify.run_notify(now=NOW)

    row = await stored(factory, alert)
    assert row.notify_state == "uncertain"
    assert row.notified_at is None and row.notified_severity is None
    assert result.mails == 0
    assert (await notify_row(factory))["last_digest_failed_at"] == NOW.isoformat()
    assert "last_digest_at" not in await notify_row(factory)


async def test_uncertain_mail_settles_though_the_webhook_fails(factory, postbox, monkeypatch):
    # A retry would outlive the 24-hour event key and could mail the same digest again.
    webhook_answers(monkeypatch, 500)
    alert = await seed(factory, CRITICAL)
    postbox.default = "uncertain"

    await notify.run_notify(now=NOW)
    await notify.run_notify(now=NOW + timedelta(minutes=1))

    assert len(postbox.sent) == 1
    assert (await stored(factory, alert)).notify_state == "uncertain"


async def test_a_failed_recipient_beside_an_uncertain_one_stays_pending(
    factory, postbox, monkeypatch
):
    monkeypatch.setattr(get_settings(), "secops_alert_emails", [OPERATOR, SECOND_OPERATOR])
    alert = await seed(factory, CRITICAL)
    postbox.answers = {OPERATOR: "uncertain", SECOND_OPERATOR: "failed"}

    await notify.run_notify(now=NOW)

    assert (await stored(factory, alert)).notify_state == "pending"


async def test_a_console_mail_does_not_end_the_webhook_retry(factory, mail, monkeypatch):
    # The second pass reads "uncertain" from the console's event key. Nothing left the host.
    webhook_answers(monkeypatch, *[500] * (2 * WEBHOOK_RETRIES), 200)
    alert = await seed(factory, CRITICAL)

    for minute in range(2):
        await notify.run_notify(now=NOW + timedelta(minutes=minute))
        assert (await stored(factory, alert)).notify_state == "pending"

    await notify.run_notify(now=NOW + timedelta(minutes=2))
    assert (await stored(factory, alert)).notify_state == "sent"


async def test_uncertain_with_no_relay_is_undelivered(factory, postbox, monkeypatch):
    monkeypatch.setattr(notify, "email_delivery_configured", lambda: False)
    alert = await seed(factory, CRITICAL)
    postbox.default = "uncertain"

    await notify.run_notify(now=NOW)

    assert (await stored(factory, alert)).notify_state == "undelivered"


async def test_failed_digest_retries_under_the_same_dedupe_id(factory, postbox):
    alert = await seed(factory, CRITICAL)
    postbox.default = "failed"

    await notify.run_notify(now=NOW)
    await notify.run_notify(now=NOW + timedelta(minutes=1))

    assert (await stored(factory, alert)).notify_state == "pending"
    first, second = (mail["intent"].dedupe_id for mail in postbox.sent)
    assert first == second
    assert (await notify_row(factory))["last_digest_failed_at"] is not None


async def test_a_failed_recipient_cannot_read_as_a_clean_digest(factory, postbox, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_alert_emails", [OPERATOR, SECOND_OPERATOR])
    alert = await seed(factory, CRITICAL)
    postbox.answers[SECOND_OPERATOR] = "failed"

    await notify.run_notify(now=NOW)

    assert (await stored(factory, alert)).notify_state == "sent"
    written = await notify_row(factory)
    assert written["last_digest_failed_at"] == NOW.isoformat()
    assert "last_digest_at" not in written


async def test_no_retry_after_a_mail_that_may_have_landed(factory, smtp, monkeypatch):
    alert = await seed(factory, CRITICAL)
    real_write = state.write_notify

    async def crash(session, value):
        raise OSError("the process died between the relay and the commit")

    monkeypatch.setattr(notify.state, "write_notify", crash)
    with pytest.raises(OSError):
        await notify.run_notify(now=NOW)
    monkeypatch.setattr(notify.state, "write_notify", real_write)

    await notify.run_notify(now=NOW + timedelta(minutes=1))

    assert len(smtp.sent) == 1
    assert (await stored(factory, alert)).notify_state == "uncertain"


async def test_console_backend_is_undelivered(factory, mail):
    alert = await seed(factory, CRITICAL)

    await notify.run_notify(now=NOW)

    assert len(mail.sent) == 1
    row = await stored(factory, alert)
    assert row.notify_state == "undelivered" and row.notified_at is None
    assert "last_digest_at" not in await notify_row(factory)


async def test_no_recipient_and_no_webhook_is_undelivered(factory, postbox, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_alert_emails", [])
    alert = await seed(factory, CRITICAL)

    await notify.run_notify(now=NOW)

    assert postbox.sent == []
    assert (await stored(factory, alert)).notify_state == "undelivered"


async def test_first_run_suppression(factory, postbox):
    first_tick = NOW - timedelta(seconds=FIRST_RUN_SUPPRESS_S - 1)
    async with factory() as session:
        await state.write_tick(session, {"first_tick_at": first_tick.isoformat()})
        await session.commit()
    alert = await seed(factory, CRITICAL)

    await notify.run_notify(now=NOW)

    assert postbox.sent == []
    assert (await stored(factory, alert)).notify_state == "none"

    later = await seed(factory, CRITICAL)
    await notify.run_notify(now=first_tick + timedelta(seconds=FIRST_RUN_SUPPRESS_S))

    assert len(postbox.sent) == 1
    assert (await stored(factory, later)).notify_state == "sent"


async def test_a_first_tick_still_running_holds_the_digest(factory, postbox, monkeypatch):
    # Rules commit their fires before the tick stamps itself, so these rows are day-one backlog.
    remote = webhook_answers(monkeypatch, 200)
    async with factory() as session:
        await session.delete(await session.get(InstanceSetting, "secops_tick"))
        await session.commit()
    alert = await seed(factory, CRITICAL)

    assert await notify.run_notify(now=NOW) == notify.NotifyResult()

    assert postbox.sent == [] and remote.requests == []
    assert (await stored(factory, alert)).notify_state == "pending"

    async with factory() as session:
        await state.write_tick(session, {"first_tick_at": NOW.isoformat()})
        await session.commit()
    await notify.run_notify(now=NOW + timedelta(minutes=1))

    assert postbox.sent == []
    assert (await stored(factory, alert)).notify_state == "none"


async def test_a_malformed_first_tick_cannot_silence_mail(factory, postbox):
    async with factory() as session:
        await state.write_tick(session, {"first_tick_at": "not a time"})
        await session.commit()
    alert = await seed(factory, CRITICAL)

    await notify.run_notify(now=NOW)

    assert (await stored(factory, alert)).notify_state == "sent"


async def test_restore_pause(factory, postbox):
    paused_until = NOW + timedelta(seconds=RESTORE_PAUSE_S)
    async with factory() as session:
        await state.write_restore(session, {"paused_until": paused_until.isoformat()})
        await session.commit()
    alert = await seed(factory, CRITICAL)

    await notify.run_notify(now=NOW)

    assert postbox.sent == []
    assert (await stored(factory, alert)).notify_state == "none"

    later = await seed(factory, CRITICAL)
    await notify.run_notify(now=paused_until)

    assert (await stored(factory, later)).notify_state == "sent"


async def test_a_far_future_stamp_cannot_silence_mail(factory, postbox):
    far = NOW + timedelta(days=365)
    async with factory() as session:
        await state.write_tick(session, {"first_tick_at": far.isoformat()})
        await state.write_restore(session, {"paused_until": far.isoformat()})
        await session.commit()
    alert = await seed(factory, CRITICAL)

    await notify.run_notify(now=NOW)

    assert (await stored(factory, alert)).notify_state == "sent"


async def test_a_closed_alert_still_goes_out(factory, postbox):
    alert = await seed(factory, CRITICAL, state="resolved", resolved_at=NOW)

    await notify.run_notify(now=NOW)

    assert (await stored(factory, alert)).notify_state == "sent"
    assert CRITICAL.title in postbox.sent[0]["text"]
    assert " open" not in postbox.sent[0]["text"].lower()


async def test_a_retired_rule_is_listed_by_its_id(factory, postbox):
    retired = await seed(factory, CRITICAL)
    async with factory() as session:
        await session.execute(update(SecopsAlert).values(rule_id="ato.retired_rule"))
        await session.commit()

    await notify.run_notify(now=NOW)

    assert "ato.retired_rule" in postbox.sent[0]["text"]
    assert (await stored(factory, retired)).notify_state == "sent"


async def test_a_severity_rise_after_a_digest_mails_again(factory, smtp):
    key = str(uuid4())
    alert = await seed(
        factory, HIGH, severity="high", seen=NOW - timedelta(seconds=HIGH_BATCH_S), key=key
    )
    await notify.run_notify(now=NOW)
    assert (await stored(factory, alert)).notify_state == "sent"

    rose = NOW + timedelta(minutes=5)
    async with factory() as session:
        fire = Fire(HIGH.id, HIGH.entity_type, key, 12, rose, severity="critical")
        await record_fires(session, HIGH, [fire], rose)
        await session.commit()
    await notify.run_notify(now=rose + timedelta(minutes=1))

    assert len(smtp.sent) == 2
    row = await stored(factory, alert)
    assert row.notify_state == "sent" and row.notified_severity == "critical"


async def test_a_renotify_inside_the_mail_event_ttl_mails_again(factory, smtp):
    key = str(uuid4())
    seen = NOW - timedelta(seconds=HIGH_BATCH_S)
    alert = await seed(factory, HIGH, seen=seen, key=key)
    await notify.run_notify(now=NOW)

    # A quiet gap counts from the evidence, and the mail's event key from the send 15 minutes on.
    gap_over = seen + timedelta(hours=24)
    async with factory() as session:
        fire = Fire(HIGH.id, HIGH.entity_type, key, 12, gap_over)
        await record_fires(session, HIGH, [fire], gap_over)
        await session.commit()
    await notify.run_notify(now=gap_over + timedelta(minutes=1))

    assert len(smtp.sent) == 2
    assert (await stored(factory, alert)).notify_state == "sent"


async def test_a_rise_during_the_send_stays_pending(factory, postbox):
    alert = await seed(factory, HIGH, seen=NOW - timedelta(seconds=HIGH_BATCH_S))

    async def rise():
        async with factory() as session:
            await session.execute(update(SecopsAlert).values(severity="critical"))
            await session.commit()

    postbox.during = rise
    await notify.run_notify(now=NOW)

    row = await stored(factory, alert)
    assert row.notify_state == "pending" and row.notified_at is None


async def test_webhook_signed_and_retried(factory, postbox, monkeypatch):
    remote = webhook_answers(monkeypatch, 500, 500, 200)
    payload = {"count": 1, "title": "é"}
    before = int(datetime.now(UTC).timestamp())

    assert await notify.post_webhook(payload) is True

    assert len(remote.requests) == WEBHOOK_RETRIES
    request = remote.requests[-1]
    assert request.method == "POST" and str(request.url) == HOOK
    assert json.loads(request.content) == payload
    timestamp = request.headers["X-DossierMD-Timestamp"]
    assert int(timestamp) >= before
    signed = timestamp.encode() + b"." + request.content
    digest = hmac.new(SECRET.encode(), signed, hashlib.sha256).hexdigest()
    assert request.headers["X-DossierMD-Signature"] == f"v1={digest}"
    # Each try is pinned to the address the check returned (pinned_client keeps redirects off).
    assert all(client["addresses"] == ("203.0.113.5",) for client in remote.clients)


async def test_webhook_gives_up_after_three_tries(factory, monkeypatch):
    remote = webhook_answers(monkeypatch, 500)

    assert await notify.post_webhook({"count": 1}) is False

    assert len(remote.requests) == WEBHOOK_RETRIES


async def test_webhook_follows_no_redirect(factory, monkeypatch):
    remote = webhook_answers(monkeypatch, 302)

    assert await notify.post_webhook({"count": 1}) is False

    assert {str(request.url) for request in remote.requests} == {HOOK}


async def test_webhook_refuses_a_private_url(factory, monkeypatch):
    remote = webhook_answers(monkeypatch, 200)
    monkeypatch.setattr(notify, "validate_public_url", notify_real_validate)
    monkeypatch.setattr(get_settings(), "secops_webhook_url", SecretStr("https://10.0.0.8/hook"))

    assert await notify.post_webhook({"count": 1}) is False

    assert remote.requests == []


@pytest.mark.parametrize(
    ("url", "secret"),
    [
        ("http://hooks.example.test/x", SECRET),
        ("https://user:pass@hooks.example.test/x", SECRET),
        (HOOK, "s" * 31),
        (HOOK, "s" * 31 + "   "),
        ("", SECRET),
    ],
)
async def test_webhook_refuses_a_config_production_would_refuse(factory, monkeypatch, url, secret):
    # `validate_for_production` skips a self-hosted install, so the sender holds this line itself.
    remote = webhook_answers(monkeypatch, 200)
    monkeypatch.setattr(get_settings(), "secops_webhook_url", SecretStr(url))
    monkeypatch.setattr(get_settings(), "secops_webhook_secret", SecretStr(secret))

    assert await notify.post_webhook({"count": 1}) is False

    assert remote.requests == []


async def test_a_hung_webhook_stops_at_the_deadline(factory, monkeypatch):
    async def hang(request):
        await asyncio.sleep(60)

    monkeypatch.setattr(
        notify,
        "pinned_client",
        lambda url, addresses, **kwargs: httpx.AsyncClient(
            transport=httpx.MockTransport(hang), **kwargs
        ),
    )
    monkeypatch.setattr(notify, "validate_public_url", lambda url: ("203.0.113.5",))
    monkeypatch.setattr(notify, "WEBHOOK_TIMEOUT_S", 0.01)
    monkeypatch.setattr(get_settings(), "secops_webhook_url", SecretStr(HOOK))
    monkeypatch.setattr(get_settings(), "secops_webhook_secret", SecretStr(SECRET))

    assert await asyncio.wait_for(notify.post_webhook({"count": 1}), timeout=2) is False


async def test_webhook_failure_logs_no_capability(factory, monkeypatch, caplog):
    webhook_answers(monkeypatch, httpx.ConnectError(f"could not reach {HOOK}"))

    with caplog.at_level(logging.DEBUG, logger=notify.__name__):
        assert await notify.post_webhook({"count": 1}) is False

    assert "capability-in-the-path" not in caplog.text
    assert "hooks.example.test" not in caplog.text


async def test_webhook_counts_as_delivery(factory, mail, monkeypatch):
    remote = webhook_answers(monkeypatch, 200)
    alert = await seed(factory, CRITICAL)

    await notify.run_notify(now=NOW)

    row = await stored(factory, alert)
    assert row.notify_state == "sent" and row.notified_at is not None
    assert (await notify_row(factory))["last_webhook_ok_at"] == NOW.isoformat()
    assert len(remote.requests) == 1


async def test_webhook_carries_the_mail_fields_and_no_identifier(factory, postbox, monkeypatch):
    remote = webhook_answers(monkeypatch, 200)
    key = "ab" * 32
    await seed(factory, CRITICAL, entity_type="network", key=key)

    await notify.run_notify(now=NOW)

    body = json.loads(remote.requests[0].content)
    assert body == {
        "count": 1,
        "critical": 1,
        "high": 0,
        "alerts": [{"severity": "critical", "title": CRITICAL.title}],
        "more": 0,
        "console_url": get_settings().admin_console_origin + "/security/alerts",
    }


async def test_failed_webhook_with_no_mail_stays_pending(factory, postbox, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_alert_emails", [])
    webhook_answers(monkeypatch, 500)
    alert = await seed(factory, CRITICAL)

    await notify.run_notify(now=NOW)

    assert (await stored(factory, alert)).notify_state == "pending"
    assert (await notify_row(factory))["last_webhook_failed_at"] == NOW.isoformat()


async def test_mail_lands_though_the_webhook_fails(factory, postbox, monkeypatch):
    webhook_answers(monkeypatch, 500)
    alert = await seed(factory, CRITICAL)

    await notify.run_notify(now=NOW)

    assert (await stored(factory, alert)).notify_state == "sent"
    written = await notify_row(factory)
    assert written["last_digest_at"] == NOW.isoformat()
    assert written["last_webhook_failed_at"] == NOW.isoformat()


async def test_nothing_pending_writes_nothing(factory, postbox):
    assert await notify.run_notify(now=NOW) == notify.NotifyResult(alerts=0, mails=0)

    assert await notify_row(factory) == {}


def test_stalled_relay_cannot_stop_detection():
    package = Path(notify.__file__).parent
    for path in package.rglob("*.py"):
        if path.name in ("notify.py", "jobs.py"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Name | ast.Attribute):
                name = node.id if isinstance(node, ast.Name) else node.attr
                assert name != "run_notify", f"{path.name} reaches the notify job"
            if path.name == "engine.py" and isinstance(node, ast.ImportFrom | ast.Import):
                names = [alias.name for alias in node.names]
                assert "notify" not in names and "app.services.secops.notify" not in names
                assert getattr(node, "module", None) != "app.services.secops.notify"
                assert "deadman" not in names
                assert getattr(node, "module", None) != "app.services.secops.deadman"


def notify_real_validate(url):
    from app.services.net_guard import validate_public_url

    validate_public_url(url)
