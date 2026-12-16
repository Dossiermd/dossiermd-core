# tests/test_inbound_receive.py
"""Email in: the receiving core (every entry point calls receive_message)."""

from __future__ import annotations

import asyncio
import datetime
import io
import threading
import uuid

import pytest
from sqlalchemy import func, select

import app.db as _db
from app import cli
from app.config import get_settings
from app.models.ai_job import AiJob
from app.models.audit import AuditAction, AuditLog
from app.models.feature_flag import FeatureFlag
from app.models.inbound_mail import InboundMessage, InboundStatus, InboundVia
from app.models.user import User
from app.services.blobstore import FsBlobStore
from app.services.inbound_mail import receive, storage
from app.services.inbound_mail.constants import KIND_INBOUND_MAIL
from app.services.inbound_mail.receive import receive_message
from tests.inbound_mail_fixtures import gmail_inline_forward, plain_trusted_forward
from tests.test_inbound_foundation import (
    FakeRedis,
    auth_header,
    consent_body,
    enable_email_in,
    register,
)

SENDER = "maya@example.com"


async def _address(client, monkeypatch, email: str) -> tuple[dict[str, str], str]:

    class QuietSender:
        async def send(self, **kwargs):
            return None

    # Receipt tests don't exercise outbound mail. Keep the configured console
    # sender from printing confirmation capabilities even in failing test output.
    monkeypatch.setattr("app.services.email.get_email_sender", QuietSender)
    ctx = await register(client, email)
    await enable_email_in(monkeypatch)
    resp = await client.post(
        "/me/inbound-address",
        json=await consent_body(client, ctx["token"]),
        headers=auth_header(ctx["token"]),
    )
    assert resp.status_code == 200, resp.text
    return ctx, resp.json()["address"]


async def _receive(raw: bytes, recipients: list[str], redis=None):
    async with _db.SessionLocal() as session:
        return await receive_message(session, redis, raw, recipients, InboundVia.cli)


async def _messages(family_id: str) -> list[InboundMessage]:
    async with _db.SessionLocal() as session:
        return list(
            (
                await session.execute(
                    select(InboundMessage).where(InboundMessage.family_id == uuid.UUID(family_id))
                )
            ).scalars()
        )


@pytest.mark.asyncio
async def test_receive_stores_encrypted_raw_and_queues_a_job(client, monkeypatch) -> None:
    ctx, address = await _address(client, monkeypatch, "store@example.com")
    raw = gmail_inline_forward(sender=SENDER, to=address)
    result = await _receive(raw, [address])
    assert result == receive.ReceiveResult(accepted=1)
    [msg] = await _messages(ctx["unit_id"])
    assert msg.status is InboundStatus.received and msg.via is InboundVia.cli
    assert msg.owner_user_id == uuid.UUID(ctx["user_id"])
    assert (msg.expires_at - msg.received_at).days == 30
    async with _db.SessionLocal() as session:
        stored = await storage.load_raw_ciphertext(session, msg)
        assert stored and raw not in stored  # encrypted at rest
        assert await storage.decrypt_raw(session, msg, reason="test") == raw
        job = (
            await session.execute(select(AiJob).where(AiJob.kind == KIND_INBOUND_MAIL))
        ).scalar_one()
        assert job.payload == {"message_id": str(msg.id)}
        audit = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.inbound_received)
            )
        ).scalar_one()
        assert audit.resource == str(msg.id) and audit.reason == "Action recorded."


@pytest.mark.asyncio
async def test_unknown_or_foreign_addresses_are_dropped(client, monkeypatch) -> None:
    ctx, address = await _address(client, monkeypatch, "drop@example.com")
    raw = plain_trusted_forward(sender=SENDER)
    assert (await _receive(raw, ["maya-abcdefghjkmn@in.test"])).dropped == 1
    assert (await _receive(raw, [address.replace("in.test", "elsewhere.test")])).dropped == 1
    assert (await _receive(raw, [])).dropped == 1
    assert await _messages(ctx["unit_id"]) == []


@pytest.mark.asyncio
async def test_oversized_email_is_dropped(client, monkeypatch) -> None:
    ctx, address = await _address(client, monkeypatch, "big@example.com")
    monkeypatch.setattr(get_settings(), "inbound_max_mb", 0)
    assert (await _receive(plain_trusted_forward(sender=SENDER), [address])).dropped == 1
    assert await _messages(ctx["unit_id"]) == []


@pytest.mark.asyncio
async def test_same_message_twice_is_one_item(client, monkeypatch) -> None:
    """A Postmark retry / IMAP re-read must not make a second item."""
    ctx, address = await _address(client, monkeypatch, "twice@example.com")
    raw = plain_trusted_forward(sender=SENDER)
    assert (await _receive(raw, [address])).accepted == 1
    assert (await _receive(raw, [address])) == receive.ReceiveResult(duplicates=1)
    assert len(await _messages(ctx["unit_id"])) == 1


@pytest.mark.asyncio
async def test_message_without_message_id_dedups_on_bytes(client, monkeypatch) -> None:
    ctx, address = await _address(client, monkeypatch, "noid@example.com")
    raw = b"From: a@example.org\r\nSubject: hi\r\n\r\nbody\r\n"
    assert receive.message_id_of(raw) is None
    assert (await _receive(raw, [address])).accepted == 1
    assert (await _receive(raw, [address])).duplicates == 1
    assert (await _receive(raw + b"more\r\n", [address])).accepted == 1


@pytest.mark.asyncio
async def test_two_of_our_addresses_get_one_copy_each(client, monkeypatch) -> None:
    a, addr_a = await _address(client, monkeypatch, "first@example.com")
    b, addr_b = await _address(client, monkeypatch, "second@example.com")
    raw = plain_trusted_forward(sender=SENDER)
    assert (await _receive(raw, [addr_a, addr_b, addr_a])).accepted == 2
    assert len(await _messages(a["unit_id"])) == 1
    assert len(await _messages(b["unit_id"])) == 1


@pytest.mark.asyncio
async def test_pending_cap_drops(client, monkeypatch) -> None:
    ctx, address = await _address(client, monkeypatch, "cap@example.com")
    monkeypatch.setattr(receive, "PENDING_CAP_PER_FAMILY", 1)
    assert (await _receive(plain_trusted_forward(sender=SENDER), [address])).accepted == 1
    assert (await _receive(plain_trusted_forward(sender=SENDER), [address])).dropped == 1


@pytest.mark.asyncio
async def test_one_address_cannot_fill_the_family_cap_for_other_logins(
    client, monkeypatch, mail
) -> None:
    """Someone who learns one login's forwarding address can fill only that
    address's share of the family's open items; another login still receives mail."""
    from tests.inbound_mail_helpers import add_co_member

    ctx, address = await _address(client, monkeypatch, "share@example.com")
    co_token = await add_co_member(
        client, ctx["token"], ctx["unit_id"], "share-co@example.com", "member", mail=mail
    )
    resp = await client.post(
        "/me/inbound-address",
        json=await consent_body(client, co_token),
        headers=auth_header(co_token),
    )
    assert resp.status_code == 200, resp.text
    co_address = resp.json()["address"]
    monkeypatch.setattr(receive, "PENDING_CAP_PER_FAMILY", 3)
    monkeypatch.setattr(receive, "PENDING_CAP_PER_ADDRESS", 2)
    for n in range(3):
        raw = f"Message-ID: <flood-{n}@spam.example>\r\n\r\njunk\r\n".encode()
        expected = receive.ReceiveResult(accepted=1) if n < 2 else receive.ReceiveResult(dropped=1)
        assert await _receive(raw, [address]) == expected
    assert await _receive(plain_trusted_forward(sender=SENDER), [co_address]) == (
        receive.ReceiveResult(accepted=1)
    )
    # The family cap stays the backstop.
    raw = b"Message-ID: <late@in.test>\r\n\r\nlate\r\n"
    assert await _receive(raw, [co_address]) == receive.ReceiveResult(dropped=1)


@pytest.mark.asyncio
async def test_rate_limit_drops_and_the_queue_is_woken(client, monkeypatch) -> None:
    ctx, address = await _address(client, monkeypatch, "rate@example.com")
    monkeypatch.setattr(receive, "MESSAGES_PER_ADDRESS_PER_DAY", 1)
    redis = FakeRedis()
    assert (await _receive(plain_trusted_forward(sender=SENDER), [address], redis)).accepted == 1
    assert redis.jobs == ["ai_queue_wake"]
    assert (await _receive(plain_trusted_forward(sender=SENDER), [address], redis)).dropped == 1
    assert redis.jobs == ["ai_queue_wake"]  # nothing stored → no wake


@pytest.mark.asyncio
async def test_owner_with_email_in_disabled_is_dropped(client, monkeypatch) -> None:
    ctx, address = await _address(client, monkeypatch, "flagoff@example.com")
    async with _db.SessionLocal() as session:
        row = (
            await session.execute(select(FeatureFlag).where(FeatureFlag.key == "email_in"))
        ).scalar_one()
        row.default_enabled = False
        await session.commit()
    assert (await _receive(plain_trusted_forward(sender=SENDER), [address])).dropped == 1
    assert await _messages(ctx["unit_id"]) == []


@pytest.mark.asyncio
async def test_disabled_address_is_dropped(client, monkeypatch) -> None:
    ctx, address = await _address(client, monkeypatch, "disabled@example.com")
    await client.post(
        "/me/inbound-address", json={"action": "disable"}, headers=auth_header(ctx["token"])
    )
    assert (await _receive(plain_trusted_forward(sender=SENDER), [address])).dropped == 1


@pytest.mark.asyncio
async def test_fs_backend_keeps_the_raw_email_off_the_row(client, monkeypatch, tmp_path) -> None:
    ctx, address = await _address(client, monkeypatch, "fs@example.com")
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    raw = plain_trusted_forward(sender=SENDER)
    assert (await _receive(raw, [address])).accepted == 1
    [msg] = await _messages(ctx["unit_id"])
    assert msg.raw_storage_backend == "fs" and msg.raw_storage_ref
    async with _db.SessionLocal() as session:
        column = (
            await session.execute(
                select(InboundMessage.raw_ciphertext).where(InboundMessage.id == msg.id)
            )
        ).scalar_one()
        assert column is None
        assert await storage.decrypt_raw(session, msg, reason="test") == raw
    assert any(tmp_path.rglob("*.bin"))
    ref = msg.raw_storage_ref
    async with _db.SessionLocal() as session:
        msg = await session.get(InboundMessage, msg.id)
        await storage.delete_raw(msg)
        assert any(tmp_path.rglob("*.bin"))  # physical deletion cannot roll back
        await session.commit()
    await storage.delete_blob_ref(ref)
    assert not any(tmp_path.rglob("*.bin"))
    assert msg.raw_storage_ref is None
    async with _db.SessionLocal() as session:
        with pytest.raises(LookupError):
            await storage.decrypt_raw(session, msg, reason="test")


@pytest.mark.asyncio
async def test_cli_ingest_mail_feeds_the_core(client, monkeypatch, tmp_path, capsys) -> None:
    ctx, address = await _address(client, monkeypatch, "cli@example.com")
    path = tmp_path / "message.eml"
    path.write_bytes(plain_trusted_forward(sender=SENDER))
    args = cli.build_parser().parse_args(["ingest-mail", "--to", address, "--in", str(path)])
    await cli._ingest_mail(args)
    assert "accepted=1 duplicates=0 dropped=0" in capsys.readouterr().out
    assert len(await _messages(ctx["unit_id"])) == 1


@pytest.mark.asyncio
async def test_inactive_owner_is_dropped(client, monkeypatch) -> None:
    ctx, address = await _address(client, monkeypatch, "inactive@example.com")
    async with _db.SessionLocal() as session:
        owner = await session.get(User, uuid.UUID(ctx["user_id"]))
        owner.is_active = False
        await session.commit()
    assert await _receive(plain_trusted_forward(sender=SENDER), [address]) == receive.ReceiveResult(
        dropped=1
    )
    assert await _messages(ctx["unit_id"]) == []


@pytest.mark.asyncio
async def test_empty_email_is_dropped(client, monkeypatch) -> None:
    ctx, address = await _address(client, monkeypatch, "empty@example.com")
    assert await _receive(b"", [address]) == receive.ReceiveResult(dropped=1)
    assert await _messages(ctx["unit_id"]) == []


@pytest.mark.asyncio
async def test_terminal_tombstones_dedup_a_byte_identical_redelivery(client, monkeypatch) -> None:
    ctx, address = await _address(client, monkeypatch, "tombstone@example.com")
    raw = b"Message-ID: <stable@in.test>\r\n\r\nfirst body\r\n"
    assert (await _receive(raw, [address])).accepted == 1
    [msg] = await _messages(ctx["unit_id"])
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        row.status = InboundStatus.discarded
        await storage.delete_raw(row)
        await session.commit()
    monkeypatch.setattr(receive, "PENDING_CAP_PER_FAMILY", 0)
    assert await _receive(raw, [address]) == receive.ReceiveResult(duplicates=1)
    assert len(await _messages(ctx["unit_id"])) == 1


@pytest.mark.asyncio
async def test_a_reused_message_id_cannot_suppress_different_mail(client, monkeypatch) -> None:
    """Whoever sends a Message-ID first must not own it. A forged message with a
    predicted ID, even once discarded, never hides the real one."""
    ctx, address = await _address(client, monkeypatch, "reused-id@example.com")
    forged = b"Message-ID: <result-1001@lab.example>\r\n\r\njunk\r\n"
    real = b"Message-ID: <result-1001@lab.example>\r\n\r\nyour results\r\n"
    assert (await _receive(forged, [address])).accepted == 1
    [junk] = await _messages(ctx["unit_id"])
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, junk.id)
        row.status = InboundStatus.discarded
        await session.commit()
    assert (await _receive(real, [address])) == receive.ReceiveResult(accepted=1)
    assert (await _receive(real, [address])) == receive.ReceiveResult(duplicates=1)
    assert len(await _messages(ctx["unit_id"])) == 2


@pytest.mark.asyncio
async def test_unique_constraint_handles_a_delivery_that_loses_the_insert_race(
    client, monkeypatch, tmp_path
) -> None:
    """Enter the insert path after the winner committed, bypassing the optimistic check."""
    ctx, address = await _address(client, monkeypatch, "race@example.com")
    monkeypatch.setattr(storage, "get_blob_store", lambda: FsBlobStore(str(tmp_path)))
    raw = plain_trusted_forward(sender=SENDER)
    assert (await _receive(raw, [address])).accepted == 1
    [winner] = await _messages(ctx["unit_id"])
    async with _db.SessionLocal() as session:
        [target] = await receive._targets(session, [address])
        assert not await receive._store(
            session,
            raw,
            target,
            InboundVia.cli,
            winner.dedup_hash,
            datetime.datetime.now(datetime.UTC),
        )
        assert (await session.scalar(select(func.count()).select_from(AiJob))) == 1
    assert len(await _messages(ctx["unit_id"])) == 1
    assert len(list(tmp_path.rglob("*.bin"))) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["put", "enqueue", "audit", "commit", "cancel"])
async def test_failed_receive_transaction_removes_new_blob_and_rolls_back(
    client, monkeypatch, tmp_path, failure, caplog
) -> None:
    from app.services import ai_queue

    ctx, address = await _address(client, monkeypatch, "failure@example.com")
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    error = asyncio.CancelledError if failure == "cancel" else RuntimeError

    async def fail(*args, **kwargs):
        raise error("untrusted error detail")

    if failure == "put":
        original_put = store.put

        async def failed_put(ref, data):
            await original_put(ref, data)
            await fail()

        monkeypatch.setattr(store, "put", failed_put)
    elif failure in {"enqueue", "cancel"}:
        original_enqueue = ai_queue.enqueue_ai_job

        async def failed_enqueue(*args, **kwargs):
            await original_enqueue(*args, **kwargs)
            await fail()

        monkeypatch.setattr(ai_queue, "enqueue_ai_job", failed_enqueue)
    elif failure == "audit":
        monkeypatch.setattr(receive, "record_audit", fail)

    async with _db.SessionLocal() as session:
        if failure == "commit":
            monkeypatch.setattr(session, "commit", fail)
        with pytest.raises(error):
            await receive_message(
                session, None, plain_trusted_forward(sender=SENDER), [address], InboundVia.cli
            )
        assert (await session.scalar(select(func.count()).select_from(AiJob))) == 0
        assert (await session.scalar(select(func.count()).select_from(InboundMessage))) == 0
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == AuditAction.inbound_received)
            )
        ) == 0
    assert not any(tmp_path.rglob("*.bin"))
    assert "untrusted error detail" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["rollback", "failed_commit"])
async def test_raw_purge_rollback_keeps_the_committed_blob_readable(
    client, monkeypatch, tmp_path, finish
) -> None:
    ctx, address = await _address(client, monkeypatch, "rollback@example.com")
    monkeypatch.setattr(storage, "get_blob_store", lambda: FsBlobStore(str(tmp_path)))
    raw = plain_trusted_forward(sender=SENDER)
    assert (await _receive(raw, [address])).accepted == 1
    [msg] = await _messages(ctx["unit_id"])
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        await storage.delete_raw(row)
        await session.flush()
        if finish == "failed_commit":

            async def failed_commit():
                raise RuntimeError("commit failed")

            monkeypatch.setattr(session, "commit", failed_commit)
            with pytest.raises(RuntimeError):
                await session.commit()
        await session.rollback()
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        assert await storage.decrypt_raw(session, row, reason="test rollback") == raw
    assert len(list(tmp_path.rglob("*.bin"))) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["incr", "expire", "enqueue_job"])
async def test_stalled_redis_is_bounded_and_does_not_lose_the_durable_job(
    client, monkeypatch, operation
) -> None:
    from app.services import ratelimit

    ctx, address = await _address(client, monkeypatch, "stalled@example.com")
    redis = FakeRedis()

    async def stalled(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(redis, operation, stalled)
    monkeypatch.setattr(ratelimit, "_REDIS_TIMEOUT_S", 0.01)
    monkeypatch.setattr(receive, "_REDIS_TIMEOUT_S", 0.01)
    result = await asyncio.wait_for(
        _receive(plain_trusted_forward(sender=SENDER), [address], redis), timeout=1
    )
    assert result == receive.ReceiveResult(accepted=1)
    assert len(await _messages(ctx["unit_id"])) == 1
    async with _db.SessionLocal() as session:
        assert (await session.scalar(select(func.count()).select_from(AiJob))) == 1


@pytest.mark.asyncio
async def test_queue_wake_observes_all_committed_messages(client, monkeypatch) -> None:
    a, addr_a = await _address(client, monkeypatch, "wakefirst@example.com")
    b, addr_b = await _address(client, monkeypatch, "wakesecond@example.com")
    redis = FakeRedis()
    observed = []

    async def wake(name):
        assert name == "ai_queue_wake"
        observed.append((len(await _messages(a["unit_id"])), len(await _messages(b["unit_id"]))))

    monkeypatch.setattr(redis, "enqueue_job", wake)
    assert (
        await _receive(plain_trusted_forward(sender=SENDER), [addr_a, addr_b], redis)
    ).accepted == 2
    assert observed == [(1, 1)]


@pytest.mark.asyncio
async def test_db_raw_stays_readable_after_switching_to_fs(client, monkeypatch, tmp_path) -> None:
    ctx, address = await _address(client, monkeypatch, "legacy@example.com")
    raw = plain_trusted_forward(sender=SENDER)
    assert (await _receive(raw, [address])).accepted == 1
    [msg] = await _messages(ctx["unit_id"])
    monkeypatch.setattr(storage, "get_blob_store", lambda: FsBlobStore(str(tmp_path)))
    async with _db.SessionLocal() as session:
        assert await storage.decrypt_raw(session, msg, reason="test") == raw


@pytest.mark.asyncio
async def test_missing_offloaded_blob_reports_purged(client, monkeypatch, tmp_path) -> None:
    ctx, address = await _address(client, monkeypatch, "missing@example.com")
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    assert (await _receive(plain_trusted_forward(sender=SENDER), [address])).accepted == 1
    [msg] = await _messages(ctx["unit_id"])
    await store.delete(msg.raw_storage_ref)
    async with _db.SessionLocal() as session:
        assert await storage.load_raw_ciphertext(session, msg) is None
        with pytest.raises(LookupError):
            await storage.decrypt_raw(session, msg, reason="test")


@pytest.mark.asyncio
async def test_cli_stdin_feeds_the_core_without_printing_content(
    client, monkeypatch, capsys
) -> None:
    ctx, address = await _address(client, monkeypatch, "stdin@example.com")
    monkeypatch.setattr(
        cli.sys, "stdin", io.TextIOWrapper(io.BytesIO(plain_trusted_forward(sender=SENDER)))
    )
    args = cli.build_parser().parse_args(["ingest-mail", "--to", address])
    await cli._ingest_mail(args)
    out = capsys.readouterr()
    assert out.out == "accepted=1 duplicates=0 dropped=0\n"
    assert out.err == ""
    assert len(await _messages(ctx["unit_id"])) == 1


@pytest.mark.asyncio
async def test_cancellation_during_threaded_blob_put_cleans_up_after_the_write(
    client, monkeypatch, tmp_path
) -> None:
    """A cancelled to_thread await does not stop the underlying filesystem write."""
    from app.services import blobstore

    ctx, address = await _address(client, monkeypatch, "putcancel@example.com")
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    original_replace = blobstore.os.replace

    def blocked_replace(src, dst):
        started.set()
        assert release.wait(2)
        original_replace(src, dst)
        finished.set()

    monkeypatch.setattr(blobstore.os, "replace", blocked_replace)
    task = asyncio.create_task(_receive(plain_trusted_forward(sender=SENDER), [address]))
    try:
        assert await asyncio.wait_for(asyncio.to_thread(started.wait, 2), timeout=3)
        task.cancel()
        await asyncio.sleep(0.05)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await asyncio.wait_for(asyncio.to_thread(finished.wait, 2), timeout=3)
        assert not any(tmp_path.rglob("*.bin"))
        assert await _messages(ctx["unit_id"]) == []
    finally:
        release.set()


@pytest.mark.asyncio
async def test_other_integrity_failure_is_not_acknowledged_as_a_duplicate(
    client, monkeypatch, tmp_path
) -> None:
    from sqlalchemy.exc import IntegrityError

    ctx, address = await _address(client, monkeypatch, "integrity@example.com")
    monkeypatch.setattr(storage, "get_blob_store", lambda: FsBlobStore(str(tmp_path)))

    async def failed_commit():
        raise IntegrityError("commit", {}, RuntimeError("other constraint"))

    async with _db.SessionLocal() as session:
        monkeypatch.setattr(session, "commit", failed_commit)
        with pytest.raises(IntegrityError):
            await receive_message(
                session, None, plain_trusted_forward(sender=SENDER), [address], InboundVia.cli
            )
    assert not any(tmp_path.rglob("*.bin"))
    assert await _messages(ctx["unit_id"]) == []


@pytest.mark.asyncio
async def test_complete_message_ids_with_the_same_255_char_prefix_are_distinct(client, monkeypatch):
    ctx, address = await _address(client, monkeypatch, "longid@example.com")
    prefix = "a" * 260
    for suffix in ("one", "two"):
        raw = f"Message-ID: <{prefix}{suffix}@in.test>\r\n\r\nbody\r\n".encode()
        assert (await _receive(raw, [address])) == receive.ReceiveResult(accepted=1)
    assert len(await _messages(ctx["unit_id"])) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("header", [b"not-an-id", b"<bad id@in.test>", b"<\xff@in.test>"])
async def test_unusable_message_id_falls_back_to_raw_bytes(client, monkeypatch, header):
    ctx, address = await _address(client, monkeypatch, "badid@example.com")
    raw = b"Message-ID: " + header + b"\r\n\r\nbody\r\n"
    assert receive.message_id_of(raw) is None
    assert (await _receive(raw, [address])).accepted == 1
    assert (await _receive(raw, [address])).duplicates == 1
    assert (await _receive(raw + b"changed", [address])).accepted == 1
    assert len(await _messages(ctx["unit_id"])) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["file", "stdin"])
async def test_cli_caps_input_and_rejects_oversize_before_the_core(
    client, monkeypatch, capsys, source
):
    ctx, address = await _address(client, monkeypatch, "cappedcli@example.com")
    monkeypatch.setattr(get_settings(), "inbound_max_mb", 1)
    cap = 1024 * 1024
    reads, calls = [], []

    class Input(io.BytesIO):
        def read(self, size=-1):
            reads.append(size)
            return super().read(size)

    stream = Input(b"x" * (cap + 20))
    argv = ["ingest-mail", "--to", address]
    if source == "file":
        monkeypatch.setattr(cli, "open", lambda *args: stream, raising=False)
        argv += ["--in", "fake.eml"]
    else:
        monkeypatch.setattr(cli.sys, "stdin", io.TextIOWrapper(stream))
    original_receive = receive.receive_message

    async def observe(*args, **kwargs):
        calls.append(True)
        return await original_receive(*args, **kwargs)

    monkeypatch.setattr(receive, "receive_message", observe)
    await cli._ingest_mail(cli.build_parser().parse_args(argv))
    assert reads == [cap + 1]
    assert calls == []
    assert capsys.readouterr().out == "accepted=0 duplicates=0 dropped=1\n"
    assert await _messages(ctx["unit_id"]) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation", ["removed", "viewer"])
async def test_receipt_requires_current_write_membership(client, monkeypatch, tmp_path, revocation):
    from app.models.family import Membership, Role

    ctx, address = await _address(client, monkeypatch, "revoked@example.com")
    monkeypatch.setattr(storage, "get_blob_store", lambda: FsBlobStore(str(tmp_path)))
    async with _db.SessionLocal() as session:
        member = (
            await session.execute(
                select(Membership).where(
                    Membership.user_id == uuid.UUID(ctx["user_id"]),
                    Membership.family_id == uuid.UUID(ctx["unit_id"]),
                )
            )
        ).scalar_one()
        if revocation == "removed":
            await session.delete(member)
        else:
            member.role = Role.viewer
        await session.commit()
    assert (
        await _receive(plain_trusted_forward(sender=SENDER), [address])
    ) == receive.ReceiveResult(dropped=1)
    assert await _messages(ctx["unit_id"]) == []
    assert not any(tmp_path.rglob("*.bin"))
    async with _db.SessionLocal() as session:
        assert (await session.scalar(select(func.count()).select_from(AiJob))) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_real_commit_then_exception_keeps_readable_committed_blob(
    client, monkeypatch, tmp_path, error
):
    ctx, address = await _address(client, monkeypatch, "committed@example.com")
    monkeypatch.setattr(storage, "get_blob_store", lambda: FsBlobStore(str(tmp_path)))
    raw = plain_trusted_forward(sender=SENDER)
    async with _db.SessionLocal() as session:
        original_commit = session.commit

        async def committed_then_raises():
            await original_commit()
            raise error("lost commit acknowledgement")

        monkeypatch.setattr(session, "commit", committed_then_raises)
        with pytest.raises(error):
            await receive_message(session, None, raw, [address], InboundVia.cli)
    [msg] = await _messages(ctx["unit_id"])
    assert len(list(tmp_path.rglob("*.bin"))) == 1
    async with _db.SessionLocal() as session:
        assert await storage.decrypt_raw(session, msg, reason="test ambiguous commit") == raw
        assert (await session.scalar(select(func.count()).select_from(AiJob))) == 1
    assert (await _receive(raw, [address])) == receive.ReceiveResult(duplicates=1)


@pytest.mark.asyncio
async def test_unknown_commit_outcome_keeps_blob_when_fresh_read_fails(
    client, monkeypatch, tmp_path
):
    ctx, address = await _address(client, monkeypatch, "unknowncommit@example.com")
    monkeypatch.setattr(storage, "get_blob_store", lambda: FsBlobStore(str(tmp_path)))

    def unreadable_session():
        raise RuntimeError("verification unavailable")

    async with _db.SessionLocal() as session:

        async def failed_commit():
            monkeypatch.setattr(_db, "SessionLocal", unreadable_session)
            raise RuntimeError("commit failed")

        monkeypatch.setattr(session, "commit", failed_commit)
        with pytest.raises(RuntimeError):
            await receive_message(
                session, None, plain_trusted_forward(sender=SENDER), [address], InboundVia.cli
            )
    assert len(list(tmp_path.rglob("*.bin"))) == 1


@pytest.mark.asyncio
async def test_pending_count_and_receipt_commit_hold_the_rotation_lock(client, monkeypatch):
    from sqlalchemy import event

    from app.security import locks

    ctx, address = await _address(client, monkeypatch, "lockedcap@example.com")
    fid = uuid.UUID(ctx["unit_id"])
    locked, counts, commits = [], [], []
    original_lock = locks.acquire_family_crypto_lock

    async def observe_lock(session, family_id, *, blocking=False):
        assert family_id == fid and blocking
        result = await original_lock(session, family_id, blocking=blocking)
        locked.append(True)
        return result

    monkeypatch.setattr(receive, "acquire_family_crypto_lock", observe_lock, raising=False)
    monkeypatch.setattr(receive, "PENDING_CAP_PER_FAMILY", 1)
    async with _db.SessionLocal() as session:

        def observe_query(state):
            if state.is_select:
                sql = str(state.statement)
                if "count(" in sql and "FROM inbound_messages" in sql:
                    assert locked, "pending count ran without the crypto lock"
                    counts.append(True)

        def before_commit(_session):
            assert locked, "receipt commit ran without the crypto lock"
            commits.append(True)

        event.listen(session.sync_session, "do_orm_execute", observe_query)
        event.listen(session.sync_session, "before_commit", before_commit)
        event.listen(session.sync_session, "after_rollback", lambda _session: locked.clear())
        assert (
            await receive_message(
                session, None, plain_trusted_forward(sender=SENDER), [address], InboundVia.cli
            )
        ).accepted == 1
        locked.clear()
        assert (
            await receive_message(
                session, None, plain_trusted_forward(sender=SENDER), [address], InboundVia.cli
            )
        ).dropped == 1
    assert counts == [True, True] and commits == [True]


@pytest.mark.asyncio
async def test_receipt_waits_for_rotation_before_opening_the_live_dek(client, monkeypatch):
    from app.models.family_key import FamilyKey
    from app.security import locks
    from app.security.principal import Principal
    from app.security.rotation import rotate_family_dek

    ctx, address = await _address(client, monkeypatch, "rotationrace@example.com")
    fid = uuid.UUID(ctx["unit_id"])
    lock_requested, rotation_done = asyncio.Event(), asyncio.Event()
    original_lock = locks.acquire_family_crypto_lock

    async def wait_for_rotation(session, family_id, *, blocking=False):
        assert family_id == fid and blocking
        lock_requested.set()
        await rotation_done.wait()
        return await original_lock(session, family_id, blocking=blocking)

    monkeypatch.setattr(receive, "acquire_family_crypto_lock", wait_for_rotation, raising=False)
    raw = plain_trusted_forward(sender=SENDER)
    async with _db.SessionLocal() as session:
        # A live session may already cache the previous key generation.
        cached_key = (
            await session.execute(select(FamilyKey).where(FamilyKey.family_id == fid))
        ).scalar_one()
        old_version = cached_key.key_version
        task = asyncio.create_task(receive_message(session, None, raw, [address], InboundVia.cli))
        try:
            await asyncio.wait_for(lock_requested.wait(), timeout=0.5)
            async with _db.SessionLocal() as rotating:
                await rotate_family_dek(rotating, fid, Principal.worker("test rotation"))
                await rotating.commit()
            rotation_done.set()
            assert (await task).accepted == 1
        finally:
            rotation_done.set()
            if not task.done():
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
    [msg] = await _messages(ctx["unit_id"])
    async with _db.SessionLocal() as session:
        key = (
            await session.execute(select(FamilyKey).where(FamilyKey.family_id == fid))
        ).scalar_one()
        assert key.key_version == old_version + 1
        assert await storage.decrypt_raw(session, msg, reason="test live DEK") == raw


async def test_cli_consent_denial_prints_counts_only(client, monkeypatch, tmp_path, capsys):
    from unittest.mock import Mock

    from app.models.inbound_mail import InboundAddress

    ctx, address = await _address(client, monkeypatch, "revoked-cli@example.com")
    async with _db.SessionLocal() as session:
        row = await session.scalar(
            select(InboundAddress).where(
                InboundAddress.user_id == uuid.UUID(ctx["user_id"]),
                InboundAddress.enabled.is_(True),
            )
        )
        row.processor_consented_at = None
        await session.commit()
    monkeypatch.setattr(receive, "open_family_cipher", Mock(side_effect=AssertionError("crypto")))
    path = tmp_path / "message.eml"
    path.write_bytes(plain_trusted_forward())
    capsys.readouterr()
    await cli._ingest_mail(
        cli.build_parser().parse_args(["ingest-mail", "--to", address, "--in", str(path)])
    )
    assert capsys.readouterr().out == "accepted=0 duplicates=0 dropped=1\n"
    assert await _messages(ctx["unit_id"]) == []
