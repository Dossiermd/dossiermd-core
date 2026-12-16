"""Upload paths store files ``pending`` and hand them to the background scan; files parsed on the spot get a warm-only scan instead (Q1 for meal photos).

The scan job's own verdict handling is tested in tests/test_file_scan.py. Here: what each
upload path stores and dispatches, and that a scanner outage never fails an upload.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select

import app.db as _db
from app.config import get_settings
from app.deps import get_dispatcher
from app.main import app
from app.models.audit import AuditAction, AuditLog
from app.models.document import Document, ScanStatus
from app.models.family import FamilyMember
from app.security.principal import Principal
from app.services import file_scan, malware
from app.services.malware import ClamAVScanner, get_scanner
from tests.test_file_scan import ScriptedScanner
from tests.test_food_estimate import _jpeg_with_gps
from tests.test_malware_scan import CLEAN, EICAR, _auth, _ctx, _upload

CSV = b"metric,value,unit,date\nweight,80.5,kg,2024-03-01\n"


class RecordingDispatcher:
    """Records the scan / parse hand-offs instead of running them."""

    def __init__(self):
        self.parsed: list[uuid.UUID] = []
        self.scanned: list[tuple[str, uuid.UUID]] = []

    async def parse_document(self, session, document):
        self.parsed.append(document.id)

    async def scan_file(self, session, kind, file_id, *, scanner):
        self.scanned.append((kind, file_id))


@pytest.fixture
def scan_on(client, monkeypatch):
    """A scanner is configured (DM_CLAMAV_HOST), so new files start pending."""
    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
    monkeypatch.setattr(malware, "_scanner", None)
    return client


@pytest.fixture
def recorder(scan_on):
    rec = RecordingDispatcher()
    app.dependency_overrides[get_dispatcher] = lambda: rec  # cleared by the client fixture
    return rec


class _Writer:
    def write(self, data):
        pass

    async def drain(self):
        pass

    def close(self):
        pass

    async def wait_closed(self):
        pass


def _clamd_replies(monkeypatch, reply: bytes) -> None:
    """Every connect to clamd succeeds and answers ``reply`` (the real ClamAVScanner runs)."""

    async def connect(self):
        reader = asyncio.StreamReader()
        reader.feed_data(reply)
        reader.feed_eof()
        return reader, _Writer()

    monkeypatch.setattr(ClamAVScanner, "_connect", connect)


def _clamd_unreachable(monkeypatch) -> None:
    async def connect(self):
        raise ConnectionRefusedError("synthetic clamd down")

    monkeypatch.setattr(ClamAVScanner, "_connect", connect)


async def _doc(doc_id) -> Document:
    async with _db.SessionLocal() as s:
        return await s.get(Document, uuid.UUID(str(doc_id)))


async def _malware_audits(unit) -> int:
    async with _db.SessionLocal() as s:
        rows = (
            await s.execute(
                select(AuditLog).where(
                    AuditLog.family_id == uuid.UUID(unit),
                    AuditLog.action == AuditAction.document_malware_blocked,
                )
            )
        ).scalars()
        return len(list(rows))


# --- documents --------------------------------------------------------------------------


async def test_document_upload_is_pending_and_parsed_only_after_a_clean_verdict(scan_on, recorder):
    token, unit, self_id = await _ctx(scan_on, "pending-doc@example.com")
    r = await _upload(scan_on, token, unit, self_id, "report.pdf", CLEAN)
    assert r.status_code == 201, r.text
    [body] = r.json()
    assert body["scan_status"] == "pending"
    doc_id = uuid.UUID(body["id"])
    assert recorder.scanned == [("document", doc_id)]
    assert recorder.parsed == []  # never parsed before a verdict

    async with _db.SessionLocal() as s:
        out = await file_scan.scan_stored_file(
            s, "document", doc_id, scanner=ScriptedScanner("clean"), dispatcher=recorder
        )
    assert out == "clean"
    assert recorder.parsed == [doc_id]
    assert (await _doc(doc_id)).scan_status is ScanStatus.clean


async def test_collection_upload_stores_each_file_pending_and_dispatches_each(scan_on, recorder):
    token, unit, self_id = await _ctx(scan_on, "pending-coll@example.com")
    r = await scan_on.post(
        f"/families/{unit}/collections",
        files=[
            ("files", (f"slice-{i}.txt", f"slice {i}".encode(), "text/plain")) for i in range(3)
        ],
        data={"member_id": self_id, "name": "Study"},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    docs = r.json()["documents"]
    assert [d["scan_status"] for d in docs] == ["pending"] * 3
    assert sorted(recorder.scanned) == sorted(("document", uuid.UUID(d["id"])) for d in docs)
    assert recorder.parsed == []


async def test_a_form_retry_answers_the_same_row_and_dispatches_no_second_scan(scan_on, recorder):
    token, unit, self_id = await _ctx(scan_on, "pending-retry@example.com")
    headers = {**_auth(token), "Idempotency-Key": "pending-retry-key-0001"}

    async def post():
        return await scan_on.post(
            f"/families/{unit}/documents",
            data={"member_id": self_id, "document_type": "other"},
            files={"file": ("report.pdf", CLEAN, "application/pdf")},
            headers=headers,
        )

    first, replay = await post(), await post()
    assert first.status_code == replay.status_code == 201, replay.text
    assert [d["id"] for d in replay.json()] == [d["id"] for d in first.json()]
    assert replay.json()[0]["scan_status"] == "pending"
    assert len(recorder.scanned) == 1


async def test_inline_outage_keeps_the_upload(scan_on):
    """InlineDispatcher (no Redis) scans inside the upload's transaction; clamd being down
    leaves the row pending for the sweep and never rolls the upload back."""
    scanner = ScriptedScanner("down")
    app.dependency_overrides[get_scanner] = lambda: scanner
    token, unit, self_id = await _ctx(scan_on, "inline-down@example.com")
    r = await _upload(scan_on, token, unit, self_id, "report.pdf", CLEAN)
    assert r.status_code == 201, r.text
    assert r.json()[0]["scan_status"] == "pending"
    assert scanner.calls == 1
    docs = (await scan_on.get(f"/families/{unit}/documents", headers=_auth(token))).json()
    assert [(d["id"], d["scan_status"]) for d in docs] == [(r.json()[0]["id"], "pending")]


async def test_inline_unreadable_file_keeps_the_upload(scan_on, monkeypatch):
    """The inline scan can't read the file it was just handed (a blob-store hiccup): the
    upload still succeeds and the row stays pending for the sweep."""
    scanner = ScriptedScanner("clean")
    app.dependency_overrides[get_scanner] = lambda: scanner

    async def unreadable(session, document):
        raise OSError("synthetic blob store failure")

    monkeypatch.setattr(file_scan, "load_document_blob", unreadable)
    token, unit, self_id = await _ctx(scan_on, "inline-unreadable@example.com")
    r = await _upload(scan_on, token, unit, self_id, "report.pdf", CLEAN)
    assert r.status_code == 201, r.text
    assert r.json()[0]["scan_status"] == "pending"
    assert scanner.calls == 0
    assert (await _doc(r.json()[0]["id"])).scan_status is ScanStatus.pending


async def test_inline_clean_verdict_parses_in_the_upload(scan_on):
    app.dependency_overrides[get_scanner] = lambda: ScriptedScanner("clean")
    token, unit, self_id = await _ctx(scan_on, "inline-clean@example.com")
    r = await _upload(
        scan_on, token, unit, self_id, "labs.txt", b"Haemoglobin 135 g/L", "text/plain"
    )
    assert r.status_code == 201, r.text
    assert r.json()[0]["scan_status"] == "clean"
    assert r.json()[0]["parse_status"] == "parsed"


async def test_no_scanner_stores_not_scanned_and_parses_at_once(client):
    token, unit, self_id = await _ctx(client, "no-scanner@example.com")
    r = await _upload(
        client, token, unit, self_id, "labs.txt", b"Haemoglobin 135 g/L", "text/plain"
    )
    assert r.status_code == 201, r.text
    assert r.json()[0]["scan_status"] == "not_scanned"
    assert r.json()[0]["parse_status"] == "parsed"


@pytest.mark.parametrize(
    ("status", "code", "detail"),
    [(ScanStatus.pending, 409, "file_scan_pending"), (ScanStatus.blocked, 410, "file_blocked")],
)
async def test_reparse_refuses_a_file_without_a_clean_verdict(
    scan_on, recorder, status, code, detail
):
    token, unit, self_id = await _ctx(scan_on, f"reparse-{status.value}@example.com")
    doc_id = (await _upload(scan_on, token, unit, self_id, "a.pdf", CLEAN)).json()[0]["id"]
    async with _db.SessionLocal() as s:
        (await s.get(Document, uuid.UUID(doc_id))).scan_status = status
        await s.commit()
    r = await scan_on.post(f"/families/{unit}/documents/{doc_id}/reparse", headers=_auth(token))
    assert (r.status_code, r.json()["detail"]) == (code, detail)
    assert recorder.parsed == []


# --- member photos ----------------------------------------------------------------------


async def _put_photo(client, token, unit, member_id, data=None):
    if data is None:
        data = (CORPUS / "control.png").read_bytes()
    return await client.put(
        f"/families/{unit}/members/{member_id}/photo",
        files={"file": ("avatar.png", data, "image/png")},
        headers=_auth(token),
    )


async def test_member_photo_upload_is_pending(scan_on, recorder):
    token, unit, self_id = await _ctx(scan_on, "pending-photo@example.com")
    r = await _put_photo(scan_on, token, unit, self_id)
    assert r.status_code == 200, r.text
    assert r.json()["photo_scan_status"] == "pending"
    assert r.json()["has_photo"] is True
    assert recorder.scanned == [("member_photo", uuid.UUID(self_id))]


async def test_a_deleted_pending_photo_is_gone_to_the_scan_job(scan_on, recorder):
    """Without the reset, the job would decrypt a photo that no longer exists, error, and the
    sweep would re-enqueue it every 2 minutes forever."""
    token, unit, self_id = await _ctx(scan_on, "deleted-photo@example.com")
    assert (await _put_photo(scan_on, token, unit, self_id)).status_code == 200
    r = await scan_on.delete(f"/families/{unit}/members/{self_id}/photo", headers=_auth(token))
    assert r.status_code == 204, r.text
    member = (await scan_on.get(f"/families/{unit}/members/{self_id}", headers=_auth(token))).json()
    assert member["photo_scan_status"] is None
    assert member["has_photo"] is False

    scanner = ScriptedScanner("clean")
    async with _db.SessionLocal() as s:
        out = await file_scan.scan_stored_file(
            s, "member_photo", uuid.UUID(self_id), scanner=scanner, dispatcher=recorder
        )
    assert out == "gone"
    assert scanner.calls == 0


async def test_member_photo_without_a_scanner_is_not_scanned(client):
    token, unit, self_id = await _ctx(client, "photo-noscan@example.com")
    r = await _put_photo(client, token, unit, self_id)
    assert r.status_code == 200, r.text
    assert r.json()["photo_scan_status"] == "not_scanned"


def _verdict_lands_after_the_lookup(monkeypatch, **columns):
    """Commit ``columns`` on the member from another session right after the endpoint's
    family-scoped lookup, standing in for a scan job that held the row lock and committed while
    the request waited. SQLite has no row locks, so the interleaving is simulated at the ORM
    level: the request's identity map still holds what it loaded before the commit."""
    from app.api import members as members_api

    original = members_api._get_member

    async def lookup_then_commit(session, family_id, member_id):
        member = await original(session, family_id, member_id)
        async with _db.SessionLocal() as s:
            row = await s.get(FamilyMember, member_id)
            for key, value in columns.items():
                setattr(row, key, value)
            await s.commit()
        return member

    monkeypatch.setattr(members_api, "_get_member", lookup_then_commit)


_TOMBSTONE = {
    "photo_scan_status": ScanStatus.blocked,
    "has_photo": False,
    "photo_content_type": None,
    "photo_size_bytes": 0,
    "photo_ciphertext": None,
    "photo_storage_backend": "db",
    "photo_storage_ref": None,
}


@pytest.mark.parametrize(
    "verdict", [{"photo_scan_status": ScanStatus.clean}, _TOMBSTONE], ids=["clean", "blocked"]
)
async def test_a_photo_replaced_mid_scan_stays_pending_and_is_scanned(
    scan_on, recorder, monkeypatch, verdict
):
    """Photo B is uploaded while photo A is still being scanned. A's verdict commits after
    B's lookup; B's pending/has_photo writes equal what B loaded, so without a locked re-read
    they are skipped and B's bytes sit under A's verdict (clean: never scanned; blocked: a
    wrong "Removed" and an orphaned blob)."""
    token, unit, self_id = await _ctx(scan_on, f"photo-race-{len(verdict)}@example.com")
    member_id = uuid.UUID(self_id)
    assert (await _put_photo(scan_on, token, unit, self_id)).status_code == 200  # A, pending
    _verdict_lands_after_the_lookup(monkeypatch, **verdict)
    photo_b = (CORPUS / "control.png").read_bytes() + b" -- the replacement"
    r = await _put_photo(scan_on, token, unit, self_id, photo_b)
    assert r.status_code == 200, r.text
    async with _db.SessionLocal() as s:
        row = await s.get(FamilyMember, member_id)
        assert row.photo_scan_status is ScanStatus.pending
        assert row.has_photo is True and row.photo_content_type == "image/png"
        assert row.photo_size_bytes == len(photo_b)
        from fastapi import HTTPException

        from app.security.boundary import open_family_cipher
        from app.services.blob_codec import decompress_blob
        from app.services.file_snapshot import capture_servable_file
        from app.services.photo import load_photo_ciphertext

        with pytest.raises(HTTPException) as refused:
            await capture_servable_file(
                s, family_id=row.family_id, file_id=row.id, kind="member_photo"
            )
        assert refused.value.status_code == 409
        # Pending bytes remain stored for scanning, but cannot use the serving seam.
        blob = await load_photo_ciphertext(s, row)
        async with open_family_cipher(
            s, row.family_id, Principal.worker("test"), reason="read member photo", for_write=False
        ) as cipher:
            assert (
                decompress_blob(cipher.decrypt(blob, context=row.photo_aad("photo_ciphertext")))
                == photo_b
            )
    assert recorder.scanned == [("member_photo", member_id)] * 2


async def test_deleting_a_photo_rereads_the_row_under_the_lock(scan_on, recorder, monkeypatch):
    """On delete: the request loaded a tombstone; a replacement photo commits before the
    clear. Every cleared value equals the stale one, so without a locked re-read the clear
    wrote nothing but the status and left has_photo True over no bytes."""
    token, unit, self_id = await _ctx(scan_on, "photo-race-delete@example.com")
    member_id = uuid.UUID(self_id)
    assert (await _put_photo(scan_on, token, unit, self_id)).status_code == 200
    async with _db.SessionLocal() as s:
        row = await s.get(FamilyMember, member_id)
        for key, value in _TOMBSTONE.items():
            setattr(row, key, value)
        await s.commit()
    _verdict_lands_after_the_lookup(
        monkeypatch,
        photo_scan_status=ScanStatus.pending,
        has_photo=True,
        photo_content_type="image/png",
        photo_size_bytes=10,
    )
    r = await scan_on.delete(f"/families/{unit}/members/{self_id}/photo", headers=_auth(token))
    assert r.status_code == 204, r.text
    async with _db.SessionLocal() as s:
        row = await s.get(FamilyMember, member_id)
        assert row.has_photo is False and row.photo_scan_status is None
        assert row.photo_content_type is None and row.photo_size_bytes == 0


async def test_photo_endpoints_lock_the_member_for_no_key_update(scan_on, recorder, monkeypatch):
    """A plain FOR UPDATE conflicts with the FOR KEY SHARE every FK insert takes, so a
    request holding it would block every insert that references the member."""
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.ext.asyncio import AsyncSession

    locks: list[str] = []
    real_execute = AsyncSession.execute

    async def spy(self, statement, *args, **kwargs):
        if getattr(statement, "_for_update_arg", None) is not None:
            locks.append(str(statement.compile(dialect=postgresql.dialect())))
        return await real_execute(self, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", spy)
    token, unit, self_id = await _ctx(scan_on, "photo-lock@example.com")
    assert (await _put_photo(scan_on, token, unit, self_id)).status_code == 200
    r = await scan_on.delete(f"/families/{unit}/members/{self_id}/photo", headers=_auth(token))
    assert r.status_code == 204, r.text
    member_locks = [q for q in locks if "FROM family_members" in q]
    assert len(member_locks) >= 2
    assert all(q.endswith("FOR NO KEY UPDATE") for q in member_locks), member_locks


async def test_the_tree_carries_each_photos_scan_status(scan_on, recorder):
    """M-a: TreeNode is a FamilyMemberOut, but /tree built it field by field and dropped
    photo_scan_status, so every client's tree asked /photo for a pending photo (409)."""
    token, unit, self_id = await _ctx(scan_on, "tree-photo@example.com")
    assert (await _put_photo(scan_on, token, unit, self_id)).status_code == 200
    tree = (await scan_on.get(f"/families/{unit}/tree", headers=_auth(token))).json()
    [me] = [n for n in tree["nodes"] if n["id"] == self_id]
    assert me["has_photo"] is True
    assert me["photo_scan_status"] == "pending"


async def test_the_physician_report_omits_removed_documents(scan_on, recorder):
    """M-b: a blocked tombstone is not a 0-byte document of the patient's. The report lists
    metadata only (never bytes), so a pending document keeps its row."""
    token, unit, self_id = await _ctx(scan_on, "report-blocked@example.com")
    blocked = (await _upload(scan_on, token, unit, self_id, "removed.pdf", CLEAN)).json()[0]
    await _upload(scan_on, token, unit, self_id, "checking.pdf", CLEAN)
    async with _db.SessionLocal() as s:
        (await s.get(Document, uuid.UUID(blocked["id"]))).scan_status = ScanStatus.blocked
        await s.commit()
    r = await scan_on.get(
        f"/families/{unit}/members/{self_id}/report",
        params={"sections": "documents"},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert [d["filename"] for d in r.json()["documents"]] == ["checking.pdf"]


# --- the inline path's blob purge ------------------------------------------------------


async def test_a_failed_commit_drops_queued_blob_refs(db_session, monkeypatch):
    """An inline tombstone queues its external blob for deletion; if the upload's own commit
    then fails, the tombstone never landed, the row (rolled back) still points at those bytes,
    and the ref must never be purged later."""
    deleted: list[tuple[str, str]] = []

    async def delete_stale_blob(backend, ref):
        deleted.append((backend, ref))

    async def failing_commit():
        raise RuntimeError("synthetic commit failure")

    monkeypatch.setattr(file_scan, "delete_stale_blob", delete_stale_blob)
    db_session.info[file_scan._STALE_REFS] = {("fs", "fam/blob-1")}
    monkeypatch.setattr(db_session, "commit", failing_commit)
    with pytest.raises(RuntimeError):
        await file_scan.commit_and_purge(db_session)
    assert file_scan._STALE_REFS not in db_session.info
    await file_scan.purge_blocked_blobs(db_session)  # a later purge finds nothing
    assert deleted == []


async def test_a_committed_tombstone_purges_its_blob(db_session, monkeypatch):
    deleted: list[tuple[str, str]] = []

    async def delete_stale_blob(backend, ref):
        deleted.append((backend, ref))

    monkeypatch.setattr(file_scan, "delete_stale_blob", delete_stale_blob)
    db_session.info[file_scan._STALE_REFS] = {("s3", "fam/blob-2")}
    await file_scan.commit_and_purge(db_session)
    assert deleted == [("s3", "fam/blob-2")]  # the store the row recorded
    assert file_scan._STALE_REFS not in db_session.info


# --- parse-immediately imports: warm-only scan -------------------------------


async def _import(client, token, unit, self_id, path, data=CSV):
    fmt_field = "fmt" if path.endswith("/import") else "format"
    return await client.post(
        f"/families/{unit}/measurements/{path}",
        data={"member_id": self_id, fmt_field: "csv"},
        files={"file": ("readings.csv", data, "text/csv")},
        headers=_auth(token),
    )


@pytest.mark.parametrize("path", ["import", "import/preview"])
async def test_measurement_import_proceeds_when_the_scanner_is_unreachable(
    scan_on, monkeypatch, path
):
    _clamd_unreachable(monkeypatch)
    token, unit, self_id = await _ctx(scan_on, f"warm-down-{path[-7:]}@example.com")
    r = await _import(scan_on, token, unit, self_id, path)
    assert r.status_code in (200, 201), r.text


@pytest.mark.parametrize("path", ["import", "import/preview"])
async def test_measurement_import_signature_is_still_refused_and_audited(
    scan_on, monkeypatch, path
):
    _clamd_replies(monkeypatch, b"stream: Eicar-Test-Signature FOUND\x00")
    token, unit, self_id = await _ctx(scan_on, f"warm-hit-{path[-7:]}@example.com")
    r = await _import(scan_on, token, unit, self_id, path, EICAR)
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == "malware_detected"
    assert await _malware_audits(unit) == 1


async def test_measurement_import_limit_hit_is_never_a_503(scan_on, monkeypatch):
    _clamd_replies(monkeypatch, b"stream: Heuristics.Limits.Exceeded.MaxFileSize FOUND\x00")
    monkeypatch.setattr(get_settings(), "malware_scan_fail_closed", True)
    token, unit, self_id = await _ctx(scan_on, "warm-limit@example.com")
    r = await _import(scan_on, token, unit, self_id, "import")
    assert r.status_code == 201, r.text
    assert await _malware_audits(unit) == 0


async def _meal_photo(client, token, unit, self_id, payload):
    return await client.post(
        f"/families/{unit}/meal-photos",
        headers=_auth(token),
        data={"member_id": self_id, "logged_on": "2026-08-24", "meal": "lunch"},
        files={"file": ("meal.jpg", payload, "image/jpeg")},
    )


async def test_meal_photo_proceeds_when_the_scanner_is_unreachable(scan_on, monkeypatch):
    """A meal photo has no pending state; a cold scanner never delays the estimate."""
    _clamd_unreachable(monkeypatch)
    token, unit, self_id = await _ctx(scan_on, "meal-warm-down@example.com")
    r = await _meal_photo(scan_on, token, unit, self_id, _jpeg_with_gps(64, 64))
    assert r.status_code == 201, r.text


async def test_meal_photo_signature_is_refused(scan_on, monkeypatch):
    _clamd_replies(monkeypatch, b"stream: Eicar-Test-Signature FOUND\x00")
    token, unit, self_id = await _ctx(scan_on, "meal-warm-hit@example.com")
    r = await _meal_photo(scan_on, token, unit, self_id, _jpeg_with_gps(64, 64) + EICAR)
    assert r.status_code == 422, r.text
    assert "malware_detected" in r.json()["detail"]
    assert await _malware_audits(unit) == 1


from tests.file_safety_helpers import CORPUS, SVG_WITH_SCRIPT  # noqa: E402
from tests.file_safety_helpers import file_world as file_world  # noqa: E402


@pytest.mark.parametrize("via", ["session", "pat", "zip", "collection", "archive", "cli", "direct"])
async def test_all_storage_adapters_neutralize_active_files(file_world, via):
    doc = await file_world.store(via, "result.svg", "image/png", SVG_WITH_SCRIPT)
    assert doc.filename == "result.svg"
    assert doc.content_type == "application/octet-stream"
    assert await file_world.decrypt_original(doc.id) == SVG_WITH_SCRIPT


@pytest.mark.parametrize("via", ["session", "pat", "collection", "archive", "cli", "direct"])
async def test_conflicting_mime_is_not_promoted_by_repeated_classification(file_world, via):
    original = (CORPUS / "control.pdf").read_bytes()
    doc = await file_world.store(via, "scan.pdf", "image/png", original)
    assert doc.content_type == "application/octet-stream"
    assert await file_world.decrypt_original(doc.id) == original


@pytest.mark.parametrize(
    ("suffix", "content_type"),
    [("png", "image/png"), ("jpg", "image/jpeg"), ("webp", "image/webp"), ("gif", "image/gif")],
)
async def test_member_photo_accepts_legacy_native_filename(file_world, suffix, content_type):
    """Android/iOS PersonScreen upload original bytes + MIME under the fixed photo.jpg name."""
    original = (CORPUS / f"control.{suffix}").read_bytes()
    path = f"/families/{file_world.family}/members/{file_world.member}/photo"
    headers = _auth(file_world.token)
    response = await file_world.client.put(
        path, files={"file": ("photo.jpg", original, content_type)}, headers=headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["has_photo"] is True
    assert response.json()["photo_scan_status"] == "not_scanned"
    downloaded = await file_world.client.get(path, headers=headers)
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.headers["content-type"] == content_type
    assert downloaded.content == original


@pytest.mark.parametrize(
    ("suffix", "content_type"),
    [("jpg", "image/png"), ("png", "image/jpeg"), ("png", "image/webp"), ("png", "image/gif")],
)
async def test_member_photo_legacy_filename_still_checks_mime(file_world, suffix, content_type):
    original = (CORPUS / f"control.{suffix}").read_bytes()
    path = f"/families/{file_world.family}/members/{file_world.member}/photo"
    headers = _auth(file_world.token)
    response = await file_world.client.put(
        path, files={"file": ("photo.jpg", original, content_type)}, headers=headers
    )
    assert response.status_code == 415, response.text
    assert response.json()["detail"] == "photo must be a PNG, JPEG, WebP, or GIF image"
    assert (await file_world.client.get(path, headers=headers)).status_code == 404
    async with _db.SessionLocal() as session:
        assert not (await session.get(FamilyMember, uuid.UUID(file_world.member))).has_photo


async def test_member_photo_rejects_mismatching_signature(client):
    token, unit, member = await _ctx(client, "photo-signature@example.com")
    response = await _put_photo(client, token, unit, member, SVG_WITH_SCRIPT)
    assert response.status_code == 415
    assert response.json()["detail"] == "photo must be a PNG, JPEG, WebP, or GIF image"
    async with _db.SessionLocal() as session:
        assert not (await session.get(FamilyMember, uuid.UUID(member))).has_photo


async def test_member_photo_service_rejects_mismatching_signature(file_world):
    from fastapi import HTTPException

    from app.services.photo import set_member_photo

    async with _db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(file_world.member))
        with pytest.raises(HTTPException) as refusal:
            await set_member_photo(
                session,
                member,
                content_type="image/png",
                data=SVG_WITH_SCRIPT,
                principal=Principal.worker("fixture"),
            )
        assert refusal.value.status_code == 415
        assert not member.has_photo


@pytest.mark.parametrize(
    "filename,declared,expected",
    [
        ("control.csv", "text/csv", "text/plain"),
        ("control.dcm", "image/png", "application/octet-stream"),
    ],
)
async def test_storage_archive_import_keeps_normalized_decision(
    file_world, filename, declared, expected
):
    import json

    from tests.file_safety_helpers import CORPUS, FIXTURE_NOW, ZIP_FIXTURE_TIMESTAMP
    from tests.test_viewer_previews import _archive, _previews

    raw = b"a,b\n1,2\n" if filename.endswith("csv") else (CORPUS / "control.dcm").read_bytes()
    doc = await file_world.store("direct", filename, declared, raw)
    assert doc.content_type == expected
    with await _archive(file_world.client, file_world.token, file_world.family) as archive:
        assert json.loads(archive.read("manifest.json"))["created_at"] == FIXTURE_NOW.isoformat()
        assert all(info.date_time == ZIP_FIXTURE_TIMESTAMP for info in archive.infolist())
        rows = json.loads(archive.read("data/documents.json"))
        assert len(rows) == 1 and rows[0]["content_type"] == expected
        assert archive.read(rows[0]["file_path"]) == raw
        assert str(doc.id) not in _previews(archive)
        archive_bytes = archive.fp.getvalue()
    file_world.monkeypatch.setattr(get_settings(), "archive_import_enabled", True)
    response = await file_world.client.post(
        f"/families/{file_world.family}/archive/import",
        files={"file": ("archive.zip", archive_bytes, "application/zip")},
        headers=_auth(file_world.token),
    )
    assert response.status_code == 200, response.text
    async with _db.SessionLocal() as session:
        imported = (await session.scalars(select(Document).where(Document.id != doc.id))).one()
        assert imported.content_type == expected
    assert await file_world.decrypt_original(imported.id) == raw


async def test_inbox_prepared_adapter_preserves_stronger_rejection(file_world):
    from httpx import HTTPStatusError

    from tests.file_safety_helpers import SVG_WITH_SCRIPT

    with pytest.raises(HTTPStatusError) as refusal:
        await file_world.store("inbox", "control.svg", "image/png", SVG_WITH_SCRIPT)
    assert refusal.value.response.status_code == 422
    async with _db.SessionLocal() as session:
        assert not (await session.scalars(select(Document))).all()


async def test_inbox_prepared_adapter_keeps_private_original(file_world):
    raw = b"Synthetic text\n"
    doc = await file_world.store("inbox", "control.txt", "text/plain", raw)
    assert doc.content_type == "text/plain"
    assert doc.exclude_from_processing
    assert doc.scan_status == ScanStatus.not_scanned
    assert await file_world.decrypt_original(doc.id) == raw


@pytest.mark.security_foundation
async def test_missing_remote_dicom_runner_preserves_archive_original(
    file_world, refusing_parser_client, monkeypatch
):
    import json

    from tests.file_safety_helpers import preview_input
    from tests.test_viewer_previews import _archive, _previews

    def forbidden(*args, **kwargs):
        raise AssertionError("local_dicom_decoder_called")

    monkeypatch.setattr("app.export.dicom_preview_worker._render", forbidden)
    raw = preview_input("dicom_multiframe")
    doc = await file_world.store("direct", "control.dcm", "application/dicom", raw)
    with await _archive(file_world.client, file_world.token, file_world.family) as archive:
        [row] = json.loads(archive.read("data/documents.json"))
        assert archive.read(row["file_path"]) == raw
        assert _previews(archive) == {str(doc.id): {"skipped": "preview rendering is unavailable"}}
