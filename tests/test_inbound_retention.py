# tests/test_inbound_retention.py
"""Retention: open items expire after EXPIRY_DAYS, tombstones go after
TOMBSTONE_DAYS, and closing an account disables its address + purges its open mail."""

from __future__ import annotations

import asyncio
import datetime
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import or_, select

import app.db as _db
from app.models.inbound_mail import OPEN_STATUSES, InboundAddress, InboundMessage, InboundStatus
from app.models.schedule import Notification
from app.services import ai_queue
from app.services.erasure.engine import run_due_erasures
from app.services.erasure.outbox import run_due_side_effects
from app.services.inbound_mail import process as inbound_process
from app.services.inbound_mail.retention import prune_inbound_messages
from tests.device_transport import DeviceTransport
from tests.inbound_mail_fixtures import forward_with_text_attachment, plain_trusted_forward
from tests.inbound_mail_helpers import (
    PASSWORD,
    add_co_member,
    auth,
    deliver,
    drain,
    items,
    only_item,
    patch_trust,
    payload_of,
    setup_account,
    trust,
)

SENDER = "maya@mail.example"


@pytest.fixture
def deferred_erasure(monkeypatch):
    # Keep the access cut observable; these tests drive the worker/outbox explicitly.
    monkeypatch.setattr("app.tasks.InlineDispatcher.wake_erasure", AsyncMock())


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


async def _ready(client, monkeypatch, email: str):
    ctx = await setup_account(client, monkeypatch, email)
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(forward_with_text_attachment(sender=SENDER, text="x"), ctx.address)
    await drain()
    return ctx, await only_item(ctx.user_id)


async def _set(message_id, **values) -> None:
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, message_id)
        for key, value in values.items():
            setattr(row, key, value)
        await session.commit()


async def _prune(now: datetime.datetime) -> int:
    async with _db.SessionLocal() as session:
        n = await prune_inbound_messages(session, now=now)
        await session.commit()
        return n


@pytest.mark.asyncio
async def test_open_items_past_their_expiry_are_expired_and_purged(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "ret-expire@example.com")
    await _set(msg.id, expires_at=_now() - datetime.timedelta(days=1))
    assert await _prune(_now()) == 1
    after = await only_item(ctx.user_id)
    assert after.status == InboundStatus.expired
    assert after.terminal_at is not None
    assert await payload_of(msg.id) == (None, None)


@pytest.mark.asyncio
async def test_fresh_items_are_left_alone(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "ret-fresh@example.com")
    assert await _prune(_now()) == 0
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready


@pytest.mark.asyncio
async def test_old_tombstones_are_deleted_young_ones_kept(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "ret-tomb@example.com")
    resp = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/discard", headers=auth(ctx.token)
    )
    assert resp.status_code == 204
    await _set(msg.id, terminal_at=_now() - datetime.timedelta(days=29))
    assert await _prune(_now()) == 0
    await _set(msg.id, terminal_at=_now() - datetime.timedelta(days=31))
    assert await _prune(_now()) == 1
    assert await items(ctx.user_id) == []


@pytest.mark.asyncio
async def test_closing_the_account_disables_the_address_and_purges_open_mail(
    client, monkeypatch, deferred_erasure, *, mail
):
    ctx, ready = await _ready(client, monkeypatch, "ret-close@example.com")
    co_token = await add_co_member(
        client, ctx.token, ctx.unit_id, "ret-close-co@example.com", "member", mail=mail
    )
    await deliver(plain_trusted_forward(sender="x@elsewhere.example"), ctx.address)
    await drain()
    assert {m.status for m in await items(ctx.user_id)} == {InboundStatus.ready, InboundStatus.held}
    before = {m.id: await payload_of(m.id) for m in await items(ctx.user_id)}

    resp = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=auth(ctx.token),
    )
    assert resp.status_code == 202
    assert resp.json()["families_erased"] == 0
    assert (await client.get("/me", headers=auth(ctx.token))).status_code == 401
    assert (await client.get("/me", headers=auth(co_token))).status_code == 200

    async with _db.SessionLocal() as session:
        addresses = (
            (
                await session.execute(
                    select(InboundAddress).where(InboundAddress.user_id == ctx.user_id)
                )
            )
            .scalars()
            .all()
        )
    assert addresses and all(a.enabled is False for a in addresses)
    rows = await items(ctx.user_id)
    assert {m.status for m in rows} == {InboundStatus.discarded}
    for row in rows:
        assert await payload_of(row.id) == (None, None)
    assert (
        await client.get(f"/families/{ctx.unit_id}/inbox/{ready.id}", headers=auth(ctx.token))
    ).status_code == 401
    assert (await deliver(plain_trusted_forward(sender=SENDER), ctx.address)).accepted == 0
    assert {m.id for m in await items(ctx.user_id)} == set(before)
    assert await run_due_erasures() == 1
    assert await items(ctx.user_id) == []
    async with _db.SessionLocal() as session:
        assert await session.get(InboundAddress, ready.address_id) is None
    assert await _notifications(ready.id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("offloaded", [False, True])
async def test_rotating_the_family_key_keeps_inbox_items_readable(
    client, monkeypatch, tmp_path, offloaded
):
    """Changing the family's keys re-encrypts an Inbox item's raw email (DB column OR blob store) and
    its summary under the new key, so the item still opens and files afterwards."""
    import uuid as _uuid

    from app.security.principal import Principal
    from app.security.rotation import purge_rotation_blobs
    from app.services.blobstore import FsBlobStore
    from app.services.inbound_mail.process import load_summary
    from app.services.inbound_mail.storage import decrypt_raw
    from tests.key_change_helpers import change_family_keys

    if offloaded:
        store = FsBlobStore(str(tmp_path))
        monkeypatch.setattr("app.services.inbound_mail.storage.get_blob_store", lambda: store)
        monkeypatch.setattr(
            "app.services.inbound_mail.storage.blob_store_for", lambda backend: store
        )
        monkeypatch.setattr("app.security.rotation.blob_store_for", lambda backend: store)
    ctx, msg = await _ready(client, monkeypatch, f"ret-rotate-{offloaded}@example.com")
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        raw_before = await decrypt_raw(session, row, reason="test read")
        summary_before = await load_summary(session, row)
        ref_before = row.raw_storage_ref
    assert (ref_before is not None) is offloaded

    async with _db.SessionLocal() as session:
        await change_family_keys(session, _uuid.UUID(ctx.unit_id), Principal.worker("test"))
        await session.commit()
        await purge_rotation_blobs(session)

    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        assert await decrypt_raw(session, row, reason="test read") == raw_before
        assert await load_summary(session, row) == summary_before
        if offloaded:
            assert row.raw_storage_ref != ref_before  # re-encrypted to a fresh blob ref


def test_the_prune_job_is_registered_daily_at_a_free_slot():
    from app.worker.main import WorkerSettings, prune_inbound_messages_job

    name = prune_inbound_messages_job.__name__
    assert any(
        getattr(f, "__name__", getattr(f, "name", "")) == name for f in WorkerSettings.functions
    )
    [job] = [j for j in WorkerSettings.cron_jobs if getattr(j.coroutine, "__name__", "") == name]
    assert (job.hour, job.minute) == (4, 25)
    clash = [j for j in WorkerSettings.cron_jobs if j.hour == 4 and j.minute == 25]
    assert len(clash) == 1


async def _notifications(message_id):
    async with _db.SessionLocal() as session:
        return list(
            (
                await session.execute(
                    select(Notification).where(Notification.source_record_id == message_id)
                )
            ).scalars()
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["received", "processing", "ready", "held", "failed"])
async def test_every_open_status_expires_and_loses_its_notification(client, monkeypatch, status):
    ctx, msg = await _ready(client, monkeypatch, "ret-status@example.com")
    now = _now()
    await _set(msg.id, status=InboundStatus(status), expires_at=now - datetime.timedelta(seconds=1))
    assert await _prune(now) == 1
    assert (await only_item(ctx.user_id)).status == InboundStatus.expired
    assert await payload_of(msg.id) == (None, None)
    assert await _notifications(msg.id) == []
    assert await _prune(now) == 0


@pytest.mark.asyncio
async def test_expiry_and_tombstone_cutoffs_are_strict(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "ret-boundary@example.com")
    now = _now()
    await _set(msg.id, expires_at=now)
    assert await _prune(now) == 0
    assert await _prune(now + datetime.timedelta(microseconds=1)) == 1
    await _set(msg.id, terminal_at=now - datetime.timedelta(days=30))
    assert await _prune(now) == 0
    assert await _prune(now + datetime.timedelta(microseconds=1)) == 1
    assert await items(ctx.user_id) == []


@pytest.mark.asyncio
async def test_prune_processes_more_than_one_batch(client, monkeypatch):
    ctx, msg = await _ready(client, monkeypatch, "ret-batch@example.com")
    now = _now()
    async with _db.SessionLocal() as session:
        session.add_all(
            InboundMessage(
                family_id=msg.family_id,
                address_id=msg.address_id,
                owner_user_id=ctx.user_id,
                received_at=now - datetime.timedelta(days=31),
                expires_at=now - datetime.timedelta(days=1),
                via=msg.via,
                dedup_hash=f"{i:064x}",
                status=InboundStatus.received,
                raw_ciphertext=b"fake ciphertext",
            )
            for i in range(501)
        )
        await session.commit()
    assert await _prune(now) == 501
    rows = await items(ctx.user_id)
    assert len(rows) == 502
    assert sum(m.status == InboundStatus.expired for m in rows) == 501
    assert await _notifications(msg.id)  # fresh item still owns its bell row


@pytest.mark.asyncio
async def test_prune_skips_a_busy_family_then_retries(client, monkeypatch):
    from app.services.inbound_mail import retention

    ctx, msg = await _ready(client, monkeypatch, "ret-busy@example.com")
    now = _now()
    await _set(msg.id, expires_at=now - datetime.timedelta(seconds=1))
    original = retention.acquire_family_crypto_lock

    async def busy(session, family_id, *, blocking=False):
        assert family_id == uuid.UUID(ctx.unit_id)
        assert not blocking
        return False

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", busy)
    assert await _prune(now) == 0
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    assert (await payload_of(msg.id))[1] is not None
    monkeypatch.setattr(retention, "acquire_family_crypto_lock", original)
    assert await _prune(now) == 1


@pytest.mark.asyncio
async def test_prune_rechecks_candidates_after_acquiring_family_lock(client, monkeypatch):
    from app.services.inbound_mail import retention

    ctx, msg = await _ready(client, monkeypatch, "ret-refresh@example.com")
    now = _now()
    await _set(msg.id, expires_at=now - datetime.timedelta(seconds=1))
    original = retention.acquire_family_crypto_lock

    async def finished_before_lock(session, family_id, *, blocking=False):
        # Emulate a filing transaction finishing before prune gets the lock.
        row = await session.get(InboundMessage, msg.id)
        row.status = InboundStatus.filed
        row.terminal_at = now
        await session.flush()
        return await original(session, family_id, blocking=blocking)

    monkeypatch.setattr(retention, "acquire_family_crypto_lock", finished_before_lock)
    assert await _prune(now) == 0
    assert (await only_item(ctx.user_id)).status == InboundStatus.filed


@pytest.mark.asyncio
async def test_suspended_worker_cannot_resurrect_a_pruned_item(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "ret-worker@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    msg = await only_item(ctx.user_id)
    await _set(msg.id, expires_at=_now() - datetime.timedelta(days=1))
    paused, resume = asyncio.Event(), asyncio.Event()

    async def pause(*args):
        paused.set()
        await resume.wait()
        return []

    monkeypatch.setattr(inbound_process, "extract_free_text", pause)
    task = asyncio.create_task(ai_queue.process_next_ai_job(_db.SessionLocal))
    try:
        await asyncio.wait_for(paused.wait(), timeout=15)
        assert await _prune(_now()) == 1
    finally:
        resume.set()
        await asyncio.wait_for(task, timeout=15)
    assert (await only_item(ctx.user_id)).status == InboundStatus.expired
    assert await payload_of(msg.id) == (None, None)
    assert await _notifications(msg.id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["expire", "tombstone", "close"])
async def test_offloaded_purge_keeps_raw_readable_until_commit_and_on_rollback(
    client, monkeypatch, tmp_path, operation
):
    from app.services.blobstore import FsBlobStore
    from app.services.inbound_mail.retention import lock_user_inbound_families, purge_user_inbound
    from app.services.inbound_mail.storage import decrypt_raw

    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr("app.services.inbound_mail.storage.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.inbound_mail.storage.blob_store_for", lambda backend: store)
    ctx, msg = await _ready(client, monkeypatch, "ret-rollback@example.com")
    now = _now()
    await _set(msg.id, expires_at=now - datetime.timedelta(days=1))
    if operation == "tombstone":
        # Defensive cleanup of a terminal row still carrying a raw ref.
        await _set(
            msg.id, status=InboundStatus.discarded, terminal_at=now - datetime.timedelta(days=31)
        )
    async with _db.SessionLocal() as session:
        if operation == "close":
            await lock_user_inbound_families(session, ctx.user_id)
        row = await session.get(InboundMessage, msg.id)
        raw = await decrypt_raw(session, row, reason="test read")
        ref = row.raw_storage_ref
        if operation == "close":
            assert await purge_user_inbound(session, ctx.user_id) == 1
        else:
            assert await prune_inbound_messages(session, now=now) == 1
        await session.flush()
        assert await store.get(ref)  # bytes must survive the uncommitted pointer clear/delete
        await session.rollback()
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        assert row.raw_storage_ref == ref
        assert await decrypt_raw(session, row, reason="test read") == raw
    assert await store.get(ref)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["expire", "tombstone", "close"])
async def test_offloaded_purge_deletes_bytes_after_commit(
    client, monkeypatch, tmp_path, operation, deferred_erasure, *, mail
):
    from app.models.erasure import ErasureSideEffect
    from app.services.blob_mutation import run_due_blob_deletes
    from app.services.blobstore import FsBlobStore
    from app.worker.main import prune_inbound_messages_job

    blob_root = tmp_path / "blobs"
    store = FsBlobStore(str(blob_root))
    monkeypatch.setattr("app.services.inbound_mail.storage.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.inbound_mail.storage.blob_store_for", lambda backend: store)
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)
    monkeypatch.setattr("app.services.blob_mutation.blob_store_for", lambda backend: store)
    ctx, msg = await _ready(client, monkeypatch, "ret-blob@example.com")
    assert any(p.is_file() for p in blob_root.rglob("*"))
    if operation == "close":
        await add_co_member(
            client, ctx.token, ctx.unit_id, "ret-blob-co@example.com", "member", mail=mail
        )
        resp = await client.post(
            "/auth/close-account",
            json={"confirm": True, "password": "correct horse battery staple"},
            headers=auth(ctx.token),
        )
        assert resp.status_code == 202
        assert (await only_item(ctx.user_id)).raw_storage_ref is None
        async with _db.SessionLocal() as session:
            assert (await session.get(InboundAddress, msg.address_id)).enabled is False
        assert await store.get(msg.raw_storage_ref)
        # Row deletion is a sweep; physical deletion waits for its durable outbox receipt.
        assert await run_due_erasures() == 1
        assert await items(ctx.user_id) == []
        async with _db.SessionLocal() as session:
            [effect] = (
                await session.scalars(
                    select(ErasureSideEffect).where(ErasureSideEffect.kind == "blob_delete")
                )
            ).all()
            assert effect.payload == {"backend": "fs", "ref": msg.raw_storage_ref}
            assert effect.completed_at is None
        assert await store.get(msg.raw_storage_ref)
        assert await run_due_side_effects() >= 1
    else:
        await _set(msg.id, expires_at=_now() - datetime.timedelta(days=1))
        if operation == "tombstone":
            await _set(
                msg.id,
                status=InboundStatus.filed,
                terminal_at=_now() - datetime.timedelta(days=31),
            )
        assert await prune_inbound_messages_job({}) == 1
        assert await store.get(msg.raw_storage_ref)
        assert await run_due_blob_deletes() == 1
    assert not any(p.is_file() for p in blob_root.rglob("*"))
    if operation in ("tombstone", "close"):
        assert await items(ctx.user_id) == []
    else:
        assert await payload_of(msg.id) == (None, None)
        assert (await only_item(ctx.user_id)).raw_storage_ref is None


@pytest.mark.asyncio
async def test_shared_close_purges_only_the_closing_logins_mail(
    client, monkeypatch, deferred_erasure, *, mail
):
    from tests.inbound_mail_helpers import enable_address

    ctx, msg = await _ready(client, monkeypatch, "ret-isolation@example.com")
    co = await add_co_member(
        client, ctx.token, ctx.unit_id, "ret-isolation-co@example.com", "member", mail=mail
    )
    co_address = await enable_address(client, co)
    await deliver(plain_trusted_forward(sender=SENDER), co_address)
    await drain()
    co_id = uuid.UUID((await client.get("/me", headers=auth(co))).json()["id"])
    co_msg = await only_item(co_id)
    before = await payload_of(co_msg.id)
    resp = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=auth(ctx.token),
    )
    assert resp.status_code == 202
    async with _db.SessionLocal() as session:
        assert (await session.get(InboundAddress, msg.address_id)).enabled is False
        assert (await session.get(InboundAddress, co_msg.address_id)).enabled is True
    assert (await only_item(ctx.user_id)).status == InboundStatus.discarded
    assert await payload_of(msg.id) == (None, None)
    assert (await client.get("/me", headers=auth(ctx.token))).status_code == 401
    assert (await deliver(plain_trusted_forward(sender=SENDER), ctx.address)).accepted == 0
    assert await payload_of(co_msg.id) == before
    assert (await only_item(co_id)).status == co_msg.status
    assert await run_due_erasures() == 1
    assert await items(ctx.user_id) == []
    async with _db.SessionLocal() as session:
        assert await session.get(InboundAddress, msg.address_id) is None
        assert (await session.get(InboundAddress, co_msg.address_id)).enabled is True
    assert await payload_of(co_msg.id) == before
    assert (await only_item(co_id)).status == co_msg.status
    assert (await client.get("/me", headers=auth(co))).status_code == 200


@pytest.mark.asyncio
async def test_sole_close_requires_reauth_before_any_inbox_mutation(
    client, monkeypatch, deferred_erasure
):
    ctx, msg = await _ready(client, monkeypatch, "ret-reauth@example.com")
    before = await payload_of(msg.id)
    for body, status in [({"confirm": True}, 400), ({"confirm": True, "password": "wrong"}, 400)]:
        resp = await client.post("/auth/close-account", json=body, headers=auth(ctx.token))
        assert resp.status_code == status
        assert await payload_of(msg.id) == before
        async with _db.SessionLocal() as session:
            assert (await session.get(InboundAddress, msg.address_id)).enabled
    resp = await client.post(
        "/auth/close-account", json={"confirm": True, "password": PASSWORD}, headers=auth(ctx.token)
    )
    assert resp.status_code == 202
    assert resp.json()["families_erased"] == 1
    assert (await only_item(ctx.user_id)).status == InboundStatus.discarded
    assert await payload_of(msg.id) == (None, None)
    async with _db.SessionLocal() as session:
        assert (await session.get(InboundAddress, msg.address_id)).enabled is False
    assert (await client.get("/me", headers=auth(ctx.token))).status_code == 401
    assert (await deliver(plain_trusted_forward(sender=SENDER), ctx.address)).accepted == 0
    now = _now()
    assert await run_due_erasures(now=now) == 1
    assert await run_due_erasures(now=now + datetime.timedelta(minutes=2)) == 1
    assert await items(ctx.user_id) == []
    async with _db.SessionLocal() as session:
        assert await session.get(InboundAddress, msg.address_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["expire", "shared_close", "sole_close", "erase"])
async def test_failed_commit_never_deletes_offloaded_mail(
    client,
    monkeypatch,
    tmp_path,
    tmp_path_factory,
    operation,
    email="ret-failed-commit@example.com",
    *,
    mail,
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.config import get_settings
    from app.models.erasure import ErasureRequest, ErasureSideEffect
    from app.services.blobstore import FsBlobStore
    from app.services.inbound_mail.storage import decrypt_raw
    from app.worker.main import prune_inbound_messages_job

    monkeypatch.setattr(
        get_settings(), "erasure_ledger_dir", str(tmp_path_factory.mktemp("erasure-ledger"))
    )
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr("app.services.inbound_mail.storage.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.inbound_mail.storage.blob_store_for", lambda backend: store)
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)
    ctx, msg = await _ready(client, monkeypatch, email)
    effects = (
        select(ErasureSideEffect)
        .join(ErasureRequest)
        .where(
            or_(
                ErasureRequest.target_family_id == uuid.UUID(ctx.unit_id),
                ErasureRequest.target_user_id == ctx.user_id,
            )
        )
    )
    if operation == "shared_close":
        await add_co_member(
            client, ctx.token, ctx.unit_id, "ret-failed-commit-co@example.com", "member", mail=mail
        )
    if operation == "expire":
        await _set(msg.id, expires_at=_now() - datetime.timedelta(days=1))
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        raw = await decrypt_raw(session, row, reason="test read")

    commit = AsyncSession.commit
    failed_commit_reached = False
    failed_cut_reached = False

    async def failed_commit(session):
        nonlocal failed_commit_reached, failed_cut_reached
        await session.flush()
        if operation == "erase" and not any(
            isinstance(row, ErasureRequest) for row in session.identity_map.values()
        ):
            await commit(session)  # the password proof that comes before the erase
            return
        failed_commit_reached = True
        failed_cut_reached = any(
            isinstance(row, ErasureRequest) and row.target_family_id == uuid.UUID(ctx.unit_id)
            for row in session.identity_map.values()
        )
        raise RuntimeError("fake commit failure")

    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "commit", failed_commit)
        if operation == "erase":
            from httpx import AsyncClient

            from app.main import app

            # Inspect the failed HTTP request as a client sees it, after rollback.
            transport = DeviceTransport(app=app, raise_app_exceptions=False)
            transport.logins = client._transport.logins
            async with AsyncClient(transport=transport, base_url=client.base_url) as failing_client:
                response = await failing_client.post(
                    f"/families/{ctx.unit_id}/erase",
                    json={"password": PASSWORD, "confirm": "DELETE"},
                    headers=auth(ctx.token),
                )
            assert response.status_code == 500
        elif operation == "expire":
            with pytest.raises(RuntimeError, match="fake commit failure"):
                await prune_inbound_messages_job({})
        else:
            response = await client.post(
                "/auth/close-account",
                json={"password": PASSWORD, "confirm": True},
                headers=auth(ctx.token),
            )
            assert response.status_code == 500
            assert response.json() == {"detail": "Internal Server Error"}
    # A 500 could originate before commit; prove the request reached the injected fault.
    assert failed_commit_reached
    if operation == "erase":
        assert failed_cut_reached, "the failing commit must follow the family access cut"
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        assert row.status == InboundStatus.ready
        assert await decrypt_raw(session, row, reason="test read") == raw
        assert (await session.get(InboundAddress, msg.address_id)).enabled
        assert (
            await session.scalars(effects.where(ErasureSideEffect.kind == "blob_delete"))
        ).all() == []
    assert (await client.get("/me", headers=auth(ctx.token))).status_code == 200
    await run_due_side_effects()
    assert await store.get(msg.raw_storage_ref)
    assert any(p.is_file() for p in tmp_path.rglob("*"))
    async with _db.SessionLocal() as session:
        completed = effects.where(ErasureSideEffect.completed_at.is_not(None))
        if operation == "erase" and session.get_bind().dialect.name == "sqlite":
            # SQLite's legacy transaction control has no BEGIN before the initial SAVEPOINT,
            # so it is the outermost transaction: RELEASE commits the request and ledger receipt.
            # The outbox writes that mirror to a file outside the rolled-back erase
            # transaction. It may complete; no destructive effect may survive or run.
            completed = completed.where(ErasureSideEffect.kind != "ledger_mirror")
        assert (await session.scalars(completed)).all() == []


@pytest.mark.asyncio
@pytest.mark.pg
async def test_pg_failed_family_erase_commit_never_deletes_offloaded_mail(
    pg_client, monkeypatch, tmp_path, tmp_path_factory, *, mail
):
    await test_failed_commit_never_deletes_offloaded_mail(
        pg_client,
        monkeypatch,
        tmp_path,
        tmp_path_factory,
        "erase",
        email=f"ret-pg-failed-commit-{uuid.uuid4().hex}@example.com",
        mail=mail,
    )


@pytest.mark.asyncio
async def test_sole_close_keeps_two_factor_reauth_before_purging_mail(
    client, monkeypatch, deferred_erasure
):
    import time

    from app.security import totp

    ctx, msg = await _ready(client, monkeypatch, "ret-twofa@example.com")
    headers = auth(ctx.token)
    setup = await client.post(
        "/auth/2fa/setup", headers=headers, json={"current_password": PASSWORD}
    )
    assert setup.status_code == 200
    code = totp._hotp(setup.json()["secret"], int(time.time()) // 30)
    enabled = await client.post(
        "/auth/2fa/enable", json={"code": code, "current_password": PASSWORD}, headers=headers
    )
    assert enabled.status_code == 200
    headers = auth(enabled.json()["session"]["access_token"])  # the enable ended the old pair
    before = await payload_of(msg.id)
    denied = await client.post(
        "/auth/close-account", json={"confirm": True, "password": PASSWORD}, headers=headers
    )
    assert denied.status_code == 400
    assert await payload_of(msg.id) == before
    async with _db.SessionLocal() as session:
        assert (await session.get(InboundAddress, msg.address_id)).enabled
    closed = await client.post(
        "/auth/close-account",
        json={
            "confirm": True,
            "password": PASSWORD,
            "totp_code": enabled.json()["recovery_codes"][0],
        },
        headers=headers,
    )
    assert closed.status_code == 202
    assert closed.json()["families_erased"] == 1
    assert (await only_item(ctx.user_id)).status == InboundStatus.discarded
    assert await payload_of(msg.id) == (None, None)
    async with _db.SessionLocal() as session:
        assert (await session.get(InboundAddress, msg.address_id)).enabled is False
    assert (await client.get("/me", headers=headers)).status_code == 401
    now = _now()
    assert await run_due_erasures(now=now) == 1
    assert await run_due_erasures(now=now + datetime.timedelta(minutes=2)) == 1
    assert await items(ctx.user_id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("has_inbox", [False, True])
async def test_close_acquires_family_lock_before_first_user_row_write(
    client, monkeypatch, shared, has_inbox, *, mail
):
    from sqlalchemy import event

    from app.models.user import User
    from app.services.erasure import cut
    from app.services.inbound_mail import retention
    from tests.inbound_mail_helpers import register

    if has_inbox:
        ctx, _msg = await _ready(client, monkeypatch, "ret-lock-order@example.com")
        token, unit_id = ctx.token, ctx.unit_id
    else:
        token, unit_id, _self_id, _user_id = await register(client, "ret-lock-order@example.com")
    if shared:
        await add_co_member(
            client, token, unit_id, "ret-lock-order-co@example.com", "member", mail=mail
        )
    acquired = set()
    writes = []
    lock = retention.acquire_family_crypto_lock

    async def track_lock(session, family_id, *, blocking=False):
        result = await lock(session, family_id, blocking=blocking)
        if result:
            acquired.add(family_id)
        return result

    def track_write(connection, cursor, statement, parameters, context, executemany):
        if context.compiled is not None and context.compiled.isupdate:
            if context.compiled.statement.table.name == User.__tablename__:
                writes.append(set(acquired))

    engine = _db.SessionLocal.kw["bind"].sync_engine
    monkeypatch.setattr(retention, "acquire_family_crypto_lock", track_lock)
    monkeypatch.setattr(cut, "acquire_family_crypto_lock", track_lock)
    event.listen(engine, "before_cursor_execute", track_write)
    try:
        response = await client.post(
            "/auth/close-account",
            json={"confirm": True, "password": PASSWORD},
            headers=auth(token),
        )
    finally:
        event.remove(engine, "before_cursor_execute", track_write)
    assert response.status_code == 202
    assert writes, "close must deactivate the user and revoke its token version"
    assert all(uuid.UUID(unit_id) in held for held in writes), "user write preceded family lock"


@pytest.mark.asyncio
@pytest.mark.pg
async def test_pg_close_and_always_accept_complete_without_lock_inversion(
    pg_client, monkeypatch, *, mail
):
    from app.models.inbound_mail import TrustedSender
    from app.models.user import User
    from app.services.inbound_mail import actions, retention

    ctx = await setup_account(
        pg_client, monkeypatch, f"ret-pg-close-{uuid.uuid4().hex}@example.com"
    )
    await add_co_member(
        pg_client,
        ctx.token,
        ctx.unit_id,
        f"ret-pg-co-{uuid.uuid4().hex}@example.com",
        "member",
        mail=mail,
    )
    patch_trust(monkeypatch)
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.held
    family_held, close_waiting, close_finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    lock = actions.acquire_family_crypto_lock

    async def accepting_lock(session, family_id, *, blocking=False):
        result = await lock(session, family_id, blocking=blocking)
        family_held.set()
        await asyncio.wait_for(close_waiting.wait(), timeout=10)
        return result

    async def closing_lock(session, family_id, *, blocking=False):
        # Let the accepting request proceed to the real user FOR UPDATE only once
        # close is about to wait for the family advisory lock it currently holds.
        close_waiting.set()
        return await lock(session, family_id, blocking=blocking)

    from app.api import inbox

    original_wake = inbox._wake

    async def response_after_close(redis):
        await original_wake(redis)
        await asyncio.wait_for(close_finished.wait(), timeout=10)

    monkeypatch.setattr(inbox, "_wake", response_after_close)
    monkeypatch.setattr(actions, "acquire_family_crypto_lock", accepting_lock)
    monkeypatch.setattr(retention, "acquire_family_crypto_lock", closing_lock)
    accept_task = asyncio.create_task(
        pg_client.post(
            f"/families/{ctx.unit_id}/inbox/{msg.id}/accept",
            json={"always_trust": True},
            headers=auth(ctx.token),
        )
    )
    close_task = None
    try:
        await asyncio.wait_for(family_held.wait(), timeout=10)

        async def close():
            try:
                return await pg_client.post(
                    "/auth/close-account",
                    json={"confirm": True, "password": "correct horse battery staple"},
                    headers=auth(ctx.token),
                )
            finally:
                close_finished.set()

        close_task = asyncio.create_task(close())
        accepted, closed = await asyncio.wait_for(
            asyncio.gather(accept_task, close_task), timeout=20
        )
        assert accepted.status_code == 401  # committed acceptance cannot return PHI after closure
        assert "summary" not in accepted.json()
        assert closed.status_code == 202
    finally:
        for task in (accept_task, close_task):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *(t for t in (accept_task, close_task) if t is not None), return_exceptions=True
        )
    # The erasure engine replaced the synchronous tombstone: pg_client's inline worker
    # runs the login sweep after the 202, and the hard-deleted login takes its address,
    # unfiled mail and trusted senders with it (cascade, blobs via the outbox).
    async with _db.SessionLocal() as session:
        assert await session.get(User, ctx.user_id) is None
        assert await session.get(InboundAddress, msg.address_id) is None
        assert await session.get(InboundMessage, msg.id) is None
        senders = (
            await session.execute(select(TrustedSender).where(TrustedSender.user_id == ctx.user_id))
        ).all()
        assert senders == []


@pytest.mark.asyncio
async def test_user_purge_does_not_autoflush_dirty_user_before_family_lock(client, monkeypatch):
    from sqlalchemy import event

    from app.models.user import User
    from app.services.inbound_mail import retention

    ctx, msg = await _ready(client, monkeypatch, "ret-dirty-user@example.com")
    acquired, writes = set(), []
    lock = retention.acquire_family_crypto_lock

    async def track_lock(session, family_id, *, blocking=False):
        result = await lock(session, family_id, blocking=blocking)
        if result:
            acquired.add(family_id)
        return result

    def track_write(connection, cursor, statement, parameters, context, executemany):
        if context.compiled is not None and context.compiled.isupdate:
            if context.compiled.statement.table.name == User.__tablename__:
                writes.append(set(acquired))

    engine = _db.SessionLocal.kw["bind"].sync_engine
    monkeypatch.setattr(retention, "acquire_family_crypto_lock", track_lock)
    event.listen(engine, "before_cursor_execute", track_write)
    try:
        async with _db.SessionLocal() as session:
            user = await session.get(User, ctx.user_id)
            await retention.lock_user_inbound_families(session, ctx.user_id)
            user.is_active = False
            assert await retention.purge_user_inbound(session, ctx.user_id) == 1
            await session.commit()
    finally:
        event.remove(engine, "before_cursor_execute", track_write)
    assert writes
    assert all(msg.family_id in held for held in writes), "family discovery autoflushed user"
    assert await payload_of(msg.id) == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("mail_status", sorted(OPEN_STATUSES))
async def test_close_discards_open_mail_with_durable_blob_receipt_at_cut(
    client, monkeypatch, tmp_path, deferred_erasure, mail_status, *, mail
):
    from app.models.erasure import ErasureSideEffect
    from app.services.blobstore import BlobNotFound, FsBlobStore

    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr("app.services.inbound_mail.storage.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.inbound_mail.storage.blob_store_for", lambda backend: store)
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)
    ctx, msg = await _ready(client, monkeypatch, "ret-cut-receipt@example.com")
    await add_co_member(
        client, ctx.token, ctx.unit_id, "ret-cut-co@example.com", "member", mail=mail
    )
    await _set(msg.id, status=mail_status)
    ref = msg.raw_storage_ref
    assert await store.get(ref)
    response = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=auth(ctx.token),
    )
    assert response.status_code == 202, response.text
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        assert row.status == InboundStatus.discarded
        assert row.terminal_at is not None
        assert row.raw_storage_ref is None
        effects = list(
            await session.scalars(
                select(ErasureSideEffect).where(
                    ErasureSideEffect.request_id == uuid.UUID(response.json()["request_id"]),
                    ErasureSideEffect.kind == "blob_delete",
                )
            )
        )
        assert [effect.payload for effect in effects] == [{"backend": "fs", "ref": ref}]
    assert await payload_of(msg.id) == (None, None)
    assert await store.get(ref)
    await run_due_side_effects()
    with pytest.raises(BlobNotFound):
        await store.get(ref)
    # Queued processing cannot revive a discarded item while login deletion waits.
    await drain()
    assert (await only_item(ctx.user_id)).status == InboundStatus.discarded
    assert await payload_of(msg.id) == (None, None)


@pytest.mark.asyncio
async def test_close_discards_mail_in_former_and_current_families_with_one_receipt_per_blob(
    client, monkeypatch, tmp_path, deferred_erasure, *, mail
):
    from app.models.erasure import ErasureSideEffect
    from app.services.blobstore import BlobNotFound, FsBlobStore
    from tests.inbound_mail_helpers import enable_address

    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr("app.services.inbound_mail.storage.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.inbound_mail.storage.blob_store_for", lambda backend: store)
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)
    ctx, _former = await _ready(client, monkeypatch, "ret-former@example.com")
    co = await add_co_member(
        client, ctx.token, ctx.unit_id, "ret-former-co@example.com", "member", mail=mail
    )
    co_id = (await client.get("/me", headers=auth(co))).json()["id"]
    left = await client.post(
        f"/families/{ctx.unit_id}/leave",
        headers=auth(ctx.token),
        json={"stays": "everything", "new_owner_user_id": co_id, "password": PASSWORD},
    )
    assert left.status_code == 202, left.text
    address = await enable_address(client, ctx.token)
    await deliver(plain_trusted_forward(sender=SENDER), address)
    await drain()
    mail = await items(ctx.user_id)
    assert len(mail) == 2 and len({msg.family_id for msg in mail}) == 2
    refs = {msg.raw_storage_ref for msg in mail}
    closed = await client.post(
        "/auth/close-account", headers=auth(ctx.token), json={"confirm": True, "password": PASSWORD}
    )
    assert closed.status_code == 202, closed.text
    async with _db.SessionLocal() as session:
        for msg in mail:
            row = await session.get(InboundMessage, msg.id)
            assert row.status == InboundStatus.discarded
            assert row.raw_storage_ref is None
        effects = list(
            await session.scalars(
                select(ErasureSideEffect).where(
                    ErasureSideEffect.request_id == uuid.UUID(closed.json()["request_id"]),
                    ErasureSideEffect.kind == "blob_delete",
                )
            )
        )
        assert len(effects) == 2
        assert {effect.payload["ref"] for effect in effects} == refs
        assert all(effect.payload["backend"] == "fs" for effect in effects)
    for msg in mail:
        assert await payload_of(msg.id) == (None, None)
    await run_due_side_effects()
    for ref in refs:
        with pytest.raises(BlobNotFound):
            await store.get(ref)
    assert (await client.get("/me", headers=auth(co))).status_code == 200


@pytest.mark.asyncio
async def test_suspended_inbound_worker_cannot_restore_closed_owners_payload(
    client, monkeypatch, deferred_erasure, *, mail
):
    ctx = await setup_account(client, monkeypatch, "ret-close-worker@example.com")
    await add_co_member(
        client, ctx.token, ctx.unit_id, "ret-close-worker-co@example.com", "member", mail=mail
    )
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(plain_trusted_forward(sender=SENDER), ctx.address)
    msg = await only_item(ctx.user_id)
    paused, resume = asyncio.Event(), asyncio.Event()

    async def pause(*args):
        paused.set()
        await resume.wait()
        return []

    monkeypatch.setattr(inbound_process, "extract_free_text", pause)
    task = asyncio.create_task(ai_queue.process_next_ai_job(_db.SessionLocal))
    try:
        await asyncio.wait_for(paused.wait(), timeout=15)
        response = await client.post(
            "/auth/close-account",
            headers=auth(ctx.token),
            json={"confirm": True, "password": "correct horse battery staple"},
        )
        assert response.status_code == 202, response.text
        assert (await only_item(ctx.user_id)).status == InboundStatus.discarded
    finally:
        resume.set()
        await asyncio.wait_for(task, timeout=15)
    assert (await only_item(ctx.user_id)).status == InboundStatus.discarded
    assert await payload_of(msg.id) == (None, None)
    assert await _notifications(msg.id) == []
