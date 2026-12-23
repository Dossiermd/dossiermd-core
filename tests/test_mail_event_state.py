"""Event ownership, transport boundaries and lost replies share one state machine."""

import asyncio
import smtplib
from unittest.mock import AsyncMock

import pytest

from app.services import email as mail
from app.services import email_budgets as budgets


@pytest.fixture(autouse=True, params=["memory", "lua"])
def event_store(request, monkeypatch):
    from tests.mail_event_fake import LuaRedisFake

    store = budgets._console_store if request.param == "memory" else LuaRedisFake()
    monkeypatch.setattr(budgets, "_console_store", store)

    async def evaluate(keys, args):
        return store.evaluate(keys, args)

    monkeypatch.setattr(budgets, "_eval", evaluate)
    yield store
    if request.param == "lua":
        store.close()


@pytest.fixture
def clock(monkeypatch):
    now = [1800000000]
    monkeypatch.setattr(budgets.time, "time", lambda: now[0])
    return now


def event():
    return mail.MailIntent("ordinary", "notice@example.test", "server-event")


def counters():
    return {k: v for k, v in budgets._console_store.values.items() if ":event:" not in k}


def receipt():
    return budgets._console_store.values[budgets._event_key(event())]


@pytest.fixture
def smtp(monkeypatch):
    """Run the real smtplib envelope/data code, replacing only wire operations."""
    wire = {"bodies": [], "failure": None, "reply": 250}

    def send(smtp, command):
        smtp.command = command.encode() if isinstance(command, str) else command
        if smtp.command.endswith(b"\r\n.\r\n"):
            wire["bodies"].append(smtp.command)
            if wire["failure"] == "mid_body":
                raise smtplib.SMTPServerDisconnected("private partial body")

    def reply(smtp):
        if smtp.command.endswith(b"\r\n.\r\n"):
            if wire["failure"] == "after_body":
                raise smtplib.SMTPServerDisconnected("private final reply")
            return wire["reply"], b"final reply"
        phase = smtp.command.lower().split(b" ", 1)[0].strip()
        return {b"data": (354, b"continue"), b"quit": (221, b"bye")}.get(phase, (250, b"ok"))

    monkeypatch.setattr(smtplib.SMTP, "connect", lambda *a, **kw: (220, b"ready"))
    monkeypatch.setattr(smtplib.SMTP, "send", send)
    monkeypatch.setattr(smtplib.SMTP, "getreply", reply)
    sender = mail.SMTPEmailSender(
        host="smtp.example.test",
        port=587,
        username="",
        password="",
        use_tls=False,
        from_addr="sender@example.test",
    )
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    return wire


async def test_failed_attempts_keep_the_event_charged_once(monkeypatch):
    sender = AsyncMock()
    sender.send.side_effect = ConnectionRefusedError()
    monkeypatch.setattr(mail, "get_email_sender", lambda: sender)
    for _ in range(15):
        assert await mail.send_email(event(), "subject", "body") == "failed"
        assert all(value == 1 for value, _ in counters().values())
    sender.send.side_effect = None
    assert await mail.send_email(event(), "subject", "body") == "sent"
    assert receipt()[0]["charged"] == "1"


async def test_memory_error_preparing_data_is_retryable_without_a_body(monkeypatch, smtp):
    quote = smtplib._quote_periods
    monkeypatch.setattr(smtplib, "_quote_periods", lambda msg: (_ for _ in ()).throw(MemoryError()))
    assert await mail.send_email(event(), "subject", "body") == "failed"
    assert smtp["bodies"] == []
    assert receipt()[0]["state"] == "failed"
    monkeypatch.setattr(smtplib, "_quote_periods", quote)
    assert await mail.send_email(event(), "subject", "body") == "sent"
    assert len(smtp["bodies"]) == 1
    assert all(value == 1 for value, _ in counters().values())


@pytest.mark.parametrize("phase", ["mid_body", "after_body"])
async def test_unknown_body_outcome_never_resends(smtp, phase, clock):
    smtp["failure"] = phase
    assert await mail.send_email(event(), "subject", "body") == "uncertain"
    smtp["failure"] = None
    clock[0] += 3600
    assert await mail.send_email(event(), "subject", "body") == "uncertain"
    assert len(smtp["bodies"]) == 1
    assert receipt()[0]["state"] == "uncertain"


@pytest.mark.parametrize("code", [451, 554])
async def test_final_rejection_retries_without_spending_again(smtp, code):
    smtp["reply"] = code
    assert await mail.send_email(event(), "subject", "body") == "failed"
    charged = counters()
    smtp["reply"] = 250
    assert await mail.send_email(event(), "subject", "body") == "sent"
    assert len(smtp["bodies"]) == 2
    assert counters() == charged


async def test_begin_renews_receipt_before_a_send_crosses_24_hours(monkeypatch, smtp, clock):
    reservation = await mail.reserve_email(event())
    clock[0] += 86399
    send = smtplib.SMTP.send

    def cross_expiry(smtp, command):
        if command == "data\r\n":
            clock[0] += 2
        return send(smtp, command)

    monkeypatch.setattr(smtplib.SMTP, "send", cross_expiry)
    assert await mail.send_email(event(), "subject", "body", reservation=reservation) == "sent"
    assert await mail.send_email(event(), "subject", "body") == "sent"
    assert receipt()[1] >= clock[0] + 86398
    assert len(smtp["bodies"]) == 1


async def test_workers_cannot_finish_or_erase_another_owners_receipt(clock):
    first = await mail.reserve_email(event())
    second = await mail.reserve_email(event())
    assert await budgets.begin_email(first) == "sending"
    clock[0] += budgets.SEND_LEASE_SECONDS + 1
    assert await budgets.begin_email(second) == "sending"
    await budgets.mark_email_body(second)
    await budgets.finish_email(second, "accepted")
    await budgets.finish_email(first, "failed")
    assert receipt()[0]["state"] == "accepted"
    assert receipt()[0]["owner"] == second.owner
    assert all(value == 1 for value, _ in counters().values())


async def test_concurrent_workers_write_exactly_one_body(monkeypatch, smtp):
    first, second = await asyncio.gather(mail.reserve_email(event()), mail.reserve_email(event()))
    outcomes = await asyncio.gather(
        mail.send_email(event(), "subject", "body", reservation=first),
        mail.send_email(event(), "subject", "body", reservation=second),
    )
    assert "sent" in outcomes
    assert set(outcomes) <= {"sent", "failed", "uncertain"}
    assert len(smtp["bodies"]) == 1
    assert receipt()[0]["state"] == "accepted"
    assert all(value == 1 for value, _ in counters().values())


@pytest.mark.parametrize("lost", ["admit", "begin", "body", "finish"])
@pytest.mark.parametrize("committed", [False, True])
async def test_lost_transition_reply_never_duplicates_or_recharges(
    monkeypatch, smtp, clock, lost, committed
):
    evaluate = budgets._eval
    dropped = False

    async def lose_reply(keys, args):
        nonlocal dropped
        if args[0] == lost and not dropped:
            dropped = True
            if committed:
                await evaluate(keys, args)
            raise ConnectionError("lost reply")
        return await evaluate(keys, args)

    monkeypatch.setattr(budgets, "_use_console_store", lambda: False)
    monkeypatch.setattr(budgets, "_eval", lose_reply)
    first = await mail.send_email(event(), "subject", "body")
    assert first == ("uncertain" if lost in {"body", "finish"} else "failed")
    if lost == "begin" and committed:
        assert await mail.send_email(event(), "subject", "body") == "failed"
        assert smtp["bodies"] == []
    clock[0] += budgets.SEND_LEASE_SECONDS + 1
    retry = await mail.send_email(event(), "subject", "body")
    unknown = (lost == "body" and committed) or (lost == "finish" and not committed)
    assert retry == ("uncertain" if unknown else "sent")
    assert len(smtp["bodies"]) == (0 if lost == "body" and committed else 1)
    assert all(value == 1 for value, _ in counters().values())


async def test_lost_finish_leaves_body_terminal_after_lease(monkeypatch, smtp, clock):
    evaluate = budgets._eval

    async def lose_finish(keys, args):
        if args[0] == "finish":
            raise ConnectionError()
        return await evaluate(keys, args)

    monkeypatch.setattr(budgets, "_use_console_store", lambda: False)
    monkeypatch.setattr(budgets, "_eval", lose_finish)
    assert await mail.send_email(event(), "subject", "body") == "uncertain"
    assert receipt()[0]["state"] == "body"
    clock[0] += budgets.SEND_LEASE_SECONDS + 1
    assert await mail.send_email(event(), "subject", "body") == "uncertain"
    assert receipt()[0]["state"] == "uncertain"
    assert len(smtp["bodies"]) == 1
