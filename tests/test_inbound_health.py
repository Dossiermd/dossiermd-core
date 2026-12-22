"""Email-in health for operators: counts, times and fixed codes, and nothing else."""

from __future__ import annotations

import asyncio
import datetime
from collections import defaultdict
from time import monotonic
from typing import get_args

import pytest
from sqlalchemy import select, update

import app.db as _db
from app.config import get_settings
from app.models.admin_user import AdminUser
from app.models.inbound_mail import InboundMessage, InboundStatus, InboundVia
from app.schemas.inbound_mail import InboundDropReason
from app.services import ai_queue, malware
from app.services.inbound_mail import health
from app.services.inbound_mail.policy import processor_policy
from app.services.inbound_mail.receive import receive_message
from tests.inbound_mail_fixtures import forward_with_text_attachment, plain_trusted_forward
from tests.inbound_mail_helpers import (
    FakeClamd,
    auth,
    patch_trust,
    set_flag,
    setup_account,
    trust,
)
from tests.test_admin_step_up import _with_store
from tests.test_cost_admission import ScriptClient
from tests.test_observability import _admin_login

PATH = "/admin/observability/email-in"
SENDER = "maya@mail.example"


class Store(ScriptClient):
    """Admits the operator, and keeps the drop counters."""

    def __init__(self) -> None:
        super().__init__()
        self.hashes: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.ttl: dict[str, int] = {}

    async def incr(self, key):
        return 1

    async def expire(self, key, seconds):
        return True

    async def enqueue_job(self, *args, **kwargs):
        return None

    async def publish(self, *args, **kwargs):
        return 0

    def pipeline(self, transaction=True):
        return _Pipeline(self)


class _Pipeline:
    def __init__(self, store: Store) -> None:
        self.store, self.replies = store, []

    def hincrby(self, key, field, count):
        self.store.hashes[key][field] += count

    def expire(self, key, seconds):
        self.store.ttl[key] = seconds

    def hgetall(self, key):
        fields = self.store.hashes.get(key, {})
        # A real client answers bytes.
        self.replies.append({k.encode(): str(v).encode() for k, v in fields.items()})

    async def execute(self):
        return self.replies


async def _health(client, headers, store):
    async def read():
        return await client.get(PATH, headers=headers)

    response = await _with_store(store, read)
    assert response.status_code == 200, response.text
    return response.json()


async def _deliver(raw: bytes, to: str, store) -> None:
    async with _db.SessionLocal() as session:
        await receive_message(session, store, raw, [to], InboundVia.cli)


async def _drain(store) -> None:
    while await ai_queue.process_next_ai_job(_db.SessionLocal, redis=store):
        pass


def _drops(body) -> dict[str, tuple[int, int]]:
    return {d["reason"]: (d["last_24h"], d["last_7d"]) for d in body["drops"]}


@pytest.mark.asyncio
async def test_needs_an_operator_session(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "health-patient@example.com")
    assert (await client.get(PATH)).status_code == 401
    assert (await client.get(PATH, headers=auth(ctx.token))).status_code == 401


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_budget_denies_before_any_read(client, monkeypatch):
    headers = auth(await _admin_login(client))

    async def never(*args):
        raise AssertionError("read without a budget")

    monkeypatch.setattr("app.api.observability.inbound_health", never)

    async def read():
        return await client.get(PATH, headers=headers)

    for store, status in ((ScriptClient(result=0), 429), (None, 503)):
        assert (await _with_store(store, read)).status_code == status


@pytest.mark.asyncio
async def test_counts_statuses_receipts_and_drops_and_nothing_else(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "health-counts@example.com")
    headers = auth(await _admin_login(client))
    store = Store()
    held = plain_trusted_forward(sender=SENDER)
    old = plain_trusted_forward(sender="old@mail.example")
    await _deliver(old, ctx.address, store)
    async with _db.SessionLocal() as session:
        two_days_ago = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=2)
        await session.execute(update(InboundMessage).values(received_at=two_days_ago))
        await session.commit()
    await _deliver(held, ctx.address, store)
    await _drain(store)

    monkeypatch.setattr(get_settings(), "inbound_max_mb", 1)
    await _deliver(b"x" * (1024 * 1024 + 1), ctx.address, store)
    await _deliver(held, "nobody@elsewhere.example", store)
    monkeypatch.setattr("app.services.inbound_mail.receive.PENDING_CAP_PER_FAMILY", 0)
    await _deliver(plain_trusted_forward(sender="b@mail.example"), ctx.address, store)
    monkeypatch.setattr("app.services.inbound_mail.receive.MESSAGES_PER_ADDRESS_PER_DAY", 0)
    await _deliver(plain_trusted_forward(sender="c@mail.example"), ctx.address, store)
    await set_flag(False)
    await _deliver(plain_trusted_forward(sender="d@mail.example"), ctx.address, store)

    body = await _health(client, headers, store)
    assert body["configured"] is True and body["switched_on"] is False  # set_flag above
    assert body["statuses"] == [{"status": "held", "last_24h": 1, "last_7d": 2}]
    receipts = {r["via"]: r for r in body["receipts"]}
    assert set(receipts) == {"postmark", "imap", "cli"}
    assert receipts["cli"]["last_received_at"] is not None
    assert receipts["imap"] == {"via": "imap", "configured": False, "last_received_at": None}
    assert _drops(body) == {
        reason: (1, 1)
        for reason in (
            "too_large",
            "unknown_address",
            "inbox_full",
            "rate_limited",
            "not_accepted",
        )
    }
    assert body["scanner"] == {"state": "off", "checked_at": None}
    # The whole answer is these fields: nothing that could name a person or an email.
    assert set(body) == {"configured", "switched_on", "statuses", "receipts", "drops", "scanner"}
    assert ctx.address not in str(body) and str(ctx.unit_id) not in str(body)
    # The counters hold only an hour and fixed codes, and expire.
    assert all(key.removeprefix("inbound:drops:").isdigit() for key in store.hashes)
    assert set(store.ttl) == set(store.hashes)


@pytest.mark.asyncio
async def test_attachment_drops_count_once_and_never_for_private_mail(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "health-parts@example.com")
    headers = auth(await _admin_login(client))
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    FakeClamd(canary_response="stream: OK\x00").install(monkeypatch)
    store = Store()
    raw = forward_with_text_attachment(sender=SENDER, filename="results.txt", text="x")
    await _deliver(raw, ctx.address, store)
    await _drain(store)
    assert _drops(await _health(client, headers, store)) == {"unscanned": (1, 1)}

    private = forward_with_text_attachment(sender=SENDER, filename="launch.js", text="x")
    private = private.replace(b"\nSubject: ", b"\nSubject: #private ", 1)
    assert b"#private" in private
    await _deliver(private, ctx.address, store)
    await _drain(store)
    async with _db.SessionLocal() as session:
        rows = (await session.scalars(select(InboundMessage))).all()
    assert [(r.status, r.is_private) for r in rows if r.is_private] == [(InboundStatus.ready, True)]
    assert _drops(await _health(client, headers, store)) == {"unscanned": (1, 1)}


@pytest.mark.asyncio
async def test_drop_windows_and_unknown_reasons():
    store = Store()
    now = datetime.datetime(2026, 12, 22, 21, 30, tzinfo=datetime.UTC)
    for hours, count in ((0, 1), (23, 2), (24, 4), (167, 8), (168, 16)):
        store.hashes[health._bucket(now - datetime.timedelta(hours=hours))]["infected"] = count
    store.hashes[health._bucket(now)]["maya@mail.example"] = 5  # never one of ours
    rows = await health._drops(store, now)
    assert [(r.reason, r.last_24h, r.last_7d) for r in rows] == [("infected", 3, 15)]

    empty = Store()
    await health.note_drops(empty, ["maya@mail.example", None])
    assert not empty.hashes


@pytest.mark.asyncio
async def test_unreadable_drop_counts_are_unknown_not_zero(client):
    headers = auth(await _admin_login(client))
    # Admits, but has no counters to read.
    assert (await _health(client, headers, ScriptClient()))["drops"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("canary", "state"),
    [
        (None, "verified"),
        ("stream: OK\x00", "unverified"),
        (ConnectionRefusedError("clamd"), "unavailable"),
    ],
)
async def test_scanner_limits_state(client, monkeypatch, canary, state):
    headers = auth(await _admin_login(client))
    clamd = FakeClamd(canary_response=canary).install(monkeypatch)
    before = datetime.datetime.now(datetime.UTC)
    first = (await _health(client, headers, Store()))["scanner"]
    assert first["state"] == state
    assert datetime.datetime.fromisoformat(first["checked_at"]) >= before
    # The cached verdict answers the next read: no second probe.
    assert (await _health(client, headers, Store()))["scanner"] == first
    assert len(clamd.requests) == 1


@pytest.mark.asyncio
async def test_a_slow_scanner_is_asked_once_and_its_verdict_answers_the_next_read(monkeypatch):
    answer = asyncio.Event()

    async def slow(data):
        await answer.wait()
        return "stream: Heuristics.Limits.Exceeded.MaxFileSize FOUND\x00"

    clamd = FakeClamd(canary_response=slow).install(monkeypatch)
    monkeypatch.setattr(malware, "_LIMITS_STATE_TIMEOUT_S", 0.5)
    assert await malware.email_in_limits() == ("checking", None)
    answer.set()
    state, checked_at = await malware.email_in_limits()
    assert state == "verified" and checked_at is not None
    assert len(clamd.requests) == 1


@pytest.mark.asyncio
async def test_a_scanner_that_broke_after_a_good_check_shows_within_a_minute(monkeypatch):
    clamd = FakeClamd().install(monkeypatch)
    assert (await malware.email_in_limits())[0] == "verified"
    clamd.canary_response = ConnectionRefusedError("clamd")
    (check,) = malware._limits_cache.values()
    assert check.next_probe <= monotonic() + 60
    check.next_probe = 0
    assert (await malware.email_in_limits())[0] == "unavailable"


@pytest.mark.asyncio
async def test_a_hanging_scanner_keeps_its_last_verdict(monkeypatch):
    clamd = FakeClamd(canary_response=ConnectionRefusedError("clamd")).install(monkeypatch)
    failed = await malware.email_in_limits()
    assert failed[0] == "unavailable"

    async def hang(data):
        await asyncio.Event().wait()

    clamd.canary_response = hang
    monkeypatch.setattr(malware, "_LIMITS_STATE_TIMEOUT_S", 0.5)
    (check,) = malware._limits_cache.values()
    check.next_probe = 0
    assert await malware.email_in_limits() == failed


@pytest.mark.asyncio
async def test_the_page_never_changes_the_verdict_that_scans_use(monkeypatch):
    clamd = FakeClamd().install(monkeypatch)
    scanner = malware.get_email_in_scanner()
    await scanner.scan(b"letter")
    clamd.canary_response = ConnectionRefusedError("clamd")
    assert (await malware.email_in_limits())[0] == "unavailable"
    await scanner.scan(b"letter")


@pytest.mark.asyncio
async def test_an_incomplete_processing_statement_reads_as_not_set_up(client, monkeypatch):
    await setup_account(client, monkeypatch, "health-policy@example.com")
    headers = auth(await _admin_login(client))
    body = await _health(client, headers, Store())
    policy = processor_policy(get_settings())
    assert [r["via"] for r in body["receipts"] if r["configured"]] in ([], [policy.via])
    monkeypatch.setattr(get_settings(), "inbound_processor_privacy_url", "")
    body = await _health(client, headers, Store())
    assert body["configured"] is False
    assert not any(r["configured"] for r in body["receipts"])


@pytest.mark.asyncio
async def test_a_support_operator_can_read_it(client):
    headers = auth(await _admin_login(client))
    async with _db.SessionLocal() as session:
        await session.execute(update(AdminUser).values(role="support"))
        await session.commit()
    await _health(client, headers, Store())


def test_every_drop_the_splitter_or_worker_records_has_a_code():
    from pathlib import Path

    source = Path("app/services/inbound_mail/split_sandbox.py").read_text()
    allowed = source.split('part["drop_reason"] not in (')[1].split(")")[0]
    codes = {line.strip().strip('",') for line in allowed.splitlines()} - {""}
    assert codes | {"unscanned"} <= set(get_args(InboundDropReason))
