"""The egress gate: a stored file leaves the server only once it is
servable (clean | not_scanned). Authenticated callers get 409 ``file_scan_pending`` / 410
``file_blocked``; public share-link callers get the route's ordinary unknown-link 404, never the
scan state.

``EGRESS_ROUTES`` is the review checklist: EVERY route that returns stored document or photo
bytes (or mints a link that will) is listed here, and the sweep test runs each one against a
pending and a blocked file. A new egress route belongs in this table.

Rows start ``not_scanned`` (uploaded with no scanner configured); a pending row is then set in
the DB, and a blocked one is driven through the real scan path (``scan_stored_file`` with an
infected verdict), so its bytes are really gone.
"""

from __future__ import annotations

import io
import uuid
import zipfile
from dataclasses import dataclass
from typing import Any

import pytest

import app.db as _appdb  # rebound by the `client` fixture; NOT the conftest db_session
from app.models.document import Document, ParseStatus, ScanStatus
from app.models.family import FamilyMember
from app.security.principal import Principal
from app.services import file_scan
from tests.file_safety_helpers import CORPUS
from tests.test_file_scan import RecordingDispatcher, ScriptedScanner
from tests.test_malware_scan import CLEAN, _auth, _ctx, _upload

# (method, path template, kind, auth). auth: "session" (a signed-in member), "pat" (a public
# API token) or "capability" (a share-link holder's opened handle, X-Share-Password;
# retired the ``/shared/{token}`` URLs: test_retired_share_urls_are_fixed_410_for_every_scan_state).
# {unit},{doc},{coll},{member},
# {token} are filled by the fixture. EVERY egress route must be listed.
SCAN_STATUS_ROUTES = (
    ("GET", "/families/{unit}/documents/{doc}/content", "document", "session"),
    ("GET", "/api/v1/documents/{doc}/content", "document", "pat"),
    ("POST", "/families/{unit}/documents/{doc}/extract", "document", "session"),
    ("POST", "/families/{unit}/documents/{doc}/lab-extract", "document", "session"),
    ("POST", "/families/{unit}/documents/{doc}/reparse", "document", "session"),
    ("POST", "/families/{unit}/documents/{doc}/share-links", "document", "session"),
    ("GET", "/families/{unit}/collections/{coll}/download", "collection", "session"),
    ("POST", "/families/{unit}/collections/{coll}/share-links", "collection", "session"),
    ("GET", "/families/{unit}/members/{member}/photo", "member_photo", "session"),
    # Open can mint file authority; meta/content act on a header handle. The
    # handle is minted while the file is servable, before its scan state changes.
    ("POST", "/capabilities/open", "document_link", "capability_open"),
    ("POST", "/capabilities/document/meta", "document_link", "capability"),
    ("POST", "/capabilities/document/content", "document_link", "capability"),
    ("POST", "/capabilities/open", "collection_link", "capability_open"),
    ("POST", "/capabilities/document/meta", "collection_link", "capability"),
    ("POST", "/capabilities/document/content", "collection_link", "capability"),
)

# These adapters deliberately have no Document scan enum or retain ciphertext only.
# Keep them in the same exhaustive route inventory, with executable dedicated regressions.
EGRESS_ADAPTERS = (
    ("GET", "/families/{unit}/inbox/{item}/parts/{part}", "inbox", "session"),
    ("GET", "/families/{unit}/meal-photos/{photo}", "sanitized_jpeg", "session"),
    ("GET", "/families/{unit}/archive", "archive_omissions", "session"),
    ("GET", "/families/{unit}/exports/{job}/download", "archive_artifact", "session"),
    ("GET", "/families/{unit}/backup", "encrypted_backup", "session"),
    ("GET", "/families/{unit}/exports/{job}/download", "backup_artifact", "session"),
    # ADR-0061: a sealed copy is ciphertext the server cannot scan, so the gate sits on the
    # original: prepare refuses a non-servable file, and the view rechecks it every time.
    ("POST", "/families/{unit}/documents/{doc}/share-links/prepare", "sealed_prepare", "session"),
    (
        "POST",
        "/families/{unit}/collections/{coll}/share-links/prepare",
        "sealed_prepare",
        "session",
    ),
    ("POST", "/capabilities/document/sealed", "sealed_view", "capability"),
)
EGRESS_ROUTES = SCAN_STATUS_ROUTES + EGRESS_ADAPTERS


CAPABILITY_UNAVAILABLE = {"code": "capability_unavailable"}
CONTENT = "/capabilities/document/content"


@dataclass
class GateWorld:
    client: Any
    token: str
    unit: str
    member: str
    pat: str | None = None
    doc_id: uuid.UUID | None = None
    coll_id: uuid.UUID | None = None
    doc_ids: tuple[uuid.UUID, ...] = ()
    link_token: str | None = None
    link_password: str | None = None
    capability_handle: str | None = None
    worker_principal: Principal = Principal.worker("document-parser")

    def fill(self, path: str) -> str:
        return path.format(
            unit=self.unit,
            doc=self.doc_id,
            coll=self.coll_id,
            member=self.member,
            token=self.link_token,
        )

    def body(self, auth: str) -> dict[str, Any]:
        if auth == "capability_open":
            return {"purpose": "document", "token": self.link_token}
        return {}

    def headers(self, auth: str) -> dict[str, str]:
        if auth == "capability_open":
            return {}
        if auth == "capability":
            headers = {"X-Share-Password": self.link_password} if self.link_password else {}
            assert self.capability_handle is not None
            headers["X-Capability-Handle"] = self.capability_handle
            return headers
        if auth == "pat":
            assert self.pat is not None
            return _auth(self.pat)
        return _auth(self.token)

    async def reload_doc(self) -> Document:
        async with _appdb.SessionLocal() as s:
            doc = await s.get(Document, self.doc_id)
            assert doc is not None
            return doc


def _detail(r) -> str:
    """The error text: ``detail`` on the app, ``error.message`` on the /api/v1 sub-app."""
    body = r.json()
    return body["detail"] if "detail" in body else body["error"]["message"]


async def _set(model, row_id, **values) -> None:
    async with _appdb.SessionLocal() as s:
        row = await s.get(model, row_id)
        for key, value in values.items():
            setattr(row, key, value)
        await s.commit()


async def _block(kind: str, file_id: uuid.UUID) -> None:
    """Drive the real scan path to a signature hit: tombstone, commit, purge the blob."""
    model = Document if kind == "document" else FamilyMember
    col = "scan_status" if kind == "document" else "photo_scan_status"
    await _set(model, file_id, **{col: ScanStatus.pending})
    async with _appdb.SessionLocal() as s:
        out = await file_scan.scan_stored_file(
            s, kind, file_id, scanner=ScriptedScanner("infected"), dispatcher=RecordingDispatcher()
        )
    assert out == "blocked"


async def _apply(kind: str, file_id: uuid.UUID, state: str) -> None:
    if state == "blocked":
        await _block(kind, file_id)
    elif kind == "document":
        await _set(Document, file_id, scan_status=ScanStatus(state))
    else:
        await _set(FamilyMember, file_id, photo_scan_status=ScanStatus(state))


@pytest.fixture
def gate_world(client):
    from app.deps import get_redis
    from app.main import app
    from tests.capability_helpers import HandleStore

    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles

    async def build(*, kind: str, state: str) -> GateWorld:
        token, unit, member = await _ctx(client, f"gate-{uuid.uuid4().hex[:8]}@example.com")
        world = GateWorld(client, token, unit, member)
        if kind in ("document", "document_link"):
            r = await _upload(client, token, unit, member, "report.txt", CLEAN)
            assert r.status_code == 201, r.text
            assert r.json()[0]["scan_status"] == "not_scanned"
            world.doc_id = uuid.UUID(r.json()[0]["id"])
            world.doc_ids = (world.doc_id,)
        elif kind in ("collection", "collection_link"):
            r = await client.post(
                f"/families/{unit}/collections",
                files=[
                    ("files", (f"slice-{i}.txt", f"slice {i}".encode(), "text/plain"))
                    for i in range(3)
                ],
                data={"member_id": member, "name": "Study"},
                headers=_auth(token),
            )
            assert r.status_code == 201, r.text
            world.coll_id = uuid.UUID(r.json()["id"])
            world.doc_ids = tuple(uuid.UUID(d["id"]) for d in r.json()["documents"])
        else:
            r = await client.put(
                f"/families/{unit}/members/{member}/photo",
                files={"file": ("avatar.png", (CORPUS / "control.png").read_bytes(), "image/png")},
                headers=_auth(token),
            )
            assert r.status_code == 200, r.text

        if kind == "document":
            r = await client.post(
                "/me/api-tokens",
                json={
                    "name": "gate",
                    "scopes": ["documents:read"],
                    "current_password": "correct horse battery staple",
                },
                headers=_auth(token),
            )
            assert r.status_code == 201, r.text
            world.pat = r.json()["token"]
        if kind.endswith("_link"):
            # Minted while the file is still servable, then rescanned.
            target = (
                f"documents/{world.doc_id}"
                if kind == "document_link"
                else f"collections/{world.coll_id}"
            )
            r = await client.post(
                f"/families/{unit}/{target}/share-links", json={}, headers=_auth(token)
            )
            assert r.status_code == 201, r.text
            world.link_token, world.link_password = r.json()["token"], r.json()["password"]
            opened = await client.post(
                "/capabilities/open", json={"purpose": "document", "token": world.link_token}
            )
            assert opened.status_code == 200, opened.text
            world.capability_handle = opened.json()["handle"]

        if kind == "member_photo":
            await _apply("member_photo", uuid.UUID(member), state)
        elif state == "mixed":  # 2 servable + 1 pending
            await _apply("document", world.doc_ids[-1], "pending")
        else:
            for doc_id in world.doc_ids:
                await _apply("document", doc_id, state)
        return world

    return build


@pytest.mark.parametrize("method,path,kind,auth", SCAN_STATUS_ROUTES)
@pytest.mark.parametrize("state", ["pending", "blocked"])
async def test_non_servable_never_leaves(gate_world, method, path, kind, auth, state):
    world = await gate_world(kind=kind, state=state)
    kwargs = {"json": world.body(auth)} if method == "POST" else {}
    r = await world.client.request(method, world.fill(path), headers=world.headers(auth), **kwargs)
    if auth in ("capability", "capability_open"):
        assert r.status_code == 404, r.text
        assert r.json()["detail"] == CAPABILITY_UNAVAILABLE
        assert "scan" not in r.text and "blocked" not in r.text
    else:
        assert r.status_code == (409 if state == "pending" else 410), r.text
        assert _detail(r) == ("file_scan_pending" if state == "pending" else "file_blocked")
        if auth == "pat":  # the /api/v1 sub-app's stable error code
            assert r.json()["error"]["code"] == ("conflict" if state == "pending" else "gone")


@pytest.mark.parametrize("kind", ["document_link", "collection_link"])
@pytest.mark.parametrize("state", ["pending", "blocked", "clean"])
@pytest.mark.parametrize("with_password", [False, True])
async def test_retired_share_urls_are_fixed_410_for_every_scan_state(
    gate_world, monkeypatch, kind, state, with_password
):
    """The former ``/shared/{token}`` byte and metadata URLs answer the fixed 410 in
    every scan state, with or without the password, and never read or decrypt a byte."""
    from app.services import file_snapshot

    world = await gate_world(kind=kind, state=state)

    async def forbidden(*args, **kwargs):
        raise AssertionError("a retired share URL touched stored bytes")

    monkeypatch.setattr(file_snapshot, "capture_servable_file", forbidden)
    monkeypatch.setattr(file_snapshot, "decrypt_file_snapshot", forbidden)
    headers = {"X-Share-Password": world.link_password} if with_password else {}
    for path in ("/shared/{token}", "/shared/{token}/meta", "/shared/{token}/"):
        r = await world.client.get(world.fill(path), headers=headers, follow_redirects=False)
        assert r.status_code == 410, (path, r.text)
        assert r.json()["detail"]["code"] == "legacy_link_retired"
        assert "scan" not in r.text and "blocked" not in r.text


async def test_unknown_resource_still_404s_before_the_gate(gate_world):
    """The family-scoped lookup answers first: another family's pending document is a 404,
    not a 409 that would confirm it exists."""
    world = await gate_world(kind="document", state="pending")
    other = await gate_world(kind="document", state="clean")
    r = await world.client.get(
        f"/families/{other.unit}/documents/{world.doc_id}/content", headers=other.headers("session")
    )
    assert r.status_code == 404


async def test_collection_with_one_pending_slice_refuses_whole(gate_world):
    world = await gate_world(kind="collection", state="mixed")  # 2 servable + 1 pending
    r = await world.client.get(
        world.fill("/families/{unit}/collections/{coll}/download"), headers=world.headers("session")
    )
    assert r.status_code == 409
    r = await world.client.post(
        world.fill("/families/{unit}/collections/{coll}/share-links"),
        json={},
        headers=world.headers("session"),
    )
    assert r.status_code == 409


async def test_collection_link_with_one_pending_slice_is_unknown(gate_world):
    world = await gate_world(kind="collection_link", state="mixed")
    for path, auth in (
        ("/capabilities/document/meta", "capability"),
        ("/capabilities/document/content", "capability"),
        ("/capabilities/open", "capability_open"),
    ):
        r = await world.client.post(path, json=world.body(auth), headers=world.headers(auth))
        assert r.status_code == 404, path
        assert r.json()["detail"] == CAPABILITY_UNAVAILABLE


@pytest.mark.parametrize("kind", ["document_link", "collection_link"])
@pytest.mark.parametrize("state", ["pending", "blocked"])
@pytest.mark.parametrize("password", ["absent", "wrong", "correct"])
async def test_capability_refusal_precedes_password_bytes_decrypt_zip_and_audit(
    gate_world, monkeypatch, kind, state, password
):
    from app.services import file_snapshot, share_link

    world = await gate_world(kind=kind, state=state)
    calls: list[str] = []

    def spy(name, original):
        def wrapped(*args, **kwargs):
            calls.append(name)
            return original(*args, **kwargs)

        return wrapped

    async def aspy_factory(name, original):
        async def wrapped(*args, **kwargs):
            calls.append(name)
            return await original(*args, **kwargs)

        return wrapped

    monkeypatch.setattr(
        "app.api.public.check_share_password", spy("kdf", share_link.check_share_password)
    )
    for target, name in (
        ("app.services.file_snapshot.capture_servable_file", "blob"),
        ("app.services.file_snapshot.decrypt_file_snapshot", "decrypt"),
        ("app.services.share_link.zip_documents", "zip"),
        ("app.api.public.record_audit", "audit"),
    ):
        module, _, attr = target.rpartition(".")
        import importlib

        original = getattr(importlib.import_module(module), attr)
        monkeypatch.setattr(target, await aspy_factory(name, original))
    if password == "absent":
        world.link_password = None
    elif password == "wrong":
        world.link_password = "WRONG-PASS-123"
    for path in ("/capabilities/document/meta", "/capabilities/document/content"):
        r = await world.client.post(path, json={}, headers=world.headers("capability"))
        assert r.status_code == 404, r.text
        assert r.json()["detail"] == CAPABILITY_UNAVAILABLE
    assert calls == []
    del file_snapshot


async def _zip_names(r) -> list[str]:
    return sorted(zipfile.ZipFile(io.BytesIO(r.content)).namelist())


async def test_collection_leaves_blocked_slices_out(gate_world):
    """A blocked slice is left out of the zip (download and public link); the rest is served."""
    world = await gate_world(kind="collection_link", state="clean")
    await _block("document", world.doc_ids[0])
    r = await world.client.get(
        world.fill("/families/{unit}/collections/{coll}/download"), headers=world.headers("session")
    )
    assert r.status_code == 200, r.text
    assert await _zip_names(r) == sorted(f"{doc_id}.txt" for doc_id in world.doc_ids[1:])
    r = await world.client.post(CONTENT, json={}, headers=world.headers("capability"))
    assert r.status_code == 200, r.text
    assert await _zip_names(r) == sorted(f"{doc_id}.txt" for doc_id in world.doc_ids[1:])


async def test_clean_and_not_scanned_are_served(gate_world):
    for state in ("clean", "not_scanned"):
        world = await gate_world(kind="document", state=state)
        r = await world.client.get(
            world.fill("/families/{unit}/documents/{doc}/content"), headers=world.headers("session")
        )
        assert r.status_code == 200
        assert r.content == CLEAN
        r = await world.client.get(
            world.fill("/api/v1/documents/{doc}/content"), headers=world.headers("pat")
        )
        assert r.status_code == 200
        photo = await gate_world(kind="member_photo", state=state)
        r = await photo.client.get(
            photo.fill("/families/{unit}/members/{member}/photo"), headers=photo.headers("session")
        )
        assert r.status_code == 200
        link = await gate_world(kind="document_link", state=state)
        r = await link.client.post(CONTENT, json={}, headers=link.headers("capability"))
        assert r.status_code == 200
        assert r.content == CLEAN


async def test_member_without_a_photo_is_still_404(gate_world):
    world = await gate_world(kind="member_photo", state="clean")
    r = await world.client.delete(
        world.fill("/families/{unit}/members/{member}/photo"), headers=world.headers("session")
    )
    assert r.status_code == 204
    r = await world.client.get(
        world.fill("/families/{unit}/members/{member}/photo"), headers=world.headers("session")
    )
    assert r.status_code == 404


async def test_deleting_a_blocked_photo_clears_the_tombstone(gate_world):
    """A blocked photo answers 410 until it is deleted; then there is simply no photo (404)."""
    world = await gate_world(kind="member_photo", state="blocked")
    path = world.fill("/families/{unit}/members/{member}/photo")
    assert (await world.client.get(path, headers=world.headers("session"))).status_code == 410
    r = await world.client.delete(path, headers=world.headers("session"))
    assert r.status_code == 204
    async with _appdb.SessionLocal() as s:
        member = await s.get(FamilyMember, uuid.UUID(world.member))
        assert member is not None and member.photo_scan_status is None
    assert (await world.client.get(path, headers=world.headers("session"))).status_code == 404


@pytest.mark.parametrize("state", ["pending", "blocked"])
async def test_parse_refuses_non_servable(gate_world, state):
    from app.services.documents import parse_document

    world = await gate_world(kind="document", state=state)
    await _set(Document, world.doc_id, parse_status=ParseStatus.pending)
    async with _appdb.SessionLocal() as session:
        await parse_document(session, world.doc_id, world.worker_principal)
        await session.commit()
    assert (await world.reload_doc()).parse_status is ParseStatus.pending  # untouched


@pytest.mark.parametrize(
    "deployment,host", [("hosted", "clamd"), ("hosted", ""), ("self_hosted", "clamd")]
)
def test_not_scanned_is_denied_unless_explicit_self_host_scanner_off(monkeypatch, deployment, host):
    from fastapi import HTTPException

    from app.config import get_settings
    from app.services.scan_gate import collection_servable, is_servable, require_servable

    monkeypatch.setattr(get_settings(), "deployment_kind", deployment)
    monkeypatch.setattr(get_settings(), "clamav_host", host)
    assert not is_servable(ScanStatus.not_scanned)
    with pytest.raises(HTTPException) as caught:
        require_servable(ScanStatus.not_scanned)
    assert (caught.value.status_code, caught.value.detail) == (409, "file_scan_pending")
    assert not collection_servable([ScanStatus.clean, ScanStatus.not_scanned])


@pytest.mark.parametrize("method,path,kind,auth", SCAN_STATUS_ROUTES)
async def test_hosted_legacy_rows_are_denied_before_requeue(
    gate_world, monkeypatch, method, path, kind, auth
):
    from app.config import get_settings

    world = await gate_world(kind=kind, state="not_scanned")
    monkeypatch.setattr(get_settings(), "deployment_kind", "hosted")
    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
    response = await world.client.request(
        method,
        world.fill(path),
        headers=world.headers(auth),
        **({"json": world.body(auth)} if method == "POST" else {}),
    )
    if auth in ("capability", "capability_open"):
        assert response.status_code == 404, response.text
        assert response.json()["detail"] == CAPABILITY_UNAVAILABLE
        return
    assert response.status_code == 409, response.text
    assert _detail(response) == "file_scan_pending"


def test_dedicated_adapters_have_executable_regressions():
    from pathlib import Path

    cases = {
        "inbox": (
            "test_inbox_api.py",
            "test_attachment_response_classifies_bytes_before_selecting_type",
        ),
        "sanitized_jpeg": (
            "test_file_egress.py",
            "test_meal_photo_validates_bytes_even_for_matching_etag",
        ),
        "archive_omissions": (
            "test_file_egress.py",
            "test_archive_paths_are_inert_and_original_metadata_survives",
        ),
        "archive_artifact": (
            "test_file_egress.py",
            "test_saved_artifact_requires_producer_policy_marker",
        ),
        "encrypted_backup": (
            "test_scan_archive.py",
            "test_legacy_backup_missing_scan_verdict_remains_unavailable",
        ),
        "backup_artifact": (
            "test_file_egress.py",
            "test_saved_artifact_requires_producer_policy_marker",
        ),
        "sealed_prepare": (
            "test_outward_links.py",
            "test_sealed_prepare_refuses_a_file_that_is_not_servable",
        ),
        "sealed_view": (
            "test_outward_links.py",
            "test_document_link_round_trip_and_scan_block_at_view",
        ),
    }
    assert {row[2] for row in EGRESS_ADAPTERS} == set(cases)
    for filename, name in cases.values():
        assert f"def {name}(" in (Path(__file__).parent / filename).read_text()


def test_scan_status_cases_remain_separate_from_dedicated_adapters():
    assert not set(SCAN_STATUS_ROUTES).intersection(EGRESS_ADAPTERS)
    assert EGRESS_ROUTES == SCAN_STATUS_ROUTES + EGRESS_ADAPTERS
    for test in (test_non_servable_never_leaves, test_hosted_legacy_rows_are_denied_before_requeue):
        [route_cases] = [
            mark.args[1]
            for mark in test.pytestmark
            if mark.name == "parametrize" and mark.args[0] == "method,path,kind,auth"
        ]
        assert route_cases == SCAN_STATUS_ROUTES


# --- Metadata-only (unavailable) originals --------------------------------------

UNAVAILABLE_STATES = [
    ScanStatus.pending,
    ScanStatus.blocked,
    ScanStatus.clean,
    ScanStatus.not_scanned,
]


@pytest.mark.parametrize("available", [None, True, False])
@pytest.mark.parametrize("status", UNAVAILABLE_STATES)
def test_availability_is_enforced_independently_of_scan_state(monkeypatch, available, status):
    from fastapi import HTTPException

    from app.config import get_settings
    from app.services.scan_gate import (
        effective_scan_status,
        is_servable,
        require_servable,
        servable_or_404,
    )

    # Scanner off: not_scanned is servable when the original is present.
    monkeypatch.setattr(get_settings(), "deployment_kind", "self_hosted")
    monkeypatch.setattr(get_settings(), "clamav_host", "")
    kwargs = {} if available is None else {"file_available": available}
    present = available is not False
    expected_servable = present and status in (ScanStatus.clean, ScanStatus.not_scanned)
    assert is_servable(status, **kwargs) is expected_servable
    assert effective_scan_status(status, present) is (status if present else ScanStatus.blocked)
    not_found = HTTPException(404, "unknown")
    if expected_servable:
        require_servable(status, **kwargs)
        servable_or_404(status, not_found, **kwargs)
        return
    with pytest.raises(HTTPException) as caught:
        require_servable(status, **kwargs)
    if not present:
        # Final: never "still being checked", even when the source said pending.
        expected = (410, "file_unavailable")
    elif status is ScanStatus.pending:
        expected = (409, "file_scan_pending")
    else:
        expected = (410, "file_blocked")
    assert (caught.value.status_code, caught.value.detail) == expected
    with pytest.raises(HTTPException) as hidden:
        servable_or_404(status, not_found, **kwargs)
    assert hidden.value is not_found


@pytest.mark.parametrize("method,path,kind,auth", SCAN_STATUS_ROUTES)
@pytest.mark.parametrize("status", UNAVAILABLE_STATES)
async def test_unavailable_original_never_leaves(
    gate_world, monkeypatch, method, path, kind, auth, status
):
    """A metadata-only import keeps its scan state but has no original: every byte route
    refuses before any blob read or decryption — 410 ``file_unavailable`` whatever that state
    says (a whole collection of them answers as all-blocked), public routes 404."""
    from app.services import documents as document_service
    from app.services import file_snapshot

    if kind == "member_photo":
        pytest.skip("photos have no availability marker")
    world = await gate_world(kind=kind, state="clean")
    for doc_id in world.doc_ids:
        await _set(
            Document, doc_id, file_available=False, scan_status=status, content_ciphertext=b""
        )
    reads: list[str] = []

    async def no_blob(*args, **kwargs):
        reads.append("blob")
        raise AssertionError("an unavailable original was read")

    async def no_decrypt(*args, **kwargs):
        reads.append("decrypt")
        raise AssertionError("an unavailable original was decrypted")

    monkeypatch.setattr(document_service, "load_document_blob", no_blob)
    monkeypatch.setattr(file_snapshot, "decrypt_file_snapshot", no_decrypt)
    kwargs = {"json": world.body(auth)} if method == "POST" else {}
    r = await world.client.request(method, world.fill(path), headers=world.headers(auth), **kwargs)
    if auth in ("capability", "capability_open"):
        assert r.status_code == 404, r.text
        assert r.json()["detail"] == CAPABILITY_UNAVAILABLE
    else:
        assert r.status_code == 410, r.text
        assert _detail(r) == ("file_blocked" if kind == "collection" else "file_unavailable")
    assert reads == []


@pytest.mark.parametrize("status", UNAVAILABLE_STATES)
async def test_unavailable_slices_are_left_out_of_a_collection_zip(gate_world, status):
    """An unavailable slice is treated as blocked whatever its stored state — pending
    included, because nothing will ever scan it: the study still downloads (and still
    shares publicly) without it, never waiting for ever."""
    world = await gate_world(kind="collection_link", state="clean")
    missing = world.doc_ids[0]
    await _set(Document, missing, file_available=False, scan_status=status, content_ciphertext=b"")
    r = await world.client.get(
        world.fill("/families/{unit}/collections/{coll}/download"),
        headers=world.headers("session"),
    )
    assert r.status_code == 200, r.text
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert len(names) == len(world.doc_ids) - 1
    assert not any(str(missing) in name for name in names)
    shared = await world.client.post(CONTENT, json={}, headers=world.headers("capability"))
    assert shared.status_code == 200, shared.text
    shared_names = zipfile.ZipFile(io.BytesIO(shared.content)).namelist()
    assert len(shared_names) == len(world.doc_ids) - 1


@pytest.mark.parametrize("status", [ScanStatus.pending, ScanStatus.blocked])
async def test_unavailable_original_metadata_stays_readable(gate_world, status):
    """Metadata still reads; the client sees blocked, never a pending to poll for ever."""
    world = await gate_world(kind="document", state="clean")
    await _set(
        Document, world.doc_id, file_available=False, scan_status=status, content_ciphertext=b""
    )
    r = await world.client.get(
        world.fill("/families/{unit}/documents/{doc}"), headers=world.headers("session")
    )
    assert r.status_code == 200
    assert (r.json()["file_available"], r.json()["scan_status"]) == (False, "blocked")
