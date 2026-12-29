# tests/test_inbox_api.py
"""Inbox read/action API: owner-only visibility, the counts endpoint that
never opens the cipher, part preview, accept / discard / retry, and the bell deep-link."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

import app.db as _db
from app.models.ai_job import AiJob
from app.models.audit import AuditAction, AuditLog
from app.models.inbound_mail import InboundMessage, InboundStatus, TrustedSender
from app.models.schedule import Notification
from tests.inbound_mail_fixtures import forward_with_text_attachment
from tests.inbound_mail_helpers import (
    LAB_TEXT,
    add_co_member,
    auth,
    deliver,
    drain,
    only_item,
    patch_trust,
    payload_of,
    register,
    set_flag,
    setup_account,
    trust,
)

SENDER = "maya@mail.example"
STRANGER = "stranger@elsewhere.example"


async def test_attachment_response_classifies_bytes_before_selecting_type(client, monkeypatch):
    from tests.file_safety_helpers import fixture_mail
    from tests.test_inbox_filing import _ready

    raw = b"Synthetic\x00text"
    ctx, msg = await _ready(
        client,
        monkeypatch,
        "file-safety-preview@example.com",
        fixture_mail("control.txt", "text/plain", raw),
    )
    response = await client.get(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/2", headers=auth(ctx.token)
    )
    assert response.status_code == 200
    assert response.content == raw
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-disposition"].endswith(".bin")
    assert '.bin"; filename*=UTF-8' in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in response.headers["content-security-policy"]


async def _item(client, monkeypatch, email: str, sender: str = SENDER):
    ctx = await setup_account(client, monkeypatch, email)
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    raw = forward_with_text_attachment(
        sender=sender, subject="Fwd: results", filename="results.txt", text=LAB_TEXT
    )
    await deliver(raw, ctx.address)
    await drain()
    return ctx, await only_item(ctx.user_id)


async def _key_unwraps() -> int:
    async with _db.SessionLocal() as session:
        return (
            await session.execute(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == AuditAction.key_unwrap)
            )
        ).scalar_one()


@pytest.mark.asyncio
async def test_list_shows_only_my_open_items(client, monkeypatch, *, mail):
    ctx, msg = await _item(client, monkeypatch, "inbox-list@example.com")
    resp = await client.get(f"/families/{ctx.unit_id}/inbox", headers=auth(ctx.token))
    assert resp.status_code == 200, resp.text
    [row] = resp.json()
    assert row["id"] == str(msg.id)
    assert row["status"] == "ready"
    assert row["from_address"] == SENDER
    assert row["subject"] == "Fwd: results"
    assert (row["attachment_count"], row["lab_hint_count"]) == (1, 2)
    assert row["suggested_member_id"] == ctx.self_id

    co = await add_co_member(
        client, ctx.token, ctx.unit_id, "inbox-list-co@example.com", "member", mail=mail
    )
    assert (await client.get(f"/families/{ctx.unit_id}/inbox", headers=auth(co))).json() == []


@pytest.mark.asyncio
async def test_another_login_in_the_same_family_gets_404_everywhere(client, monkeypatch, *, mail):
    ctx, msg = await _item(client, monkeypatch, "inbox-idor@example.com")
    co = await add_co_member(
        client, ctx.token, ctx.unit_id, "inbox-idor-co@example.com", "admin", mail=mail
    )
    base = f"/families/{ctx.unit_id}/inbox/{msg.id}"
    h = auth(co)
    assert (await client.get(base, headers=h)).status_code == 404
    assert (await client.get(f"{base}/parts/1", headers=h)).status_code == 404
    assert (await client.post(f"{base}/accept", json={}, headers=h)).status_code == 404
    assert (await client.post(f"{base}/discard", headers=h)).status_code == 404
    assert (await client.post(f"{base}/retry", headers=h)).status_code == 404
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready  # untouched


@pytest.mark.asyncio
async def test_another_family_path_is_404(client, monkeypatch):
    ctx, msg = await _item(client, monkeypatch, "inbox-xfam@example.com")
    token, other_unit, _self, _uid = await register(client, "inbox-xfam-other@example.com")
    resp = await client.get(f"/families/{other_unit}/inbox/{msg.id}", headers=auth(token))
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_counts_never_open_the_cipher(client, monkeypatch):
    ctx, _msg = await _item(client, monkeypatch, "inbox-counts@example.com")
    before = await _key_unwraps()
    resp = await client.get(f"/families/{ctx.unit_id}/inbox/counts", headers=auth(ctx.token))
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ready": 1, "held": 0, "failed": 0, "processing": 0, "paused": 0}
    assert await _key_unwraps() == before


@pytest.mark.asyncio
async def test_detail_returns_the_decrypted_summary(client, monkeypatch):
    ctx, msg = await _item(client, monkeypatch, "inbox-detail@example.com")
    resp = await client.get(f"/families/{ctx.unit_id}/inbox/{msg.id}", headers=auth(ctx.token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "See attached" in body["body_text"]
    [part] = [p for p in body["parts"] if p["kind"] == "attachment"]
    assert (part["filename"], part["lab_hint"], part["suggested_type"]) == (
        "results.txt",
        2,
        "lab_report",
    )
    assert body["proposals"] == []
    assert "proposal_uid_hashes" not in body
    assert "proposal_visits_on" not in body


@pytest.mark.asyncio
async def test_part_preview_downloads_the_attachment(client, monkeypatch):
    ctx, msg = await _item(client, monkeypatch, "inbox-part@example.com")
    detail = (
        await client.get(f"/families/{ctx.unit_id}/inbox/{msg.id}", headers=auth(ctx.token))
    ).json()
    part_id = next(p["part_id"] for p in detail["parts"] if p["kind"] == "attachment")
    resp = await client.get(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/{part_id}", headers=auth(ctx.token)
    )
    assert resp.status_code == 200, resp.text
    assert b"Haemoglobin 14.2" in resp.content
    assert resp.headers["content-disposition"].startswith("attachment;")
    assert "no-store" in resp.headers["cache-control"]
    missing = await client.get(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/9.9", headers=auth(ctx.token)
    )
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_a_held_items_parts_are_not_served(client, monkeypatch):
    ctx, msg = await _item(client, monkeypatch, "inbox-heldpart@example.com", sender=STRANGER)
    assert msg.status == InboundStatus.held
    resp = await client.get(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/2", headers=auth(ctx.token)
    )
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_accept_reprocesses_and_can_trust_the_sender(client, monkeypatch):
    ctx, msg = await _item(client, monkeypatch, "inbox-accept@example.com", sender=STRANGER)
    resp = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/accept",
        json={"always_trust": True},
        headers=auth(ctx.token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "received"
    assert await drain() == 1
    after = await only_item(ctx.user_id)
    assert after.status == InboundStatus.ready
    assert after.accepted_at is not None
    assert after.lab_hint_count == 2  # now actually read
    async with _db.SessionLocal() as session:
        row = (
            await session.execute(
                select(TrustedSender).where(
                    TrustedSender.user_id == ctx.user_id, TrustedSender.address == STRANGER
                )
            )
        ).scalar_one()
    assert row.origin.value == "accepted" and row.confirmed_at is not None

    again = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/accept", json={}, headers=auth(ctx.token)
    )
    assert again.status_code == 409  # only a HELD item can be accepted


@pytest.mark.asyncio
async def test_discard_purges_the_payload_and_the_bell_row(client, monkeypatch):
    ctx, msg = await _item(client, monkeypatch, "inbox-discard@example.com")
    resp = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/discard", headers=auth(ctx.token)
    )
    assert resp.status_code == 204, resp.text
    assert (
        await client.get(f"/families/{ctx.unit_id}/inbox", headers=auth(ctx.token))
    ).json() == []
    after = await only_item(ctx.user_id)
    assert after.status == InboundStatus.discarded and after.terminal_at is not None
    assert await payload_of(msg.id) == (None, None)
    async with _db.SessionLocal() as session:
        left = (
            await session.execute(
                select(func.count())
                .select_from(Notification)
                .where(Notification.source_record_id == msg.id)
            )
        ).scalar_one()
    assert left == 0
    gone = await client.get(f"/families/{ctx.unit_id}/inbox/{msg.id}", headers=auth(ctx.token))
    assert gone.status_code == 404


@pytest.mark.asyncio
async def test_retry_requeues_a_failed_item(client, monkeypatch):
    ctx, msg = await _item(client, monkeypatch, "inbox-retry@example.com")
    not_failed = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/retry", headers=auth(ctx.token)
    )
    assert not_failed.status_code == 409
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        row.status = InboundStatus.failed
        await session.commit()
    resp = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/retry", headers=auth(ctx.token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "received"
    async with _db.SessionLocal() as session:
        queued = (
            await session.execute(
                select(func.count()).select_from(AiJob).where(AiJob.status == "queued")
            )
        ).scalar_one()
    assert queued == 1


@pytest.mark.asyncio
async def test_notifications_deep_link_to_the_item_for_its_owner_only(client, monkeypatch, *, mail):
    ctx, msg = await _item(client, monkeypatch, "inbox-bell@example.com")
    rows = (
        await client.get(f"/families/{ctx.unit_id}/notifications", headers=auth(ctx.token))
    ).json()
    [bell] = [n for n in rows if n["kind"] == "inbox"]
    assert bell["inbound_message_id"] == str(msg.id)
    co = await add_co_member(
        client, ctx.token, ctx.unit_id, "inbox-bell-co@example.com", "member", mail=mail
    )
    co_rows = (await client.get(f"/families/{ctx.unit_id}/notifications", headers=auth(co))).json()
    assert [n for n in co_rows if n["kind"] in ("inbox", "inbox_held")] == []


@pytest.mark.asyncio
async def test_existing_inbox_history_remains_available_when_flag_off(client, monkeypatch):
    ctx, msg = await _item(client, monkeypatch, "inbox-flagoff@example.com")
    await set_flag(False)
    h = auth(ctx.token)
    assert (await client.get(f"/families/{ctx.unit_id}/inbox", headers=h)).status_code == 200
    assert (await client.get(f"/families/{ctx.unit_id}/inbox/counts", headers=h)).status_code == 200
    assert (
        await client.get(f"/families/{ctx.unit_id}/inbox/{msg.id}", headers=h)
    ).status_code == 200


@pytest.mark.asyncio
async def test_unknown_item_id_is_404_not_500(client, monkeypatch):
    ctx, _msg = await _item(client, monkeypatch, "inbox-unknown@example.com")
    resp = await client.get(
        f"/families/{ctx.unit_id}/inbox/{uuid.uuid4()}", headers=auth(ctx.token)
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["filed", "discarded", "expired"])
async def test_terminal_items_are_hidden_and_cannot_be_actioned(client, monkeypatch, terminal):
    ctx, msg = await _item(client, monkeypatch, "terminal@example.com")
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        row.status = InboundStatus(terminal)
        await session.commit()
    base = f"/families/{ctx.unit_id}/inbox/{msg.id}"
    for path in (base, f"{base}/parts/2"):
        assert (await client.get(path, headers=auth(ctx.token))).status_code == 404
    for action in ("accept", "retry", "discard"):
        assert (
            await client.post(f"{base}/{action}", json={}, headers=auth(ctx.token))
        ).status_code == 409
    assert (
        await client.get(f"/families/{ctx.unit_id}/inbox", headers=auth(ctx.token))
    ).json() == []


@pytest.mark.asyncio
async def test_only_new_processing_is_refused_when_receiving_is_off(client, monkeypatch):
    ctx, msg = await _item(client, monkeypatch, "gated@example.com")
    await set_flag(False)
    base = f"/families/{ctx.unit_id}/inbox/{msg.id}"
    assert (await client.get(f"{base}/parts/2", headers=auth(ctx.token))).status_code == 200
    for action in ("accept", "retry"):
        assert (
            await client.post(f"{base}/{action}", json={}, headers=auth(ctx.token))
        ).status_code == 409
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    assert (await client.post(f"{base}/discard", headers=auth(ctx.token))).status_code == 204


@pytest.mark.asyncio
async def test_nonmember_cannot_use_any_inbox_route(client, monkeypatch):
    ctx, msg = await _item(client, monkeypatch, "membership@example.com")
    token, _, _, _ = await register(client, "outsider@example.com")
    base = f"/families/{ctx.unit_id}/inbox"
    for suffix in ("", "/counts", f"/{msg.id}", f"/{msg.id}/parts/2"):
        assert (await client.get(base + suffix, headers=auth(token))).status_code == 403
    for action in ("accept", "retry", "discard"):
        assert (
            await client.post(f"{base}/{msg.id}/{action}", json={}, headers=auth(token))
        ).status_code == 403


async def _private_item(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "private-preview@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(
        forward_with_text_attachment(sender=SENDER, subject="#private", text=LAB_TEXT), ctx.address
    )
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.ready and msg.is_private
    return ctx, msg, f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/2"


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", ["clean", "infected", "unavailable"])
async def test_private_preview_scans_before_returning_bytes(client, monkeypatch, verdict):
    from app.main import app
    from app.models.audit import ActorType
    from app.services.malware import MalwareFound, ScannerUnavailable, get_email_in_scanner

    ctx, msg, path = await _private_item(client, monkeypatch)
    scanned = []

    class Scanner:
        async def scan(self, data, filename="file"):
            scanned.append((data, filename))
            if verdict == "infected":
                raise MalwareFound(filename, "Eicar-Test-Signature")
            if verdict == "unavailable":
                raise ScannerUnavailable()

    app.dependency_overrides[get_email_in_scanner] = Scanner
    resp = await client.get(path, headers=auth(ctx.token))
    assert resp.status_code == {"clean": 200, "infected": 422, "unavailable": 503}[verdict]
    assert len(scanned) == 1 and b"Haemoglobin 14.2" in scanned[0][0]
    assert scanned[0][1] != "results.txt" and scanned[0][1].endswith(".txt")
    if verdict != "clean":
        assert b"Haemoglobin 14.2" not in resp.content
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    async with _db.SessionLocal() as session:
        audits = list(
            (
                await session.execute(
                    select(AuditLog).where(AuditLog.action == AuditAction.document_malware_blocked)
                )
            ).scalars()
        )
        if verdict == "infected":
            [audit] = audits
            assert audit.actor_type == ActorType.user and audit.actor_id == str(ctx.user_id)
            assert audit.family_id == msg.family_id and audit.reason == "Action recorded."
            assert audit.resource is not None
            assert str(uuid.UUID(audit.resource)) == audit.resource
            assert audit.evidence_ids == [audit.resource]
        else:
            assert audits == []


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", ["unavailable", "infected"])
async def test_private_preview_opaque_suffix_in_scanner_diagnostics_and_audit(
    client, monkeypatch, caplog, verdict
):
    from app.main import app
    from app.services.malware import ClamAVScanner, get_email_in_scanner

    sentinel = "synthetic-identifying-suffix"
    ctx = await setup_account(client, monkeypatch, "suffix-preview@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(
        forward_with_text_attachment(
            sender=SENDER, subject="#private", filename="attachment." + sentinel, text=LAB_TEXT
        ),
        ctx.address,
    )
    await drain()
    msg = await only_item(ctx.user_id)
    scanner = ClamAVScanner("unused", 1, 1, False)

    async def instream(data):
        if verdict == "unavailable":
            raise ConnectionError("synthetic outage")
        return "stream: Eicar-Test-Signature FOUND"

    monkeypatch.setattr(scanner, "_instream", instream)
    app.dependency_overrides[get_email_in_scanner] = lambda: scanner
    resp = await client.get(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/2", headers=auth(ctx.token)
    )
    assert resp.status_code == (200 if verdict == "unavailable" else 422)
    assert sentinel not in caplog.text
    async with _db.SessionLocal() as session:
        audits = list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.document_malware_blocked,
                    AuditLog.family_id == msg.family_id,
                )
            )
        )
        assert len(audits) == (1 if verdict == "infected" else 0)
        for audit in audits:
            assert sentinel not in (audit.resource or "") + (audit.reason or "")
            assert audit.resource is not None
            assert str(uuid.UUID(audit.resource)) == audit.resource
            assert audit.evidence_ids == [audit.resource] and audit.format_version == 1


@pytest.mark.asyncio
async def test_always_accept_rejects_oversized_sender_without_writes(client, monkeypatch):
    ctx, msg = await _item(
        client, monkeypatch, "oversized-accept@example.com", sender="x" * 330 + "@example.com"
    )
    before = await _key_unwraps()
    resp = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/accept",
        json={"always_trust": True},
        headers=auth(ctx.token),
    )
    assert resp.status_code == 422
    assert "x" * 330 not in resp.text
    # Reading the sender opened the key; the refusal keeps that in the log.
    assert await _key_unwraps() == before + 1
    after = await only_item(ctx.user_id)
    assert after.status == InboundStatus.held and after.accepted_at is None
    async with _db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(TrustedSender)
                .where(TrustedSender.user_id == ctx.user_id, TrustedSender.origin == "accepted")
            )
            == 0
        )


@pytest.mark.asyncio
async def test_held_preview_never_decrypts_or_scans(client, monkeypatch):
    from app.services.inbound_mail import storage

    ctx, msg = await _item(client, monkeypatch, "held-no-read@example.com", sender=STRANGER)

    async def forbidden(*args, **kwargs):
        raise AssertionError("held mail must not be read")

    monkeypatch.setattr(storage, "load_raw_ciphertext", forbidden)
    before = await _key_unwraps()
    resp = await client.get(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/2", headers=auth(ctx.token)
    )
    assert resp.status_code == 409
    assert await _key_unwraps() == before


@pytest.mark.asyncio
async def test_preview_decrypts_under_the_users_principal(client, monkeypatch):
    from app.models.audit import ActorType

    ctx, msg = await _item(client, monkeypatch, "preview-audit@example.com")
    before = await _key_unwraps()
    resp = await client.get(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/2", headers=auth(ctx.token)
    )
    assert resp.status_code == 200
    async with _db.SessionLocal() as session:
        rows = list(
            (
                await session.execute(
                    select(AuditLog)
                    .where(AuditLog.action == AuditAction.key_unwrap)
                    .order_by(AuditLog.created_at)
                )
            ).scalars()
        )
    assert len(rows) > before
    assert all(
        a.actor_type == ActorType.user and a.actor_id == str(ctx.user_id) for a in rows[before:]
    )


@pytest.mark.asyncio
async def test_private_active_attachment_is_dropped_and_cannot_be_previewed(client, monkeypatch):
    from email.message import EmailMessage

    ctx = await setup_account(client, monkeypatch, "active-preview@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    raw = EmailMessage()
    raw["From"] = SENDER
    raw["Subject"] = "#private"
    raw.set_content("attached")
    raw.add_attachment(
        b"<script>alert(1)</script>", maintype="text", subtype="html", filename="active.html"
    )
    await deliver(raw.as_bytes(), ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.ready
    detail = await client.get(f"/families/{ctx.unit_id}/inbox/{msg.id}", headers=auth(ctx.token))
    [part] = detail.json()["parts"]
    assert (part["kind"], part["drop_reason"], part["infected"]) == (
        "dropped",
        "blocked_type",
        False,
    )
    resp = await client.get(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/2", headers=auth(ctx.token)
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_discard_deletes_external_blob_only_after_commit(client, monkeypatch, tmp_path):
    from app.services import blob_mutation
    from app.services.blobstore import BlobNotFound, FsBlobStore
    from app.services.inbound_mail import storage

    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    monkeypatch.setattr(storage, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(blob_mutation, "blob_store_for", lambda backend: store)
    ctx, msg = await _item(client, monkeypatch, "discard-blob@example.com")
    ref = msg.raw_storage_ref
    ciphertext = await store.get(ref)
    delete = store.delete

    async def checked_delete(old_ref):
        async with _db.SessionLocal() as session:
            row = await session.get(InboundMessage, msg.id)
            assert row.status == InboundStatus.discarded and row.raw_storage_ref is None
        await delete(old_ref)

    monkeypatch.setattr(store, "delete", checked_delete)
    resp = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/discard", headers=auth(ctx.token)
    )
    assert resp.status_code == 204
    assert ciphertext and await store.get(ref) == ciphertext  # queued, not deleted in the request
    await blob_mutation.run_due_blob_deletes()
    with pytest.raises(BlobNotFound):
        await store.get(ref)
    async with _db.SessionLocal() as session:
        audit = (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.inbound_discarded)
            )
        ).scalar_one()
        assert audit.resource == str(msg.id) and audit.actor_id == str(ctx.user_id)


@pytest.mark.asyncio
async def test_discard_failed_commit_keeps_external_payload(client, monkeypatch, tmp_path):
    from app.db import get_session
    from app.main import app
    from app.services.blobstore import FsBlobStore
    from app.services.inbound_mail import storage

    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr(storage, "get_blob_store", lambda: store)
    monkeypatch.setattr(storage, "blob_store_for", lambda backend: store)
    ctx, msg = await _item(client, monkeypatch, "discard-rollback@example.com")
    ref = msg.raw_storage_ref
    ciphertext = await store.get(ref)

    async def fail_session():
        async with _db.SessionLocal() as session:

            async def failed_commit():
                raise RuntimeError("commit failed")

            monkeypatch.setattr(session, "commit", failed_commit)
            yield session

    app.dependency_overrides[get_session] = fail_session
    failed = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/discard", headers=auth(ctx.token)
    )
    assert failed.status_code == 500
    assert failed.json() == {"detail": "Internal Server Error"}
    assert await store.get(ref) == ciphertext
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        assert row.raw_storage_ref == ref
        from email import policy
        from email.parser import BytesParser

        raw = await storage.decrypt_raw(session, row, reason="test rollback")
        parsed = BytesParser(policy=policy.default).parsebytes(raw)
        assert next(parsed.iter_attachments()).get_payload(decode=True) == LAB_TEXT.encode()
        assert (
            await session.execute(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == AuditAction.inbound_discarded)
            )
        ).scalar_one() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["accept", "retry"])
async def test_action_wake_has_deadline_and_preserves_durable_job(client, monkeypatch, action):
    import asyncio
    import json

    from app.deps import get_redis
    from app.main import app

    ctx, msg = await _item(
        client, monkeypatch, "wake@example.com", sender=STRANGER if action == "accept" else SENDER
    )
    if action == "retry":
        async with _db.SessionLocal() as session:
            row = await session.get(InboundMessage, msg.id)
            row.status = InboundStatus.failed
            await session.commit()
    published = []

    class StalledRedis:
        async def eval(self, *_args):
            return 1  # admitted

        async def enqueue_job(self, name):
            assert name == "ai_queue_wake"
            await asyncio.Event().wait()

        async def publish(self, channel, payload):
            published.append(json.loads(payload)["resource"])

    app.dependency_overrides[get_redis] = StalledRedis
    resp = await asyncio.wait_for(
        client.post(
            f"/families/{ctx.unit_id}/inbox/{msg.id}/{action}", json={}, headers=auth(ctx.token)
        ),
        timeout=3,
    )
    assert resp.status_code == 200 and resp.json()["status"] == "received"
    assert "inbox" in published
    assert await drain() == 1
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready


@pytest.mark.asyncio
async def test_accept_sender_limit_leaves_held_item_and_job_unchanged(client, monkeypatch):
    from app.services.inbound_mail.constants import MAX_TRUSTED_SENDERS

    ctx, msg = await _item(client, monkeypatch, "sender-limit@example.com", sender=STRANGER)
    # setup added the login and SENDER, leaving 18 slots.
    await trust(ctx.user_id, *(f"s{i}@example.com" for i in range(MAX_TRUSTED_SENDERS - 2)))
    resp = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/accept",
        json={"always_trust": True},
        headers=auth(ctx.token),
    )
    assert resp.status_code == 422
    assert resp.json()["detail"] == "You can add up to 20 trusted senders."
    after = await only_item(ctx.user_id)
    assert after.status == InboundStatus.held and after.accepted_at is None
    assert await drain() == 0


@pytest.mark.asyncio
async def test_accept_existing_sender_at_limit_is_idempotent(client, monkeypatch):
    from app.services.inbound_mail.constants import MAX_TRUSTED_SENDERS

    ctx, msg = await _item(client, monkeypatch, "sender-existing@example.com", sender=STRANGER)
    await trust(
        ctx.user_id, STRANGER, *(f"s{i}@example.com" for i in range(MAX_TRUSTED_SENDERS - 3))
    )
    resp = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/accept",
        json={"always_trust": True},
        headers=auth(ctx.token),
    )
    assert resp.status_code == 200
    async with _db.SessionLocal() as session:
        assert (
            await session.execute(
                select(func.count())
                .select_from(TrustedSender)
                .where(TrustedSender.user_id == ctx.user_id)
            )
        ).scalar_one() == 20


@pytest.mark.asyncio
async def test_held_notification_links_and_existing_filters_remain(client, monkeypatch):
    import datetime

    ctx, msg = await _item(client, monkeypatch, "held-bell@example.com", sender=STRANGER)
    async with _db.SessionLocal() as session:
        now = datetime.datetime.now(datetime.UTC)
        # Other kinds may use source_record_id but must never gain an Inbox link.
        session.add(
            Notification(
                family_id=msg.family_id,
                member_id=uuid.UUID(ctx.self_id),
                user_id=ctx.user_id,
                kind="security",
                source_record_id=uuid.uuid4(),
                due_on=now.date(),
            )
        )
        session.add(
            Notification(
                family_id=msg.family_id,
                member_id=uuid.UUID(ctx.self_id),
                user_id=ctx.user_id,
                kind="inbox",
                source_record_id=uuid.uuid4(),
                due_on=now.date(),
                snoozed_until=now + datetime.timedelta(hours=1),
            )
        )
        await session.commit()
    resp = await client.get(f"/families/{ctx.unit_id}/notifications", headers=auth(ctx.token))
    assert resp.status_code == 200
    rows = resp.json()
    [held] = [n for n in rows if n["kind"] == "inbox_held"]
    assert held["inbound_message_id"] == str(msg.id)
    assert not [n for n in rows if n["kind"] == "inbox"]
    [security] = [n for n in rows if n["kind"] == "security"]
    assert security["inbound_message_id"] is None


@pytest.mark.asyncio
async def test_preview_supports_unicode_download_filenames(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "unicode-preview@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(
        forward_with_text_attachment(sender=SENDER, filename="結果.txt", text=LAB_TEXT), ctx.address
    )
    await drain()
    msg = await only_item(ctx.user_id)
    resp = await client.get(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/2", headers=auth(ctx.token)
    )
    assert resp.status_code == 200
    from uuid import uuid5

    name = f"{uuid5(msg.id, '2')}.txt"
    assert resp.headers["content-disposition"] == (
        f"attachment; filename=\"{name}\"; filename*=UTF-8''{name}"
    )
    assert b"Haemoglobin 14.2" in resp.content


@pytest.mark.asyncio
async def test_accept_sender_conflict_uses_existing_error_copy(client, monkeypatch):
    from app.services.inbound_mail import actions
    from app.services.inbound_mail.senders import SenderConflict

    ctx, msg = await _item(client, monkeypatch, "sender-conflict@example.com", sender=STRANGER)

    async def conflict(*args, **kwargs):
        raise SenderConflict()

    monkeypatch.setattr(actions, "add_accepted_sender", conflict)
    resp = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/accept",
        json={"always_trust": True},
        headers=auth(ctx.token),
    )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "That address is already on your list."
    after = await only_item(ctx.user_id)
    assert after.status == InboundStatus.held and after.accepted_at is None
    assert await drain() == 0


@pytest.mark.asyncio
async def test_counts_include_all_open_states_and_no_other_login(client, monkeypatch, *, mail):
    ctx, _msg = await _item(client, monkeypatch, "counts-states@example.com")
    # The builder stamps a fresh Message-ID on each delivery.
    for _ in range(5):
        await deliver(forward_with_text_attachment(sender=SENDER, text=LAB_TEXT), ctx.address)
    async with _db.SessionLocal() as session:
        rows = list(
            (
                await session.execute(
                    select(InboundMessage)
                    .where(InboundMessage.owner_user_id == ctx.user_id)
                    .order_by(InboundMessage.received_at)
                )
            ).scalars()
        )
        assert len(rows) == 6
        for row, state in zip(
            rows,
            ["ready", "held", "failed", "received", "processing", "policy_paused"],
            strict=True,
        ):
            row.status = InboundStatus(state)
        await session.commit()
    before = await _key_unwraps()
    resp = await client.get(f"/families/{ctx.unit_id}/inbox/counts", headers=auth(ctx.token))
    assert resp.status_code == 200 and resp.json() == {
        "ready": 1,
        "held": 1,
        "failed": 1,
        "processing": 2,
        "paused": 1,
    }
    assert await _key_unwraps() == before
    co = await add_co_member(
        client, ctx.token, ctx.unit_id, "counts-co@example.com", "member", mail=mail
    )
    resp = await client.get(f"/families/{ctx.unit_id}/inbox/counts", headers=auth(co))
    assert resp.status_code == 200 and resp.json() == {
        "ready": 0,
        "held": 0,
        "failed": 0,
        "processing": 0,
        "paused": 0,
    }


@pytest.mark.asyncio
async def test_unprocessed_item_detail_has_empty_summary_without_decryption(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "unprocessed@example.com")
    await deliver(forward_with_text_attachment(sender=SENDER, text=LAB_TEXT), ctx.address)
    msg = await only_item(ctx.user_id)
    before = await _key_unwraps()
    resp = await client.get(f"/families/{ctx.unit_id}/inbox/{msg.id}", headers=auth(ctx.token))
    assert resp.status_code == 200
    assert resp.json()["status"] == "received"
    assert resp.json()["from_address"] is None
    assert resp.json()["body_text"] == "" and resp.json()["parts"] == []
    assert await _key_unwraps() == before


@pytest.mark.asyncio
async def test_discard_during_processing_cannot_be_resurrected(client, monkeypatch):
    import asyncio

    from app.services import ai_queue
    from app.services.inbound_mail import process

    ctx = await setup_account(client, monkeypatch, "discard-race@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    await deliver(forward_with_text_attachment(sender=SENDER, text=LAB_TEXT), ctx.address)
    msg = await only_item(ctx.user_id)
    paused, resume = asyncio.Event(), asyncio.Event()

    async def suspended(*args):
        paused.set()
        await resume.wait()
        return []

    monkeypatch.setattr(process, "extract_free_text", suspended)
    task = asyncio.create_task(ai_queue.process_next_ai_job(_db.SessionLocal))
    try:
        await asyncio.wait_for(paused.wait(), timeout=15)
        assert (await only_item(ctx.user_id)).status == InboundStatus.processing
        resp = await client.post(
            f"/families/{ctx.unit_id}/inbox/{msg.id}/discard", headers=auth(ctx.token)
        )
        assert resp.status_code == 204
        resume.set()
        assert await asyncio.wait_for(task, timeout=15)
    finally:
        resume.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert (await only_item(ctx.user_id)).status == InboundStatus.discarded
    assert await payload_of(msg.id) == (None, None)
    rows = (
        await client.get(f"/families/{ctx.unit_id}/notifications", headers=auth(ctx.token))
    ).json()
    assert not [n for n in rows if n["kind"] in ("inbox", "inbox_held")]


@pytest.mark.asyncio
async def test_preview_invalid_mime_is_safe(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "mime-preview@example.com")
    await trust(ctx.user_id, SENDER)
    patch_trust(monkeypatch)
    raw = forward_with_text_attachment(sender=SENDER, subject="#private", text=LAB_TEXT)
    attachment_header = b"Content-Type: text/plain\n"
    assert raw.count(attachment_header) == 1
    raw = raw.replace(attachment_header, "Content-Type: application/☃\n".encode())
    await deliver(raw, ctx.address)
    await drain()
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.ready
    resp = await client.get(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/2", headers=auth(ctx.token)
    )
    assert resp.status_code == 200
    # The malformed type is filed as opaque bytes; the download is typed from its contents.
    assert resp.headers["content-type"] == "text/plain; charset=utf-8"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["content-disposition"].startswith("attachment;")
    assert resp.headers["cache-control"] == "no-store"
    assert b"Haemoglobin 14.2" in resp.content


# --- Attachment downloads re-split the whole email; closed budgets and two slots -------


@pytest.mark.asyncio
async def test_inbox_part_admission_charges_the_login_and_the_family():
    from fastapi import HTTPException

    from app.services.cost_admission import admit_inbox_part
    from tests.test_cost_admission import ScriptClient

    store = ScriptClient()
    family, user = uuid.uuid4(), uuid.uuid4()
    await admit_inbox_part(store, family, user)
    assert [call[2][:3] for call in store.calls] == [
        (f"rl:inbox-part:user:{user}", 30, 60_000),
        (f"rl:inbox-part:family:{family}", 60, 60_000),
    ]
    with pytest.raises(HTTPException) as over:
        await admit_inbox_part(ScriptClient(result=0), family, user)
    assert over.value.status_code == 429
    for down in (None, ScriptClient(failure=ConnectionError())):
        with pytest.raises(HTTPException) as refused:
            await admit_inbox_part(down, family, user)
        assert refused.value.status_code == 503


@pytest.mark.pg_race
@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_inbox_part_admission(pg_client, monkeypatch):
    """The reviewed rows' evidence: the real admission script on real Redis, through the
    real route. The per-login budget refuses before any decrypt or split, and before the
    family budget is charged."""
    import os

    from redis.asyncio import Redis

    from app.api import inbox as inbox_api
    from app.deps import get_redis
    from app.main import app
    from app.services.cost_admission import INBOX_PART_USER_LIMIT

    if not os.environ.get("DM_TEST_REDIS_URL"):
        pytest.skip("Disposable Redis not supplied (DM_TEST_REDIS_URL)")
    ctx, msg = await _item(pg_client, monkeypatch, f"inbox-part-{uuid.uuid4().hex}@example.com")
    detail = (
        await pg_client.get(f"/families/{ctx.unit_id}/inbox/{msg.id}", headers=auth(ctx.token))
    ).json()
    part_id = next(p["part_id"] for p in detail["parts"] if p["kind"] == "attachment")
    url = f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/{part_id}"
    user_key = f"rl:inbox-part:user:{ctx.user_id}"
    family_key = f"rl:inbox-part:family:{ctx.unit_id}"
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            first = await pg_client.get(url, headers=auth(ctx.token))
            assert first.status_code == 200, first.text
            assert await redis.hget(user_key, "count") == b"1"
            assert await redis.hget(family_key, "count") == b"1"
            assert 0 < await redis.pttl(user_key) <= 60_000
            await redis.hset(user_key, "count", INBOX_PART_USER_LIMIT)

            async def forbidden(*_args, **_kwargs):
                pytest.fail("work started after admission refused")

            monkeypatch.setattr(inbox_api, "load_summary", forbidden)
            monkeypatch.setattr(inbox_api, "split_isolated", forbidden)
            refused = await pg_client.get(url, headers=auth(ctx.token))
            assert refused.status_code == 429, refused.text
            assert refused.headers["Retry-After"] == "60"
            assert await redis.hget(user_key, "count") == str(INBOX_PART_USER_LIMIT).encode()
            assert await redis.hget(family_key, "count") == b"1"
        finally:
            await redis.delete(user_key, family_key)
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous


@pytest.mark.pg_race
@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_inbox_retry_admission(pg_client, monkeypatch):
    """ "Try again" decrypts the whole email, so it is charged to the attachment budgets through
    the real route and refused before any decrypt."""
    import os

    from redis.asyncio import Redis

    from app.api import inbox as inbox_api
    from app.deps import get_redis
    from app.main import app
    from app.services.cost_admission import INBOX_PART_USER_LIMIT

    if not os.environ.get("DM_TEST_REDIS_URL"):
        pytest.skip("Disposable Redis not supplied (DM_TEST_REDIS_URL)")
    ctx, msg = await _item(pg_client, monkeypatch, f"inbox-again-{uuid.uuid4().hex}@example.com")
    url = f"/families/{ctx.unit_id}/inbox/{msg.id}/retry"
    user_key = f"rl:inbox-part:user:{ctx.user_id}"
    family_key = f"rl:inbox-part:family:{ctx.unit_id}"
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(os.environ["DM_TEST_REDIS_URL"]) as redis:
        app.dependency_overrides[get_redis] = lambda: redis
        try:
            # Only an email that couldn't be read can be tried again; this one was.
            assert (await pg_client.post(url, headers=auth(ctx.token))).status_code == 409
            assert await redis.hget(user_key, "count") == b"1"
            assert await redis.hget(family_key, "count") == b"1"
            await redis.hset(user_key, "count", INBOX_PART_USER_LIMIT)

            async def forbidden(*_args, **_kwargs):
                pytest.fail("work started after admission refused")

            monkeypatch.setattr(inbox_api, "retry_item", forbidden)
            refused = await pg_client.post(url, headers=auth(ctx.token))
            assert refused.status_code == 429, refused.text
            assert refused.headers["Retry-After"] == "60"
        finally:
            await redis.delete(user_key, family_key)
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous


def test_the_attachment_route_is_reviewed_with_its_executed_budgets():
    """The route policy names the two closed budgets and the work slot that run, while
    the historical debt (no read-side bound on the stored input) stays claimed."""
    import json
    from pathlib import Path

    from app.config import Settings
    from scripts.limiter_policy import limiter_registry

    key = {"method": "GET", "path": "/families/{family_id}/inbox/{item_id}/parts/{part_id}"}
    review = json.loads(Path("tests/snapshots/route-policy-review.json").read_text())
    row = next(row for row in review["operations"] if row["key"] == key)
    assert row["limiter_ids"] == ["inbox.part.user", "inbox.part.family", "inbox.part.work"]
    assert {"body-limit", "decoded-limit"} <= set(row["legacy_cost_debt"]["missing_controls"])
    registry = limiter_registry(Settings())
    shape = {
        id: (d.key_source, d.ceiling, d.window_seconds, d.maximum_concurrency, d.outage_mode)
        for id, d in registry.items()
        if id.startswith("inbox.part.")
    }
    assert shape == {
        "inbox.part.user": ("user", 30, 60, None, "closed"),
        "inbox.part.family": ("family", 60, 60, None, "closed"),
        "inbox.part.work": ("process", None, None, 2, "closed"),
    }
    # The strict lane credits a real recorded admission, so the budgets name the real-Redis test.
    assert {ref.regression_node for ref in registry["inbox.part.user"].enforcement} == {
        "tests/test_inbox_api.py::test_inbox_part_admission",
        "tests/test_inbox_api.py::test_inbox_retry_admission",
    }


@pytest.mark.asyncio
async def test_a_refused_attachment_read_decrypts_and_splits_nothing(client, monkeypatch):
    from fastapi import HTTPException

    from app.api import inbox as inbox_api

    ctx, msg = await _item(client, monkeypatch, "inbox-part-budget@example.com")
    charged = []

    async def refuse(redis, family_id, user_id):
        charged.append((family_id, user_id))
        raise HTTPException(429, "Too many attempts.", headers={"Retry-After": "60"})

    async def never(*args, **kwargs):
        pytest.fail("work started after admission refused")

    monkeypatch.setattr(inbox_api, "admit_inbox_part", refuse)
    monkeypatch.setattr(inbox_api, "load_summary", never)
    monkeypatch.setattr(inbox_api, "split_isolated", never)
    resp = await client.get(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/2", headers=auth(ctx.token)
    )
    assert resp.status_code == 429
    assert charged == [(uuid.UUID(ctx.unit_id), ctx.user_id)]


@pytest.mark.asyncio
async def test_a_third_concurrent_attachment_split_is_refused(client, monkeypatch):
    from app.api import inbox as inbox_api

    ctx, msg = await _item(client, monkeypatch, "inbox-part-slots@example.com")
    url = f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/2"
    assert inbox_api._PART_SPLIT_SLOTS.acquire(blocking=False)
    assert inbox_api._PART_SPLIT_SLOTS.acquire(blocking=False)
    try:

        async def never(*args, **kwargs):
            pytest.fail("a refused request must not split")

        monkeypatch.setattr(inbox_api, "split_isolated", never)
        busy = await client.get(url, headers=auth(ctx.token))
        assert busy.status_code == 503
        assert busy.json()["detail"]["code"] == "resource_busy"
        assert busy.headers["Retry-After"] == "1"
    finally:
        inbox_api._PART_SPLIT_SLOTS.release()
        inbox_api._PART_SPLIT_SLOTS.release()


@pytest.mark.asyncio
async def test_a_cancelled_split_keeps_its_slot_until_the_child_ends(monkeypatch):
    """The slot is released only once the split's thread has finished, even when the request
    is cancelled (a disconnecting client)."""
    import asyncio
    import threading

    from app.services.inbound_mail import split_sandbox

    started, finish = threading.Event(), threading.Event()

    def slow(raw, include_data):
        started.set()
        finish.wait(5)
        return "done"

    monkeypatch.setattr(split_sandbox, "_split_blocking", slow)
    task = asyncio.create_task(split_sandbox.split_isolated(b"x", include_data=True))
    while not started.is_set():
        await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.sleep(0.05)
    assert not task.done()  # still waiting for the thread, so a held slot is still held
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
