"""The portable archive and move-out respect scan state.

Export writes a file's bytes only while it is servable, and every data row still carries its
``scan_status`` (a file left out has no ``file_path``). Import and move-out store every file
they re-create as a NEW upload: ``pending`` with a scanner configured, then queued for scanning
— never the source archive's own verdict.
"""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from uuid import UUID

import pytest
from sqlalchemy import select

import app.db as _appdb
from app.config import get_settings
from app.deps import get_dispatcher
from app.export.portable import build_portable_archive, import_portable_archive
from app.main import app
from app.models.document import Document, ScanStatus
from app.models.family import FamilyMember
from app.security.principal import Principal
from app.security.tno_metadata import hydrate_document_names
from app.tasks import InlineDispatcher
from tests.quota_cases import family_owner
from tests.recent_auth_cases import proof_headers
from tests.restore_helpers import backup_bytes, pack_backup, restore_in_scope, unpack_backup
from tests.source_roots import python_sources
from tests.test_portable import PNG
from tests.test_scaling_moveout import _claim_teen
from tests.test_scaling_moveout import _ctx as _owner_ctx
from tests.test_scan_gate import _block, _set
from tests.test_viewer_emit import shard_payload


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str) -> tuple[str, str, str]:
    from tests.test_malware_scan import _ctx as ctx

    return await ctx(client, email)


async def _upload(client, token, unit, member, name: str, body: bytes, *, private=False) -> str:
    r = await client.post(
        f"/families/{unit}/documents",
        data={
            "member_id": member,
            "document_type": "other",
            "exclude_from_processing": str(private).lower(),
        },
        files={"file": (name, body, "application/pdf")},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()[0]["id"]


async def _photo(client, token, unit, member) -> None:
    r = await client.put(
        f"/families/{unit}/members/{member}/photo",
        files={"file": ("me.png", PNG, "image/png")},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text


class ScanRecorder(InlineDispatcher):
    """The inline dispatcher, except a scan is only recorded: rows stay as stored."""

    def __init__(self) -> None:
        self.scans: list[tuple[str, uuid.UUID]] = []

    async def scan_file(self, session, kind, file_id, *, scanner) -> None:
        self.scans.append((kind, file_id))


# --- export ---------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_export_writes_bytes_only_for_servable_files(client):
    token, unit, self_id = await _ctx(client, "scan-export@example.com")
    clean = await _upload(client, token, unit, self_id, "clean.pdf", b"%PDF-1.4 clean")
    pending = await _upload(client, token, unit, self_id, "pending.pdf", b"%PDF-1.4 pending")
    blocked = await _upload(client, token, unit, self_id, "blocked.pdf", b"%PDF-1.4 blocked")
    await _photo(client, token, unit, self_id)
    await _set(Document, UUID(clean), scan_status=ScanStatus.clean)
    await _set(Document, UUID(pending), scan_status=ScanStatus.pending)
    await _block("document", UUID(blocked))
    await _set(FamilyMember, UUID(self_id), photo_scan_status=ScanStatus.pending)

    resp = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
    )
    assert resp.status_code == 200, resp.text
    z = zipfile.ZipFile(io.BytesIO(resp.content))
    names = z.namelist()

    files = [n for n in names if n.startswith("documents/") and not n.endswith("/")]
    assert files == [f"documents/{self_id}/{clean}.pdf"]
    assert z.read(files[0]) == b"%PDF-1.4 clean"
    assert not [n for n in names if n.startswith("photos/")]

    rows = {d["id"]: d for d in json.loads(z.read("data/documents.json"))}
    assert {rows[i]["scan_status"] for i in (clean, pending, blocked)} == {
        "clean",
        "pending",
        "blocked",
    }
    assert rows[clean]["file_path"] == files[0]
    assert rows[pending]["file_path"] is None
    assert rows[blocked]["file_path"] is None
    me = next(m for m in json.loads(z.read("data/members.json")) if m["id"] == self_id)
    assert me["photo_scan_status"] == "pending"
    assert me["photo_path"] is None

    # The viewer's shard rows carry the real state, not a hard-coded "not_scanned".
    shard = shard_payload(z.read("viewer/data/documents-000.js").decode(), "documents")
    by_id = {r["id"]: r for r in shard["rows"]}
    assert by_id[pending]["scan_status"] == "pending"
    assert by_id[blocked]["scan_status"] == "blocked"
    assert by_id[clean]["scan_status"] == "clean"


async def _synthetic_document(family: str, member: str, name: str) -> uuid.UUID:
    """A parsed text document stored straight through the boundary (the lifecycle fixture's
    shape), so a saved explanation can be built over it."""
    from app.models.document import DocumentType, ParseStatus
    from app.security.boundary import open_family_cipher

    async with _appdb.SessionLocal() as session:
        doc = Document(
            id=uuid.uuid4(),
            family_id=UUID(family),
            member_id=UUID(member),
            filename=name,
            content_type="text/plain",
            size_bytes=6,
            document_type=DocumentType.other,
            parse_status=ParseStatus.parsed,
        )
        async with open_family_cipher(
            session, UUID(family), Principal.worker("fixture"), reason="synthetic document"
        ) as cipher:
            doc.content_ciphertext = cipher.encrypt(
                b"source", context=doc.aad_context("content_ciphertext")
            )
            doc.text_ciphertext = cipher.encrypt_str(
                "source", context=doc.aad_context("text_ciphertext")
            )
            doc.extraction_metadata_ciphertext = cipher.encrypt_str(
                '{"method":"native","completeness":"complete"}',
                context=doc.aad_context("extraction_metadata_ciphertext"),
            )
        session.add(doc)
        await session.commit()
        return doc.id


async def _explained_family(client):
    """One family holding a saved explanation over a PENDING document and one over a BLOCKED
    document. Returns (ctx, pending_id, blocked_id).

    The blocked one is a HISTORICAL copy (imported from another family): a live explanation
    over a since-blocked file is already left out of an export by the explanation freshness
    check (its source text is gone, so the revision no longer matches) — record-explanation
    semantics, not the scan gate's. A historical copy is retained whatever its source does."""
    from app.schemas.record_explanations import SourceRef
    from tests.test_record_explanation_lifecycle import _persist, _setup
    from tests.test_scaling_backup import _ctx as backup_ctx

    origin, origin_uid, first = await _setup(client, kind="document")
    async with _appdb.SessionLocal() as session:
        await _persist(session, origin, origin_uid, first)
        await session.commit()
    ctx = await backup_ctx(client, f"explained-{uuid.uuid4()}@example.com")
    uid = UUID((await client.get("/me", headers=_auth(ctx[0]))).json()["id"])
    await _import(
        await _portable(origin[1], origin_uid), ctx[1]
    )  # → a historical copy over its doc
    async with _appdb.SessionLocal() as session:
        blocked = (
            await session.scalars(select(Document.id).where(Document.family_id == UUID(ctx[1])))
        ).one()
    pending = await _synthetic_document(ctx[1], ctx[2], "second.txt")
    async with _appdb.SessionLocal() as session:
        await _persist(session, ctx, uid, SourceRef(kind="document", id=pending))
        await session.commit()
    await _set(Document, pending, scan_status=ScanStatus.pending)
    await _block("document", blocked)
    return ctx, pending, blocked


async def _portable(family: str, user_id: UUID) -> bytes:
    async with _appdb.SessionLocal() as session:
        spool, _ = await build_portable_archive(session, UUID(family), Principal.user(str(user_id)))
        try:
            return spool.read()
        finally:
            spool.close()


def _rewrite_documents(blob: bytes, change) -> bytes:
    """The same archive with ``change(row)`` applied to every data/documents.json row."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "data/documents.json":
                rows = json.loads(data)
                for row in rows:
                    change(row)
                data = json.dumps(rows).encode()
            dst.writestr(item, data)
    return out.getvalue()


async def _import(blob: bytes, target: str):
    async with _appdb.SessionLocal() as session:
        outcome = await import_portable_archive(
            session,
            UUID(target),
            blob,
            Principal.worker("portable-test"),
            dispatcher=InlineDispatcher(),
            actor_user_id=await family_owner(UUID(target)),
        )
        await session.commit()
    return outcome


@pytest.mark.asyncio
async def test_explanations_over_unexported_files_stay_in_the_archive(client):
    """Explanations are copy of record: the archive and its viewer keep every one, even
    over a document whose bytes stayed behind."""
    ctx, pending, blocked = await _explained_family(client)
    user_id = UUID((await client.get("/me", headers=_auth(ctx[0]))).json()["id"])
    blob = await _portable(ctx[1], user_id)
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        saved = json.loads(z.read("data/record_explanations.json"))
        shard = shard_payload(
            z.read("viewer/data/record_explanations-000.js").decode(), "record_explanations"
        )
        rows = {d["id"]: d for d in json.loads(z.read("data/documents.json"))}
    sources = {link["source"]["id"] for e in saved for link in e["links"]}
    assert sources == {str(pending), str(blocked)}
    assert len(shard["rows"]) == 2
    assert rows[str(pending)]["file_path"] is None
    assert rows[str(blocked)]["scan_status"] == "blocked"


@pytest.mark.asyncio
async def test_import_keeps_explanations_over_unexported_files(client):
    from app.models.record_explanation import RecordExplanation, RecordExplanationSource
    from tests.test_scaling_backup import _ctx as backup_ctx

    ctx, _, _ = await _explained_family(client)
    user_id = UUID((await client.get("/me", headers=_auth(ctx[0]))).json()["id"])
    target = await backup_ctx(client, f"target-{uuid.uuid4()}@example.com")
    outcome = await _import(await _portable(ctx[1], user_id), target[1])
    assert outcome.counts["record_explanations"] == 2
    # Both documents arrive as metadata only (no bytes, file_available false).
    assert outcome.counts["documents"] == 2
    async with _appdb.SessionLocal() as session:
        imported = list(
            await session.scalars(select(Document).where(Document.family_id == UUID(target[1])))
        )
        cited = set(
            await session.scalars(
                select(RecordExplanationSource.source_id)
                .join(
                    RecordExplanation,
                    RecordExplanation.id == RecordExplanationSource.explanation_id,
                )
                .where(RecordExplanation.family_id == UUID(target[1]))
            )
        )
    assert {(d.file_available, d.scan_status) for d in imported} == {
        (False, ScanStatus.pending),
        (False, ScanStatus.blocked),
    }
    assert cited == {d.id for d in imported}


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True])
async def test_an_event_keeps_its_link_to_a_document_without_its_file(client, private):
    from app.models.schedule import CalendarEvent
    from tests.test_scaling_backup import _ctx as backup_ctx

    token, unit, self_id = await _ctx(client, f"scan-event-{private}@example.com")
    letter = b"%PDF-1.4 letter"
    doc = await _upload(client, token, unit, self_id, "letter.pdf", letter, private=private)
    made = await client.post(
        f"/families/{unit}/events",
        json={
            "member_id": self_id,
            "event_type": "appointment",
            "title": "Clinic",
            "scheduled_for": "2026-09-07",
        },
        headers=_auth(token),
    )
    assert made.status_code == 201, made.text
    # The create API takes neither value.
    await _set(
        CalendarEvent,
        UUID(made.json()["id"]),
        document_id=UUID(doc),
        exclude_from_processing=private,
    )
    await _set(Document, UUID(doc), scan_status=ScanStatus.pending)
    user_id = UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    target = await backup_ctx(client, f"scan-event-dst-{private}@example.com")
    await _import(await _portable(unit, user_id), target[1])
    async with _appdb.SessionLocal() as session:
        document = (
            await session.scalars(select(Document).where(Document.family_id == UUID(target[1])))
        ).one()
        event = (
            await session.scalars(
                select(CalendarEvent).where(CalendarEvent.family_id == UUID(target[1]))
            )
        ).one()
    assert not document.file_available
    assert event.document_id == document.id
    assert document.exclude_from_processing is event.exclude_from_processing is private


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tamper",
    [
        # The bytes are gone but the row still names a path: a damaged archive.
        lambda row: row.update(file_path=f"documents/x/{row['id'][:8]}-gone.txt"),
        # No path, yet the row says the file was servable: also damage, not scan state.
        lambda row: row.update(scan_status="clean"),
    ],
    ids=["path-kept", "servable-without-path"],
)
async def test_a_damaged_archive_still_refuses_an_explanation_without_its_file(client, tamper):
    from tests.test_scaling_backup import _ctx as backup_ctx

    ctx, _, _ = await _explained_family(client)
    user_id = UUID((await client.get("/me", headers=_auth(ctx[0]))).json()["id"])
    target = await backup_ctx(client, f"target-{uuid.uuid4()}@example.com")
    blob = _rewrite_documents(await _portable(ctx[1], user_id), tamper)
    with pytest.raises(ValueError, match="source is unavailable"):
        await _import(blob, target[1])


@pytest.mark.asyncio
async def test_a_file_blocked_mid_export_refuses_stale_archive_then_retries(client, monkeypatch):
    """Source changes refuse the prepared archive; a fresh copy omits bytes."""
    from sqlalchemy import update

    from app.services import file_snapshot

    token, unit, self_id = await _ctx(client, "scan-race@example.com")
    doc = await _upload(client, token, unit, self_id, "late.pdf", b"%PDF-1.4 late")
    await _photo(client, token, unit, self_id)
    real_capture = file_snapshot.capture_servable_file

    async def blocked_after_copy(session, **kwargs):
        snapshot = await real_capture(session, **kwargs)
        if kwargs["kind"] == "document":
            await session.execute(
                update(Document)
                .where(Document.id == snapshot.file_id)
                .values(scan_status=ScanStatus.blocked, content_ciphertext=b"", size_bytes=0)
            )
        else:
            await session.execute(
                update(FamilyMember)
                .where(FamilyMember.id == snapshot.file_id)
                .values(photo_scan_status=ScanStatus.blocked, photo_ciphertext=None)
            )
        return snapshot

    monkeypatch.setattr(file_snapshot, "capture_servable_file", blocked_after_copy)
    resp = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
    )
    assert resp.status_code == 409, resp.text
    assert resp.json() == {
        "detail": "The record changed while preparing the archive. Please try again."
    }
    monkeypatch.setattr(file_snapshot, "capture_servable_file", real_capture)
    resp = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
    )
    assert resp.status_code == 200, resp.text
    z = zipfile.ZipFile(io.BytesIO(resp.content))
    assert not [n for n in z.namelist() if n.startswith(("documents/", "photos/"))]
    row = next(d for d in json.loads(z.read("data/documents.json")) if d["id"] == doc)
    assert row["file_path"] is None and row["scan_status"] == "blocked"
    me = next(m for m in json.loads(z.read("data/members.json")) if m["id"] == self_id)
    assert me["photo_path"] is None and me["photo_scan_status"] == "blocked"


@pytest.mark.asyncio
async def test_an_infected_meal_photo_is_dropped_not_the_import(client, caplog):
    """Every import path (the CLI and move-out too, and a zip too big for the HTTP layer's
    warm scan) warm-scans each meal photo's original bytes; a hit drops that photo only."""
    import datetime

    from tests.test_malware_scan import EICAR, FakeScanner

    token, unit, self_id = await _ctx(client, "meal-src@example.com")
    r = await client.post(
        f"/families/{unit}/food-entries",
        json={
            "member_id": self_id,
            "logged_on": datetime.date.today().isoformat(),
            "meal": "lunch",
            "name": "Soup",
            "nutrients": {"calories": 200},
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    archive = (
        await client.get(
            f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
        )
    ).content
    out = io.BytesIO()
    plate = "meal-photos/planted/plate.jpg"
    with zipfile.ZipFile(io.BytesIO(archive)) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "data/food_entries.json":
                rows = json.loads(data)
                rows[0]["meal_photo_path"] = plate
                data = json.dumps(rows).encode()
            dst.writestr(item, data)
        dst.writestr(plate, EICAR)
    _, unit2, _ = await _ctx(client, "meal-dst@example.com")
    async with _appdb.SessionLocal() as session:
        outcome = await import_portable_archive(
            session,
            UUID(unit2),
            out.getvalue(),
            Principal.worker("portable-test"),
            scanner=FakeScanner(),
            dispatcher=InlineDispatcher(),
            actor_user_id=await family_owner(UUID(unit2)),
        )
        await session.commit()
    from app.models.audit import AuditAction, AuditLog

    async with _appdb.SessionLocal() as session:
        audit = (
            await session.execute(
                select(AuditLog).where(
                    AuditLog.family_id == UUID(unit2),
                    AuditLog.action == AuditAction.document_malware_blocked,
                )
            )
        ).scalar_one()
        assert audit.resource is not None and str(UUID(audit.resource)) == audit.resource
        assert audit.reason == "Action recorded."
        assert audit.evidence_ids == [audit.resource]
    assert "Eicar-Test-Signature" not in caplog.text
    assert outcome.counts["meal_photos_dropped_malware"] == 1
    assert outcome.counts["meal_photos"] == 0
    assert outcome.counts["food_entries"] == 1


def test_only_move_out_builds_an_archive_with_pending_bytes():
    """``include_pending`` puts not-yet-scanned bytes in an archive. Only the move-out
    transport (consumed inside one server transaction) may ask for it; ``_collect`` is fed
    it only by ``build_portable_archive``'s own forwarding."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "app"
    callers: set[str] = set()
    for path, module in python_sources(root.parent):
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name == "build_portable_archive" and any(
                k.arg == "include_pending" for k in node.keywords
            ):
                callers.add(f"{module}:build_portable_archive")
            elif name == "_collect" and (
                module == "app.export.portable"
                or any(k.arg == "include_pending" for k in node.keywords)
            ):
                callers.add(f"{module}:_collect")
    assert callers == {
        "app.services.moveout:build_portable_archive",
        "app.export.portable:_collect",
    }


# --- import -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_import_stores_files_pending_and_queues_each_once(client, monkeypatch):
    token, unit, self_id = await _ctx(client, "scan-import-src@example.com")
    await _upload(client, token, unit, self_id, "report.pdf", b"%PDF-1.4 report")
    await _photo(client, token, unit, self_id)
    archive = (
        await client.get(
            f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
        )
    ).content

    token2, unit2, _ = await _ctx(client, "scan-import-dst@example.com")
    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
    recorder = ScanRecorder()
    app.dependency_overrides[get_dispatcher] = lambda: recorder
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=_auth(token2),
    )
    assert imp.status_code == 200, imp.text

    docs = (await client.get(f"/families/{unit2}/documents", headers=_auth(token2))).json()
    assert [d["scan_status"] for d in docs] == ["pending"]
    members = (await client.get(f"/families/{unit2}/members", headers=_auth(token2))).json()
    with_photo = [m for m in members if m["has_photo"]]
    assert len(with_photo) == 1
    # Replaces the interim `not_scanned` stamp: an imported photo is a new upload.
    assert with_photo[0]["photo_scan_status"] == "pending"
    assert sorted(recorder.scans) == sorted(
        [("document", UUID(docs[0]["id"])), ("member_photo", UUID(with_photo[0]["id"]))]
    )


@pytest.mark.asyncio
async def test_import_without_a_scanner_stores_files_not_scanned_and_queues_nothing(client):
    token, unit, self_id = await _ctx(client, "noscan-import-src@example.com")
    await _upload(client, token, unit, self_id, "report.pdf", b"%PDF-1.4 report")
    await _photo(client, token, unit, self_id)
    archive = (
        await client.get(
            f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
        )
    ).content

    token2, unit2, _ = await _ctx(client, "noscan-import-dst@example.com")
    recorder = ScanRecorder()
    app.dependency_overrides[get_dispatcher] = lambda: recorder
    imp = await client.post(
        f"/families/{unit2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=_auth(token2),
    )
    assert imp.status_code == 200, imp.text
    docs = (await client.get(f"/families/{unit2}/documents", headers=_auth(token2))).json()
    assert [d["scan_status"] for d in docs] == ["not_scanned"]
    members = (await client.get(f"/families/{unit2}/members", headers=_auth(token2))).json()
    assert [m["photo_scan_status"] for m in members if m["has_photo"]] == ["not_scanned"]
    assert recorder.scans == []


# --- move-out ---------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_move_out_stores_moved_files_pending(client, monkeypatch, *, mail):
    owner, unit = await _owner_ctx(client, "scan-moveout-owner@example.com")
    teen, teen_id, _ = await _claim_teen(client, owner, unit, mail=mail)
    await _upload(client, owner, unit, teen_id, "kept.pdf", b"%PDF-1.4 kept")
    waiting = await _upload(client, owner, unit, teen_id, "waiting.pdf", b"%PDF-1.4 waiting")
    removed = await _upload(client, owner, unit, teen_id, "removed.pdf", b"%PDF-1.4 removed")
    await _photo(client, owner, unit, teen_id)
    # A file still being checked moves with the person (the transport never leaves the
    # server and the copy is scanned in its new home); a removed file has nothing to move.
    await _set(Document, UUID(waiting), scan_status=ScanStatus.pending)
    await _block("document", UUID(removed))

    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
    recorder = ScanRecorder()
    app.dependency_overrides[get_dispatcher] = lambda: recorder
    resp = await client.post(
        f"/families/{unit}/members/{teen_id}/move-out",
        json={"create_connection": False, "password": "correct horse battery staple"},
        headers=_auth(teen),
    )
    assert resp.status_code == 200, resp.text
    new_family = resp.json()["new_family_id"]
    # The person's device now holds the new family's key.
    assert (
        await client.get(f"/families/{new_family}/documents", headers=_auth(teen))
    ).status_code == 200

    async with _appdb.SessionLocal() as s:
        moved = (
            await s.scalars(select(Document).where(Document.family_id == UUID(new_family)))
        ).all()
        person = (
            await s.scalars(select(FamilyMember).where(FamilyMember.family_id == UUID(new_family)))
        ).one()
        await hydrate_document_names(s, UUID(new_family), moved)
    # The removed file's record moves as metadata only (no bytes, still blocked,
    # never scanned); the files with bytes are stored pending and scanned in the new home.
    with_bytes = [d for d in moved if d.file_available]
    [removed_row] = [d for d in moved if not d.file_available]
    assert sorted(d.filename for d in with_bytes) == ["kept.pdf", "waiting.pdf"]
    assert {d.scan_status for d in with_bytes} == {ScanStatus.pending}
    assert (removed_row.filename, removed_row.scan_status) == ("removed.pdf", ScanStatus.blocked)
    assert person.has_photo and person.photo_scan_status is ScanStatus.pending
    assert sorted(recorder.scans) == sorted(
        [("document", d.id) for d in with_bytes] + [("member_photo", person.id)]
    )


@pytest.mark.parametrize(
    "extension,mime",
    [
        ("pdf", "application/pdf"),
        ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("eml", "message/rfc822"),
        ("dcm", "application/dicom"),
    ],
)
async def test_import_clinical_originals_are_preserved_and_source_verdict_ignored(
    client, monkeypatch, extension, mime
):
    from tests.file_safety_helpers import CORPUS, portable_file, read_stored_file

    _, target, _ = await _ctx(client, "clinical-import@example.com")
    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
    raw = (CORPUS / f"control.{extension}").read_bytes()
    async with _appdb.SessionLocal() as session:
        await import_portable_archive(
            session,
            UUID(target),
            portable_file(f"control.{extension}", mime, raw),
            Principal.worker("fixture"),
            dispatcher=ScanRecorder(),
            actor_user_id=await family_owner(UUID(target)),
        )
        await session.commit()
    async with _appdb.SessionLocal() as session:
        doc = (
            await session.scalars(select(Document).where(Document.family_id == UUID(target)))
        ).one()
        assert doc.content_type == mime
        assert doc.scan_status is ScanStatus.pending
        doc.scan_status = ScanStatus.clean  # a pending file's bytes are never served
        assert await read_stored_file(session, doc, Principal.worker("fixture")) == raw


async def test_import_photo_does_not_trust_source_mime_or_clean_verdict(client):
    from tests.file_safety_helpers import SVG_WITH_SCRIPT, portable_file

    _, target, _ = await _ctx(client, "photo-import@example.com")
    async with _appdb.SessionLocal() as session:
        await import_portable_archive(
            session,
            UUID(target),
            portable_file("x.png", "image/png", SVG_WITH_SCRIPT, photo=True),
            Principal.worker("fixture"),
            dispatcher=ScanRecorder(),
            actor_user_id=await family_owner(UUID(target)),
        )
        await session.commit()
    from tests.file_safety_helpers import read_stored_file

    async with _appdb.SessionLocal() as session:
        member = (
            await session.scalars(
                select(FamilyMember).where(
                    FamilyMember.family_id == UUID(target), FamilyMember.has_photo.is_(True)
                )
            )
        ).one()
        assert member.photo_content_type == "application/octet-stream"
        assert member.photo_scan_status is ScanStatus.not_scanned
        assert (
            await read_stored_file(
                session, member, Principal.worker("fixture"), kind="member_photo"
            )
            == SVG_WITH_SCRIPT
        )


@pytest.mark.security_foundation
async def test_backup_missing_scan_verdict_remains_unavailable(
    client, db_session, monkeypatch, host_restore_runner
):
    from fastapi import HTTPException

    from app.backup.archive import restore_backup_archive
    from app.config import get_settings
    from app.services.scan_gate import require_servable
    from tests.file_safety_helpers import CORPUS, FIXTURE_NOW
    from tests.test_backup_restore import _seed

    family, _, phrase = await _seed(client, "file-backup@example.com")
    async with _appdb.SessionLocal() as session:
        member = await session.scalar(select(FamilyMember).where(FamilyMember.family_id == family))
        from app.models.document import DocumentType
        from app.services.documents import UploadedFile, store_documents

        doc = (
            await store_documents(
                session,
                family_id=family,
                member_id=member.id,
                files=[
                    UploadedFile(
                        "synthetic.pdf", "application/pdf", (CORPUS / "control.pdf").read_bytes()
                    )
                ],
                document_type=DocumentType.other,
                document_date=None,
                exclude_from_processing=True,
                principal=Principal.worker("fixture"),
                scan_status=ScanStatus.not_scanned,
            )
        )[0]
        doc.created_at = doc.updated_at = FIXTURE_NOW
        await session.commit()
        manifest, blobs = unpack_backup(
            await backup_bytes(session, family, Principal.worker("fixture"))
        )
        await session.commit()
        doc_id = doc.id
    for row in manifest["tables"]["documents"]:
        row.pop("scan_status", None)
    monkeypatch.setattr(get_settings(), "deployment_kind", "hosted")
    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
    await restore_in_scope(
        restore_backup_archive,
        db_session,
        pack_backup(manifest, blobs),
        phrase,
        Principal.worker("fixture"),
    )
    await db_session.commit()
    restored = await db_session.get(Document, doc_id)
    with pytest.raises(HTTPException) as refusal:
        require_servable(restored.scan_status)
    assert refusal.value.status_code in {409, 410}


# --- Metadata-only import of originals the archive did not carry -----------------

ORIGINAL = b"%PDF-1.4 original"


async def unavailable_import_case(client, source_status: str):
    """A source family whose archive carries one linked document WITHOUT its file (pending or
    blocked at export), a readable clean control and a study whose only slice is pending,
    imported into a fresh family. Returns (target ctx incl. recovery phrase, ids by role)."""
    from tests.test_scaling_backup import _ctx as backup_ctx

    token, unit, member = await _ctx(client, f"p07-src-{uuid.uuid4().hex[:8]}@example.com")
    headers = _auth(token)
    record = await client.post(
        f"/families/{unit}/records",
        json={"member_id": member, "record_type": "condition", "title": "Asthma"},
        headers=headers,
    )
    assert record.status_code == 201, record.text
    rid = record.json()["id"]
    missing = await _upload(client, token, unit, member, "unavailable.pdf", ORIGINAL)
    renamed = await client.patch(
        f"/families/{unit}/documents/{missing}",
        json={"display_name": "Imported study"},
        headers=headers,
    )
    assert renamed.status_code == 200, renamed.text
    control = await _upload(client, token, unit, member, "control.pdf", b"%PDF-1.4 control")
    study = await client.post(
        f"/families/{unit}/collections",
        data={"member_id": member, "name": "Pending study"},
        files=[("files", ("slice.dcm", b"Synthetic slice", "application/dicom"))],
        headers=headers,
    )
    assert study.status_code == 201, study.text
    cid = study.json()["id"]
    slice_id = study.json()["documents"][0]["id"]
    for target in (f"documents/{missing}", f"documents/{control}", f"collections/{cid}"):
        linked = await client.post(
            f"/families/{unit}/{target}/links", json={"record_id": rid}, headers=headers
        )
        assert linked.status_code == 201, linked.text
    await _set(Document, UUID(missing), scan_status=ScanStatus(source_status))
    await _set(Document, UUID(slice_id), scan_status=ScanStatus.pending)
    await _set(Document, UUID(control), scan_status=ScanStatus.clean)
    user_id = UUID((await client.get("/me", headers=headers)).json()["id"])
    blob = await _portable(unit, user_id)
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        rows = {d["id"]: d for d in json.loads(z.read("data/documents.json"))}
        studies = json.loads(z.read("data/collections.json"))
    assert rows[missing]["file_path"] is None and rows[slice_id]["file_path"] is None
    assert [s["linked_record_ids"] for s in studies] == [[rid]]
    target = await backup_ctx(client, f"p07-dst-{uuid.uuid4().hex[:8]}@example.com")
    outcome = await _import(blob, target[1])
    assert outcome.counts["record_document_links_dropped"] == 0
    async with _appdb.SessionLocal() as session:
        copies = list(
            await session.scalars(select(Document).where(Document.family_id == UUID(target[1])))
        )
        await hydrate_document_names(session, UUID(target[1]), copies)
        docs = {d.filename: d for d in copies}
    return target, {
        "unavailable": docs["unavailable.pdf"].id,
        "available": docs["control.pdf"].id,
        "slice": docs["slice.dcm"].id,
        "source_record": rid,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("source_status", ["pending", "blocked"])
async def test_metadata_only_linked_files_survive_archive_import(client, source_status):
    target, ids = await unavailable_import_case(client, source_status)
    async with _appdb.SessionLocal() as session:
        missing = await session.get(Document, ids["unavailable"])
        stored = await session.scalar(
            select(Document.content_ciphertext).where(Document.id == ids["unavailable"])
        )
        control = await session.get(Document, ids["available"])
        study_slice = await session.get(Document, ids["slice"])
        await hydrate_document_names(session, missing.family_id, [missing])
    assert (missing.file_available, missing.scan_status) == (False, ScanStatus(source_status))
    assert (missing.display_name, missing.size_bytes) == (
        "Imported study",
        0,
    )  # no bytes stored, none counted
    assert missing.storage_ref is None and stored == b""
    assert (study_slice.file_available, study_slice.scan_status) == (False, ScanStatus.pending)
    assert study_slice.collection_id is not None
    assert control.file_available is True
    headers = _auth(target[0])
    records = await target_records(client, target)
    [rid] = records
    assert rid != ids["source_record"]
    combined = await client.get(
        f"/families/{target[1]}/records/{rid}/document-links", headers=headers
    )
    assert combined.status_code == 200, combined.text
    payload = combined.json()
    assert {d["id"]: d["file_available"] for d in payload["documents"]} == {
        str(ids["unavailable"]): False,
        str(ids["available"]): True,
    }
    assert [c["linked_record_ids"] for c in payload["collections"]] == [[rid]]
    assert payload["collections"][0]["id"] == str(study_slice.collection_id)
    content = await client.get(
        f"/families/{target[1]}/documents/{ids['unavailable']}/content", headers=headers
    )
    assert (content.status_code, content.json()["detail"]) == (410, "file_unavailable")


async def target_records(client, target) -> list[str]:
    response = await client.get(f"/families/{target[1]}/records", headers=_auth(target[0]))
    assert response.status_code == 200, response.text
    return [r["id"] for r in response.json()]


@pytest.mark.asyncio
@pytest.mark.parametrize("include_pending", [False, True], ids=["archive", "moveout"])
async def test_unavailable_original_export_and_moveout_remain_metadata_only(
    client, monkeypatch, include_pending
):
    """Re-exporting an imported metadata-only row (also as internal move-out transport) emits
    metadata only and never reads or decrypts it; the second generation keeps the marker."""
    from app.services import file_snapshot
    from tests.test_scaling_backup import _ctx as backup_ctx

    target, ids = await unavailable_import_case(client, "pending")
    decrypted: list[UUID] = []
    real_decrypt = file_snapshot.decrypt_file_snapshot

    async def spy(session, snapshot, principal):
        decrypted.append(snapshot.file_id)
        return await real_decrypt(session, snapshot, principal)

    monkeypatch.setattr(file_snapshot, "decrypt_file_snapshot", spy)
    user_id = UUID((await client.get("/me", headers=_auth(target[0]))).json()["id"])
    async with _appdb.SessionLocal() as session:
        spool, _ = await build_portable_archive(
            session, UUID(target[1]), Principal.user(str(user_id)), include_pending=include_pending
        )
        try:
            blob = spool.read()
        finally:
            spool.close()
    assert ids["unavailable"] not in decrypted and ids["slice"] not in decrypted
    assert ids["available"] in decrypted
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        rows = {d["id"]: d for d in json.loads(z.read("data/documents.json"))}
        files = [n for n in z.namelist() if n.startswith("documents/") and not n.endswith("/")]
        shard = shard_payload(z.read("viewer/data/documents-000.js").decode(), "documents")
    missing = rows[str(ids["unavailable"])]
    assert (missing["file_path"], missing["scan_status"]) == (None, "pending")
    assert missing["linked_record_ids"] and missing["display_name"] == "Imported study"
    assert not any(str(ids["unavailable"]) in name for name in files)
    assert rows[str(ids["available"])]["file_path"] in files
    by_id = {r["id"]: r for r in shard["rows"]}
    assert by_id[str(ids["unavailable"])]["file_available"] is False
    assert by_id[str(ids["available"])]["file_available"] is True
    third = await backup_ctx(client, f"p07-third-{uuid.uuid4().hex[:8]}@example.com")
    await _import(blob, third[1])
    async with _appdb.SessionLocal() as session:
        copies = list(
            await session.scalars(select(Document).where(Document.family_id == UUID(third[1])))
        )
        await hydrate_document_names(session, UUID(third[1]), copies)
        again = {d.filename: d for d in copies}
    assert (again["unavailable.pdf"].file_available, again["unavailable.pdf"].scan_status) == (
        False,
        ScanStatus.pending,
    )
    assert again["control.pdf"].file_available is True


@pytest.mark.asyncio
async def test_metadata_only_import_ignores_archive_size_and_quota(client):
    """An archive-supplied size (even past BIGINT) is never trusted for a row without its
    original: it is stored as 0, and unavailable rows never count toward storage quota."""
    from app.services.quota import _storage_used
    from tests.test_scaling_backup import _ctx as backup_ctx

    token, unit, member = await _ctx(client, f"p07-size-{uuid.uuid4().hex[:8]}@example.com")
    missing = await _upload(client, token, unit, member, "huge.pdf", ORIGINAL)
    await _set(Document, UUID(missing), scan_status=ScanStatus.pending)
    user_id = UUID((await client.get("/me", headers=_auth(token))).json()["id"])

    def huge(row):
        if row["id"] == missing:
            row["size_bytes"] = 2**70

    blob = _rewrite_documents(await _portable(unit, user_id), huge)
    target = await backup_ctx(client, f"p07-size-dst-{uuid.uuid4().hex[:8]}@example.com")
    outcome = await _import(blob, target[1])
    assert outcome.counts["documents"] == 1
    async with _appdb.SessionLocal() as session:
        row = await session.scalar(select(Document).where(Document.family_id == UUID(target[1])))
        assert (row.file_available, row.size_bytes) == (False, 0)
        before = await _storage_used(session, UUID(target[1]))
    # Even a size written by other means never counts for an unavailable row.
    await _set(Document, row.id, size_bytes=10**9)
    async with _appdb.SessionLocal() as session:
        assert await _storage_used(session, UUID(target[1])) == before
