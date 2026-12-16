"""The dead-man and the heartbeat, an outage must reach someone off the tick."""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db
from app.config import get_settings
from app.services import email_budgets
from app.services.email import MailResult
from app.services.secops import deadman, notify, state
from app.services.secops.constants import TICK_STALE_S, WEBHOOK_RETRIES
from tests.conftest import _sqlite_engine

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
STALE = timedelta(seconds=TICK_STALE_S + 1)
OPERATOR = "ops@example.test"
SECOND_OPERATOR = "second@example.test"
BEAT = "https://beat.example.test/ping/capability-in-the-path"
HOOK = "https://hooks.example.test/secops/capability-in-the-path"


@pytest_asyncio.fixture
async def factory(monkeypatch, secops_on):
    engine = await _sqlite_engine()
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker)
    monkeypatch.setattr(get_settings(), "secops_alert_emails", [OPERATOR])
    monkeypatch.setattr(email_budgets, "_console_store", email_budgets.MemoryBudgetStore())
    monkeypatch.setattr(deadman, "PROCESS_STARTED", NOW - timedelta(hours=1))
    yield sessionmaker
    await engine.dispose()


@pytest.fixture
def relay(monkeypatch):
    monkeypatch.setattr(deadman, "email_delivery_configured", lambda: True)


@pytest.fixture
def redis_down(monkeypatch):
    async def down(keys, args):
        raise ConnectionError("redis down")

    monkeypatch.setattr(email_budgets, "_eval", down)
    monkeypatch.setattr(email_budgets, "_use_console_store", lambda: False)


def off_host(monkeypatch):
    calls = SimpleNamespace(requests=[], answer=httpx.Response(200), clients=[])

    def handle(request):
        calls.requests.append(request)
        if isinstance(calls.answer, Exception):
            raise calls.answer
        return calls.answer

    def client(url, addresses, **kwargs):
        calls.clients.append({"url": url, "addresses": addresses, **kwargs})
        return httpx.AsyncClient(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(notify, "pinned_client", client)
    monkeypatch.setattr(notify, "validate_public_url", lambda url: ("203.0.113.5",))
    return calls


@pytest.fixture
def hook(monkeypatch):
    calls = off_host(monkeypatch)
    monkeypatch.setattr(get_settings(), "secops_webhook_url", SecretStr(HOOK))
    monkeypatch.setattr(get_settings(), "secops_webhook_secret", SecretStr("s" * 32))
    return calls


@pytest.fixture
def beat(monkeypatch):
    calls = off_host(monkeypatch)
    monkeypatch.setattr(get_settings(), "secops_heartbeat_url", SecretStr(BEAT))
    return calls


async def write_tick(factory, at):
    async with factory() as session:
        await state.write_tick(session, {"last_tick_at": at.isoformat()})
        await session.commit()


async def check(factory, now=NOW):
    async with factory() as session:
        return await deadman.check_tick_age(session, redis=None, now=now)


async def test_fresh_tick_is_quiet(factory, mail):
    await write_tick(factory, NOW - timedelta(seconds=TICK_STALE_S))

    assert await check(factory) is False

    assert mail.sent == []


async def test_stale_mails_once_per_outage(factory, mail, relay):
    tick_at = NOW - STALE
    await write_tick(factory, tick_at)

    assert await check(factory) is True
    assert await check(factory, NOW + timedelta(minutes=1)) is False
    assert await check(factory, NOW + timedelta(days=2)) is False

    assert len(mail.sent) == 1
    assert mail.sent[0]["subject"] == "DossierMD security monitoring has stopped"
    console = get_settings().admin_console_origin + "/security/alerts"
    assert mail.sent[0]["text"] == (
        "The DossierMD security tick has not run for over five minutes, so detection is not "
        f"running. Check the worker.\n\n{console}"
    )
    async with factory() as session:
        stored = await state.read_deadman(session)
    assert stored["alerted_for_tick"] == tick_at.isoformat()
    assert stored["alerted_at"] == NOW.isoformat()

    recovered = NOW + timedelta(minutes=10)
    await write_tick(factory, recovered)
    assert await check(factory, recovered + timedelta(seconds=30)) is False

    assert await check(factory, recovered + STALE) is True
    assert len(mail.sent) == 2


async def test_no_tick_ever_is_stale_and_mails_once(factory, mail, relay, monkeypatch):
    monkeypatch.setattr(deadman, "PROCESS_STARTED", NOW - timedelta(seconds=TICK_STALE_S))
    assert await check(factory) is False
    assert mail.sent == []

    monkeypatch.setattr(deadman, "PROCESS_STARTED", NOW - STALE)
    assert await check(factory) is True
    assert await check(factory, NOW + timedelta(minutes=1)) is False

    assert len(mail.sent) == 1
    async with factory() as session:
        status = await deadman.tick_status(session, NOW, process_started=deadman.PROCESS_STARTED)
        stored = await state.read_deadman(session)
    assert status == deadman.TickStatus(tick_at=None, age_seconds=None, stale=True)
    assert stored["alerted_for_tick"] == "never"


async def test_a_restart_during_a_never_ticked_outage_stays_quiet(
    factory, mail, relay, monkeypatch
):
    monkeypatch.setattr(deadman, "PROCESS_STARTED", NOW - STALE)
    assert await check(factory) is True

    restarted = NOW + timedelta(hours=1)
    monkeypatch.setattr(deadman, "PROCESS_STARTED", restarted - STALE)

    assert await check(factory, restarted) is False
    assert len(mail.sent) == 1


async def test_a_restart_grace_does_not_end_a_never_ticked_outage(
    factory, mail, relay, monkeypatch
):
    monkeypatch.setattr(deadman, "PROCESS_STARTED", NOW - STALE)
    assert await check(factory) is True

    restarted = NOW + timedelta(hours=1)
    monkeypatch.setattr(deadman, "PROCESS_STARTED", restarted)

    assert await check(factory, restarted) is False
    async with factory() as session:
        assert (await state.read_deadman(session))["alerted_for_tick"] == "never"


async def test_switching_back_on_waits_for_the_first_tick(factory, mail, relay, monkeypatch):
    """The switch was off for a day, so the stored tick is a day old when the api boots again."""
    tick_at = NOW - timedelta(days=1)
    await write_tick(factory, tick_at)
    started = NOW - timedelta(seconds=60)
    monkeypatch.setattr(deadman, "PROCESS_STARTED", started)

    assert await check(factory) is False
    assert await check(factory, started + timedelta(seconds=TICK_STALE_S)) is False
    assert mail.sent == []

    # No tick within the grace: the outage dates from the stored tick, as before the restart.
    assert await check(factory, started + STALE) is True
    assert len(mail.sent) == 1
    async with factory() as session:
        assert (await state.read_deadman(session))["alerted_for_tick"] == tick_at.isoformat()


async def test_a_restart_grace_does_not_end_an_outage(factory, mail, relay, monkeypatch):
    tick_at = NOW - STALE
    await write_tick(factory, tick_at)
    assert await check(factory) is True

    restarted = NOW + timedelta(hours=1)
    monkeypatch.setattr(deadman, "PROCESS_STARTED", restarted)
    assert await check(factory, restarted) is False
    async with factory() as session:
        assert (await state.read_deadman(session))["alerted_for_tick"] == tick_at.isoformat()

    assert await check(factory, restarted + STALE) is False
    assert len(mail.sent) == 1


async def test_an_api_restarting_inside_the_grace_never_pages(factory, mail, relay, monkeypatch):
    """DEPLOYMENT's "What to expect" says so; the off-host heartbeat is the channel left."""
    await write_tick(factory, NOW - timedelta(hours=1))
    for boot in range(5):
        started = NOW + boot * timedelta(seconds=TICK_STALE_S - 60)
        monkeypatch.setattr(deadman, "PROCESS_STARTED", started)
        for minute in range(1, TICK_STALE_S // 60):
            assert await check(factory, started + timedelta(minutes=minute)) is False
    assert mail.sent == []


@pytest.mark.parametrize("skew", [timedelta(minutes=6), timedelta(minutes=-3)])
async def test_a_skewed_worker_clock_mails_once(factory, mail, relay, skew):
    for minute in range(5):
        now = NOW + timedelta(minutes=minute)
        await write_tick(factory, now - skew)
        await check(factory, now)

    assert len(mail.sent) == 1

    fresh = NOW + timedelta(minutes=10)
    await write_tick(factory, fresh)
    assert await check(factory, fresh) is False
    await write_tick(factory, fresh + timedelta(minutes=1) - skew)

    assert await check(factory, fresh + timedelta(minutes=1)) is True
    assert len(mail.sent) == 2


async def test_a_console_mail_is_not_an_alert(factory, mail, monkeypatch):
    await write_tick(factory, NOW - STALE)

    assert await check(factory) is False

    assert len(mail.sent) == 1
    async with factory() as session:
        assert await state.read_deadman(session) == {}

    # SMTP configured and the API restarted during the outage: the operator still hears of it.
    monkeypatch.setattr(deadman, "email_delivery_configured", lambda: True)
    monkeypatch.setattr(email_budgets, "_console_store", email_budgets.MemoryBudgetStore())

    assert await check(factory, NOW + timedelta(minutes=1)) is True
    assert len(mail.sent) == 2


async def test_a_webhook_reports_an_outage_with_redis_down(factory, relay, redis_down, hook):
    tick_at = NOW - STALE
    await write_tick(factory, tick_at)

    assert await check(factory) is True
    assert await check(factory, NOW + timedelta(minutes=1)) is False

    assert len(hook.requests) == 1
    async with factory() as session:
        assert (await state.read_deadman(session))["alerted_for_tick"] == tick_at.isoformat()


async def test_webhook_only_install_is_alerted(factory, hook, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_alert_emails", [])
    await write_tick(factory, NOW - STALE)

    assert await check(factory) is True

    request = hook.requests[0]
    assert "X-DossierMD-Signature" in request.headers
    assert json.loads(request.content) == {
        "count": 1,
        "critical": 1,
        "high": 0,
        "alerts": [{"severity": "critical", "title": deadman.DEADMAN_SUBJECT}],
        "more": 0,
        "console_url": get_settings().admin_console_origin + "/security/alerts",
    }


async def test_an_outage_nobody_heard_of_logs_an_error_and_retries(
    factory, relay, redis_down, hook, caplog
):
    hook.answer = httpx.Response(500)
    await write_tick(factory, NOW - STALE)

    with caplog.at_level(logging.ERROR, logger=deadman.__name__):
        assert await check(factory) is False
        assert await check(factory, NOW + timedelta(minutes=1)) is False

    assert len(hook.requests) == 2 * WEBHOOK_RETRIES
    assert [record.levelname for record in caplog.records].count("ERROR") == 2
    async with factory() as session:
        assert await state.read_deadman(session) == {}


async def test_tick_status_with_no_grace_is_stale_when_no_tick_ever(factory):
    async with factory() as session:
        assert (await deadman.tick_status(session, NOW)).stale is True

        started = NOW - timedelta(seconds=TICK_STALE_S)
        fresh = await deadman.tick_status(session, NOW, process_started=started)
        assert fresh == deadman.TickStatus(tick_at=None, age_seconds=None, stale=False)


async def test_tick_status_reports_the_tick(factory):
    tick_at = NOW - timedelta(seconds=90)
    await write_tick(factory, tick_at)

    async with factory() as session:
        status = await deadman.tick_status(session, NOW)

    assert status == deadman.TickStatus(tick_at=tick_at, age_seconds=90, stale=False)


async def test_tick_status_reads_an_old_tick_stale_in_a_new_process(factory):
    """Only the page waits out the grace: posture and the banner must not call it running."""
    tick_at = NOW - timedelta(days=1)
    await write_tick(factory, tick_at)

    async with factory() as session:
        status = await deadman.tick_status(session, NOW, process_started=NOW)

    age = int(timedelta(days=1).total_seconds())
    assert status == deadman.TickStatus(tick_at=tick_at, age_seconds=age, stale=True)


async def test_tick_status_treats_a_malformed_tick_as_none(factory):
    async with factory() as session:
        await state.write_tick(session, {"last_tick_at": "not a time"})
        await session.commit()

        status = await deadman.tick_status(session, NOW)

    assert status == deadman.TickStatus(tick_at=None, age_seconds=None, stale=True)


async def test_a_far_future_tick_is_stale(factory):
    await write_tick(factory, NOW + timedelta(days=30))

    async with factory() as session:
        assert (await deadman.tick_status(session, NOW)).stale is True


async def test_disabled_never_checks(monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_enabled", False)

    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError("a disabled instance must not read the database")

    assert await deadman.check_tick_age(Untouchable(), redis=None, now=NOW) is False


async def test_read_failure_is_not_an_outage(factory, monkeypatch):
    sent = []

    async def send(*args, **kwargs):
        sent.append(args)
        return MailResult("sent")

    class BrokenSession:
        async def get(self, *args, **kwargs):
            raise OperationalError("SELECT", {}, Exception("connection lost"))

    monkeypatch.setattr(deadman, "send_email", send)

    with pytest.raises(OperationalError):
        await deadman.check_tick_age(BrokenSession(), redis=None, now=NOW)

    assert sent == []


async def test_replicas_dedupe(factory, mail, relay, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_alert_emails", [OPERATOR, SECOND_OPERATOR])
    tick_at = NOW - STALE
    await write_tick(factory, tick_at)

    results = await asyncio.gather(check(factory), check(factory))

    assert sorted(item["to"] for item in mail.sent) == [OPERATOR, SECOND_OPERATOR]
    assert any(results)
    async with factory() as session:
        assert (await state.read_deadman(session))["alerted_for_tick"] == tick_at.isoformat()


async def test_a_mail_nobody_got_retries_next_loop(factory, relay, monkeypatch):
    answers = ["failed", "sent"]
    ids = []

    async def send(intent, subject, text):
        ids.append(intent.dedupe_id)
        return MailResult(answers.pop(0))

    monkeypatch.setattr(deadman, "send_email", send)
    tick_at = NOW - STALE
    await write_tick(factory, tick_at)

    assert await check(factory) is False
    assert await check(factory, NOW + timedelta(minutes=1)) is True

    assert ids == [f"secops-deadman:{tick_at.isoformat()}"] * 2


async def test_uncertain_mail_ends_the_outage_notice(factory, relay, monkeypatch):
    sent = []

    async def send(intent, subject, text):
        sent.append(intent)
        return MailResult("uncertain")

    monkeypatch.setattr(deadman, "send_email", send)
    await write_tick(factory, NOW - STALE)

    assert await check(factory) is False
    assert await check(factory, NOW + timedelta(minutes=1)) is False

    assert len(sent) == 1


async def test_no_recipient_sends_nothing(factory, mail, monkeypatch):
    monkeypatch.setattr(get_settings(), "secops_alert_emails", [])
    await write_tick(factory, NOW - STALE)

    assert await check(factory) is False

    assert mail.sent == []


async def test_heartbeat_ping_never_raises(beat):
    assert await deadman.ping_heartbeat() is True
    assert [(r.method, str(r.url)) for r in beat.requests] == [("POST", BEAT)]
    # The post goes through the address-pinned client, which never follows a redirect.
    assert beat.clients[0]["addresses"] == ("203.0.113.5",)

    beat.answer = httpx.Response(500)
    assert await deadman.ping_heartbeat() is False

    beat.answer = httpx.ConnectError("refused")
    assert await deadman.ping_heartbeat() is False


async def test_heartbeat_follows_no_redirect(beat):
    beat.answer = httpx.Response(302, headers={"location": "https://elsewhere.example.test/"})

    assert await deadman.ping_heartbeat() is False

    assert [str(request.url) for request in beat.requests] == [BEAT]


async def test_heartbeat_unset_or_refused_sends_nothing(beat, monkeypatch):
    for url in ("", "http://beat.example.test/ping"):
        monkeypatch.setattr(get_settings(), "secops_heartbeat_url", SecretStr(url))
        assert await deadman.ping_heartbeat() is False

    def refuse(url):
        raise ValueError("private")

    monkeypatch.setattr(get_settings(), "secops_heartbeat_url", SecretStr(BEAT))
    monkeypatch.setattr(notify, "validate_public_url", refuse)
    assert await deadman.ping_heartbeat() is False

    assert beat.requests == []


async def test_a_hung_heartbeat_stops_at_the_deadline(monkeypatch):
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
    monkeypatch.setattr(get_settings(), "secops_heartbeat_url", SecretStr(BEAT))

    assert await asyncio.wait_for(deadman.ping_heartbeat(), timeout=2) is False
