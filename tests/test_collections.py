"""Document collections — folder/zip uploads grouped as one study, listed and viewed."""

from __future__ import annotations

import datetime
import io
import uuid
import zipfile

import pytest

from app import db
from app.models.admin_user import AdminRole, AdminUser
from app.security.passwords import hash_password
from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _admin_token(client) -> str:
    """Seed an admin-realm operator and log in (the console uses admin_users now)."""
    async with db.SessionLocal() as s:
        s.add(
            AdminUser(
                email="ops@example.com",
                password_hash=hash_password("supersecretpw123"),
                display_name="ops",
                role=AdminRole.super_admin,
            )
        )
        await s.commit()
    from tests.operator_cases import operator_bearer

    return await operator_bearer(client, email="ops@example.com", password="supersecretpw123")


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


@pytest.mark.asyncio
async def test_folder_upload_creates_collection(client):
    token, unit_id, self_id = await _ctx(client, "scan@example.com")
    # A "folder" is many files sent under the same field.
    files = [
        ("files", (f"IM{i:03d}.dcm", b"DICM" + bytes([i]) * 64, "application/dicom"))
        for i in range(3)
    ]
    resp = await client.post(
        f"/families/{unit_id}/collections",
        data={"member_id": self_id, "name": "Brain MRI 2024", "document_type": "imaging"},
        files=files,
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    col = resp.json()
    assert col["name"] == "Brain MRI 2024"
    assert col["document_count"] == 3
    assert col["size_bytes"] == 3 * (4 + 64)  # "DICM" + 64 bytes each
    assert len(col["documents"]) == 3
    assert all(d["collection_id"] == col["id"] for d in col["documents"])

    # It shows up in the collections list with the right count.
    cols = (await client.get(f"/families/{unit_id}/collections", headers=_auth(token))).json()
    assert any(c["id"] == col["id"] and c["document_count"] == 3 for c in cols)

    # And its slices come back ordered for the viewer.
    detail = (
        await client.get(f"/families/{unit_id}/collections/{col['id']}", headers=_auth(token))
    ).json()
    assert [d["filename"] for d in detail["documents"]] == ["IM000.dcm", "IM001.dcm", "IM002.dcm"]

    # The grouped slices are excluded from the loose-documents list.
    loose = (
        await client.get(
            f"/families/{unit_id}/documents", params={"ungrouped": True}, headers=_auth(token)
        )
    ).json()
    assert loose == []


@pytest.mark.asyncio
async def test_zip_upload_unpacks_into_one_collection(client):
    token, unit_id, self_id = await _ctx(client, "zipscan@example.com")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(4):
            zf.writestr(f"slice{i}.dcm", b"DICM" + bytes([i]) * 32)
    resp = await client.post(
        f"/families/{unit_id}/collections",
        data={"member_id": self_id, "name": "CT chest"},
        files={"files": ("ct.zip", buf.getvalue(), "application/zip")},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["document_count"] == 4


@pytest.mark.asyncio
async def test_collection_counts_as_one_document_in_stats(client):
    token, unit_id, self_id = await _ctx(client, "count@example.com")
    # A 3-slice study…
    await client.post(
        f"/families/{unit_id}/collections",
        data={"member_id": self_id, "name": "MRI"},
        files=[
            ("files", (f"s{i}.dcm", b"DICM" + bytes([i]) * 16, "application/dicom"))
            for i in range(3)
        ],
        headers=_auth(token),
    )
    # …plus one loose document.
    await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": self_id, "document_type": "letter"},
        files={"file": ("note.txt", b"hello", "text/plain")},
        headers=_auth(token),
    )
    admin = await _admin_token(client)
    stats = (await client.get("/admin/stats", headers=_auth(admin))).json()
    # The series counts as 1, not 3 → 1 collection + 1 loose = 2 (not 4).
    assert stats["documents"] == 2


@pytest.mark.asyncio
async def test_dicomdir_index_file_is_skipped(client):
    """A scan folder's DICOMDIR index (no pixels) shouldn't become a viewable
    slice — it's dropped, leaving only the real images."""
    token, unit_id, self_id = await _ctx(client, "ddir@example.com")
    files = [
        ("files", ("DICOMDIR", b"DICM-index-no-pixels", "application/octet-stream")),
        ("files", ("IM001.dcm", b"DICM" + b"a" * 64, "application/dicom")),
        ("files", ("IM002.dcm", b"DICM" + b"b" * 64, "application/dicom")),
    ]
    resp = await client.post(
        f"/families/{unit_id}/collections",
        data={"member_id": self_id, "name": "CT"},
        files=files,
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    col = resp.json()
    assert col["document_count"] == 2  # DICOMDIR dropped
    assert {d["filename"] for d in col["documents"]} == {"IM001.dcm", "IM002.dcm"}


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_download_collection_as_zip(lease_client):
    client = lease_client
    token, unit_id, self_id = await _ctx(client, f"dlcol-{uuid.uuid4().hex[:8]}@example.com")
    files = [
        ("files", (f"IM{i}.dcm", b"DICM" + bytes([i]) * 8, "application/dicom")) for i in range(2)
    ]
    col = (
        await client.post(
            f"/families/{unit_id}/collections",
            data={"member_id": self_id, "name": "CT chest"},
            files=files,
            headers=_auth(token),
        )
    ).json()
    resp = await client.get(
        f"/families/{unit_id}/collections/{col['id']}/download", headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/zip")
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    # Members are server-named "<document id>.<safe suffix>", never the
    # uploaded filename; these bytes are not a real DICOM preamble, so they ride as binary.
    ids = {d["filename"]: d["id"] for d in col["documents"]}
    assert sorted(zf.namelist()) == sorted(f"{ids[n]}.bin" for n in ("IM0.dcm", "IM1.dcm"))
    assert zf.read(f"{ids['IM0.dcm']}.bin") == b"DICM" + bytes([0]) * 8  # decrypted round-trip


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_shared_collection_zip_admits_through_the_family_lease(lease_client, monkeypatch):
    """A collection share link builds its ZIP behind the same admission as the signed-in
    download: the family lease (``zip.family``, PostgreSQL only — the strict lane runs this on
    ``pg_client``), then a process slot (``zip.process``), via ``/capabilities/document/content``.
    Only a family whose keys the server holds has such a link: others share a sealed copy."""
    from app.models.document import DocumentShareLink
    from app.services.share_link import hash_token
    from tests.capability_client import document_content
    from tests.device_transport import open_families_on_the_server

    client = lease_client
    token, unit_id, self_id = await _ctx(client, f"shcol-{uuid.uuid4().hex[:8]}@example.com")
    col = (
        await client.post(
            f"/families/{unit_id}/collections",
            data={"member_id": self_id, "name": "MRI knee"},
            files=[("files", ("IM0.dcm", b"DICM" + bytes([7]) * 8, "application/dicom"))],
            headers=_auth(token),
        )
    ).json()
    raw = uuid.uuid4().hex
    creator = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with db.SessionLocal() as session:
        session.add(
            DocumentShareLink(
                created_by_user_id=uuid.UUID(creator),
                family_id=uuid.UUID(unit_id),
                collection_id=uuid.UUID(col["id"]),
                token=hash_token(raw),
                expires_at=datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=1),
            )
        )
        await session.commit()
    open_families_on_the_server(monkeypatch.setattr)
    public = await document_content(client, raw)
    assert public.status_code == 200, public.text
    assert public.headers["content-type"].startswith("application/zip")
    doc_id = col["documents"][0]["id"]
    with zipfile.ZipFile(io.BytesIO(public.content)) as zf:
        assert zf.namelist() == [f"{doc_id}.bin"]
        assert zf.read(f"{doc_id}.bin") == b"DICM" + bytes([7]) * 8


@pytest.mark.asyncio
async def test_delete_collection_removes_its_documents(client):
    token, unit_id, self_id = await _ctx(client, "delcol@example.com")
    resp = await client.post(
        f"/families/{unit_id}/collections",
        data={"member_id": self_id, "name": "X-ray"},
        files=[("files", ("a.dcm", b"DICM" + b"x" * 40, "application/dicom"))],
        headers=_auth(token),
    )
    col_id = resp.json()["id"]
    d = await client.delete(f"/families/{unit_id}/collections/{col_id}", headers=_auth(token))
    assert d.status_code == 204
    assert (
        await client.get(f"/families/{unit_id}/collections/{col_id}", headers=_auth(token))
    ).status_code == 404
    # The files are gone too (default delete_documents=true).
    docs = (await client.get(f"/families/{unit_id}/documents", headers=_auth(token))).json()
    assert docs == []


@pytest.mark.asyncio
async def test_collection_audit_uses_uuid_while_product_keeps_clinical_name(client):
    import uuid

    from sqlalchemy import select

    from app.models.audit import AuditAction, AuditLog

    token, family, member = await _ctx(client, "collection-audit@example.com")
    base = f"/families/{family}/collections"
    response = await client.post(
        base,
        headers=_auth(token),
        data={
            "member_id": member,
            "name": "CLINICAL_COLLECTION_SENTINEL",
            "document_type": "imaging",
        },
        files=[
            ("files", ("CLINICAL_FILENAME_SENTINEL.dcm", b"DICM" + b"0" * 64, "application/dicom"))
        ],
    )
    assert response.status_code == 201
    collection = response.json()
    assert collection["name"] == "CLINICAL_COLLECTION_SENTINEL"
    assert (
        await client.get(base + "/" + collection["id"] + "/download", headers=_auth(token))
    ).status_code == 200
    assert (
        await client.delete(base + "/" + collection["id"], headers=_auth(token))
    ).status_code == 204
    async with db.SessionLocal() as session:
        rows = (
            (await session.execute(select(AuditLog).where(AuditLog.family_id == uuid.UUID(family))))
            .scalars()
            .all()
        )
        selected = [row for row in rows if row.resource == collection["id"]]
        assert {AuditAction.document_read, AuditAction.document_delete} <= {
            row.action for row in selected
        }
        assert all("SENTINEL" not in ((row.resource or "") + (row.reason or "")) for row in rows)
