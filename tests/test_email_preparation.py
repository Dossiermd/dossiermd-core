"""Email-in shares child admission without partial filing effects."""

from __future__ import annotations

import hashlib
import uuid
import zipfile
from email.message import EmailMessage
from email.utils import make_msgid

import pytest
from sqlalchemy import select

import app.db as _db
from app.config import get_settings
from app.models.ai_job import AiJob
from app.models.document import Document, DocumentCollection, DocumentType
from app.models.inbound_mail import InboundStatus
from app.models.schedule import CalendarEvent
from app.services.blobstore import FsBlobStore
from app.services.inbound_mail import filing
from tests.inbound_mail_helpers import auth, only_item, payload_of
from tests.test_document_password import _encrypted_pdf
from tests.test_inbox_filing import SENDER, _detail, _documents, _file, _ready, _zip_forward
from tests.zip_fixtures import nested_zip_chain, overlapping_zip, zip_bytes

pytestmark = pytest.mark.asyncio


def _forward(*parts: tuple[str, bytes, str], private=False) -> bytes:
    message = EmailMessage()
    message["From"] = SENDER
    message["Message-ID"] = make_msgid(domain="example.com")
    message["Subject"] = "#private" if private else "Synthetic preparation fixtures"
    message.set_content("Files")
    for filename, data, content_type in parts:
        maintype, subtype = content_type.split("/", 1)
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return message.as_bytes()


def _lines(size: int) -> bytes:
    """`size` bytes of text in 1 KiB lines: lab-candidate admission refuses one line over 64 KiB."""
    return (b"x" * 1023 + b"\n") * (size // 1024)


def _filesystem(monkeypatch, tmp_path):
    """The blob root: its own directory, because the client fixture keeps client.db in tmp_path."""
    root = tmp_path / "blobs"
    settings = get_settings()
    monkeypatch.setattr(settings, "blob_backend", "fs")
    monkeypatch.setattr(settings, "blob_fs_root", str(root))
    return root


def _observe_filing(monkeypatch):
    """Observe real filing collaborators after processing/preview has completed."""
    effects = {"store": [], "blob": [], "scan": [], "parse": []}
    store, put, parse, scanner_factory = (
        filing.store_documents,
        FsBlobStore.put,
        filing.dispatch_document_parse,
        filing.get_email_in_scanner,
    )

    async def stored(*args, **kwargs):
        effects["store"].append(tuple(f.filename for f in kwargs["files"]))
        return await store(*args, **kwargs)

    async def blob_written(self, ref, data):
        effects["blob"].append(ref)
        return await put(self, ref, data)

    async def parsed(dispatcher, session, document):
        effects["parse"].append(document.id)
        return await parse(dispatcher, session, document)

    class ObservedScanner:
        async def scan(self, data, filename):
            effects["scan"].append(data)
            return await scanner_factory().scan(data, filename)

    monkeypatch.setattr(filing, "store_documents", stored)
    monkeypatch.setattr(FsBlobStore, "put", blob_written)
    monkeypatch.setattr(filing, "dispatch_document_parse", parsed)
    monkeypatch.setattr(filing, "get_email_in_scanner", ObservedScanner)
    return effects


async def _snapshot(ctx, msg, root):
    family_id = uuid.UUID(ctx.unit_id)
    async with _db.SessionLocal() as session:
        documents = (
            await session.execute(
                select(
                    Document.id,
                    Document.storage_backend,
                    Document.storage_ref,
                    Document.scan_status,
                    Document.parse_status,
                )
                .where(Document.family_id == family_id)
                .order_by(Document.id)
            )
        ).all()
        collections = (
            await session.execute(
                select(DocumentCollection.id).where(DocumentCollection.family_id == family_id)
            )
        ).all()
        jobs = (
            await session.execute(
                select(AiJob.id, AiJob.kind, AiJob.status, AiJob.payload)
                .where(AiJob.family_id == family_id)
                .order_by(AiJob.id)
            )
        ).all()
        events = (
            await session.execute(
                select(CalendarEvent.id, CalendarEvent.status)
                .where(CalendarEvent.family_id == family_id)
                .order_by(CalendarEvent.id)
            )
        ).all()
    blobs = {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).digest()
        for path in root.rglob("*")
        if path.is_file()
    }
    return documents, collections, jobs, events, blobs, await payload_of(msg.id)


async def _unchanged(ctx, msg, root, before, effects, *, outer_scans=()):
    assert await _snapshot(ctx, msg, root) == before
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    assert effects == {"store": [], "blob": [], "scan": list(outer_scans), "parse": []}


@pytest.mark.parametrize("parts", ["loose_and_zip", "two_loose"])
async def test_email_selected_parts_share_one_total_before_any_filing_effect(
    client, monkeypatch, tmp_path, parts
):
    root = _filesystem(monkeypatch, tmp_path)
    payload = _lines(600 * 1024)
    second = ("second.txt", payload, "text/plain")
    outer_scans = ()
    if parts == "loose_and_zip":
        archive = zip_bytes({"second.txt": payload}, compression=zipfile.ZIP_DEFLATED)
        second = ("second.zip", archive, "application/zip")
        outer_scans = (archive,)
    ctx, msg = await _ready(
        client,
        monkeypatch,
        f"email-total-{parts}@example.com",
        _forward(("first.txt", payload, "text/plain"), second),
    )
    await _detail(client, ctx, msg)
    monkeypatch.setattr(get_settings(), "max_unpacked_mb", 1)
    effects = _observe_filing(monkeypatch)
    before = await _snapshot(ctx, msg, root)
    response = await _file(client, ctx, msg, keep_email=False)
    assert response.status_code == 413, response.text
    assert response.json()["detail"]["code"] == "input_limit_exceeded"
    await _unchanged(ctx, msg, root, before, effects, outer_scans=outer_scans)


async def test_email_password_growth_uses_the_remaining_shared_output_budget(
    client, monkeypatch, tmp_path
):
    from app.services import decrypt

    root = _filesystem(monkeypatch, tmp_path)
    payload = _lines(600 * 1024)
    protected = _encrypted_pdf("secret")
    ctx, msg = await _ready(
        client,
        monkeypatch,
        "email-growth@example.com",
        _forward(
            ("first.txt", payload, "text/plain"), ("locked.pdf", protected, "application/pdf")
        ),
    )
    detail = await _detail(client, ctx, msg)
    part = next(p for p in detail["parts"] if p["filename"] == "locked.pdf")
    assert part["password_needed"]
    remaining = []

    def grown_pdf(data, password, *, max_output_bytes):
        assert data == protected and password == "secret"
        remaining.append(max_output_bytes)
        # A controlled child primitive exercises the real output sink and budget path.
        output = decrypt._BudgetedSink(max_output_bytes)
        output.write(payload)
        return output.getvalue()

    monkeypatch.setattr(decrypt, "_decrypt_pdf", grown_pdf)
    monkeypatch.setattr(get_settings(), "max_unpacked_mb", 1)
    effects = _observe_filing(monkeypatch)
    before = await _snapshot(ctx, msg, root)
    response = await _file(
        client,
        ctx,
        msg,
        keep_email=False,
        parts=[{"part_id": part["part_id"], "password": "secret"}],
    )
    assert response.status_code == 413, response.text
    assert response.json()["detail"]["code"] == "input_limit_exceeded"
    assert remaining == [1024**2 - len(payload)]
    await _unchanged(ctx, msg, root, before, effects)


@pytest.mark.parametrize("parts", ["loose_and_zip", "two_loose"])
async def test_email_exact_shared_total_is_accepted(client, monkeypatch, parts):
    payload = _lines(512 * 1024)
    second = ("second.txt", payload, "text/plain")
    if parts == "loose_and_zip":
        second = (
            "second.zip",
            zip_bytes({"second.txt": payload}, compression=zipfile.ZIP_DEFLATED),
            "application/zip",
        )
    ctx, msg = await _ready(
        client,
        monkeypatch,
        f"email-exact-{parts}@example.com",
        _forward(("first.txt", payload, "text/plain"), second),
    )
    await _detail(client, ctx, msg)
    monkeypatch.setattr(get_settings(), "max_unpacked_mb", 1)
    response = await _file(client, ctx, msg, keep_email=False, private=True)
    assert response.status_code == 200, response.text
    documents = await _documents(response.json()["document_ids"])
    assert len(documents) == 2
    assert sum(doc.size_bytes for doc in documents) == 1024**2


async def test_email_selected_document_types_follow_source_parts_after_zip_expansion(
    client, monkeypatch
):
    archive = zip_bytes({"first.txt": b"first", "second.txt": b"second"})
    ctx, msg = await _ready(
        client,
        monkeypatch,
        "email-source-types@example.com",
        _forward(
            ("ignored.txt", b"excluded", "text/plain"),
            ("study.zip", archive, "application/zip"),
            ("last.txt", b"last", "text/plain"),
        ),
    )
    parts = {p["filename"]: p["part_id"] for p in (await _detail(client, ctx, msg))["parts"]}
    monkeypatch.setattr(get_settings(), "max_zip_files", 3)
    response = await _file(
        client,
        ctx,
        msg,
        keep_email=False,
        parts=[
            {"part_id": parts["last.txt"], "document_type": "prescription"},
            {"part_id": parts["ignored.txt"], "include": False},
            {"part_id": parts["study.zip"], "document_type": "imaging"},
        ],
    )
    assert response.status_code == 200, response.text
    documents = await _documents(response.json()["document_ids"])
    assert {doc.filename: doc.document_type for doc in documents} == {
        "first.txt": DocumentType.imaging,
        "second.txt": DocumentType.imaging,
        "last.txt": DocumentType.prescription,
    }
    assert all(doc.collection_id is None for doc in documents)


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
@pytest.mark.parametrize("depth", [64, 256])
async def test_email_clean_nested_corpus_stays_one_opaque_file(
    client, monkeypatch, tmp_path, compression, depth
):
    _filesystem(monkeypatch, tmp_path)
    outer, inner = nested_zip_chain(depth=depth, compression=compression)
    ctx, msg = await _ready(
        client,
        monkeypatch,
        f"email-nested-{compression}-{depth}@example.com",
        _forward(("outer.zip", outer, "application/zip"), private=True),
    )
    await _detail(client, ctx, msg)
    effects = _observe_filing(monkeypatch)
    response = await _file(client, ctx, msg, keep_email=False)
    assert response.status_code == 200, response.text
    [document] = await _documents(response.json()["document_ids"])
    assert document.filename == "inner.zip"
    assert document.size_bytes == len(inner)
    assert document.exclude_from_processing and document.collection_id is None
    downloaded = await client.get(
        f"/families/{ctx.unit_id}/documents/{document.id}/content", headers=auth(ctx.token)
    )
    assert downloaded.status_code == 200 and downloaded.content == inner
    assert len(effects["store"]) == len(effects["blob"]) == 1
    assert effects["scan"] == [outer, inner]
    assert effects["parse"] == []


@pytest.mark.parametrize(
    "case", ["shared_local_offset", "partial_data_overlap", "central_directory_alias"]
)
async def test_email_physical_overlap_corpus_refuses_without_filing_effects(
    client, monkeypatch, tmp_path, case
):
    root = _filesystem(monkeypatch, tmp_path)
    archive = overlapping_zip(case)
    ctx, msg = await _ready(
        client, monkeypatch, f"email-overlap-{case}@example.com", _zip_forward(archive)
    )
    await _detail(client, ctx, msg)
    effects = _observe_filing(monkeypatch)
    before = await _snapshot(ctx, msg, root)
    response = await _file(client, ctx, msg, keep_email=False)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "invalid_archive"
    await _unchanged(ctx, msg, root, before, effects, outer_scans=(archive,))


async def test_email_nested_member_rechecks_policy_before_storing_or_scanning_decoded_bytes(
    client, monkeypatch, tmp_path
):
    root = _filesystem(monkeypatch, tmp_path)
    inner = zip_bytes({"blocked.exe": b"synthetic executable"})
    outer = zip_bytes({"inner.zip": inner}, compression=zipfile.ZIP_DEFLATED)
    ctx, msg = await _ready(
        client,
        monkeypatch,
        "email-nested-policy@example.com",
        _forward(("outer.zip", outer, "application/zip"), private=True),
    )
    await _detail(client, ctx, msg)
    effects = _observe_filing(monkeypatch)
    before = await _snapshot(ctx, msg, root)
    response = await _file(client, ctx, msg, keep_email=False)
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == "Blocked: it may contain files that run code"
    await _unchanged(ctx, msg, root, before, effects, outer_scans=(outer,))
