"""ZIP policy, unlocked preparation, private filing and erase."""

from __future__ import annotations

import asyncio
import io
import json
import random
import struct
import uuid
import zipfile
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event, select

import app.db as _db
from app.config import get_settings
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.document import Document, DocumentCollection
from app.models.family_key import FamilyKey
from app.models.inbound_mail import InboundMessage, InboundStatus
from app.models.schedule import CalendarEvent
from app.models.user import User
from app.security import totp
from app.security.principal import Principal
from app.services import malware
from app.services.blobstore import FsBlobStore
from app.services.inbound_mail import filing, type_policy
from app.services.inbound_mail.constants import SCAN_MAX_FILE_BYTES, SCAN_MAX_TOTAL_BYTES
from app.services.inbound_mail.split_sandbox import split_isolated
from app.services.malware import ScanInconclusive
from tests.inbound_mail_fixtures import ics_request, plain_trusted_forward
from tests.inbound_mail_helpers import PASSWORD, auth, deliver, only_item, payload_of, register
from tests.inbound_mail_helpers import fake_clamd as fake_clamd
from tests.key_change_helpers import change_family_keys
from tests.test_inbound_hardening import _mail, _zip
from tests.test_inbox_filing import SENDER, _detail, _documents, _file, _ready


@pytest.mark.parametrize("extension", "html htm xhtml shtml mht mhtml svg svgz".split())
def test_web_document_members_are_allowed_but_loose_files_remain_blocked(extension):
    name = f"embedded.{extension}"
    assert type_policy.resolve_zip(_zip(name)).drop_reason is None
    assert type_policy.attachment_drop_reason(name, "application/octet-stream", b"test") == (
        "blocked_type"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize(
    ("filename", "content_type", "member"),
    [
        (
            "letter.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "word/media/image2.svg",
        ),
        (
            "slides.pptx",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "ppt/media/icon.svg",
        ),
    ],
    ids=["docx", "pptx"],
)
async def test_office_svg_images_survive_the_mime_policy(
    monkeypatch, sandbox, filename, content_type, member
):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    [part] = (
        await split_isolated(_mail(filename, _zip(member), content_type), include_data=True)
    ).parts
    assert part.kind == "attachment"
    assert part.drop_reason is None


@pytest.mark.parametrize("name", ["launch.js", "x.exe", "x.hta", "word/vbaProject.bin"])
def test_executable_and_vba_members_still_block_a_zip(name):
    assert type_policy.resolve_zip(_zip(name)).drop_reason == "blocked_type"


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", ["svg", "html"])
async def test_filing_refuses_unpacked_web_documents(client, monkeypatch, extension):
    ctx, msg = await _ready(
        client,
        monkeypatch,
        "review-unpack@example.com",
        _mail("bundle.zip", _zip(f"x.{extension}")),
    )
    await _detail(client, ctx, msg)  # the first reading re-seals the delivered copy
    before = await payload_of(msg.id)
    response = await _file(client, ctx, msg)
    assert response.status_code == 422
    assert await payload_of(msg.id) == before
    await _assert_no_filing_rows()


def _central_hit(name=b"sample.dat", size=60 * 1024 * 1024):
    fixed = bytearray(46)
    fixed[:4] = b"PK\x01\x02"
    struct.pack_into("<I", fixed, 24, size)
    struct.pack_into("<H", fixed, 28, len(name))
    return bytes(fixed) + name


def _local_hit(name=b"sample.dat"):
    fixed = bytearray(30)
    fixed[:4] = b"PK\x03\x04"
    struct.pack_into("<H", fixed, 26, len(name))
    return bytes(fixed) + name


def test_random_binary_with_uncorroborated_central_size_is_not_refused():
    noise = random.Random(80).randbytes(256 * 1024)  # noqa: S311 - deterministic synthetic bytes
    data = noise + _central_hit(size=0xFFFFFFFE)
    result = type_policy.resolve_zip(data)
    assert (result.largest_member, result.total_size) == (0, 0)
    assert not type_policy.zip_exceeds_scan_limits(data, SCAN_MAX_FILE_BYTES, SCAN_MAX_TOTAL_BYTES)


@pytest.mark.parametrize("local_name", [b"sample.dat", b"different.dat"])
@pytest.mark.parametrize("central_first", [False, True])
def test_size_corroboration_requires_the_exact_local_name(local_name, central_first):
    records = [_local_hit(local_name), _central_hit()]
    data = b"".join(reversed(records) if central_first else records)
    expected = local_name == b"sample.dat"
    assert type_policy.zip_exceeds_scan_limits(data, SCAN_MAX_FILE_BYTES, SCAN_MAX_TOTAL_BYTES) == (
        expected
    )


def test_uncorroborated_central_names_are_still_judged():
    assert type_policy.resolve_zip(_central_hit(b"launch.js")).drop_reason == "blocked_type"


@pytest.mark.asyncio
async def test_a_real_zip_with_a_60_mib_member_remains_inconclusive(fake_clamd):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("large.txt", bytes(60 * 1024 * 1024))
    with pytest.raises(ScanInconclusive):
        await malware.get_email_in_scanner().scan(buffer.getvalue())


async def _assert_no_filing_rows(*, item_state=None, blob_put=None):
    async with _db.SessionLocal() as session:
        for model in (Document, DocumentCollection, CalendarEvent):
            assert list((await session.scalars(select(model))).all()) == []
        if item_state is not None:
            current = (
                await session.execute(
                    select(*InboundMessage.__table__.c).where(InboundMessage.id == item_state.id)
                )
            ).one()
            assert current == item_state  # Includes status, tombstone and encrypted payloads.
    if blob_put is not None:
        blob_put.assert_not_awaited()


def _transaction_locks(monkeypatch):
    """SQLite has no advisory locks: emulate their transaction lifetime, not SQL work."""
    locks = {}
    held = {}

    async def acquire(session, family_id, *, blocking=False):
        owned = held.setdefault(session.sync_session, set())
        if family_id in owned:
            return True
        mutex = locks.setdefault(family_id, asyncio.Lock())
        if not blocking and mutex.locked():
            return False
        await mutex.acquire()
        await session.connection()  # same autobegin as Postgres's advisory-lock SELECT
        owned.add(family_id)

        def release(sync_session, transaction):
            if transaction.parent is None:
                for key in list(held[sync_session]):
                    held[sync_session].remove(key)
                    locks[key].release()

        if not session.info.get("test_lock_listener"):
            event.listen(session.sync_session, "after_transaction_end", release)
            session.info["test_lock_listener"] = True
        return True

    for module in (
        "app.services.inbound_mail.actions",
        "app.services.inbound_mail.receive",
        # The documents router locks through lock_source_egress_families, which takes the
        # plural helper; the plural calls this module-level singular.
        "app.security.locks",
        "app.services.documents",
        "app.security.rotation",
    ):
        monkeypatch.setattr(f"{module}.acquire_family_crypto_lock", acquire)
    return held


def _pause_split(monkeypatch):
    entered, resume = asyncio.Event(), asyncio.Event()
    original = filing.split_isolated

    async def split(*args, **kwargs):
        entered.set()
        await resume.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(filing, "split_isolated", split)
    return entered, resume


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["receive", "upload"])
async def test_family_receive_and_upload_proceed_while_filing_splits(
    client, monkeypatch, operation
):
    ctx, msg = await _ready(client, monkeypatch, "review-concurrent@example.com")
    _transaction_locks(monkeypatch)
    entered, resume = _pause_split(monkeypatch)
    task = asyncio.create_task(_file(client, ctx, msg))
    other = None
    try:
        await asyncio.wait_for(entered.wait(), 10)
        if operation == "receive":
            other = asyncio.create_task(deliver(plain_trusted_forward(sender=SENDER), ctx.address))
        else:
            other = asyncio.create_task(
                client.post(
                    f"/families/{ctx.unit_id}/documents",
                    data={"member_id": ctx.self_id, "document_type": "other"},
                    files={"file": ("other.txt", b"synthetic", "text/plain")},
                    headers=auth(ctx.token),
                )
            )
        result = await asyncio.wait_for(asyncio.shield(other), 2)
        assert result.accepted == 1 if operation == "receive" else result.status_code == 201
    finally:
        resume.set()
        response = await asyncio.wait_for(task, 15)
        if other is not None:
            await asyncio.wait_for(other, 15)
    assert response.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["rotation", "discard", "summary"])
async def test_filing_revalidates_after_unlocked_preparation(client, monkeypatch, tmp_path, change):
    ctx, msg = await _ready(client, monkeypatch, "review-fence@example.com")
    await _detail(client, ctx, msg)  # the first reading re-seals the delivered copy
    before = await payload_of(msg.id)
    # The client fixture keeps its SQLite file in tmp_path, so the store gets its own directory.
    blob_dir = tmp_path / "blobs"
    store = FsBlobStore(str(blob_dir))
    blob_put = AsyncMock(wraps=store.put)
    monkeypatch.setattr(store, "put", blob_put)
    monkeypatch.setattr("app.services.documents.get_blob_store", lambda: store)
    access_stmt = select(AuditLog.id, AuditLog.reason).where(
        AuditLog.family_id == uuid.UUID(ctx.unit_id),
        AuditLog.actor_type == ActorType.user,
        AuditLog.actor_id == str(ctx.user_id),
        AuditLog.action == AuditAction.key_unwrap,
    )
    async with _db.SessionLocal() as session:
        prior_access = dict((await session.execute(access_stmt)).all())
    entered, resume = _pause_split(monkeypatch)
    task = asyncio.create_task(_file(client, ctx, msg))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        async with _db.SessionLocal() as session:
            phase1_access = {
                audit_id: reason
                for audit_id, reason in await session.execute(access_stmt)
                if audit_id not in prior_access
            }
        # The login's own names and the raw and summary decryptions are audited before phase 2;
        # request-scoped aggregation retains their count in one access row.
        assert list(phase1_access.values()) == ["3 key unwraps"]
        if change == "rotation":
            async with _db.SessionLocal() as session:
                await change_family_keys(session, uuid.UUID(ctx.unit_id), Principal.worker("test"))
                await session.commit()
        elif change == "discard":
            response = await client.post(
                f"/families/{ctx.unit_id}/inbox/{msg.id}/discard", headers=auth(ctx.token)
            )
            assert response.status_code == 204
        else:
            from app.schemas.inbound_mail import InboundSummary
            from app.security.boundary import open_family_cipher
            from app.services.inbound_mail.process import encrypt_summary

            async with _db.SessionLocal() as session:
                row = await session.get(InboundMessage, msg.id)
                async with open_family_cipher(
                    session, row.family_id, Principal.worker("test"), reason="test summary change"
                ) as cipher:
                    row.summary_ciphertext = encrypt_summary(cipher, row, InboundSummary())
                await session.commit()
        async with _db.SessionLocal() as session:
            item_state = (
                await session.execute(
                    select(*InboundMessage.__table__.c).where(InboundMessage.id == msg.id)
                )
            ).one()
    finally:
        resume.set()
        response = await asyncio.wait_for(task, 15)
    assert response.status_code == 409
    await _assert_no_filing_rows(item_state=item_state, blob_put=blob_put)
    assert not any(path.is_file() for path in blob_dir.rglob("*"))
    async with _db.SessionLocal() as session:
        access_after = dict((await session.execute(access_stmt)).all())
    assert {audit_id: access_after.get(audit_id) for audit_id in phase1_access} == phase1_access
    assert (await only_item(ctx.user_id)).status == (
        InboundStatus.discarded if change == "discard" else InboundStatus.ready
    )
    if change == "rotation":
        assert await payload_of(msg.id) != before
        async with _db.SessionLocal() as session:
            assert (
                await session.scalar(
                    select(FamilyKey.key_version).where(
                        FamilyKey.family_id == uuid.UUID(ctx.unit_id)
                    )
                )
                == 2
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["add", "update"])
async def test_private_filing_refuses_calendar_writes_without_mutation(client, monkeypatch, action):
    ctx, msg = await _ready(
        client, monkeypatch, "review-private@example.com", ics_request(sender=SENDER)
    )
    proposal = (await _detail(client, ctx, msg))["proposals"][0]
    before = await payload_of(msg.id)
    response = await _file(
        client,
        ctx,
        msg,
        private=True,
        appointments=[{"proposal_id": proposal["proposal_id"], "action": action}],
    )
    assert (response.status_code, response.json().get("detail")) == (
        422,
        "A private item can't add or change appointments.",
    )
    assert await payload_of(msg.id) == before
    await _assert_no_filing_rows()
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready


@pytest.mark.asyncio
async def test_private_filing_with_every_proposal_skipped_works(client, monkeypatch):
    ctx, msg = await _ready(
        client, monkeypatch, "review-private-skip@example.com", ics_request(sender=SENDER)
    )
    proposals = (await _detail(client, ctx, msg))["proposals"]
    response = await _file(
        client,
        ctx,
        msg,
        private=True,
        appointments=[{"proposal_id": p["proposal_id"], "action": "skip"} for p in proposals],
    )
    assert response.status_code == 200
    assert response.json()["event_ids"] == []
    assert all(d.exclude_from_processing for d in await _documents(response.json()["document_ids"]))


@pytest.mark.asyncio
async def test_erase_locks_family_before_consuming_a_recovery_code(client, monkeypatch):
    from app.api import family_erase as endpoint
    from app.services.erasure import cut

    token, family, _member, user_id = await register(client, "review-erase@example.com")
    family_id = uuid.UUID(family)
    code = "test-erase-recovery-code"
    async with _db.SessionLocal() as session:
        user = await session.get(User, user_id)
        user.totp_enabled = True
        user.totp_recovery = json.dumps([totp.hash_recovery_code(code)])
        await session.commit()

    acquired, dirty_at_lock, writes = set(), [], []
    original = cut.acquire_family_crypto_lock

    async def lock(session, family_id, *, blocking=False):
        if family_id not in acquired:
            dirty_at_lock.extend(u.id for u in session.dirty if isinstance(u, User))
        result = await original(session, family_id, blocking=blocking)
        acquired.add(family_id)
        return result

    def write(connection, cursor, statement, parameters, context, executemany):
        if context.compiled is not None and context.compiled.isupdate:
            if context.compiled.statement.table.name == User.__tablename__:
                writes.append(family_id in acquired)

    monkeypatch.setattr(cut, "acquire_family_crypto_lock", lock)
    # The endpoint must take the same lock before _consume_2fa can dirty User.
    monkeypatch.setattr(endpoint, "acquire_family_crypto_lock", lock)
    engine = _db.SessionLocal.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", write)
    try:
        response = await client.post(
            f"/families/{family}/erase",
            json={"password": PASSWORD, "totp_code": code, "confirm": "DELETE"},
            headers=auth(token),
        )
    finally:
        event.remove(engine, "before_cursor_execute", write)
    assert response.status_code == 202
    assert writes and all(writes)
    assert not dirty_at_lock, "recovery consumption dirtied User before taking the family lock"
    async with _db.SessionLocal() as session:
        assert (await session.get(User, user_id)).totp_recovery == "[]"
