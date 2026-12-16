from __future__ import annotations

import datetime
import sys
import uuid
from contextlib import asynccontextmanager
from types import ModuleType, SimpleNamespace

import pytest


@pytest.fixture
def smtp_delivery(monkeypatch):
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "email_backend", "smtp")
    monkeypatch.setattr(settings, "smtp_host", "mail.example.com")


async def _request(session):
    from app.models.erasure import ErasureRequest

    now = datetime.datetime.now(datetime.UTC)
    req = ErasureRequest(
        scope="family",
        target_family_id=uuid.uuid4(),
        requested_via="self",
        options={},
        status="completed",
        next_attempt_at=now,
        accepted_at=now,
    )
    session.add(req)
    await session.flush()
    return req


def test_backoff_doubles_and_caps():
    from app.services.erasure.outbox import backoff

    assert [backoff(n).total_seconds() / 60 for n in (1, 2, 3, 7, 30)] == [1, 2, 4, 60, 60]


@pytest.mark.parametrize("failure", ["budget", "connection", "admission_reply", "memory"])
async def test_notice_retries_without_losing_delivery(client, monkeypatch, smtp_delivery, failure):
    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.models.user import User
    from app.services import email, email_budgets
    from app.services.erasure import outbox

    sent = []
    unavailable = True

    class Sender:
        async def send(self, **kwargs):
            if unavailable and failure == "connection":
                raise ConnectionRefusedError("private relay failure")
            sent.append(kwargs)

    monkeypatch.setattr(email, "get_email_sender", lambda: Sender())
    evaluate = email_budgets._eval

    async def lost_reply(keys, args):
        result = await evaluate(keys, args)
        if unavailable:
            raise ConnectionError("lost admission reply")
        return result

    if failure == "admission_reply":
        monkeypatch.setattr(email_budgets, "_eval", lost_reply)
    if failure == "memory":
        sender = email.get_email_sender

        def prepare_sender():
            if unavailable:
                raise MemoryError()
            return sender()

        monkeypatch.setattr(email, "get_email_sender", prepare_sender)
    async with _db.SessionLocal() as session:
        user = User(email="notice@example.test", password_hash="unused", display_name="Private")
        session.add(user)
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(
            session, req.id, "notice", {"user_id": str(user.id), "template": "member_left"}
        )
        await session.commit()
        effect_id = effect.id
    if failure == "budget":
        for n in range(10):
            await email.reserve_email(email.MailIntent("ordinary", user.email, f"other:{n}"))
    now = datetime.datetime.now(datetime.UTC)
    assert await outbox.run_due_side_effects(now=now) == 0
    assert sent == []
    async with _db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.completed_at is None
        assert row.attempts == (0 if failure in {"budget", "admission_reply"} else 1)
    unavailable = False
    monkeypatch.setattr(email_budgets.time, "time", lambda: now.timestamp() + 3601)
    assert await outbox.run_due_side_effects(now=now + datetime.timedelta(hours=2)) == 1
    assert len(sent) == 1
    assert await outbox.run_due_side_effects(now=now + datetime.timedelta(hours=3)) == 0


async def test_notice_budget_wait_cannot_exhaust_failure_attempts(
    client, monkeypatch, smtp_delivery
):
    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.models.user import User
    from app.services import email, email_budgets
    from app.services.erasure import outbox

    now = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
    clock = [now.timestamp()]
    monkeypatch.setattr(email_budgets.time, "time", lambda: clock[0])
    async with _db.SessionLocal() as session:
        user = User(
            email="daily-notice@example.test", password_hash="unused", display_name="Private"
        )
        session.add(user)
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(
            session, req.id, "notice", {"user_id": str(user.id), "template": "member_left"}
        )
        effect.next_attempt_at = now
        effect.attempts = outbox.STUCK_AFTER_ATTEMPTS - 1
        await session.commit()
        effect_id = effect.id
    for n in range(30):
        clock[0] = now.timestamp() - (3 - n // 10) * 3600
        await email.reserve_email(email.MailIntent("ordinary", user.email, f"other:{n}"))
    clock[0] = now.timestamp()
    assert await outbox.run_due_side_effects(now=now) == 0
    async with _db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.attempts == outbox.STUCK_AFTER_ATTEMPTS - 1
        assert row.next_attempt_at.replace(tzinfo=datetime.UTC) == now + datetime.timedelta(
            hours=12
        )
    # A retry after admission opens still sends even near the failure ceiling.
    clock[0] = now.timestamp() + 12 * 3600 + 1
    from unittest.mock import AsyncMock

    sender = AsyncMock()
    monkeypatch.setattr(email, "get_email_sender", lambda: sender)
    assert await outbox.run_due_side_effects(now=now + datetime.timedelta(hours=12)) == 1
    assert sender.send.await_count == 1


@pytest.mark.parametrize("final_reply", [451, 554, None, "mid_body", "memory"])
async def test_notice_final_smtp_reply_controls_completion(
    client, monkeypatch, smtp_delivery, final_reply
):
    import smtplib

    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.models.user import User
    from app.services import email
    from app.services.erasure import outbox

    calls = []

    def send(smtp, command):
        smtp.command = command.encode() if isinstance(command, str) else command
        if smtp.command.endswith(b"\r\n.\r\n"):
            calls.append(smtp.command)
            if final_reply == "mid_body":
                raise smtplib.SMTPServerDisconnected("partial body")

    def reply(smtp):
        if smtp.command.endswith(b"\r\n.\r\n"):
            if final_reply is None:
                raise smtplib.SMTPServerDisconnected("reply lost after body")
            return final_reply, b"final reply"
        phase = smtp.command.lower().split(b" ", 1)[0].strip()
        return {b"data": (354, b"continue"), b"quit": (221, b"bye")}.get(phase, (250, b"ok"))

    quote = smtplib._quote_periods

    def prepare_body(msg):
        if final_reply == "memory":
            raise MemoryError()
        return quote(msg)

    monkeypatch.setattr(smtplib, "_quote_periods", prepare_body)
    monkeypatch.setattr(smtplib.SMTP, "connect", lambda *a, **kw: (220, b"ready"))
    monkeypatch.setattr(smtplib.SMTP, "send", send)
    monkeypatch.setattr(smtplib.SMTP, "getreply", reply)
    sender = email.SMTPEmailSender(
        host="smtp.example.test",
        port=587,
        username="",
        password="",
        use_tls=False,
        from_addr="sender@example.test",
    )
    monkeypatch.setattr(email, "get_email_sender", lambda: sender)
    async with _db.SessionLocal() as session:
        user = User(email="uncertain@example.test", password_hash="unused", display_name="Private")
        session.add(user)
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(
            session, req.id, "notice", {"user_id": str(user.id), "template": "member_left"}
        )
        await session.commit()
        effect_id = effect.id
    now = datetime.datetime.now(datetime.UTC)
    uncertain = final_reply in {None, "mid_body"}
    memory = final_reply == "memory"
    assert await outbox.run_due_side_effects(now=now) == 0
    assert len(calls) == (0 if memory else 1)
    async with _db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.completed_at is None
        assert row.attempts == (outbox.STUCK_AFTER_ATTEMPTS if uncertain else 1)
        if uncertain:
            assert row.last_error == "Email delivery unconfirmed"
    final_reply = 250
    assert await outbox.run_due_side_effects(now=now + datetime.timedelta(hours=2)) == int(
        not uncertain
    )
    assert len(calls) == (1 if uncertain or memory else 2)


@pytest.mark.asyncio
async def test_blob_delete_retries_then_succeeds(client, tmp_path, monkeypatch, caplog):
    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.services.blobstore import FsBlobStore
    from app.services.erasure import outbox

    store = FsBlobStore(str(tmp_path))
    await store.put("doc/abc", b"ciphertext")
    calls = {"n": 0}
    real_delete = store.delete

    async def flaky(ref):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk hiccup: private@example.com /private/path")
        await real_delete(ref)

    monkeypatch.setattr(store, "delete", flaky)
    monkeypatch.setattr(outbox, "blob_store_for", lambda backend: store)

    async with _db.SessionLocal() as session:
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(
            session, req.id, "blob_delete", {"backend": "fs", "ref": "doc/abc"}
        )
        await session.commit()
        effect_id = effect.id

    now = datetime.datetime.now(datetime.UTC)
    assert await outbox.run_due_side_effects(now=now) == 0
    async with _db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.attempts == 1 and row.completed_at is None
        assert row.last_error == "OSError: side effect failed"
        assert row.next_attempt_at.replace(tzinfo=datetime.UTC) == now + datetime.timedelta(
            minutes=1
        )
    assert "disk hiccup" not in caplog.text
    assert "private@example.com" not in caplog.text
    assert "/private/path" not in caplog.text
    assert "doc/abc" not in caplog.text
    assert await outbox.run_due_side_effects(now=now + datetime.timedelta(seconds=59)) == 0
    assert (tmp_path / "doc" / "abc").exists()
    later = now + datetime.timedelta(minutes=2)
    assert await outbox.run_due_side_effects(now=later) == 1
    assert not list(tmp_path.rglob("*.bin")) and not (tmp_path / "doc" / "abc").exists()
    async with _db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.completed_at.replace(tzinfo=datetime.UTC) == later
        assert row.last_error is None
    assert await outbox.run_due_side_effects(now=later) == 0
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_side_effect_goes_stuck_after_12_attempts(client, monkeypatch):
    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.services.erasure import outbox

    class Broken:
        async def delete(self, ref):
            raise RuntimeError("nope")

    monkeypatch.setattr(outbox, "blob_store_for", lambda backend: Broken())
    async with _db.SessionLocal() as session:
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(
            session, req.id, "blob_delete", {"backend": "fs", "ref": "x"}
        )
        await session.commit()
        effect_id = effect.id
    t = datetime.datetime.now(datetime.UTC)
    for _ in range(outbox.STUCK_AFTER_ATTEMPTS + 3):
        await outbox.run_due_side_effects(now=t)
        t += datetime.timedelta(hours=2)
    async with _db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.attempts == 12
        assert row.completed_at is None
        assert row.last_error == "RuntimeError: side effect failed"


@pytest.mark.asyncio
async def test_a_kind_with_no_handler_stays_pending_and_alerts(client, monkeypatch, caplog):
    """A side effect queued while the extension that runs it is not loaded is never completed
    or dropped: it stays pending, logs an error and goes stuck for the operator console
    (GET /admin/erasure-requests)."""
    import logging

    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.services.erasure import outbox

    monkeypatch.setattr(outbox, "erasure_side_effect_handler", lambda kind: object())
    async with _db.SessionLocal() as session:
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(
            session, req.id, "remote_cancel", {"subscription_id": "sub_orphaned"}
        )
        await session.commit()
        effect_id = effect.id
    # The extension that queued it is no longer loaded.
    monkeypatch.setattr(outbox, "erasure_side_effect_handler", lambda kind: None)
    t = datetime.datetime.now(datetime.UTC)
    with caplog.at_level(logging.ERROR, logger=outbox.logger.name):
        for _ in range(outbox.STUCK_AFTER_ATTEMPTS + 3):
            assert await outbox.run_due_side_effects(now=t) == 0
            t += datetime.timedelta(hours=2)
    assert "no handler is loaded for the erasure side effect kind remote_cancel" in caplog.text
    assert "sub_orphaned" not in caplog.text
    async with _db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.completed_at is None
        assert row.attempts == outbox.STUCK_AFTER_ATTEMPTS
        assert row.payload == {"subscription_id": "sub_orphaned"}


@pytest.mark.asyncio
async def test_notice_reads_email_at_send_time_and_drops_if_user_gone(
    client, monkeypatch, smtp_delivery
):
    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.services.erasure import outbox

    sent = []

    class Sender:
        async def send(self, *, to, subject, text):
            sent.append(to)

    monkeypatch.setattr("app.services.email.get_email_sender", lambda: Sender())
    async with _db.SessionLocal() as session:
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(
            session, req.id, "notice", {"user_id": str(uuid.uuid4()), "template": "family_erased"}
        )
        await session.commit()
        effect_id = effect.id
    assert await outbox.run_due_side_effects() == 1
    assert sent == []
    async with _db.SessionLocal() as session:
        assert (await session.get(ErasureSideEffect, effect_id)).completed_at is not None


@pytest.mark.asyncio
async def test_notice_uses_current_email_and_fixed_non_phi_copy(client, monkeypatch, smtp_delivery):
    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.models.user import User
    from app.services.erasure import outbox

    sent = []

    class Sender:
        async def send(self, *, to, subject, text):
            sent.append((to, subject, text))

    monkeypatch.setattr("app.services.email.get_email_sender", lambda: Sender())
    async with _db.SessionLocal() as session:
        user = User(email="old@example.com", password_hash="unused", display_name="Private Name")
        session.add(user)
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(
            session, req.id, "notice", {"user_id": str(user.id), "template": "member_left"}
        )
        await session.commit()
        user_id, effect_id = user.id, effect.id
    async with _db.SessionLocal() as session:
        user = await session.get(User, user_id)
        user.email = "current@example.com"
        await session.commit()

    assert await outbox.run_due_side_effects() == 1
    assert sent == [
        (
            "current@example.com",
            "Someone left your family on DossierMD",
            "A member left your family on DossierMD. Their choice determines what stays.",
        )
    ]
    async with _db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.payload == {"user_id": str(user_id), "template": "member_left"}
        assert row.completed_at is not None


@pytest.mark.asyncio
async def test_enqueue_shares_the_callers_transaction_and_rejects_unknown_kind(client):
    from sqlalchemy import func, select

    import app.db as _db
    from app.models.erasure import ErasureRequest, ErasureSideEffect
    from app.services.erasure import outbox

    async with _db.SessionLocal() as session:
        req = await _request(session)
        with pytest.raises(ValueError, match="unknown side effect"):
            await outbox.enqueue_side_effect(session, req.id, "unknown", {})
        effect = await outbox.enqueue_side_effect(session, req.id, "ledger_mirror", {})
        assert effect.id is not None and effect.attempts == 0
        await session.rollback()
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(ErasureRequest)) == 0
        assert await session.scalar(select(func.count()).select_from(ErasureSideEffect)) == 0


@pytest.mark.asyncio
async def test_due_effects_are_ordered_limited_and_skip_finished_or_future_rows(
    client, tmp_path, monkeypatch
):
    import app.db as _db
    from app.services.blobstore import FsBlobStore
    from app.services.erasure import outbox

    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(outbox, "blob_store_for", lambda backend: store)
    now = datetime.datetime.now(datetime.UTC)
    async with _db.SessionLocal() as session:
        req = await _request(session)
        for ref, minutes, completed in [
            ("first", -2, False),
            ("second", -1, False),
            ("future", 1, False),
            ("done", -3, True),
        ]:
            await store.put(ref, b"ciphertext")
            effect = await outbox.enqueue_side_effect(
                session, req.id, "blob_delete", {"backend": "fs", "ref": ref}
            )
            effect.next_attempt_at = now + datetime.timedelta(minutes=minutes)
            if completed:
                effect.completed_at = now
        await session.commit()
    assert await outbox.run_due_side_effects(now=now, limit=0) == 0
    assert await outbox.run_due_side_effects(now=now, limit=1) == 1
    assert not (tmp_path / "first").exists()
    assert (tmp_path / "second").exists()
    assert await outbox.run_due_side_effects(now=now) == 1
    assert not (tmp_path / "second").exists()
    assert (tmp_path / "future").exists() and (tmp_path / "done").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed_state", ["rescheduled", "stuck"])
async def test_claim_rechecks_due_and_stuck_state_after_selection(
    client, tmp_path, monkeypatch, changed_state
):
    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.services.blobstore import FsBlobStore
    from app.services.erasure import outbox

    store = FsBlobStore(str(tmp_path))
    await store.put("pending", b"ciphertext")
    monkeypatch.setattr(outbox, "blob_store_for", lambda backend: store)
    sessionmaker = _db.SessionLocal
    async with sessionmaker() as session:
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(
            session, req.id, "blob_delete", {"backend": "fs", "ref": "pending"}
        )
        await session.commit()
        effect_id = effect.id
    now = datetime.datetime.now(datetime.UTC)
    opened = 0

    @asynccontextmanager
    async def interleaved_session():
        nonlocal opened
        opened += 1
        if opened == 2:
            # Another worker changes the selected row before this worker claims it.
            async with sessionmaker() as writer:
                row = await writer.get(ErasureSideEffect, effect_id)
                if changed_state == "rescheduled":
                    row.next_attempt_at = now + datetime.timedelta(minutes=1)
                else:
                    row.attempts = 12
                await writer.commit()
        async with sessionmaker() as session:
            yield session

    monkeypatch.setattr(_db, "SessionLocal", interleaved_session)
    assert await outbox.run_due_side_effects(now=now) == 0
    assert (tmp_path / "pending").exists()
    async with sessionmaker() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.completed_at is None
        assert row.attempts == (12 if changed_state == "stuck" else 0)


@pytest.mark.asyncio
async def test_ledger_mirror_is_imported_lazily_and_retried(client, monkeypatch):
    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.services.erasure import outbox

    entries = []
    calls = 0

    def ledger_entry(req):
        return {"request_id": str(req.id), "scope": req.scope}

    async def write_mirror(entry, *, session=None):
        assert session is not None  # the index append rides the outbox transaction
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("private ledger path")
        entries.append(entry)

    ledger = ModuleType("app.services.erasure.ledger")
    ledger.ledger_entry = ledger_entry
    ledger.write_mirror = write_mirror
    monkeypatch.setitem(sys.modules, "app.services.erasure.ledger", ledger)
    async with _db.SessionLocal() as session:
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(session, req.id, "ledger_mirror", {})
        await session.commit()
        request_id, effect_id = req.id, effect.id
    now = datetime.datetime.now(datetime.UTC)
    assert await outbox.run_due_side_effects(now=now) == 0
    async with _db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.attempts == 1 and row.last_error == "OSError: side effect failed"
    assert await outbox.run_due_side_effects(now=now + datetime.timedelta(minutes=2)) == 1
    assert entries == [{"request_id": str(request_id), "scope": "family"}]


@pytest.mark.asyncio
async def test_blob_delete_uses_recorded_fs_backend_when_current_backend_is_db(
    client, tmp_path, monkeypatch
):
    import app.db as _db
    from app.config import get_settings
    from app.models.erasure import ErasureSideEffect
    from app.services.blobstore import FsBlobStore
    from app.services.erasure import outbox

    settings = get_settings()
    monkeypatch.setattr(settings, "blob_backend", "db")
    monkeypatch.setattr(settings, "blob_fs_root", str(tmp_path))
    await FsBlobStore(str(tmp_path)).put("erased.bin", b"ciphertext")
    async with _db.SessionLocal() as session:
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(
            session, req.id, "blob_delete", {"backend": "fs", "ref": "erased.bin"}
        )
        await session.commit()
        effect_id = effect.id
    assert await outbox.run_due_side_effects() == 1
    assert not (tmp_path / "erased.bin").exists()
    async with _db.SessionLocal() as session:
        assert (await session.get(ErasureSideEffect, effect_id)).completed_at is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["unknown", "fs", "s3"])
async def test_blob_delete_retries_when_recorded_backend_is_unavailable(
    client, monkeypatch, backend
):
    import app.db as _db
    from app.config import get_settings
    from app.models.erasure import ErasureSideEffect
    from app.services.erasure import outbox

    settings = get_settings()
    monkeypatch.setattr(settings, "blob_backend", "db")
    monkeypatch.setattr(settings, "blob_fs_root", None)
    monkeypatch.setattr(settings, "blob_s3_bucket", None)
    async with _db.SessionLocal() as session:
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(
            session, req.id, "blob_delete", {"backend": backend, "ref": "erased.bin"}
        )
        await session.commit()
        effect_id = effect.id
    now = datetime.datetime.now(datetime.UTC)
    for _ in range(15):
        assert await outbox.run_due_side_effects(now=now) == 0
        now += datetime.timedelta(hours=2)
    async with _db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.completed_at is None and row.attempts == 12
        assert row.last_error == "RuntimeError: side effect failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("backend,host", [("console", "mail.example.com"), ("smtp", "")])
async def test_notice_without_smtp_never_prints_or_logs_email(
    client, monkeypatch, capsys, caplog, backend, host
):
    import app.db as _db
    from app.config import get_settings
    from app.models.erasure import ErasureSideEffect
    from app.models.user import User
    from app.services.email import ConsoleEmailSender
    from app.services.erasure import outbox

    settings = get_settings()
    monkeypatch.setattr(settings, "email_backend", backend)
    monkeypatch.setattr(settings, "smtp_host", host)
    monkeypatch.setattr("app.services.email.get_email_sender", lambda: ConsoleEmailSender())
    address = "erased@example.com"
    async with _db.SessionLocal() as session:
        user = User(email=address, password_hash="unused", display_name="Private Name")
        session.add(user)
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(
            session, req.id, "notice", {"user_id": str(user.id), "template": "family_erased"}
        )
        await session.commit()
        effect_id = effect.id
    assert await outbox.run_due_side_effects() == 1
    captured = capsys.readouterr()
    assert address not in captured.out + captured.err
    assert address not in caplog.text
    async with _db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect, effect_id)
        assert row.completed_at is not None and row.attempts == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("inject_now", [False, True])
async def test_side_effect_elapsed_attempt_uses_finish_time(client, monkeypatch, fails, inject_now):
    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.services.erasure import outbox

    start = datetime.datetime(2026, 10, 4, 12, tzinfo=datetime.UTC)
    clock = SimpleNamespace(now=start)
    monkeypatch.setattr(
        outbox,
        "datetime",
        SimpleNamespace(
            datetime=SimpleNamespace(now=lambda tz: clock.now),
            UTC=datetime.UTC,
            timedelta=datetime.timedelta,
        ),
    )
    async with _db.SessionLocal() as session:
        req = await _request(session)
        effect = await outbox.enqueue_side_effect(session, req.id, "ledger_mirror", {})
        await session.commit()
        effect_id = effect.id

    calls = []

    async def elapsed_attempt(session, effect):
        calls.append(effect.id)
        clock.now += datetime.timedelta(minutes=3)
        if fails:
            raise OSError("side effect failed")

    monkeypatch.setattr(outbox, "_run_one", elapsed_attempt)
    assert await outbox.run_due_side_effects(now=start if inject_now else None) == (not fails)
    finish = start if inject_now else clock.now
    async with _db.SessionLocal() as session:
        effect = await session.get(ErasureSideEffect, effect_id)
        if fails:
            retry_at = effect.next_attempt_at.replace(tzinfo=datetime.UTC)
            assert retry_at == finish + datetime.timedelta(minutes=1)
            assert retry_at > finish
            assert effect.attempts == 1
        else:
            assert effect.completed_at.replace(tzinfo=datetime.UTC) == finish
    assert await outbox.run_due_side_effects(now=start if inject_now else None) == 0
    assert calls == [effect_id]
