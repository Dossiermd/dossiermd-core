"""Custom document names preserve original files and scan slice ordering."""

from __future__ import annotations

import io
import json
import zipfile
from uuid import UUID

import pytest
from sqlalchemy import select

from app.models.audit import AuditAction, AuditLog
from tests.capability_client import document_content, document_meta, handle_headers
from tests.recent_auth_cases import proof_headers
from tests.restore_helpers import restore_in_scope
from tests.test_documents import _auth, _ctx, _upload
from tests.test_viewer_emit import shard_payload
from tests.test_viewer_permissions import _add_co_member


def test_explanation_document_heading_uses_the_custom_name_without_changing_passages():
    from uuid import uuid4

    from app.models.document import Document, DocumentType, ParseStatus
    from app.security.envelope import FamilyCipher, generate_dek
    from app.services.record_explanations.document_source import document_snapshot

    family = uuid4()
    document = Document(
        id=uuid4(),
        family_id=family,
        member_id=uuid4(),
        filename="original.txt",
        content_type="text/plain",
        document_type=DocumentType.other,
        parse_status=ParseStatus.parsed,
        tags=[],
        exclude_from_processing=False,
        content_version=1,
    )
    cipher = FamilyCipher(str(family), bytearray(generate_dek()))
    try:
        document.text_ciphertext = cipher.encrypt_str(
            "Original passage.", context=document.aad_context("text_ciphertext")
        )
        original = document_snapshot(document, cipher)
        document.display_name = "Sleep_test-results.final"
        renamed = document_snapshot(document, cipher)
        assert renamed.title == "Sleep_test-results.final"
        assert renamed.canonical["display_name"] == "Sleep_test-results.final"
        assert renamed.canonical["filename"] == "original.txt"
        assert renamed.blocks == original.blocks
        assert renamed.revision != original.revision
        document.display_name = None
        assert document_snapshot(document, cipher).revision == original.revision
    finally:
        cipher.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["document", "collection"])
async def test_protected_share_reveals_names_only_after_password_validation(
    client, monkeypatch, kind
):
    import app.db as db
    from app.api import public
    from app.models.document import DocumentShareLink

    token, family, member = await _ctx(client, f"rename-share-{kind}@example.com")
    if kind == "document":
        doc = (await _upload(client, token, family, member, name="987hsdf98.pdf")).json()[0]
        target_id = doc["id"]
        await client.patch(
            f"/families/{family}/documents/{target_id}",
            json={"display_name": "Sleep test results"},
            headers=_auth(token),
        )
        endpoint = f"documents/{target_id}/share-links"
        filename, display_name = "987hsdf98.pdf", "Sleep test results"
    else:
        coll = await client.post(
            f"/families/{family}/collections",
            data={"member_id": member, "name": "Sleep study"},
            files=[("files", ("slice.bin", b"slice", "application/octet-stream"))],
            headers=_auth(token),
        )
        assert coll.status_code == 201, coll.text
        target_id = coll.json()["id"]
        endpoint = f"collections/{target_id}/share-links"
        filename, display_name = "Sleep study", None
    created = await client.post(
        f"/families/{family}/{endpoint}",
        json={"password_protect": True},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    link = created.json()
    opened = await handle_headers(client, "document", link["token"])
    assert isinstance(opened, dict), opened.text

    async def meta(password=None):  # type: ignore[no-untyped-def]
        extra = {"X-Share-Password": password} if password is not None else {}
        return await client.post(
            "/capabilities/document/meta", json={}, headers={**opened, **extra}
        )

    calls = []

    async def rate_limit(_redis, key, **kwargs):
        calls.append((key, kwargs))

    class Guesses:
        """The fail-closed share-password limit: checked before every guess."""

        def __init__(self, redis, key, *, limit, window_seconds, fail_closed, unavailable):
            assert fail_closed is True
            self.key, self.kwargs = key, {"limit": limit, "window_seconds": window_seconds}

        async def check(self):
            calls.append((self.key, self.kwargs))

        async def record_failure(self):
            calls.append((self.key, "failure"))

    monkeypatch.setattr(public, "rate_limit", rate_limit)
    monkeypatch.setattr(public, "FailureLimit", Guesses)
    locked = await meta()
    assert locked.status_code == 200
    assert locked.json()["requires_password"] is True
    for field in ("filename", "display_name", "content_type"):
        assert locked.json()[field] is None
    wrong = await meta("wrong")
    assert wrong.status_code == 401
    assert filename not in wrong.text and "Sleep test results" not in wrong.text
    async with db.SessionLocal() as session:
        row = await session.get(DocumentShareLink, UUID(link["id"]))
        assert row.access_count == 0
    unlocked = await meta(link["password"])
    assert unlocked.status_code == 200, unlocked.text
    assert unlocked.json()["filename"] == filename
    assert unlocked.json()["display_name"] == display_name
    assert "no-store" in unlocked.headers["cache-control"]
    assert unlocked.headers["pragma"] == "no-cache"
    # Known-link counters key on the link id, never the raw token.
    assert (f"docmeta:{link['id']}", {"limit": 60, "window_seconds": 60}) in calls
    assert calls.count((f"sharepw:{link['id']}", {"limit": 12, "window_seconds": 60})) == 2
    # Only the wrong guess is charged.
    assert calls.count((f"sharepw:{link['id']}", "failure")) == 1
    assert not any(link["token"] in key for key, _ in calls)
    async with db.SessionLocal() as session:
        audits = (
            (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.action == AuditAction.share_link_access,
                        AuditLog.resource == target_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(audits) == 1
        assert audits[0].resource == target_id
        assert audits[0].evidence_ids == sorted([target_id, link["id"]])
        assert audits[0].reason == "Action recorded." and audits[0].format_version == 1
        assert audits[0].actor_id == "share-link"
        row = await session.get(DocumentShareLink, UUID(link["id"]))
        assert row.access_count == 0 and row.last_accessed_at is None
    fetched = await client.post(
        "/capabilities/document/content",
        json={},
        headers={**opened, "X-Share-Password": link["password"]},
    )
    assert fetched.status_code == 200, fetched.text
    async with db.SessionLocal() as session:
        row = await session.get(DocumentShareLink, UUID(link["id"]))
        assert row.access_count == 1 and row.last_accessed_at is not None
    # Opening bytes does not unlock a later anonymous metadata probe.
    assert (await meta()).json()["filename"] is None


@pytest.mark.asyncio
async def test_unprotected_share_metadata_probe_writes_no_audit_row(client):
    import app.db as db

    token, family, member = await _ctx(client, "rename-share-open@example.com")
    doc = (await _upload(client, token, family, member, name="987hsdf98.pdf")).json()[0]
    created = await client.post(
        f"/families/{family}/documents/{doc['id']}/share-links",
        json={"password_protect": False},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    link = created.json()
    for _ in range(3):
        meta = await document_meta(client, link["token"])
        assert meta.status_code == 200
        assert meta.json()["filename"] == "987hsdf98.pdf"
    async with db.SessionLocal() as session:
        audits = (
            (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.action == AuditAction.share_link_access,
                        AuditLog.resource == doc["id"],
                    )
                )
            )
            .scalars()
            .all()
        )
    assert audits == []


@pytest.mark.parametrize("name", ["Sleep test results", "Épreuves du sommeil 💤", "a" * 400])
def test_document_name_accepts_trimmed_plain_text_at_the_length_limit(name):
    from app.schemas import DocumentUpdate

    assert DocumentUpdate(display_name=f"  {name}  ").display_name == name


@pytest.mark.asyncio
async def test_document_name_is_trimmed_audited_and_keeps_original_file(client):
    import app.db as db

    token, family, member = await _ctx(client, "rename-owner@example.com")
    doc = (await _upload(client, token, family, member, name="987hsdf98.pdf")).json()[0]
    path = f"/families/{family}/documents/{doc['id']}"
    renamed = await client.patch(
        path, json={"display_name": "  Sleep test results  "}, headers=_auth(token)
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["display_name"] == "Sleep test results"
    assert renamed.json()["filename"] == "987hsdf98.pdf"
    assert renamed.json()["content_type"] == doc["content_type"]
    assert (await client.get(path, headers=_auth(token))).json()[
        "display_name"
    ] == "Sleep test results"
    download = await client.get(f"{path}/content", headers=_auth(token))
    assert download.status_code == 200
    # A quoted ASCII fallback plus the RFC 5987 filename*, never the display name.
    assert download.headers["content-disposition"] == (
        f"attachment; filename=\"{doc['id']}.pdf\"; filename*=UTF-8''{doc['id']}.pdf"
    )
    assert download.content == b"%PDF-1.4 fake sleep study"
    async with db.SessionLocal() as session:
        audits = (
            (
                await session.execute(
                    select(AuditLog).where(
                        AuditLog.family_id == UUID(family),
                        AuditLog.action == AuditAction.document_update,
                        AuditLog.resource == doc["id"],
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(audits) == 1
        assert audits[0].actor_type.value == "user"
    # Other metadata edits leave the custom name alone; null restores the original label.
    edited = await client.patch(path, json={"tags": ["sleep"]}, headers=_auth(token))
    assert edited.json()["display_name"] == "Sleep test results"
    reset = await client.patch(path, json={"display_name": None}, headers=_auth(token))
    assert reset.json()["display_name"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    [
        "",
        "   ",
        "a" * 401,
        "a/b",
        "a\\b",
        'a"b',
        "a\x00b",
        "a\nb",
        "a\rb",
        "a\tb",
        "a\x7fb",
        "a\x85b",
        "a\u202eb",
    ],
)
async def test_document_name_validation(client, name):
    token, family, member = await _ctx(client, "rename-invalid@example.com")
    doc = (await _upload(client, token, family, member)).json()[0]
    path = f"/families/{family}/documents/{doc['id']}"
    result = await client.patch(path, json={"display_name": name}, headers=_auth(token))
    assert result.status_code == 422, result.text
    assert (await client.get(path, headers=_auth(token))).json()["display_name"] is None


@pytest.mark.asyncio
async def test_document_name_is_member_gated_and_family_scoped(client, *, mail):
    token, family, member = await _ctx(client, "rename-scope@example.com")
    doc = (await _upload(client, token, family, member)).json()[0]
    path = f"/families/{family}/documents/{doc['id']}"
    viewer = await _add_co_member(
        client, token, family, "rename-viewer@example.com", "viewer", mail=mail
    )
    denied = await client.patch(path, json={"display_name": "Sleep results"}, headers=_auth(viewer))
    assert denied.status_code == 403
    co_member = await _add_co_member(
        client, token, family, "rename-member@example.com", "member", mail=mail
    )
    allowed = await client.patch(
        path, json={"display_name": "Sleep results"}, headers=_auth(co_member)
    )
    assert allowed.status_code == 200
    other, other_family, _ = await _ctx(client, "rename-other@example.com")
    foreign = await client.patch(
        f"/families/{other_family}/documents/{doc['id']}",
        json={"display_name": "Foreign name"},
        headers=_auth(other),
    )
    assert foreign.status_code == 404


@pytest.mark.asyncio
async def test_document_name_rides_search_backup_export_archive_and_import(client):
    token, family, member = await _ctx(client, "rename-export@example.com")
    doc = (await _upload(client, token, family, member, name="987hsdf98.pdf")).json()[0]
    renamed = await client.patch(
        f"/families/{family}/documents/{doc['id']}",
        json={"display_name": "Sleep test results"},
        headers=_auth(token),
    )
    assert renamed.status_code == 200
    link = await client.post(
        f"/families/{family}/documents/{doc['id']}/share-links",
        json={"password_protect": False},
        headers=_auth(token),
    )
    assert link.status_code == 201, link.text
    public_token = link.json()["token"]
    meta = await document_meta(client, public_token)
    assert meta.status_code == 200
    assert meta.json()["filename"] == "987hsdf98.pdf"
    assert meta.json()["display_name"] == "Sleep test results"
    shared = await document_content(client, public_token)
    assert shared.status_code == 200
    assert shared.headers["content-disposition"] == (
        f"inline; filename=\"{doc['id']}.pdf\"; filename*=UTF-8''{doc['id']}.pdf"
    )
    protected = await client.post(
        f"/families/{family}/documents/{doc['id']}/share-links",
        json={"password_protect": True},
        headers=_auth(token),
    )
    gate = await document_meta(client, protected.json()["token"])
    assert gate.json()["filename"] is None
    assert gate.json()["display_name"] is None
    report = await client.get(
        f"/families/{family}/members/{member}/report",
        params={"sections": "documents"},
        headers=_auth(token),
    )
    assert report.status_code == 200, report.text
    assert report.json()["documents"][0]["filename"] == "987hsdf98.pdf"
    assert report.json()["documents"][0]["display_name"] == "Sleep test results"
    for query in ("Sleep test", "987hsdf98"):
        found = await client.get(
            f"/families/{family}/search", params={"q": query}, headers=_auth(token)
        )
        assert found.status_code == 200, found.text
        hit = next(h for h in found.json()["hits"] if h["id"] == doc["id"])
        assert hit["title"] == "Sleep test results"
    exported = await client.get(
        f"/families/{family}/export", headers=await proof_headers(client, _auth(token), family)
    )
    assert exported.status_code == 200, exported.text
    assert exported.json()["documents"][0]["display_name"] == "Sleep test results"
    backup = await client.get(
        f"/families/{family}/backup", headers=await proof_headers(client, _auth(token), family)
    )
    assert backup.status_code == 200, backup.text
    with zipfile.ZipFile(io.BytesIO(backup.content)) as z:
        manifest = json.loads(z.read("manifest.json"))
        assert manifest["tables"]["documents"][0]["display_name"] == "Sleep test results"
    archived = await client.get(
        f"/families/{family}/archive", headers=await proof_headers(client, _auth(token), family)
    )
    assert archived.status_code == 200, archived.text
    with zipfile.ZipFile(io.BytesIO(archived.content)) as z:
        row = json.loads(z.read("data/documents.json"))[0]
        assert row["display_name"] == "Sleep test results"
        assert row["filename"] == "987hsdf98.pdf"
        assert row["file_path"] == f"documents/{member}/{doc['id']}.pdf"
        assert z.read(row["file_path"]) == b"%PDF-1.4 fake sleep study"
        viewer = shard_payload(z.read("viewer/data/documents-000.js").decode(), "documents")["rows"]
        assert viewer[0]["display_name"] == "Sleep test results"
    other, other_family, _ = await _ctx(client, "rename-import@example.com")
    imported = await client.post(
        f"/families/{other_family}/archive/import",
        files={"file": ("archive.zip", archived.content, "application/zip")},
        headers=_auth(other),
    )
    assert imported.status_code == 200, imported.text
    imported_docs = (
        await client.get(f"/families/{other_family}/documents", headers=_auth(other))
    ).json()
    assert imported_docs[0]["display_name"] == "Sleep test results"
    assert imported_docs[0]["filename"] == "987hsdf98.pdf"


@pytest.mark.asyncio
async def test_document_text_search_uses_new_name_after_warming_the_index(client):
    from tests.test_documents import _upload_bytes

    token, family, member = await _ctx(client, "rename-text@example.com")
    uploaded = await _upload_bytes(
        client, token, family, member, "987hsdf98.txt", b"Haemoglobin 135 g/L", "text/plain"
    )
    assert uploaded.status_code == 201
    doc = uploaded.json()[0]
    before = await client.get(f"/families/{family}/search?q=Haemoglobin", headers=_auth(token))
    assert (
        next(h for h in before.json()["hits"] if h["id"] == doc["id"])["title"] == "987hsdf98.txt"
    )
    renamed = await client.patch(
        f"/families/{family}/documents/{doc['id']}",
        json={"display_name": "Blood results"},
        headers=_auth(token),
    )
    assert renamed.status_code == 200
    after = await client.get(f"/families/{family}/search?q=Haemoglobin", headers=_auth(token))
    assert next(h for h in after.json()["hits"] if h["id"] == doc["id"])["title"] == "Blood results"


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["v1", "v2"])
async def test_custom_name_survives_encrypted_backup_restore(client, db_session, version):
    import app.db as db
    from app.backup.archive import create_backup, restore_backup_archive
    from app.models.document import Document
    from app.security.principal import Principal
    from tests.file_safety_helpers import read_stored_file
    from tests.test_scaling_backup import _ctx as backup_context

    token, family, member, recovery = await backup_context(client, "rename-backup@example.com")
    doc = (await _upload(client, token, family, member, name="original.pdf", exclude=True)).json()[
        0
    ]
    patched = await client.patch(
        f"/families/{family}/documents/{doc['id']}",
        json={"display_name": "Sleep test results"},
        headers=_auth(token),
    )
    assert patched.status_code == 200
    if version == "v1":
        async with db.SessionLocal() as session:
            manifest = await create_backup(session, UUID(family), Principal.worker("backup"))
        backup = json.dumps(manifest).encode()
    else:
        response = await client.get(
            f"/families/{family}/backup", headers=await proof_headers(client, _auth(token), family)
        )
        assert response.status_code == 200
        backup = response.content
    restored = await restore_in_scope(
        restore_backup_archive, db_session, backup, recovery, Principal.worker("restore")
    )
    await db_session.commit()
    assert str(restored) == family
    document = await db_session.get(Document, UUID(doc["id"]))
    assert document.display_name == "Sleep test results"
    assert document.filename == "original.pdf"
    assert await read_stored_file(db_session, document, Principal.worker("verify")) == (
        b"%PDF-1.4 fake sleep study"
    )


@pytest.mark.asyncio
async def test_naming_collection_slice_preserves_slice_order(client):
    token, family, member = await _ctx(client, "rename-slices@example.com")
    upload = await client.post(
        f"/families/{family}/collections",
        headers=_auth(token),
        data={"member_id": member, "name": "Scan"},
        files=[
            ("files", ("001.dcm", b"one", "application/dicom")),
            ("files", ("002.dcm", b"two", "application/dicom")),
        ],
    )
    assert upload.status_code == 201, upload.text
    collection = upload.json()
    first = collection["documents"][0]
    renamed = await client.patch(
        f"/families/{family}/documents/{first['id']}",
        json={"display_name": "Last alphabetically"},
        headers=_auth(token),
    )
    assert renamed.status_code == 200
    detail = await client.get(
        f"/families/{family}/collections/{collection['id']}", headers=_auth(token)
    )
    assert [d["filename"] for d in detail.json()["documents"]] == ["001.dcm", "002.dcm"]
    assert detail.json()["documents"][0]["display_name"] == "Last alphabetically"


@pytest.mark.asyncio
async def test_upload_accepts_a_custom_name_for_a_single_document(client):
    token, family, member = await _ctx(client, "upload-name@example.com")
    resp = await client.post(
        f"/families/{family}/documents",
        files={"file": ("987hsdf98.pdf", b"%PDF-1.4 sleep", "application/pdf")},
        data={
            "member_id": member,
            "document_type": "other",
            "display_name": "  Sleep test results ",
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    doc = resp.json()[0]
    assert doc["display_name"] == "Sleep test results"
    assert doc["filename"] == "987hsdf98.pdf"
    # A blank field means no custom name.
    blank = await client.post(
        f"/families/{family}/documents",
        files={"file": ("plain.pdf", b"%PDF-1.4 plain", "application/pdf")},
        data={"member_id": member, "document_type": "other", "display_name": "   "},
        headers=_auth(token),
    )
    assert blank.status_code == 201, blank.text
    assert blank.json()[0]["display_name"] is None


@pytest.mark.asyncio
async def test_upload_refuses_an_unsafe_custom_name_before_storing(client):
    token, family, member = await _ctx(client, "upload-name-bad@example.com")
    resp = await client.post(
        f"/families/{family}/documents",
        files={"file": ("a.pdf", b"%PDF-1.4 a", "application/pdf")},
        data={"member_id": member, "document_type": "other", "display_name": "a/b"},
        headers=_auth(token),
    )
    assert resp.status_code == 422
    listed = await client.get(f"/families/{family}/documents", headers=_auth(token))
    assert listed.json() == []


@pytest.mark.asyncio
async def test_upload_of_a_zip_ignores_the_custom_name(client):
    token, family, member = await _ctx(client, "upload-name-zip@example.com")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("one.txt", "one")
        z.writestr("two.txt", "two")
    resp = await client.post(
        f"/families/{family}/documents",
        files={"file": ("bundle.zip", buf.getvalue(), "application/zip")},
        data={"member_id": member, "document_type": "other", "display_name": "Everything"},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    assert len(resp.json()) == 2
    assert all(d["display_name"] is None for d in resp.json())


@pytest.mark.asyncio
async def test_upload_of_a_one_file_zip_keeps_the_custom_name(client):
    token, family, member = await _ctx(client, "upload-name-zip1@example.com")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("only.txt", "only")
    resp = await client.post(
        f"/families/{family}/documents",
        files={"file": ("bundle.zip", buf.getvalue(), "application/zip")},
        data={"member_id": member, "document_type": "other", "display_name": "Sleep test results"},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    assert [d["display_name"] for d in resp.json()] == ["Sleep test results"]


@pytest.mark.asyncio
async def test_upload_rejects_a_name_over_400_characters_and_stores_nothing(client):
    token, family, member = await _ctx(client, "upload-name-long@example.com")
    resp = await client.post(
        f"/families/{family}/documents",
        files={"file": ("a.txt", b"hello", "text/plain")},
        data={"member_id": member, "document_type": "other", "display_name": "x" * 401},
        headers=_auth(token),
    )
    assert resp.status_code == 422, resp.text
    listing = await client.get(f"/families/{family}/documents", headers=_auth(token))
    assert listing.json() == []


pytestmark = pytest.mark.usefixtures("host_restore_runner")
