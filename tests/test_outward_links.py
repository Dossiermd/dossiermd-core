"""Device-sealed doctor and document links (ADR-0061).

Every test plays the member's device with the reference seal: prepare (the server's checks
and the report to seal), upload the envelope, activate, then the recipient's page opens the
link through the capability transport and decrypts what ``/capabilities/*/sealed`` returns.
"""

from __future__ import annotations

import json
import uuid
from urllib.parse import quote

import pytest
from sqlalchemy import select

from app import db
from app.models.outward import BLOB_DELETED, OutwardBlob, OutwardSource
from app.models.report import ProfileShareLink
from app.models.schedule import Notification
from app.security import outward_seal as seal
from app.services.private_egress import EgressPurpose, SourceRef, sources_eligible
from tests.outward_helpers import Device, device_member, open_handle, sealed_report
from tests.report_review_cases import enforced_mode  # noqa: F401
from tests.test_share_links import DOC
from tests.test_tno_outward_reports import _review_token

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enforced_mode")]

SCOPE = {"sections": ["records"], "expires_in_days": 7}
UNAVAILABLE = {"detail": {"code": "capability_unavailable"}}


async def _prepare(dev: Device, mid: str, *, password: bool = True):  # type: ignore[no-untyped-def]
    token = await _review_token(dev, mid, SCOPE)
    return await dev.post(
        f"/families/{dev.fid}/members/{mid}/report-links/prepare",
        {**SCOPE, "password": password, "review_token": token},
    )


async def _share(dev: Device, mid: str, *, password: bool = True):  # type: ignore[no-untyped-def]
    """Prepare, seal, upload and activate; returns (activated json, k_link, keys, prepared)."""
    prepared = await _prepare(dev, mid, password=password)
    assert prepared.status_code == 201, prepared.text
    p = prepared.json()
    # What the device checks before sealing: the purpose, the person and the owning link.
    assert p["purpose"] == "report" and p["member_id"] == mid and p["link_id"]
    assert p["schedule_id"] is None and p["grant_id"] is None
    body = json.dumps(p["report"]).encode()
    envelope, k_link, keys, salt = sealed_report(p["blob_id"], body, password=password)
    up = await dev.put(f"/families/{dev.fid}/outward-blobs/{p['blob_id']}", envelope)
    assert up.status_code == 204, up.text
    activate: dict = {}
    if keys is not None:
        activate = {"auth_salt": seal.b64u(salt), "auth_verifier": seal.b64u(keys.verifier)}
    done = await dev.post(f"/families/{dev.fid}/report-links/{p['link_id']}/activate", activate)
    assert done.status_code == 200, done.text
    # The page URL comes back without the key; the device only appends ``&k=``.
    out = done.json()
    assert out["url"].endswith("/report#token=" + quote(out["token"], safe=""))
    assert "&k=" not in out["url"]
    return out, k_link, keys, p


def _auth(keys: seal.PasswordKeys) -> dict[str, str]:
    return {"X-Share-Auth": seal.b64u(keys.auth)}


async def _opened_notices(prepared: dict) -> int:
    """How many "your link was opened" bells the link's creator has."""
    async with db.SessionLocal() as session:
        rows = await session.scalars(
            select(Notification).where(
                Notification.kind == "share_used",
                Notification.source_record_id == uuid.UUID(prepared["link_id"]),
            )
        )
        return len(rows.all())


async def test_doctor_link_round_trip_through_the_sealed_route(client):
    dev, mid = await device_member(client, "seal-doc")
    created, k_link, keys, prepared = await _share(dev, mid)
    assert prepared["report"]["member_name"] is not None
    assert created["token"] and created["as_of"]
    handle = await open_handle(client, "report", created["token"])
    meta = await client.post("/capabilities/report/meta", json={}, headers=handle)
    assert meta.status_code == 200, meta.text
    m = meta.json()
    assert m["sealed"] is True and m["requires_password"] is True and m["needs_link_key"] is True
    assert m["kdf"]["params"] == seal.KDF_PARAMS and m["as_of"]
    unproven = await client.post("/capabilities/report/sealed", json={}, headers=handle)
    assert unproven.status_code == 401
    assert await _opened_notices(prepared) == 0
    got = await client.post(
        "/capabilities/report/sealed", json={}, headers={**handle, **_auth(keys)}
    )
    assert got.status_code == 200, got.text
    assert await _opened_notices(prepared) == 1
    assert got.headers["content-type"] == "application/octet-stream"
    assert "no-store" in got.headers["cache-control"]
    assert got.headers["content-disposition"].startswith("attachment")
    _meta, body = seal.unframe(seal.open_envelope(got.content, k_link=k_link, pw_root=keys.pw_root))
    assert json.loads(body)["sections"] is not None
    # The live content route never serves a sealed link.
    live = await client.post("/capabilities/report/content", json={}, headers=handle)
    assert live.status_code == 404 and live.json() == UNAVAILABLE


async def test_only_a_wrong_auth_is_charged_and_the_budget_fails_closed(client, monkeypatch):
    dev, mid = await device_member(client, "seal-auth")
    created, _k, keys, _p = await _share(dev, mid)
    charged: list[str] = []
    import app.services.ratelimit as rl

    real = rl.FailureLimit.record_failure

    async def spy(self):  # type: ignore[no-untyped-def]
        if self.bucket.startswith("rl:sharepw:"):
            charged.append(self.bucket)
        return await real(self)

    monkeypatch.setattr(rl.FailureLimit, "record_failure", spy)
    handle = await open_handle(client, "report", created["token"])
    missing = await client.post("/capabilities/report/sealed", json={}, headers=handle)
    assert missing.status_code == 401 and missing.json()["detail"] == "password_required"
    malformed = await client.post(
        "/capabilities/report/sealed", json={}, headers={**handle, "X-Share-Auth": "!!"}
    )
    wrong = await client.post(
        "/capabilities/report/sealed",
        json={},
        headers={**handle, "X-Share-Auth": seal.b64u(b"\x00" * 32)},
    )
    for refused in (malformed, wrong):
        assert refused.status_code == 401 and refused.json()["detail"] == "password_incorrect"
        assert refused.content.find(b"DMOS") < 0
    assert len(charged) == 2  # the missing proof cost nothing
    right = {**handle, "X-Share-Auth": seal.b64u(keys.auth)}
    assert (
        await client.post("/capabilities/report/sealed", json={}, headers=right)
    ).status_code == 200
    assert len(charged) == 2

    async def unreachable(self):  # type: ignore[no-untyped-def]
        raise self._unavailable()

    monkeypatch.setattr(rl.FailureLimit, "check", unreachable)
    held = await client.post(
        "/capabilities/report/sealed",
        json={},
        headers={**handle, "X-Share-Auth": seal.b64u(b"\x00" * 32)},
    )
    assert held.status_code == 503


async def test_passwordless_link_needs_no_auth(client):
    dev, mid = await device_member(client, "seal-nopw")
    created, k_link, _keys, _p = await _share(dev, mid, password=False)
    handle = await open_handle(client, "report", created["token"])
    meta = (await client.post("/capabilities/report/meta", json={}, headers=handle)).json()
    assert meta["requires_password"] is False and meta["kdf"] is None
    got = await client.post("/capabilities/report/sealed", json={}, headers=handle)
    assert got.status_code == 200
    seal.open_envelope(got.content, k_link=k_link)


async def test_prepare_refuses_a_grant_carrying_the_private_slot(client):
    dev, mid = await device_member(client, "seal-scope")
    dev.standard_only = False
    refused = await _prepare(dev, mid)
    assert refused.status_code == 400
    assert refused.json()["detail"]["code"] == "grant_scope_too_wide"


async def test_prepare_without_a_grant_is_vault_locked(client):
    dev, mid = await device_member(client, "seal-nogrant")
    path = f"/families/{dev.fid}/members/{mid}/report-links/prepare"
    refused = await client.post(path, json={**SCOPE, "password": True}, headers=dev.bare())
    assert refused.status_code == 428


async def test_legacy_mint_in_a_device_held_family_needs_a_sealed_copy(client):
    dev, mid = await device_member(client, "seal-legacy")
    minted = await dev.post(
        f"/families/{dev.fid}/members/{mid}/report-links",
        {**SCOPE, "password_protect": False, "review_token": await _review_token(dev, mid, SCOPE)},
    )
    assert minted.status_code == 409
    assert minted.json()["detail"]["code"] == "sealed_mint_required"


async def test_upload_header_mismatch_and_lease(client):
    dev, mid = await device_member(client, "seal-hdr")
    p = (await _prepare(dev, mid)).json()
    path = f"/families/{dev.fid}/outward-blobs/{p['blob_id']}"
    # Another blob's id in the header.
    other, *_ = sealed_report(str(uuid.uuid4()), b"{}", password=True)
    bad = await dev.put(path, other)
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "envelope_mismatch"
    # The wrong key mix (no password layer, but the reservation has one).
    nopw, *_ = sealed_report(p["blob_id"], b"{}", password=False)
    bad = await dev.put(path, nopw)
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "envelope_mismatch"
    garbage = await dev.put(path, b"not an envelope at all, clearly not" * 3)
    assert garbage.status_code == 400 and garbage.json()["detail"]["code"] == "envelope_invalid"
    # Activating before any upload is refused.
    early = await dev.post(f"/families/{dev.fid}/report-links/{p['link_id']}/activate", {})
    assert early.status_code == 409
    # A lapsed lease refuses the upload.
    async with db.SessionLocal() as session:
        blob = await session.get(OutwardBlob, uuid.UUID(p["blob_id"]))
        assert blob is not None
        import datetime

        blob.lease_expires_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1)
        await session.commit()
    good, *_ = sealed_report(p["blob_id"], b"{}", password=True)
    late = await dev.put(path, good)
    assert late.status_code == 409 and late.json()["detail"]["code"] == "lease_expired"


async def test_unactivated_link_is_no_link_and_activation_needs_matching_auth(client):
    dev, mid = await device_member(client, "seal-act")
    p = (await _prepare(dev, mid)).json()
    envelope, _k, keys, salt = sealed_report(p["blob_id"], b"{}", password=True)
    assert (
        await dev.put(f"/families/{dev.fid}/outward-blobs/{p['blob_id']}", envelope)
    ).status_code == 204
    listed = await dev.get(f"/families/{dev.fid}/members/{mid}/report-links")
    assert listed.status_code == 200 and listed.json() == []
    act = f"/families/{dev.fid}/report-links/{p['link_id']}/activate"
    missing = await dev.post(act, {})
    assert missing.status_code == 400 and missing.json()["detail"]["code"] == "auth_mismatch"
    ok = await dev.post(
        act, {"auth_salt": seal.b64u(salt), "auth_verifier": seal.b64u(keys.verifier)}
    )
    assert ok.status_code == 200
    again = await dev.post(
        act, {"auth_salt": seal.b64u(salt), "auth_verifier": seal.b64u(keys.verifier)}
    )
    assert again.status_code == 409
    listed = await dev.get(f"/families/{dev.fid}/members/{mid}/report-links")
    [row] = listed.json()
    assert row["password_protected"] is True and row["token"] is None


async def test_revoke_deletes_the_blob(client):
    dev, mid = await device_member(client, "seal-revoke")
    created, _k, keys, p = await _share(dev, mid)
    gone = await dev.delete(f"/families/{dev.fid}/report-links/{created['link_id']}")
    assert gone.status_code == 204
    async with db.SessionLocal() as session:
        state, data = (
            await session.execute(
                select(OutwardBlob.state, OutwardBlob.ciphertext).where(
                    OutwardBlob.id == uuid.UUID(p["blob_id"])
                )
            )
        ).one()
        assert state == BLOB_DELETED and data is None
        assert not list(
            await session.scalars(
                select(OutwardSource).where(OutwardSource.blob_id == uuid.UUID(p["blob_id"]))
            )
        )
    opened = await client.post(
        "/capabilities/open", json={"purpose": "report", "token": created["token"]}
    )
    assert opened.status_code == 404


async def test_manifest_records_sources_and_making_one_private_clears_the_copy(client):
    dev, mid = await device_member(client, "seal-private")
    created, _k, keys, p = await _share(dev, mid)
    async with db.SessionLocal() as session:
        kinds = {
            (row.kind, str(row.source_id))
            for row in await session.scalars(
                select(OutwardSource).where(OutwardSource.blob_id == uuid.UUID(p["blob_id"]))
            )
        }
    record_ids = [sid for kind, sid in kinds if kind == "medical_records"]
    assert record_ids, kinds
    assert ("family_members", mid) in kinds
    dev.standard_only = False  # moving a row to the private slot needs the private key
    made_private = await dev.client.patch(
        f"/families/{dev.fid}/records/{record_ids[0]}",
        json={"exclude_from_processing": True},
        headers=dev.headers("PATCH", f"/families/{dev.fid}/records/{record_ids[0]}"),
    )
    assert made_private.status_code == 200, made_private.text
    async with db.SessionLocal() as session:
        blob = await session.get(OutwardBlob, uuid.UUID(p["blob_id"]))
        assert blob is not None and blob.state == BLOB_DELETED
        link = await session.get(ProfileShareLink, uuid.UUID(created["link_id"]))
        assert link is not None and link.revoked_at is not None
    handle = await client.post(
        "/capabilities/open", json={"purpose": "report", "token": created["token"]}
    )
    assert handle.status_code == 404


async def test_view_time_manifest_check_refuses_a_stale_copy(client):
    """A source that turned private by a path that did not retire the copy is still caught
    when the copy is read."""
    from app.models.record import MedicalRecord

    dev, mid = await device_member(client, "seal-view")
    created, _k, keys, p = await _share(dev, mid)
    handle = await open_handle(client, "report", created["token"])
    async with db.SessionLocal() as session:
        source = await session.scalar(
            select(OutwardSource.source_id).where(
                OutwardSource.blob_id == uuid.UUID(p["blob_id"]),
                OutwardSource.kind == "medical_records",
            )
        )
        record = await session.get(MedicalRecord, source)
        assert record is not None
        record.exclude_from_processing = True  # raw write: no retirement hook ran
        await session.commit()
    got = await client.post(
        "/capabilities/report/sealed", json={}, headers={**handle, **_auth(keys)}
    )
    assert got.status_code == 404 and got.json() == UNAVAILABLE
    # The meta route answers the same 404: it never describes a copy the bytes route refuses.
    meta = await client.post("/capabilities/report/meta", json={}, headers=handle)
    assert meta.status_code == 404 and meta.json() == UNAVAILABLE


async def test_sealed_document_meta_runs_the_manifest_check(client):
    from app.models.document import Document

    dev, mid = await device_member(client, "seal-docmeta")
    doc_id = await _upload_doc(dev, mid)
    prepared = await dev.post(
        f"/families/{dev.fid}/documents/{doc_id}/share-links/prepare",
        {"expires_in_days": 7, "password": False},
    )
    assert prepared.status_code == 201, prepared.text
    p = prepared.json()
    assert p["purpose"] == "document" and p["member_id"] == mid
    assert p["document_ids"] == [doc_id] and p["blob_ids"] == [p["blob_id"]]
    envelope, _k, _keys, _salt = sealed_report(
        p["blob_id"], DOC, password=False, purpose="document"
    )
    assert (
        await dev.put(f"/families/{dev.fid}/outward-blobs/{p['blob_id']}", envelope)
    ).status_code == 204
    done = await dev.post(f"/families/{dev.fid}/share-links/{p['link_id']}/activate", {})
    assert done.status_code == 200, done.text
    assert done.json()["url"].endswith("/share#token=" + quote(done.json()["token"], safe=""))
    handle = await open_handle(client, "document", done.json()["token"])
    assert (
        await client.post("/capabilities/document/meta", json={}, headers=handle)
    ).status_code == 200
    async with db.SessionLocal() as session:
        doc = await session.get(Document, uuid.UUID(doc_id))
        assert doc is not None
        doc.exclude_from_processing = True  # raw write: no retirement hook ran
        await session.commit()
    meta = await client.post("/capabilities/document/meta", json={}, headers=handle)
    assert meta.status_code == 404 and meta.json() == UNAVAILABLE


# --- documents -------------------------------------------------------------------------


async def _upload_doc(dev: Device, mid: str) -> str:
    path = f"/families/{dev.fid}/documents"
    uploaded = await dev.client.post(
        path,
        data={"member_id": mid, "document_type": "lab_report"},
        files={"file": ("labs.pdf", DOC, "application/pdf")},
        headers=dev.headers("POST", path),
    )
    assert uploaded.status_code == 201, uploaded.text
    return uploaded.json()[0]["id"]


@pytest.mark.parametrize("password", [True, False])
async def test_the_sharing_page_says_which_sealed_links_need_a_password(client, password):
    dev, mid = await device_member(client, f"seal-overview-{password}".lower())
    report, *_ = await _share(dev, mid, password=password)
    doc_id = await _upload_doc(dev, mid)
    prepared = await dev.post(
        f"/families/{dev.fid}/documents/{doc_id}/share-links/prepare",
        {"expires_in_days": 7, "password": password},
    )
    assert prepared.status_code == 201, prepared.text
    p = prepared.json()
    envelope, _k, keys, salt = sealed_report(
        p["blob_id"], DOC, password=password, purpose="document"
    )
    assert (
        await dev.put(f"/families/{dev.fid}/outward-blobs/{p['blob_id']}", envelope)
    ).status_code == 204
    proof = (
        {"auth_salt": seal.b64u(salt), "auth_verifier": seal.b64u(keys.verifier)}
        if password
        else {}
    )
    done = await dev.post(f"/families/{dev.fid}/share-links/{p['link_id']}/activate", proof)
    assert done.status_code == 200, done.text

    overview = await dev.get(f"/families/{dev.fid}/shares/overview")
    assert overview.status_code == 200, overview.text
    assert {i["id"]: i["password_protected"] for i in overview.json()["items"]} == {
        report["link_id"]: password,
        p["link_id"]: password,
    }


async def test_document_link_round_trip_and_scan_block_at_view(client):
    from app.models.document import Document, ScanStatus

    dev, mid = await device_member(client, "seal-file")
    doc_id = await _upload_doc(dev, mid)
    legacy = await dev.post(
        f"/families/{dev.fid}/documents/{doc_id}/share-links",
        {"expires_in_days": 7, "password_protect": False},
    )
    assert legacy.status_code == 409
    assert legacy.json()["detail"]["code"] == "sealed_mint_required"
    prepared = await dev.post(
        f"/families/{dev.fid}/documents/{doc_id}/share-links/prepare",
        {"expires_in_days": 7, "password": False},
    )
    assert prepared.status_code == 201, prepared.text
    p = prepared.json()
    assert p["document_ids"] == [doc_id] and p["report"] is None
    envelope, k_link, _keys, _salt = sealed_report(
        p["blob_id"], DOC, password=False, purpose="document"
    )
    assert (
        await dev.put(f"/families/{dev.fid}/outward-blobs/{p['blob_id']}", envelope)
    ).status_code == 204
    done = await dev.post(f"/families/{dev.fid}/share-links/{p['link_id']}/activate", {})
    assert done.status_code == 200, done.text
    handle = await open_handle(client, "document", done.json()["token"])
    meta = await client.post("/capabilities/document/meta", json={}, headers=handle)
    assert meta.status_code == 200, meta.text
    assert meta.json()["sealed"] is True and meta.json()["filename"] is None
    assert await _opened_notices(p) == 0
    got = await client.post("/capabilities/document/sealed", json={"index": 0}, headers=handle)
    assert got.status_code == 200, got.text
    assert await _opened_notices(p) == 1
    _m, body = seal.unframe(seal.open_envelope(got.content, k_link=k_link))
    assert body == DOC
    out_of_range = await client.post(
        "/capabilities/document/sealed", json={"index": 1}, headers=handle
    )
    assert out_of_range.status_code == 404
    live = await client.post("/capabilities/document/content", json={}, headers=handle)
    assert live.status_code == 404
    async with db.SessionLocal() as session:
        doc = await session.get(Document, uuid.UUID(doc_id))
        assert doc is not None
        doc.scan_status = ScanStatus.blocked
        await session.commit()
    blocked = await client.post("/capabilities/document/sealed", json={"index": 0}, headers=handle)
    assert blocked.status_code == 404


async def test_one_blocked_file_does_not_stop_the_rest_of_a_study_link(client):
    """The copies of a study name the study too. Its blocked file once stopped them all, so a
    link made for the files that were left could never be opened."""
    from app.models.document import Document, ScanStatus

    dev, mid = await device_member(client, "seal-study-scan")
    path = f"/families/{dev.fid}/collections"
    created = await dev.client.post(
        path,
        data={"member_id": mid, "name": "Study"},
        files=[("files", (f"{n}.pdf", DOC, "application/pdf")) for n in "abc"],
        headers=dev.headers("POST", path),
    )
    assert created.status_code == 201, created.text
    study = created.json()

    async def share() -> tuple[list[str], dict[str, str]]:
        prepared = await dev.post(
            f"{path}/{study['id']}/share-links/prepare", {"expires_in_days": 7, "password": False}
        )
        assert prepared.status_code == 201, prepared.text
        p = prepared.json()
        for blob_id in p["blob_ids"]:
            envelope, *_ = sealed_report(blob_id, DOC, password=False, purpose="document")
            up = await dev.put(f"/families/{dev.fid}/outward-blobs/{blob_id}", envelope)
            assert up.status_code == 204, up.text
        done = await dev.post(f"/families/{dev.fid}/share-links/{p['link_id']}/activate", {})
        assert done.status_code == 200, done.text
        return p["document_ids"], await open_handle(client, "document", done.json()["token"])

    async def opened(handle: dict[str, str], count: int) -> list[int]:
        meta = await client.post("/capabilities/document/meta", json={}, headers=handle)
        files = [
            await client.post("/capabilities/document/sealed", json={"index": n}, headers=handle)
            for n in range(count)
        ]
        return [meta.status_code, *(f.status_code for f in files)]

    files, earlier = await share()
    assert len(files) == 3 and await opened(earlier, 3) == [200, 200, 200, 200]
    async with db.SessionLocal() as session:
        doc = await session.get(Document, uuid.UUID(files[0]))
        assert doc is not None
        doc.scan_status = ScanStatus.blocked
        await session.commit()
    assert await opened(earlier, 3) == [200, 404, 200, 200]
    left, later = await share()
    assert left == files[1:]
    assert await opened(later, 2) == [200, 200, 200]

    # A study named on its own still needs every file to be safe.
    whole = SourceRef("document_collections", uuid.UUID(study["id"]), uuid.UUID(mid))
    one = SourceRef("documents", uuid.UUID(files[1]), uuid.UUID(mid))
    async with db.SessionLocal() as session:
        for sources, safe in (((whole,), False), ((whole, one), True)):
            assert safe is await sources_eligible(
                session,
                family_id=uuid.UUID(str(dev.fid)),
                sources=sources,
                member_ids=frozenset({uuid.UUID(mid)}),
                purpose=EgressPurpose.PUBLIC_SHARE,
            )

    # Privacy still covers the study as a whole.
    async with db.SessionLocal() as session:
        doc = await session.get(Document, uuid.UUID(files[1]))
        assert doc is not None
        doc.exclude_from_processing = True
        await session.commit()
    assert await opened(later, 2) == [404, 404, 404]


async def test_sealed_prepare_refuses_a_file_that_is_not_servable(client):
    """Scan gate: the server cannot scan a sealed copy, so prepare refuses a
    document or collection whose original is pending or blocked, before any blob exists."""
    from sqlalchemy import update

    from app.models.document import Document, ScanStatus

    dev, mid = await device_member(client, "seal-scan")
    doc_id = await _upload_doc(dev, mid)
    path = f"/families/{dev.fid}/collections"
    created = await dev.client.post(
        path,
        data={"member_id": mid, "name": "Study"},
        files=[("files", ("a.pdf", DOC, "application/pdf"))],
        headers=dev.headers("POST", path),
    )
    assert created.status_code == 201, created.text
    coll_id = created.json()["id"]
    slice_ids = [uuid.UUID(d["id"]) for d in created.json()["documents"]]
    for status, code in ((ScanStatus.pending, 409), (ScanStatus.blocked, 410)):
        async with db.SessionLocal() as session:
            await session.execute(
                update(Document)
                .where(Document.id.in_([uuid.UUID(doc_id), *slice_ids]))
                .values(scan_status=status)
            )
            await session.commit()
        for target in (f"documents/{doc_id}", f"collections/{coll_id}"):
            refused = await dev.post(
                f"/families/{dev.fid}/{target}/share-links/prepare",
                {"expires_in_days": 7, "password": False},
            )
            assert refused.status_code == code, (target, status, refused.text)
    async with db.SessionLocal() as session:
        assert not list(
            await session.scalars(select(OutwardBlob.id).where(OutwardBlob.family_id == dev.fid))
        )


async def test_sealed_prepare_refuses_a_private_file(client):
    """A private document, or a collection holding one, is refused before any copy exists."""
    from sqlalchemy import update

    from app.models.document import Document

    dev, mid = await device_member(client, "seal-private-file")
    doc_id = await _upload_doc(dev, mid)
    path = f"/families/{dev.fid}/collections"
    created = await dev.client.post(
        path,
        data={"member_id": mid, "name": "Study"},
        files=[("files", ("a.pdf", DOC, "application/pdf"))],
        headers=dev.headers("POST", path),
    )
    assert created.status_code == 201, created.text
    coll_id = created.json()["id"]
    files = [uuid.UUID(d["id"]) for d in created.json()["documents"]]
    targets = (f"documents/{doc_id}", f"collections/{coll_id}")

    async def prepare(target: str) -> tuple[int, str]:
        answer = await dev.post(
            f"/families/{dev.fid}/{target}/share-links/prepare",
            {"expires_in_days": 7, "password": False},
        )
        return answer.status_code, answer.json()["detail"]["code"]

    async with db.SessionLocal() as session:
        await session.execute(
            update(Document)
            .where(Document.id.in_([uuid.UUID(doc_id), *files]))
            .values(exclude_from_processing=True)
        )
        await session.commit()
    assert {await prepare(target) for target in targets} == {(409, "private_source")}
    async with db.SessionLocal() as session:
        assert not list(
            await session.scalars(select(OutwardBlob.id).where(OutwardBlob.family_id == dev.fid))
        )


async def test_deleting_the_document_clears_its_sealed_copy(client):
    dev, mid = await device_member(client, "seal-del")
    doc_id = await _upload_doc(dev, mid)
    p = (
        await dev.post(
            f"/families/{dev.fid}/documents/{doc_id}/share-links/prepare",
            {"expires_in_days": 7, "password": False},
        )
    ).json()
    envelope, *_ = sealed_report(p["blob_id"], DOC, password=False, purpose="document")
    await dev.put(f"/families/{dev.fid}/outward-blobs/{p['blob_id']}", envelope)
    await dev.post(f"/families/{dev.fid}/share-links/{p['link_id']}/activate", {})
    gone = await dev.delete(f"/families/{dev.fid}/documents/{doc_id}")
    assert gone.status_code == 204, gone.text
    async with db.SessionLocal() as session:
        blob = await session.get(OutwardBlob, uuid.UUID(p["blob_id"]))
        assert blob is None or blob.state == BLOB_DELETED


async def test_pending_list_is_empty_for_a_fresh_family(client):
    dev, _mid = await device_member(client, "seal-pending")
    got = await dev.get(f"/families/{dev.fid}/outward/pending")
    assert got.status_code == 200 and got.json() == {"schedules": [], "emergency": []}


def test_the_sealed_prepare_reviews_before_it_mints():
    """The sealed doctor prepare is an HTTP mint too: its review proof comes first, and the
    link is made only from that proof (the review guard in test_report_review covers the
    low-level constructor)."""
    import ast
    import inspect

    import app.api.outward as outward_api

    source = inspect.getsource(outward_api.prepare_report_link)
    calls = [
        node.func.id
        for node in ast.walk(ast.parse(source.lstrip()))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    assert "require_review" in calls and "create_reviewed_report_link" in calls
    assert source.index("require_review(") < source.index("create_reviewed_report_link(")


async def test_erasing_the_subject_retires_their_sealed_copies(client):
    """The person cut (and the family cut, which calls the same hook for every person)
    tombstones each copy about the subject and revokes its link in the cut's transaction."""
    from app.services.erasure.guard import cancel_subject_report_egress

    dev, mid = await device_member(client, "seal-erase")
    created, _k, _keys, p = await _share(dev, mid)
    async with db.SessionLocal() as session:
        await cancel_subject_report_egress(session, family_id=dev.fid, member_id=uuid.UUID(mid))
        await session.commit()
    async with db.SessionLocal() as session:
        blob = await session.get(OutwardBlob, uuid.UUID(p["blob_id"]))
        assert blob is not None and blob.state == BLOB_DELETED
        link = await session.get(ProfileShareLink, uuid.UUID(created["link_id"]))
        assert link is not None and link.revoked_at is not None
    opened = await client.post(
        "/capabilities/open", json={"purpose": "report", "token": created["token"]}
    )
    assert opened.status_code == 404


async def test_the_outward_sweep_cron_expires_and_deletes_copies(client):
    import datetime

    from app.worker import main as worker

    dev, mid = await device_member(client, "seal-sweep")
    _created, _k, _keys, p = await _share(dev, mid)
    async with db.SessionLocal() as session:
        blob = await session.get(OutwardBlob, uuid.UUID(p["blob_id"]))
        assert blob is not None
        blob.expires_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1)
        await session.commit()
    result = await worker.outward_sweep({})
    assert result["retired"] >= 1 and result["deleted"] >= 1
    async with db.SessionLocal() as session:
        assert await session.get(OutwardBlob, uuid.UUID(p["blob_id"])) is None


async def test_sealed_views_spend_the_content_gate_before_any_lookup(client, monkeypatch):
    """The sealed views spend the same per-capability gate as the live content routes
    (``reportgate:`` / ``docgate:``) before the first lookup: over the limit, nothing is
    peeked and no work lease is taken."""
    from fastapi import HTTPException

    import app.api.capabilities as capabilities_api
    import app.services.ratelimit as rl

    dev, mid = await device_member(client, "seal-gate")
    created, _k, _keys, _p = await _share(dev, mid, password=False)
    report_handle = await open_handle(client, "report", created["token"])
    doc_id = await _upload_doc(dev, mid)
    prepared = await dev.post(
        f"/families/{dev.fid}/documents/{doc_id}/share-links/prepare",
        {"expires_in_days": 7, "password": False},
    )
    assert prepared.status_code == 201, prepared.text
    p = prepared.json()
    envelope, _k_doc, _keys_doc, _salt = sealed_report(
        p["blob_id"], DOC, password=False, purpose="document"
    )
    assert (
        await dev.put(f"/families/{dev.fid}/outward-blobs/{p['blob_id']}", envelope)
    ).status_code == 204
    done = await dev.post(f"/families/{dev.fid}/share-links/{p['link_id']}/activate", {})
    assert done.status_code == 200, done.text
    doc_handle = await open_handle(client, "document", done.json()["token"])

    gated: list[str] = []
    real = rl.rate_limit

    async def gate(redis, key, *, limit, window_seconds):  # type: ignore[no-untyped-def]
        if key.startswith(("reportgate:", "docgate:")):
            gated.append(key.split(":", 1)[0])
            raise HTTPException(status_code=429, detail="rate limited")
        return await real(redis, key, limit=limit, window_seconds=window_seconds)

    def forbidden(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("a lookup ran before the content gate")

    monkeypatch.setattr(capabilities_api, "rate_limit", gate)
    for name in ("peek_active_by_reference", "peek_active_report_by_reference", "capability_work"):
        monkeypatch.setattr(capabilities_api, name, forbidden)
    report = await client.post("/capabilities/report/sealed", json={}, headers=report_handle)
    document = await client.post(
        "/capabilities/document/sealed", json={"index": 0}, headers=doc_handle
    )
    assert report.status_code == 429 and document.status_code == 429
    assert gated == ["reportgate", "docgate"]


async def test_a_condition_hub_cannot_be_sealed_yet(client):
    """A hub's tiles resolve sources the copy's manifest does not record, so a sealed hub
    copy could never go stale when a tile's source turns private or is deleted. Prepare
    refuses it before any review, reservation or blob."""
    dev, mid = await device_member(client, "seal-hub")
    refused = await dev.post(
        f"/families/{dev.fid}/members/{mid}/report-links/prepare",
        {"hub_ref": str(uuid.uuid4()), "expires_in_days": 7, "password": False},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "sealed_hub_unavailable"
    async with db.SessionLocal() as session:
        blobs = await session.scalars(select(OutwardBlob).where(OutwardBlob.family_id == dev.fid))
        assert list(blobs) == []


async def test_a_report_copy_whose_manifest_names_nothing_is_not_served(client):
    """Fail closed: a report copy whose manifest records no source, no series and no
    empty-build marker cannot be checked for freshness, so the view refuses it."""
    from sqlalchemy import delete

    dev, mid = await device_member(client, "seal-empty")
    created, _k, _keys, p = await _share(dev, mid, password=False)
    handle = await open_handle(client, "report", created["token"])
    assert (
        await client.post("/capabilities/report/sealed", json={}, headers=handle)
    ).status_code == 200
    async with db.SessionLocal() as session:
        await session.execute(
            delete(OutwardSource).where(
                OutwardSource.blob_id == uuid.UUID(p["blob_id"]),
                OutwardSource.kind != "family_members",
            )
        )
        await session.commit()
    stale = await client.post("/capabilities/report/sealed", json={}, headers=handle)
    assert stale.status_code == 404 and stale.json() == UNAVAILABLE


async def test_an_empty_assembly_is_marked_and_still_served(client):
    """An assembly that rendered nothing is recorded as genuinely empty and stays readable."""
    from sqlalchemy import delete

    from app.models.record import MedicalRecord

    dev, mid = await device_member(client, "seal-blank")
    async with db.SessionLocal() as session:
        await session.execute(delete(MedicalRecord).where(MedicalRecord.family_id == dev.fid))
        await session.commit()
    created, _k, _keys, p = await _share(dev, mid, password=False)
    async with db.SessionLocal() as session:
        kinds = set(
            await session.scalars(
                select(OutwardSource.kind).where(OutwardSource.blob_id == uuid.UUID(p["blob_id"]))
            )
        )
    assert kinds == {"family_members", "empty_manifest"}, kinds
    handle = await open_handle(client, "report", created["token"])
    got = await client.post("/capabilities/report/sealed", json={}, headers=handle)
    assert got.status_code == 200, got.text


async def _charted_share(dev: Device, mid: str):  # type: ignore[no-untyped-def]
    """A sealed doctor link whose report charts a weight series; returns (token, reading id)."""
    import datetime

    at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=2)
    made = await dev.post(
        f"/families/{dev.fid}/measurements",
        {
            "member_id": mid,
            "metric_type": "weight",
            "unit": "kg",
            "value": 72.5,
            "measured_at": at.isoformat(),
        },
    )
    assert made.status_code in (200, 201), made.text
    scope = {"sections": ["measurements"], "expires_in_days": 7}
    token = await _review_token(dev, mid, scope)
    prepared = await dev.post(
        f"/families/{dev.fid}/members/{mid}/report-links/prepare",
        {**scope, "password": False, "review_token": token},
    )
    assert prepared.status_code == 201, prepared.text
    p = prepared.json()
    async with db.SessionLocal() as session:
        kinds = set(
            await session.scalars(
                select(OutwardSource.metric_type).where(
                    OutwardSource.blob_id == uuid.UUID(p["blob_id"]),
                    OutwardSource.kind == "measurement_series",
                )
            )
        )
    assert kinds == {"weight"}, kinds
    envelope, _k, _keys, _salt = sealed_report(
        p["blob_id"], json.dumps(p["report"]).encode(), password=False
    )
    assert (
        await dev.put(f"/families/{dev.fid}/outward-blobs/{p['blob_id']}", envelope)
    ).status_code == 204
    done = await dev.post(f"/families/{dev.fid}/report-links/{p['link_id']}/activate", {})
    assert done.status_code == 200, done.text
    return done.json()["token"], made.json()["id"], p["blob_id"]


@pytest.mark.parametrize("change", ["delete", "edit"])
async def test_changing_a_charted_reading_retires_the_sealed_copy(client, change):
    """deleting or editing a reading the copy charted retires that copy at once
    (bytes tombstoned, link unavailable), not only at view time."""
    dev, mid = await device_member(client, f"seal-series-{change}")
    token, reading_id, blob_id = await _charted_share(dev, mid)
    handle = await open_handle(client, "report", token)
    assert (
        await client.post("/capabilities/report/sealed", json={}, headers=handle)
    ).status_code == 200
    path = f"/families/{dev.fid}/measurements/{reading_id}"
    if change == "delete":
        res = await dev.client.delete(path, headers=dev.headers("DELETE", path))
    else:
        res = await dev.client.patch(path, json={"value": 71.0}, headers=dev.headers("PATCH", path))
    assert res.status_code in (200, 204), res.text
    async with db.SessionLocal() as session:
        blob = await session.get(OutwardBlob, uuid.UUID(blob_id))
        assert blob is not None and blob.state == BLOB_DELETED
    gone = await client.post("/capabilities/report/sealed", json={}, headers=handle)
    assert gone.status_code == 404 and gone.json() == UNAVAILABLE


async def test_a_reading_in_another_series_leaves_the_sealed_copy(client):
    """Matched on the series: deleting a heart-rate reading leaves a weight-only copy."""
    import datetime

    dev, mid = await device_member(client, "seal-series-other")
    token, _reading, blob_id = await _charted_share(dev, mid)
    # Logged after the copy, in another series.
    other = await dev.post(
        f"/families/{dev.fid}/measurements",
        {
            "member_id": mid,
            "metric_type": "heart_rate",
            "unit": "bpm",
            "value": 61,
            "measured_at": (
                datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=3)
            ).isoformat(),
        },
    )
    assert other.status_code in (200, 201), other.text
    path = f"/families/{dev.fid}/measurements/{other.json()['id']}"
    assert (await dev.client.delete(path, headers=dev.headers("DELETE", path))).status_code == 204
    async with db.SessionLocal() as session:
        blob = await session.get(OutwardBlob, uuid.UUID(blob_id))
        assert blob is not None and blob.state != BLOB_DELETED


@pytest.mark.parametrize(
    ("days", "retired"), [([1, 2], False), ([1, -3, 2], True), ([1, None], True), ([None, 1], True)]
)
async def test_the_earliest_of_many_changes_decides_for_the_sealed_copy(client, days, retired):
    """Days from now, and the copy was made now. No day means that the whole series changed."""
    import datetime

    from app.models.measurement import MetricType
    from app.services.outward import retire_sealed_for_series

    dev, mid = await device_member(client, "seal-series-many")
    _token, _reading, blob_id = await _charted_share(dev, mid)
    now = datetime.datetime.now(datetime.UTC)
    times = [None if d is None else now + datetime.timedelta(days=d) for d in days]
    async with db.SessionLocal() as session:
        await retire_sealed_for_series(
            session,
            family_id=uuid.UUID(str(dev.fid)),
            changes=[(uuid.UUID(mid), MetricType.weight, at) for at in times],
        )
        await session.commit()
    assert (await _blob_state(blob_id) == BLOB_DELETED) is retired


async def _mirror_with_sealed_copy(dev: Device, reading_id: str):  # type: ignore[no-untyped-def]
    """The same login's self in a second family holds a mirror of ``reading_id``, and a
    sealed copy there charts that series. Returns the mirror family's blob id."""
    import datetime

    from app.models.family import Family, FamilyMember, Membership, Role
    from app.models.measurement import Measurement
    from app.security import recovery
    from app.security.locks import acquire_family_crypto_lock
    from tests.device_transport import provision_family_key

    uid = uuid.UUID(str(dev.reg["user_id"]))
    async with db.SessionLocal() as session:
        primary = await session.get(Measurement, uuid.UUID(reading_id))
        assert primary is not None
        fam = Family(id=uuid.uuid4(), name="Mirror family")
        # A family the server holds the key of: the overwrite re-mirrors into it.
        with await recovery.prepare_recovery_wrap(fam.id) as prepared:
            await acquire_family_crypto_lock(session, fam.id, blocking=True)
            session.add(fam)
            await session.flush()
            await provision_family_key(session, fam.id, prepared=prepared)
        self_member = FamilyMember(family_id=fam.id, user_id=uid, display_name="Me", is_self=True)
        session.add_all([self_member, Membership(user_id=uid, family_id=fam.id, role=Role.owner)])
        await session.flush()
        session.add(
            Measurement(
                family_id=fam.id,
                member_id=self_member.id,
                metric_type=primary.metric_type,
                unit=primary.unit,
                measured_at=primary.measured_at,
                source=primary.source,
                origin_id=primary.id,
                value_ciphertext=b"\x01" * 40,
            )
        )
        now = datetime.datetime.now(datetime.UTC)
        blob = OutwardBlob(
            family_id=fam.id,
            purpose="report",
            subject_member_id=self_member.id,
            state="ready",
            ciphertext=b"\x02" * 40,
            flags=0,
            as_of=now,
            expires_at=now + datetime.timedelta(days=7),
        )
        session.add(blob)
        await session.flush()
        session.add(
            OutwardSource(
                blob_id=blob.id,
                family_id=fam.id,
                kind="measurement_series",
                member_id=self_member.id,
                metric_type=primary.metric_type.value,
            )
        )
        await session.commit()
        return str(blob.id)


@pytest.mark.parametrize("change", ["delete", "bulk_delete", "overwrite"])
async def test_deleting_a_mirrored_reading_retires_the_mirror_familys_sealed_copy(client, change):
    """The mirror in the login's other family goes with its primary (``origin_id`` cascade),
    so a sealed copy THERE that charted the series is retired too, not left showing it."""
    dev, mid = await device_member(client, f"seal-mirror-{change}")
    _token, reading_id, own_blob = await _charted_share(dev, mid)
    mirror_blob = await _mirror_with_sealed_copy(dev, reading_id)
    if change == "delete":
        res = await dev.delete(f"/families/{dev.fid}/measurements/{reading_id}")
    elif change == "bulk_delete":
        path = f"/families/{dev.fid}/measurements"
        res = await dev.client.delete(
            path, params={"member_id": mid, "source": "manual"}, headers=dev.headers("DELETE", path)
        )
    else:
        async with db.SessionLocal() as session:
            from app.models.measurement import Measurement

            primary = await session.get(Measurement, uuid.UUID(reading_id))
            assert primary is not None
            at = primary.measured_at
        res = await dev.post(
            f"/families/{dev.fid}/measurements",
            {
                "member_id": mid,
                "metric_type": "weight",
                "unit": "kg",
                "value": 70.0,
                "measured_at": at.isoformat() + ("" if at.tzinfo else "Z"),
                "overwrite": True,
            },
        )
    assert res.status_code in (200, 201, 204), res.text
    assert await _blob_state(own_blob) == BLOB_DELETED
    assert await _blob_state(mirror_blob) == BLOB_DELETED


async def _share_scope(dev: Device, mid: str, sections: list[str]):  # type: ignore[no-untyped-def]
    scope = {"sections": sections, "expires_in_days": 7}
    token = await _review_token(dev, mid, scope)
    prepared = await dev.post(
        f"/families/{dev.fid}/members/{mid}/report-links/prepare",
        {**scope, "password": False, "review_token": token},
    )
    assert prepared.status_code == 201, prepared.text
    p = prepared.json()
    envelope, _k, _keys, _salt = sealed_report(
        p["blob_id"], json.dumps(p["report"]).encode(), password=False
    )
    assert (
        await dev.put(f"/families/{dev.fid}/outward-blobs/{p['blob_id']}", envelope)
    ).status_code == 204
    done = await dev.post(f"/families/{dev.fid}/report-links/{p['link_id']}/activate", {})
    assert done.status_code == 200, done.text
    return p["blob_id"]


async def _blob_state(blob_id: str) -> str:
    async with db.SessionLocal() as session:
        blob = await session.get(OutwardBlob, uuid.UUID(blob_id))
        assert blob is not None
        return blob.state


async def test_deleting_a_lab_panel_retires_the_sealed_copy_at_once(client):
    dev, mid = await device_member(client, "seal-lab")
    made = await dev.post(
        f"/families/{dev.fid}/lab-panels",
        {
            "member_id": mid,
            "panel_type": "lipid_panel",
            "panel_name": "Lipids",
            "collected_on": "2026-11-01",
            "results": [{"analyte": "ldl", "value_text": "2.1", "ref_text": "<3.0"}],
        },
    )
    assert made.status_code == 201, made.text
    blob_id = await _share_scope(dev, mid, ["labs"])
    assert await _blob_state(blob_id) != BLOB_DELETED
    path = f"/families/{dev.fid}/lab-panels/{made.json()['id']}"
    gone = await dev.client.delete(path, headers=dev.headers("DELETE", path))
    assert gone.status_code == 204, gone.text
    assert await _blob_state(blob_id) == BLOB_DELETED


async def test_deleting_a_scan_study_retires_the_sealed_copy_that_names_it(client):
    """Ungrouping keeps the files, so only the study itself says the copy is out of date."""
    dev, mid = await device_member(client, "seal-study")
    path = f"/families/{dev.fid}/collections"
    made = await dev.client.post(
        path,
        files=[("files", ("IM1.dcm", b"\0" * 128 + b"DICM slice", "application/dicom"))],
        data={"member_id": mid, "name": "Knee MRI", "document_type": "imaging"},
        headers=dev.headers("POST", path),
    )
    assert made.status_code == 201, made.text
    study = made.json()["id"]
    blob_id = await _share_scope(dev, mid, ["documents"])
    async with db.SessionLocal() as session:
        noted = await session.scalars(
            select(OutwardSource.source_id).where(
                OutwardSource.blob_id == uuid.UUID(str(blob_id)),
                OutwardSource.kind == "document_collections",
            )
        )
        assert [str(sid) for sid in noted] == [study]
    path = f"{path}/{study}"
    gone = await dev.client.delete(
        path, params={"delete_documents": "false"}, headers=dev.headers("DELETE", path)
    )
    assert gone.status_code == 204, gone.text
    assert await _blob_state(blob_id) == BLOB_DELETED


@pytest.mark.parametrize("change", ["private", "delete"])
async def test_a_supplement_turning_private_or_deleted_retires_the_sealed_copy(client, change):
    dev, mid = await device_member(client, f"seal-supp-{change}")
    made = await dev.post(
        f"/families/{dev.fid}/supplements",
        {"member_id": mid, "kind": "medication", "name": "Metformin", "frequency": "daily"},
    )
    assert made.status_code == 201, made.text
    blob_id = await _share_scope(dev, mid, ["supplements"])
    assert await _blob_state(blob_id) != BLOB_DELETED
    path = f"/families/{dev.fid}/supplements/{made.json()['id']}"
    if change == "delete":
        res = await dev.client.delete(path, headers=dev.headers("DELETE", path))
    else:
        dev.standard_only = False
        res = await dev.client.patch(
            path, json={"exclude_from_processing": True}, headers=dev.headers("PATCH", path)
        )
    assert res.status_code in (200, 204), res.text
    assert await _blob_state(blob_id) == BLOB_DELETED


async def test_an_upload_is_checked_before_its_body_is_read(client, monkeypatch):
    """The reservation and its purpose's cap are checked first. An unknown copy, and a
    declared length over a report's 8 MiB cap, are refused without reading the body."""
    from starlette.requests import Request

    from app.services import outward as outward_service

    dev, mid = await device_member(client, "seal-upload-early")
    prepared = await _prepare(dev, mid, password=False)
    assert prepared.status_code == 201, prepared.text
    blob_id = prepared.json()["blob_id"]
    read: list[bool] = []
    real_stream = Request.stream

    def spy(self):  # type: ignore[no-untyped-def]
        import sys

        # Only the upload handler's own read counts (middleware sees every request).
        if sys._getframe(1).f_code.co_filename.endswith("app/api/outward.py"):
            read.append(True)
        return real_stream(self)

    monkeypatch.setattr(Request, "stream", spy)
    unknown = await dev.put(f"/families/{dev.fid}/outward-blobs/{uuid.uuid4()}", b"DMOS")
    assert unknown.status_code == 404
    too_big = await dev.put(
        f"/families/{dev.fid}/outward-blobs/{blob_id}",
        b"x" * (outward_service.MAX_SEALED_REPORT_BYTES + 1),
    )
    assert too_big.status_code == 413, too_big.text
    assert too_big.json()["detail"]["code"] == "envelope_too_large"
    assert read == []


async def test_the_sweep_removes_an_object_whose_upload_never_committed(
    client, monkeypatch, tmp_path
):
    """An offloaded envelope sits at its blob's deterministic ref, so when the upload's
    commit never lands the expired reservation's sweep still deletes the object."""
    import datetime

    from app.config import get_settings
    from app.services import outward as outward_service
    from app.services.blobstore import get_blob_store
    from app.worker import main as worker

    dev, mid = await device_member(client, "seal-orphan")
    prepared = await _prepare(dev, mid, password=False)
    assert prepared.status_code == 201, prepared.text
    blob_id = uuid.UUID(prepared.json()["blob_id"])
    monkeypatch.setenv("DM_BLOB_BACKEND", "fs")
    monkeypatch.setenv("DM_BLOB_FS_ROOT", str(tmp_path))
    get_settings.cache_clear()
    try:
        store = get_blob_store()
        ref = outward_service.storage_ref(dev.fid, blob_id)
        await store.put(ref, b"orphaned envelope")  # written, then the commit failed
        assert list(tmp_path.rglob("*.dmos"))
        async with db.SessionLocal() as session:
            blob = await session.get(OutwardBlob, blob_id)
            assert blob is not None and blob.storage_ref is None
            blob.lease_expires_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(
                minutes=1
            )
            await session.commit()
        await worker.outward_sweep({})
        assert not list(tmp_path.rglob("*.dmos"))
        async with db.SessionLocal() as session:
            assert await session.get(OutwardBlob, blob_id) is None
    finally:
        get_settings.cache_clear()


async def test_an_upload_takes_the_family_lock_before_the_storage_sum(client, monkeypatch):
    """The 1 GiB family budget is summed under quota.lock_family (a row lock on
    PostgreSQL), so two concurrent uploads cannot both fit under the cap."""
    import app.services.quota as quota
    from app.services import outward as outward_service

    dev, mid = await device_member(client, "seal-upload-lock")
    prepared = await _prepare(dev, mid, password=False)
    p = prepared.json()
    events: list[str] = []
    real_lock, real_store = quota.lock_family, outward_service.store_upload

    async def lock(session, family_id):  # type: ignore[no-untyped-def]
        events.append(f"lock:{family_id}")
        return await real_lock(session, family_id)

    async def store(session, *, blob, body):  # type: ignore[no-untyped-def]
        events.append("store")
        return await real_store(session, blob=blob, body=body)

    monkeypatch.setattr(quota, "lock_family", lock)
    monkeypatch.setattr(outward_service, "store_upload", store)
    envelope, _k, _keys, _salt = sealed_report(
        p["blob_id"], json.dumps(p["report"]).encode(), password=False
    )
    up = await dev.put(f"/families/{dev.fid}/outward-blobs/{p['blob_id']}", envelope)
    assert up.status_code == 204, up.text
    assert events == [f"lock:{dev.fid}", "store"]
