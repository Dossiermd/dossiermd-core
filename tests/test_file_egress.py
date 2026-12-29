"""Real HTTP and archive producers apply the same inert file policy."""

import io
import json
import zipfile

# ruff: noqa: F811 -- imported pytest fixtures are injected by name
from uuid import UUID

import pytest
from sqlalchemy import update

import app.db as db
from app.models.document import Document, ScanStatus
from app.models.export_job import ExportJob
from tests.capability_client import PAGE, handle_headers
from tests.file_safety_helpers import (  # noqa: F401
    CORPUS,
    FIXTURE_NOW,
    PHOTO_B_VERSION,
    SVG_WITH_SCRIPT,
    ZIP_FIXTURE_TIMESTAMP,
    file_world,
)
from tests.recent_auth_cases import proof_headers
from tests.test_file_snapshot import seed_photo

pytestmark = pytest.mark.security_foundation


SHARED = "/capabilities/document/sealed"


async def _read(client, url, headers):  # type: ignore[no-untyped-def]
    """A session/PAT GET, or the opened share link's handle read."""
    if url == SHARED:
        return await client.post(url, json={}, headers=headers)
    return await client.get(url, headers=headers)


def assert_headers(response, suffix):
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in response.headers["content-security-policy"]
    # An ASCII fallback plus the RFC 5987 parameter, both naming the suffix.
    fallback, extended = response.headers["content-disposition"].split("; filename*=UTF-8''")
    assert fallback.endswith(f'.{suffix}"') and extended.endswith(f".{suffix}")


@pytest.mark.parametrize("via", ["session", "pat", "public"])
async def test_active_bytes_leave_only_as_inert_download(file_world, via):
    world = file_world
    doc = await world.store("session", "scan.svg", "image/svg+xml", SVG_WITH_SCRIPT)
    # Legacy rows can still carry the uploaded MIME: the read must reclassify bytes.
    async with db.SessionLocal() as session:
        await session.execute(
            update(Document).where(Document.id == doc.id).values(content_type="image/svg+xml")
        )
        await session.commit()
    headers = {"Authorization": f"Bearer {world.token}"}
    url = f"/families/{world.family}/documents/{doc.id}/content"
    if via == "pat":
        minted = await world.client.post(
            "/me/api-tokens",
            json={
                "name": "synthetic",
                "scopes": ["documents:read"],
                "current_password": "correct horse battery staple",
            },
            headers=headers,
        )
        assert minted.status_code == 201, minted.text
        headers = {"Authorization": f"Bearer {minted.json()['token']}"}
        url = f"/api/v1/documents/{doc.id}/content"
    elif via == "public":
        minted = await world.client.post(
            f"/families/{world.family}/documents/{doc.id}/share-links",
            json={"password_protect": False},
            headers=headers,
        )
        assert minted.status_code == 201, minted.text
        # The server's own answer, before the recipient's page opens it.
        headers = await handle_headers(world.client, "document", minted.json()["token"])
        url = SHARED
    response = await _read(world.client, url, headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/octet-stream"
    if via == "public":
        # Sealed on the device: the server hands out no readable byte of the file.
        assert response.content and SVG_WITH_SCRIPT not in response.content
        assert response.headers["content-disposition"].startswith("attachment")
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        return
    assert response.content == SVG_WITH_SCRIPT
    assert response.headers["content-disposition"] == (
        f"attachment; filename=\"{doc.id}.bin\"; filename*=UTF-8''{doc.id}.bin"
    )
    assert_headers(response, "bin")


@pytest.mark.parametrize("via", ["pat", "public"])
@pytest.mark.parametrize("scan_status", [ScanStatus.clean, ScanStatus.pending])
async def test_private_document_refuses_before_snapshot(file_world, monkeypatch, via, scan_status):
    from app.services import file_snapshot
    from tests.policy_assertions import no_policy_effects

    world = file_world
    doc = await world.store("direct", "control.pdf", "application/pdf", b"%PDF-1.4 synthetic")
    headers = {"Authorization": f"Bearer {world.token}"}
    if via == "pat":
        minted = await world.client.post(
            "/me/api-tokens",
            json={
                "name": "synthetic",
                "scopes": ["documents:read"],
                "current_password": "correct horse battery staple",
            },
            headers=headers,
        )
        assert minted.status_code == 201, minted.text
        headers = {"Authorization": f"Bearer {minted.json()['token']}"}
        url = f"/api/v1/documents/{doc.id}/content"
    else:
        minted = await world.client.post(
            f"/families/{world.family}/documents/{doc.id}/share-links", json={}, headers=headers
        )
        assert minted.status_code == 201, minted.text
        headers = await handle_headers(
            world.client,
            "document",
            minted.json()["token"],
            **PAGE,
            **{"X-Share-Password": minted.json()["password"]},
        )
        url = SHARED
    assert (await _read(world.client, url, headers)).status_code == 200
    async with db.SessionLocal() as session:
        await session.execute(
            update(Document)
            .where(Document.id == doc.id)
            .values(exclude_from_processing=True, scan_status=scan_status)
        )
        await session.commit()

    async def forbidden_capture(*args, **kwargs):
        pytest.fail("private source reached file capture")

    monkeypatch.setattr(file_snapshot, "capture_servable_file", forbidden_capture)
    headers["If-None-Match"] = f'"{FIXTURE_NOW.timestamp()}"'
    with no_policy_effects(monkeypatch) as effects:
        response = await _read(world.client, url, headers)
    assert response.status_code == 404, response.text
    effects.assert_zero()
    if via == "public":
        assert response.json() == {"detail": {"code": "capability_unavailable"}}
        assert response.headers["cache-control"] == "no-store"


async def test_archive_paths_are_inert_and_original_metadata_survives(file_world):
    world = file_world
    active = await world.store("session", "scan.svg", "image/svg+xml", SVG_WITH_SCRIPT)
    pending = await world.store(
        "session", "pending.pdf", "application/pdf", (CORPUS / "control.pdf").read_bytes()
    )
    csv = await world.store("session", "labs.csv", "text/csv", b"analyte,value\nLDL,2.1\n")
    photo = (CORPUS.parent / "phone_photo_gps.heic").read_bytes()
    heic = await world.store("session", "IMG_0001.HEIC", "image/heic", photo)
    async with db.SessionLocal() as session:
        await session.execute(
            update(Document).where(Document.id == pending.id).values(scan_status=ScanStatus.pending)
        )
        # A legacy row keeps its stored type even though the bytes are exported as .txt.
        await session.execute(
            update(Document).where(Document.id == csv.id).values(content_type="text/csv")
        )
        await session.commit()
    await seed_photo(world)
    headers = await proof_headers(
        world.client, {"Authorization": f"Bearer {world.token}"}, world.family
    )
    response = await world.client.get(f"/families/{world.family}/archive", headers=headers)
    assert response.status_code == 200, response.text
    assert_headers(response, "zip")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["file_policy_version"] == 1
        assert manifest["created_at"] == FIXTURE_NOW.isoformat()
        assert all(item.date_time == ZIP_FIXTURE_TIMESTAMP for item in archive.infolist())
        rows = {row["id"]: row for row in json.loads(archive.read("data/documents.json"))}
        row = rows[str(active.id)]
        assert row["filename"] == "scan.svg"
        assert row["file_path"] == f"documents/{world.member}/{active.id}.bin"
        assert archive.read(row["file_path"]) == SVG_WITH_SCRIPT
        assert row["preview_kind"] == "unsupported" and row["file_policy_version"] == 1
        # The viewer checks each path against the classifier's type for the bytes written there,
        # never the stored metadata (a stored text/csv is exported as .txt / text/plain).
        assert row["file_content_type"] == "application/octet-stream"
        legacy = rows[str(csv.id)]
        assert legacy["content_type"] == "text/csv"
        assert legacy["file_path"] == f"documents/{world.member}/{csv.id}.txt"
        assert legacy["file_content_type"] == "text/plain"
        assert legacy["preview_kind"] == "text"
        phone = rows[str(heic.id)]
        assert phone["file_path"] == f"documents/{world.member}/{heic.id}.heic"
        assert phone["file_content_type"] == phone["content_type"] == "image/heic"
        assert archive.read(phone["file_path"]) == photo
        assert rows[str(pending.id)]["file_path"] is None
        assert rows[str(pending.id)]["file_content_type"] is None
        member = next(
            m for m in json.loads(archive.read("data/members.json")) if m["id"] == world.member
        )
        assert member["photo_path"] == f"photos/{world.member}.png"
        assert member["photo_file_content_type"] == "image/png"
        assert member["preview_kind"] == "image"


async def test_conditional_photo_validates_format_before_304(file_world):
    from app.models.family import FamilyMember
    from app.security.principal import Principal
    from app.services.photo import set_member_photo
    from app.tasks import commit_and_run_followups

    world = file_world
    await seed_photo(world)
    url = f"/families/{world.family}/members/{world.member}/photo"
    headers = {"Authorization": f"Bearer {world.token}"}
    response = await world.client.get(url, headers=headers)
    assert response.status_code == 200
    assert_headers(response, "png")
    headers["If-None-Match"] = response.headers["etag"]
    response = await world.client.get(url, headers=headers)
    assert response.status_code == 304
    assert_headers(response, "png")
    replacement = (CORPUS / "control.jpg").read_bytes()
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, UUID(world.member))
        await set_member_photo(
            session,
            member,
            content_type="image/jpeg",
            data=replacement,
            principal=Principal.worker("fixture"),
        )
        member.photo_scan_status = ScanStatus.clean
        member.updated_at = PHOTO_B_VERSION
        await commit_and_run_followups(session)
    response = await world.client.get(url, headers=headers)
    assert response.status_code == 200
    assert response.content == replacement
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["etag"] == f'"{PHOTO_B_VERSION.timestamp()}"'
    headers["If-None-Match"] = response.headers["etag"]
    async with db.SessionLocal() as session:
        await session.execute(
            update(FamilyMember)
            .where(FamilyMember.id == UUID(world.member))
            .values(photo_content_type="image/svg+xml", updated_at=PHOTO_B_VERSION)
        )
        await session.commit()
    response = await world.client.get(url, headers=headers)
    assert response.status_code == 404


@pytest.mark.parametrize(
    "state,expected", [("pending", 409), ("blocked", 410), (None, 410), ("foreign", 404)]
)
async def test_conditional_photo_never_bypasses_scan_or_family(file_world, state, expected):
    from app.models.family import FamilyMember
    from tests.test_malware_scan import _ctx

    world = file_world
    await seed_photo(world)
    token, family = world.token, world.family
    if state == "foreign":
        token, family, _ = await _ctx(world.client, "foreign-photo@example.com")
    else:
        async with db.SessionLocal() as session:
            await session.execute(
                update(FamilyMember)
                .where(FamilyMember.id == UUID(world.member))
                .values(photo_scan_status=state, updated_at=FIXTURE_NOW)
            )
            await session.commit()
    response = await world.client.get(
        f"/families/{family}/members/{world.member}/photo",
        headers={
            "Authorization": f"Bearer {token}",
            "If-None-Match": f'"{FIXTURE_NOW.timestamp()}"',
        },
    )
    assert response.status_code == expected, response.text
    assert "etag" not in response.headers


@pytest.mark.parametrize("kind", ["archive", "backup"])
async def test_saved_artifact_requires_producer_policy_marker(file_world, kind):
    world = file_world
    headers = await proof_headers(
        world.client, {"Authorization": f"Bearer {world.token}"}, world.family
    )
    response = await world.client.post(
        f"/families/{world.family}/exports",
        json={"kind": kind, "viewer_context": {"_file_policy_version": 1}},
        headers=headers,
    )
    assert response.status_code == 202, response.text
    job = response.json()
    assert job["status"] == "ready", job
    async with db.SessionLocal() as session:
        row = await session.get(ExportJob, UUID(job["id"]))
        if kind == "archive":
            assert row.viewer_context["_file_policy_version"] == 1
            row.viewer_context = {
                k: v for k, v in row.viewer_context.items() if k != "_file_policy_version"
            }
            await session.commit()
    response = await world.client.get(
        f"/families/{world.family}/exports/{job['id']}/download", headers=headers
    )
    assert response.status_code == (409 if kind == "archive" else 200), response.text
    if kind == "archive":
        assert response.json()["detail"] == "Export a new archive to download your files safely."
        async with db.SessionLocal() as session:
            row = await session.get(ExportJob, UUID(job["id"]))
            assert row.expires_at is not None
    else:
        assert_headers(response, "zip")


async def test_request_marker_cannot_make_an_unbuilt_archive_downloadable(file_world):
    from app.deps import get_dispatcher
    from app.main import app
    from app.tasks import InlineDispatcher

    class HoldingDispatcher(InlineDispatcher):
        async def run_export(self, session, job_id):
            pass

    headers = await proof_headers(
        file_world.client, {"Authorization": f"Bearer {file_world.token}"}, file_world.family
    )
    app.dependency_overrides[get_dispatcher] = lambda: HoldingDispatcher()
    try:
        response = await file_world.client.post(
            f"/families/{file_world.family}/exports",
            json={
                "kind": "archive",
                "_file_policy_version": 1,
                "viewer_context": {"_file_policy_version": 1},
            },
            headers=headers,
        )
    finally:
        app.dependency_overrides.pop(get_dispatcher, None)
    assert response.status_code == 202, response.text
    job_id = UUID(response.json()["id"])
    async with db.SessionLocal() as session:
        job = await session.get(ExportJob, job_id)
        assert job.status == "pending"
        assert "_file_policy_version" not in (job.viewer_context or {})
        # An old producer could leave ready bytes, but no trusted attestation.
        job.status = "ready"
        job.artifact_bytes = b"synthetic old artifact"
        await session.commit()
    denied = await file_world.client.get(
        f"/families/{file_world.family}/exports/{job_id}/download", headers=headers
    )
    assert denied.status_code == 409
    assert denied.json()["detail"] == "Export a new archive to download your files safely."


async def test_collection_uses_opaque_safe_paths(file_world):
    world = file_world
    doc = await world.store("collection", "scan.svg", "image/svg+xml", SVG_WITH_SCRIPT)
    response = await world.client.get(
        f"/families/{world.family}/collections/{doc.collection_id}/download",
        headers={"Authorization": f"Bearer {world.token}"},
    )
    assert response.status_code == 200, response.text
    assert_headers(response, "zip")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == [f"{doc.id}.bin"]
        assert archive.read(archive.namelist()[0]) == SVG_WITH_SCRIPT


async def test_late_pending_slice_discards_the_partial_collection(file_world, monkeypatch):
    from app.api import documents as api
    from app.services import share_link

    headers = {"Authorization": f"Bearer {file_world.token}"}
    created = await file_world.client.post(
        f"/families/{file_world.family}/collections",
        data={"member_id": file_world.member, "name": "Synthetic"},
        files=[
            ("files", (name, b"Synthetic original", "text/plain"))
            for name in ("first.txt", "second.txt")
        ],
        headers=headers,
    )
    assert created.status_code == 201
    collection_id = created.json()["id"]
    original_slices = api.collection_slices

    async def outdated_metadata(session, collection, *, family_id):
        rows = await original_slices(session, collection, family_id=family_id)
        await session.execute(
            update(Document)
            .where(Document.id == rows[-1][0])
            .values(scan_status=ScanStatus.pending)
        )
        return rows

    spools = []
    original_spool = share_link.tempfile.SpooledTemporaryFile

    def recording_spool(*args, **kwargs):
        spool = original_spool(*args, **kwargs)
        spools.append(spool)
        return spool

    monkeypatch.setattr(api, "collection_slices", outdated_metadata)
    monkeypatch.setattr(share_link.tempfile, "SpooledTemporaryFile", recording_spool)
    response = await file_world.client.get(
        f"/families/{file_world.family}/collections/{collection_id}/download", headers=headers
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "file_scan_pending"
    assert spools and all(spool.closed for spool in spools)


async def test_inbox_legacy_accepted_active_attachment_stays_unavailable(client, monkeypatch):
    from app.models.inbound_mail import InboundMessage
    from app.security.boundary import open_family_cipher
    from app.security.locks import acquire_family_crypto_lock
    from app.security.principal import Principal
    from app.services.inbound_mail.process import load_summary
    from tests.file_safety_helpers import fixture_mail
    from tests.inbound_mail_helpers import auth
    from tests.test_inbox_filing import _ready

    ctx, msg = await _ready(
        client,
        monkeypatch,
        "legacy-file@example.com",
        fixture_mail("scan.png", "image/png", SVG_WITH_SCRIPT),
    )
    # Current ingress must drop active types. Simulate only a legacy stored summary
    # that accepted this attachment; retain the real encrypted mail and split seam.
    async with db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        principal = Principal.user(str(ctx.user_id))
        await acquire_family_crypto_lock(session, row.family_id, blocking=True)
        summary = await load_summary(session, row, principal=principal, reason="preview inbox part")
        part = next(p for p in summary.parts if p.filename == "scan.png")
        assert part.kind == "dropped"
        part.kind = "attachment"
        part.drop_reason = None
        async with open_family_cipher(
            session, row.family_id, principal, reason="preview inbox part"
        ) as cipher:
            row.summary_ciphertext = cipher.encrypt_str(
                summary.model_dump_json(), context=row.aad_context("summary_ciphertext")
            )
        await session.commit()
        part_id = part.part_id
    response = await client.get(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/parts/{part_id}", headers=auth(ctx.token)
    )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "attachment not found"


@pytest.mark.parametrize("valid", [False, True])
async def test_meal_photo_validates_bytes_even_for_matching_etag(file_world, valid):
    from app.models.nutrition import Meal, MealPhoto
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    world = file_world
    raw = (CORPUS / "control.jpg").read_bytes() if valid else SVG_WITH_SCRIPT
    photo_id = UUID(int=900)
    async with db.SessionLocal() as session:
        row = MealPhoto(
            id=photo_id,
            family_id=UUID(world.family),
            member_id=UUID(world.member),
            logged_on=FIXTURE_NOW.date(),
            meal=Meal.lunch,
            image_content_type="image/jpeg",
            image_size_bytes=len(raw),
            created_at=FIXTURE_NOW,
            updated_at=FIXTURE_NOW,
        )
        async with open_family_cipher(
            session, row.family_id, Principal.worker("fixture"), reason="read meal photo"
        ) as cipher:
            row.image_ciphertext = cipher.encrypt(raw, context=row.aad_context("image_ciphertext"))
        session.add(row)
        await session.commit()
    response = await world.client.get(
        f"/families/{world.family}/meal-photos/{photo_id}",
        headers={
            "Authorization": f"Bearer {world.token}",
            "If-None-Match": f'"{FIXTURE_NOW.timestamp()}"',
        },
    )
    assert response.status_code == (304 if valid else 404), response.text
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in response.headers["content-security-policy"]
    if valid:
        assert_headers(response, "jpg")
    archive = await world.client.get(
        f"/families/{world.family}/archive",
        headers=await proof_headers(
            world.client, {"Authorization": f"Bearer {world.token}"}, world.family
        ),
    )
    assert archive.status_code == 200
    with zipfile.ZipFile(io.BytesIO(archive.content)) as opened:
        paths = [name for name in opened.namelist() if name.startswith("meal-photos/")]
        assert bool(paths) == valid
        if valid:
            assert paths == [f"meal-photos/{world.member}/{photo_id}.jpg"]
            assert opened.read(paths[0]) == raw


@pytest.mark.parametrize("deployment", ["self_hosted", "hosted"])
@pytest.mark.parametrize("state", [ScanStatus.pending, ScanStatus.blocked, None, "unknown"])
def test_scan_refusals_have_explicit_file_security_headers(state, deployment, monkeypatch):
    from fastapi import HTTPException

    from app.config import get_settings
    from app.services.scan_gate import require_servable

    monkeypatch.setattr(get_settings(), "deployment_kind", deployment)
    with pytest.raises(HTTPException) as denied:
        require_servable(state)
    assert denied.value.headers["cache-control"] == "no-store"
    assert denied.value.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in denied.value.headers["content-security-policy"]


@pytest.mark.parametrize("conditional", [False, True])
async def test_erasure_revokes_photo_access_before_physical_deletion(file_world, conditional):
    from app.models.family import FamilyMember

    await seed_photo(file_world)
    async with db.SessionLocal() as session:
        await session.execute(
            update(FamilyMember)
            .where(FamilyMember.id == UUID(file_world.member))
            .values(erasure_requested_at=FIXTURE_NOW)
        )
        await session.commit()
    headers = {"Authorization": f"Bearer {file_world.token}"}
    if conditional:
        headers["If-None-Match"] = f'"{FIXTURE_NOW.timestamp()}"'
    response = await file_world.client.get(
        f"/families/{file_world.family}/members/{file_world.member}/photo", headers=headers
    )
    assert response.status_code == 404


def test_viewer_missing_scan_verdict_is_not_promoted():
    from app.export.viewer import _adapt_documents

    assert _adapt_documents({"id": "old", "file_path": "documents/old.pdf"})["scan_status"] is None


@pytest.mark.parametrize("size", [0, len(SVG_WITH_SCRIPT)])
async def test_legacy_photo_original_survives_archive_as_bin(file_world, size):
    from app.models.family import FamilyMember
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    world = file_world
    await seed_photo(world)
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, UUID(world.member))
        async with open_family_cipher(
            session, member.family_id, Principal.worker("fixture"), reason="set member photo"
        ) as cipher:
            member.photo_ciphertext = cipher.encrypt(
                SVG_WITH_SCRIPT, context=member.photo_aad("photo_ciphertext")
            )
        member.photo_content_type = "image/png"
        member.photo_size_bytes = size
        await session.commit()
    headers = {"Authorization": f"Bearer {world.token}"}
    response = await world.client.get(
        f"/families/{world.family}/members/{world.member}/photo", headers=headers
    )
    assert response.status_code == 404
    # Authorized copy of record keeps the original, with an inert target.
    response = await world.client.get(
        f"/families/{world.family}/archive",
        headers=await proof_headers(world.client, headers, world.family),
    )
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        row = next(
            m for m in json.loads(archive.read("data/members.json")) if m["id"] == world.member
        )
        assert row["photo_path"] == f"photos/{world.member}.bin"
        assert row["preview_kind"] == "unsupported"
        assert archive.read(row["photo_path"]) == SVG_WITH_SCRIPT


@pytest.mark.parametrize("backend", ["db", "fs"])
@pytest.mark.parametrize("size", [0, -1])
@pytest.mark.parametrize("consumer", ["live", "archive", "moveout"])
async def test_legacy_unknown_size_photo_survives(file_world, monkeypatch, backend, size, consumer):
    from app.export.portable import build_portable_archive
    from app.models.family import FamilyMember
    from app.security.principal import Principal
    from app.services import file_snapshot, photo
    from app.services.blobstore import FsBlobStore
    from app.services.feature_flags import PolicyActor

    world = file_world
    if backend == "fs":
        store = FsBlobStore(str(world.tmp_path / "legacy-photos"))
        monkeypatch.setattr(photo, "get_blob_store", lambda: store)
        monkeypatch.setattr(photo, "blob_store_for", lambda backend: store)
        monkeypatch.setattr(file_snapshot, "blob_store_for", lambda backend: store)
    await seed_photo(world)
    if size < 0:
        # A negative logical size would be quota credit; the
        # check constraint now refuses it, so the only legacy "unknown" size left is 0.
        from sqlalchemy.exc import IntegrityError

        async with db.SessionLocal() as session:
            with pytest.raises(IntegrityError, match="photo_size_nonnegative"):
                await session.execute(
                    update(FamilyMember)
                    .where(FamilyMember.id == UUID(world.member))
                    .values(photo_size_bytes=size, updated_at=FIXTURE_NOW)
                )
        return
    async with db.SessionLocal() as session:
        await session.execute(
            update(FamilyMember)
            .where(FamilyMember.id == UUID(world.member))
            .values(photo_size_bytes=size, updated_at=FIXTURE_NOW)
        )
        await session.commit()
    headers = {"Authorization": f"Bearer {world.token}"}
    raw = (CORPUS / "control.png").read_bytes()
    if consumer == "live":
        response = await world.client.get(
            f"/families/{world.family}/members/{world.member}/photo", headers=headers
        )
        assert response.status_code == 200, response.text
        assert response.content == raw
        assert_headers(response, "png")
        return
    if consumer == "archive":
        response = await world.client.get(
            f"/families/{world.family}/archive",
            headers=await proof_headers(world.client, headers, world.family),
        )
        assert response.status_code == 200, response.text
        spool = io.BytesIO(response.content)
    else:
        async with db.SessionLocal() as session:
            spool, _ = await build_portable_archive(
                session,
                UUID(world.family),
                Principal.worker("move-out"),
                now=FIXTURE_NOW,
                member_ids={UUID(world.member)},
                include_pending=True,
                export_actor=PolicyActor(
                    None, export_mode="transport", member_ids=frozenset({UUID(world.member)})
                ),
            )
    with spool, zipfile.ZipFile(spool) as archive:
        row = next(
            m for m in json.loads(archive.read("data/members.json")) if m["id"] == world.member
        )
        assert row["photo_path"] == f"photos/{world.member}.png"
        assert archive.read(row["photo_path"]) == raw


@pytest.mark.parametrize("kind", ["document", "member_photo"])
@pytest.mark.parametrize("consumer", ["live", "archive", "moveout"])
async def test_missing_s3_file_is_unavailable(file_world, monkeypatch, kind, consumer):
    from app.export.portable import build_portable_archive
    from app.models.family import FamilyMember
    from app.security.principal import Principal
    from app.services import documents, file_snapshot, photo
    from app.services.blobstore import S3BlobStore
    from app.services.feature_flags import PolicyActor
    from tests.test_scaling_blobstore import _FakeS3Client

    world = file_world
    store = S3BlobStore(bucket="synthetic", client=_FakeS3Client())
    for module in (documents, photo):
        monkeypatch.setattr(module, "get_blob_store", lambda: store)
    for module in (documents, file_snapshot, photo):
        monkeypatch.setattr(module, "blob_store_for", lambda backend: store)
    if kind == "member_photo":
        await seed_photo(world)
        file_id = world.member
        async with db.SessionLocal() as session:
            member = await session.get(FamilyMember, UUID(file_id))
            await store.delete(member.photo_storage_ref)
        url = f"/families/{world.family}/members/{file_id}/photo"
    else:
        doc = await world.store("direct", "control.txt", "text/plain", b"Synthetic original")
        file_id = str(doc.id)
        await store.delete(doc.storage_ref)
        url = f"/families/{world.family}/documents/{file_id}/content"
    headers = {"Authorization": f"Bearer {world.token}"}
    if consumer == "live":
        response = await world.client.get(url, headers=headers)
        assert response.status_code == 404, response.text
        return
    if consumer == "archive":
        response = await world.client.get(
            f"/families/{world.family}/archive",
            headers=await proof_headers(world.client, headers, world.family),
        )
        assert response.status_code == 200, response.text
        spool = io.BytesIO(response.content)
    else:
        async with db.SessionLocal() as session:
            spool, _ = await build_portable_archive(
                session,
                UUID(world.family),
                Principal.worker("move-out"),
                now=FIXTURE_NOW,
                member_ids={UUID(world.member)},
                include_pending=True,
                export_actor=PolicyActor(
                    None, export_mode="transport", member_ids=frozenset({UUID(world.member)})
                ),
            )
    dataset, path_key = (
        ("members", "photo_path") if kind == "member_photo" else ("documents", "file_path")
    )
    with spool, zipfile.ZipFile(spool) as archive:
        row = next(
            r for r in json.loads(archive.read(f"data/{dataset}.json")) if r["id"] == file_id
        )
        assert row[path_key] is None
        assert not any(name.startswith(("photos/", "documents/")) for name in archive.namelist())


async def test_collection_with_missing_s3_slice_refuses(file_world, monkeypatch):
    from app.services import documents, file_snapshot
    from app.services.blobstore import S3BlobStore
    from tests.test_scaling_blobstore import _FakeS3Client

    store = S3BlobStore(bucket="synthetic", client=_FakeS3Client())
    monkeypatch.setattr(documents, "get_blob_store", lambda: store)
    monkeypatch.setattr(documents, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(file_snapshot, "blob_store_for", lambda backend: store)
    doc = await file_world.store("collection", "control.txt", "text/plain", b"Synthetic original")
    await store.delete(doc.storage_ref)
    response = await file_world.client.get(
        f"/families/{file_world.family}/collections/{doc.collection_id}/download",
        headers={"Authorization": f"Bearer {file_world.token}"},
    )
    assert response.status_code == 404, response.text
