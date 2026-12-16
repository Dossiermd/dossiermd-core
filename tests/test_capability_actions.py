"""Handle adapters call the shared domain actions (the token URLs are retired).

SQLite functional lane. Final-consumption races and real-store admission are in
``tests/test_capability_pg.py`` (needs PostgreSQL and Redis).
"""

from __future__ import annotations

import datetime as dt
import io
import secrets
import uuid
import zipfile
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import func, select

import app.db as db
from tests.capability_helpers import (
    PASSWORD,
    HandleStore,
    auth,
    link_token,
    open_handle,
    register,
    seed_sender,
)
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)

DOC = b"%PDF-1.4 a lab report a physician should see"
UNAVAILABLE = {"detail": {"code": "capability_unavailable"}}


@pytest.fixture
def store():
    from app.deps import get_redis
    from app.main import app

    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    return handles


def _h(handle: str, **extra: str) -> dict[str, str]:
    return {"X-Capability-Handle": handle, **extra}


# --- report ------------------------------------------------------------------------------


async def _report(client, *, password: bool) -> dict:
    token, unit, me = await register(client, f"r-{uuid.uuid4().hex[:8]}@example.com")
    created = await mint_report_link(client, unit, me, {"password_protect": password}, auth(token))
    assert created.status_code == 201, created.text
    body = created.json()
    return {
        "owner": token,
        "unit": unit,
        "id": body["id"],
        "token": link_token(body["url"]),
        "password": body.get("password"),
    }


@pytest.mark.usefixtures("enforced_mode")
async def test_report_meta_and_content_through_the_handle(client, store):
    """The handle is the only report transport; the former token URL is retired."""
    case = await _report(client, password=False)
    handle = await open_handle(client, "report", case["token"])
    meta = await client.post("/capabilities/report/meta", json={}, headers=_h(handle))
    assert meta.status_code == 200
    assert meta.json()["requires_password"] is False
    content = await client.post("/capabilities/report/content", json={}, headers=_h(handle))
    assert content.status_code == 200, content.text
    assert "sections" in content.json()
    for retired in (f"/shared/report/{case['token']}/meta", f"/shared/report/{case['token']}"):
        assert (await client.get(retired)).status_code == 410
    assert "no-store" in content.headers["cache-control"]
    # Reads are reusable within the window and two handles work independently.
    other = await open_handle(client, "report", case["token"])
    again = await client.post("/capabilities/report/content", json={}, headers=_h(other))
    assert again.status_code == 200


@pytest.mark.usefixtures("enforced_mode")
async def test_report_password_is_a_header_and_wrong_password_keeps_its_meaning(client, store):
    case = await _report(client, password=True)
    handle = await open_handle(client, "report", case["token"])
    missing = await client.post("/capabilities/report/content", json={}, headers=_h(handle))
    assert missing.status_code == 401 and missing.json()["detail"] == "password_required"
    wrong = await client.post(
        "/capabilities/report/content",
        json={},
        headers=_h(handle, **{"X-Share-Password": "AAA-BBB-CCC"}),
    )
    assert wrong.status_code == 401 and wrong.json()["detail"] == "password_incorrect"
    right = await client.post(
        "/capabilities/report/content",
        json={},
        headers=_h(handle, **{"X-Share-Password": case["password"]}),
    )
    assert right.status_code == 200, right.text


@pytest.mark.usefixtures("enforced_mode")
async def test_revoked_report_retires_every_handle(client, store):
    case = await _report(client, password=False)
    handle = await open_handle(client, "report", case["token"])
    revoked = await client.delete(
        f"/families/{case['unit']}/report-links/{case['id']}", headers=auth(case["owner"])
    )
    assert revoked.status_code == 204, revoked.text
    for path in ("/capabilities/report/meta", "/capabilities/report/content"):
        response = await client.post(path, json={}, headers=_h(handle))
        assert response.status_code == 404
        assert response.json() == UNAVAILABLE


@pytest.mark.usefixtures("enforced_mode")
async def test_handles_never_ride_backup_export_or_archive(client, store):
    """Handles are transient Redis authority: opening and using them changes no family
    archive data, and neither the raw token nor a handle appears in any egress."""
    import json as jsonlib

    from tests.recent_auth_cases import proof_headers

    case = await _report(client, password=False)
    handle = await open_handle(client, "report", case["token"])
    used = await client.post("/capabilities/report/content", json={}, headers=_h(handle))
    assert used.status_code == 200
    family, owner = case["unit"], auth(case["owner"])
    outputs = []
    for path in ("export", "backup", "archive"):
        response = await client.get(
            f"/families/{family}/{path}", headers=await proof_headers(client, owner, family)
        )
        assert response.status_code == 200, response.text
        outputs.append(response.content)
        if path != "export":
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                for name in archive.namelist():
                    outputs.append(archive.read(name))
    for blob in outputs:
        assert case["token"].encode() not in blob and handle.encode() not in blob
    exported = jsonlib.loads(outputs[0])
    assert not any("capability" in key for key in exported)


@pytest.mark.usefixtures("enforced_mode")
async def test_public_reads_never_answer_family_access_changed(client, store, monkeypatch):
    """A family-set change racing the egress freeze answers a signed-in member 409 ("access
    changed, retry"); a PUBLIC link holder only ever sees the uniform unavailable answer
    on every public surface: legacy /shared, the /capabilities adapters and the
    handle open. The authenticated mint keeps its 409."""
    from app.security.locks import FamilyAccessChanged
    from app.services import report_share, share_link

    doc = await _document(client, password=False)
    rep = await _report(client, password=False)
    doc_handle = await open_handle(client, "document", doc["token"])
    rep_handle = await open_handle(client, "report", rep["token"])

    async def changed(*args, **kwargs):
        raise FamilyAccessChanged()

    monkeypatch.setattr(share_link, "lock_source_egress_families", changed)
    monkeypatch.setattr(report_share, "lock_source_egress_families", changed)

    for path in (
        f"/shared/{doc['token']}",
        f"/shared/{doc['token']}/meta",
        f"/shared/report/{rep['token']}",
        f"/shared/report/{rep['token']}/meta",
    ):
        # The former token URL is a fixed refusal; it never reaches the freeze.
        legacy = await client.get(path)
        assert legacy.status_code == 410, (path, legacy.text)
        assert legacy.json()["detail"]["code"] == "legacy_link_retired", path
    for path, handle in (
        ("/capabilities/document/meta", doc_handle),
        ("/capabilities/document/content", doc_handle),
        ("/capabilities/report/meta", rep_handle),
        ("/capabilities/report/content", rep_handle),
    ):
        adapter = await client.post(path, json={}, headers=_h(handle))
        assert adapter.status_code == 404, (path, adapter.text)
        assert adapter.json() == UNAVAILABLE, path
    for purpose, token in (("document", doc["token"]), ("report", rep["token"])):
        opened = await client.post("/capabilities/open", json={"purpose": purpose, "token": token})
        assert opened.status_code == 404, (purpose, opened.text)
        assert opened.json() == UNAVAILABLE, purpose

    # The signed-in member who triggers the same race keeps the retry hint.
    mint = await client.post(
        f"/families/{doc['unit']}/documents/{doc['doc']}/share-links",
        json={"expires_in_days": 14, "password_protect": False},
        headers=auth(doc["owner"]),
    )
    assert mint.status_code == 409, mint.text
    assert mint.json()["detail"] == "Your family access changed. Please try again."


@pytest.mark.usefixtures("enforced_mode")
async def test_public_reads_answer_a_busy_freeze_with_the_lease_503(client, store, monkeypatch):
    """The freeze hitting its lock timeout answers a signed-in member 409 + Retry-After; a
    PUBLIC link holder gets the same 503 + Retry-After the work lease uses, on every public
    surface. The authenticated mint keeps its 409. A public path never reaches the
    "profile not found" 404 (it freezes with no acting login)."""
    from app.security.locks import FamilyBusy
    from app.services import report_share, share_link
    from app.services.inbound_mail import retention

    doc = await _document(client, password=False)
    rep = await _report(client, password=False)
    doc_handle = await open_handle(client, "document", doc["token"])
    rep_handle = await open_handle(client, "report", rep["token"])

    async def busy(*args, **kwargs):
        raise FamilyBusy()

    with monkeypatch.context() as patch:
        patch.setattr(share_link, "lock_source_egress_families", busy)
        patch.setattr(report_share, "lock_source_egress_families", busy)

        def assert_busy(response, where):
            assert response.status_code == 503, (where, response.text)
            assert response.headers["retry-after"] == "1", where
            assert response.json()["detail"]["code"] == "resource_busy", where

        for path in (
            f"/shared/{doc['token']}",
            f"/shared/{doc['token']}/meta",
            f"/shared/report/{rep['token']}",
            f"/shared/report/{rep['token']}/meta",
        ):
            # Retired: a fixed 410, never a busy oracle.
            assert (await client.get(path)).status_code == 410, path
        for path, handle in (
            ("/capabilities/document/meta", doc_handle),
            ("/capabilities/document/content", doc_handle),
            ("/capabilities/report/meta", rep_handle),
            ("/capabilities/report/content", rep_handle),
        ):
            assert_busy(await client.post(path, json={}, headers=_h(handle)), path)
        for purpose, token in (("document", doc["token"]), ("report", rep["token"])):
            assert_busy(
                await client.post("/capabilities/open", json={"purpose": purpose, "token": token}),
                purpose,
            )
        mint = await client.post(
            f"/families/{doc['unit']}/documents/{doc['doc']}/share-links",
            json={"expires_in_days": 14, "password_protect": False},
            headers=auth(doc["owner"]),
        )
        assert mint.status_code == 409, mint.text
        assert mint.headers["retry-after"] == "1"
        assert mint.json()["detail"] == "Your family is busy. Please try again."

    # Public freezes have no acting login, so the login-row lookup behind "profile not found"
    # is never reached: a refusal there would be a new, distinguishable answer.
    async def forbidden(*args, **kwargs):
        raise AssertionError("a public read looked up a login row")

    monkeypatch.setattr(retention, "_lock_login_user", forbidden)
    for path, handle in (
        ("/capabilities/document/content", doc_handle),
        ("/capabilities/report/content", rep_handle),
    ):
        assert (await client.post(path, json={}, headers=_h(handle))).status_code == 200, path


@pytest.mark.usefixtures("enforced_mode")
@pytest.mark.parametrize("surface", ["document", "report"])
async def test_content_gate_refuses_before_any_lookup(client, store, monkeypatch, surface):
    """Pre-peek admission: a counter on the STORED token hash runs before the first
    SQL and before the work lease. Over its limit, a known and an unknown token get the very
    same 429, and neither reaches a lookup (no oracle, no lease for a flood)."""
    import time

    import app.api.capabilities as capabilities_api
    import app.api.public as public
    from app.services.share_link import hash_token

    case = await (_document if surface == "document" else _report)(client, password=False)
    handle = await open_handle(client, surface, case["token"])
    prefix = "docgate" if surface == "document" else "reportgate"
    unknown = secrets.token_urlsafe(32)
    # One limiter clock for the three refusals: they are compared whole, and Retry-After counts
    # down to the window end, so a second boundary between them read 13 then 12 on CI.
    frozen = time.time()

    class FrozenWindow:
        def __getattr__(self, name):
            return getattr(time, name)

        def time(self):
            return frozen

    from app.services import ratelimit

    monkeypatch.setattr(ratelimit, "time", FrozenWindow())
    window = int(frozen) // 60
    for bucket in (window, window + 1):  # a minute rollover cannot un-saturate it
        store.values[f"rl:{prefix}:{hash_token(case['token'])}:{bucket}"] = 10**6

    def forbidden(*args, **kwargs):
        raise AssertionError("a lookup ran before the pre-peek counter")

    for module, names in (
        (public, ("capability_work",)),
        (
            capabilities_api,
            ("peek_active_by_reference", "peek_active_report_by_reference"),
        ),
    ):
        for name in names:
            monkeypatch.setattr(module, name, forbidden)
    adapter = await client.post(f"/capabilities/{surface}/content", json={}, headers=_h(handle))
    assert adapter.status_code == 429, adapter.text
    assert "retry-after" in adapter.headers
    # An unknown token never gets a handle to reach this counter: the open refuses it.
    refused = await client.post("/capabilities/open", json={"purpose": surface, "token": unknown})
    assert refused.status_code == 404, refused.text


def _pin_network(monkeypatch) -> str:
    """A verified client network for the ASGI client; returns its opaque budget bucket."""
    import app.services.ratelimit as limits

    identity = limits.ClientIdentity("192.0.2.77", "direct", True)
    monkeypatch.setattr(limits, "client_identity", lambda request: identity)
    return limits.network_bucket(identity)


def _token_counter_keys(store, prefix: str) -> list[str]:
    return [key for key in store.values if key.startswith(f"rl:{prefix}:")]


@pytest.mark.usefixtures("enforced_mode")
@pytest.mark.parametrize("surface", ["document", "report"])
async def test_retired_content_url_allocates_no_counter(client, store, monkeypatch, surface):
    """Retiring the token URL supersedes the earlier token-URL rule: the retired
    ``/shared`` content route is a constant 410 that reads no store at all, so neither a known
    nor a random token can allocate a ``docgate:``/``reportgate:``/``sharedcontent`` key or
    reach a lookup. The handle route keeps its own counters (tests below)."""
    import app.api.public as public

    _pin_network(monkeypatch)
    case = await (_document if surface == "document" else _report)(client, password=False)
    base = "/shared/report/" if surface == "report" else "/shared/"

    def forbidden(*args, **kwargs):
        raise AssertionError("a retired route did work")

    monkeypatch.setattr(public, "capability_work", forbidden)
    before = dict(store.values)
    for token in (case["token"], secrets.token_urlsafe(32)):
        response = await client.get(base + token)
        assert response.status_code == 410, response.text
    assert store.values == before


@pytest.mark.usefixtures("enforced_mode")
@pytest.mark.parametrize("surface", ["document", "report"])
async def test_capability_content_global_admission_precedes_the_token_counter(
    client, store, monkeypatch, surface
):
    """``/capabilities/*/content`` spends ``anonymous.global`` (before the handle is even read)
    ahead of its ``docgate:``/``reportgate:`` counter: a refusing global gate leaves no per-token
    key. Negative control: the same call admitted does create it."""
    import app.services.cost_admission as cost
    import app.services.ratelimit as limits

    case = await (_document if surface == "document" else _report)(client, password=False)
    handle = await open_handle(client, surface, case["token"])
    prefix = "docgate" if surface == "document" else "reportgate"
    url = f"/capabilities/{surface}/content"

    async def busy(redis):
        raise cost._busy()

    with monkeypatch.context() as patched:
        patched.setattr(limits, "_admit_global", busy)
        refused = await client.post(url, json={}, headers=_h(handle))
    assert refused.status_code == 429, refused.text
    assert _token_counter_keys(store, prefix) == []

    admitted = await client.post(url, json={}, headers=_h(handle))
    assert admitted.status_code == 200, admitted.text
    assert _token_counter_keys(store, prefix)


# --- document / collection ---------------------------------------------------------------


async def _document(client, *, password: bool) -> dict:
    token, unit, me = await register(client, f"d-{uuid.uuid4().hex[:8]}@example.com")
    uploaded = await client.post(
        f"/families/{unit}/documents",
        data={"member_id": me, "document_type": "lab_report"},
        files={"file": ("labs.pdf", DOC, "application/pdf")},
        headers=auth(token),
    )
    assert uploaded.status_code == 201, uploaded.text
    doc_id = uploaded.json()[0]["id"]
    link = await client.post(
        f"/families/{unit}/documents/{doc_id}/share-links",
        json={"expires_in_days": 14, "password_protect": password},
        headers=auth(token),
    )
    assert link.status_code == 201, link.text
    return {
        "owner": token,
        "unit": unit,
        "doc": doc_id,
        "id": link.json()["id"],
        "token": link_token(link.json()["url"]),
        "password": link.json().get("password"),
    }


@pytest.mark.parametrize("download", [False, True])
async def test_post_document_preserves_safelist_and_disposition(client, store, download):
    case = await _document(client, password=False)
    handle = await open_handle(client, "document", case["token"])
    response = await client.post(
        "/capabilities/document/content", json={"download": download}, headers=_h(handle)
    )
    assert response.status_code == 200, response.text
    assert response.content == DOC
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/pdf")
    assert "sandbox" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"].startswith(
        "attachment" if download else "inline"
    )


async def test_protected_document_metadata_hides_names_until_password(client, store):
    case = await _document(client, password=True)
    handle = await open_handle(client, "document", case["token"])
    gated = await client.post("/capabilities/document/meta", json={}, headers=_h(handle))
    assert gated.status_code == 200, gated.text
    assert gated.json()["requires_password"] is True
    assert gated.json()["filename"] is None and gated.json()["display_name"] is None
    assert gated.json()["content_type"] is None
    unlocked = await client.post(
        "/capabilities/document/meta",
        json={},
        headers=_h(handle, **{"X-Share-Password": case["password"]}),
    )
    assert unlocked.status_code == 200 and unlocked.json()["filename"] == "labs.pdf"
    wrong = await client.post(
        "/capabilities/document/content",
        json={},
        headers=_h(handle, **{"X-Share-Password": "WRONG-PASS"}),
    )
    assert wrong.status_code == 401 and wrong.json()["detail"] == "password_incorrect"
    assert DOC not in wrong.content


async def test_pending_scan_after_open_reads_as_unavailable_without_bytes(
    client, store, monkeypatch
):
    from app.models.document import Document, ScanStatus
    from app.services import file_snapshot

    case = await _document(client, password=False)
    handle = await open_handle(client, "document", case["token"])
    async with db.SessionLocal() as session:
        (await session.get(Document, uuid.UUID(case["doc"]))).scan_status = ScanStatus.pending
        await session.commit()

    async def no_decrypt(*args, **kwargs):
        raise AssertionError("decrypted a non-servable file")

    monkeypatch.setattr(file_snapshot, "decrypt_file_snapshot", no_decrypt)
    for path, body in (
        ("/capabilities/document/meta", {}),
        ("/capabilities/document/content", {"download": True}),
    ):
        response = await client.post(path, json=body, headers=_h(handle))
        assert response.status_code == 404
        assert response.json() == UNAVAILABLE
        assert "scan" not in response.text and DOC not in response.content
    reopened = await client.post(
        "/capabilities/open", json={"purpose": "document", "token": case["token"]}
    )
    assert reopened.status_code == 404


async def test_document_decoded_bound_refuses_with_413_and_no_bytes(client, store, monkeypatch):
    from app.services import share_link

    case = await _document(client, password=False)
    handle = await open_handle(client, "document", case["token"])
    monkeypatch.setattr(
        share_link, "public_plaintext_bounds", lambda: share_link.PlaintextBounds(8, 8)
    )
    monkeypatch.setattr(
        "app.api.public.public_plaintext_bounds", lambda: share_link.PlaintextBounds(8, 8)
    )
    response = await client.post("/capabilities/document/content", json={}, headers=_h(handle))
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "content_too_large"
    assert DOC not in response.content


async def test_cancelled_download_keeps_its_work_slot_until_the_thread_ends(
    client, store, monkeypatch
):
    """``capability_work`` bounds actual decrypt work. ``asyncio.to_thread`` lets a
    cancelled request leave while its decrypt thread still runs, so the slot came back
    early and repeated cancels ran unbounded threads. The slot must stay held until the
    thread ends, the cancellation must still propagate, and nothing is applied: no audit,
    no access count."""
    import asyncio
    import threading

    from app.models.audit import AuditAction, AuditLog
    from app.models.document import DocumentShareLink
    from app.services import cost_admission, file_snapshot

    case = await _document(client, password=False)
    handle = await open_handle(client, "document", case["token"])
    started, finish = threading.Event(), threading.Event()
    real = file_snapshot.decompress_blob

    def blocking(data, **kwargs):  # type: ignore[no-untyped-def]
        started.set()
        assert finish.wait(30), "the test never released the decrypt thread"
        return real(data, **kwargs)

    monkeypatch.setattr(file_snapshot, "decompress_blob", blocking)
    slots = cost_admission._CAPABILITY_WORK_SLOTS
    free_before = slots._value  # type: ignore[attr-defined]
    request = asyncio.create_task(
        client.post("/capabilities/document/content", json={}, headers=_h(handle))
    )
    assert await asyncio.to_thread(started.wait, 10)
    request.cancel()
    try:
        await asyncio.wait_for(asyncio.shield(request), 0.5)
    except (TimeoutError, asyncio.CancelledError):
        pass
    # The decrypt thread is still running: its slot is still held.
    assert slots._value == free_before - 1  # type: ignore[attr-defined]
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert slots._value == free_before  # type: ignore[attr-defined]
    async with db.SessionLocal() as session:
        link = await session.get(DocumentShareLink, uuid.UUID(case["id"]))
        assert link.access_count == 0
        reads = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == AuditAction.document_read)
        )
        assert reads == 0


@pytest.mark.usefixtures("enforced_mode")
async def test_cancelled_report_keeps_its_work_slot_until_the_decrypt_thread_ends(
    client, store, monkeypatch
):
    """The report build's measurement decrypt (``read_series``) ran in ``asyncio.to_thread``:
    an aborted /capabilities/report/content freed the work slot,
    the family lease and the cipher while decrypt threads still ran."""
    import asyncio
    import datetime
    import threading

    from app.models.audit import AuditAction, AuditLog
    from app.services import cost_admission, measurement

    case = await _report(client, password=False)
    members = (
        await client.get(f"/families/{case['unit']}/members", headers=auth(case["owner"]))
    ).json()
    me = next(m for m in members if m["is_self"])["id"]
    seeded = await client.post(
        f"/families/{case['unit']}/measurements/batch",
        json={
            "measurements": [
                {
                    "member_id": me,
                    "metric_type": "weight",
                    "unit": "kg",
                    "value": 70,
                    "measured_at": (
                        datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)
                    ).isoformat(),
                }
            ],
            "source": "manual",
        },
        headers=auth(case["owner"]),
    )
    assert seeded.status_code == 201, seeded.text
    started, finish = threading.Event(), threading.Event()
    real = measurement.decrypt_measurement

    def blocking(cipher, row):  # type: ignore[no-untyped-def]
        started.set()
        assert finish.wait(30), "the test never released the decrypt thread"
        return real(cipher, row)

    monkeypatch.setattr(measurement, "decrypt_measurement", blocking)
    async with db.SessionLocal() as session:
        audits_before = await session.scalar(select(func.count()).select_from(AuditLog))
    slots = cost_admission._CAPABILITY_WORK_SLOTS
    free_before = slots._value  # type: ignore[attr-defined]
    handle = await open_handle(client, "report", case["token"])
    call = client.post("/capabilities/report/content", json={}, headers=_h(handle))
    request = asyncio.create_task(call)
    assert await asyncio.to_thread(started.wait, 10)
    request.cancel()
    try:
        await asyncio.wait_for(asyncio.shield(request), 0.5)
    except (TimeoutError, asyncio.CancelledError):
        pass
    # The decrypt thread is still running: its slot is still held.
    assert slots._value == free_before - 1  # type: ignore[attr-defined]
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert slots._value == free_before  # type: ignore[attr-defined]
    async with db.SessionLocal() as session:
        # Nothing committed: no report-access audit, no access count.
        assert await session.scalar(select(func.count()).select_from(AuditLog)) == audits_before
        assert (
            await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.action == AuditAction.share_link_access)
            )
            == 0
        )


async def test_collection_zip_through_a_handle(client, store):
    token, unit, me = await register(client, f"c-{uuid.uuid4().hex[:8]}@example.com")
    files = [
        ("files", (f"slice{i}.dcm", b"DICM" + bytes([i]) * 64, "application/dicom"))
        for i in range(2)
    ]
    created = await client.post(
        f"/families/{unit}/collections",
        data={"member_id": me, "name": "Study", "document_type": "imaging"},
        files=files,
        headers=auth(token),
    )
    if created.status_code != 201:
        pytest.skip(f"collection upload unavailable in this lane: {created.status_code}")
    collection = created.json()["id"]
    link = await client.post(
        f"/families/{unit}/collections/{collection}/share-links",
        json={"expires_in_days": 7, "password_protect": False},
        headers=auth(token),
    )
    assert link.status_code == 201, link.text
    raw = link_token(link.json()["url"])
    handle = await open_handle(client, "document", raw)
    response = await client.post("/capabilities/document/content", json={}, headers=_h(handle))
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"].startswith("attachment")
    assert len(zipfile.ZipFile(io.BytesIO(response.content)).namelist()) == 2


SLICE = 68  # b"DICM" + 64 bytes


async def _collection_link(client, slices: int = 2, size: int = SLICE) -> dict:
    token, unit, me = await register(client, f"z-{uuid.uuid4().hex[:8]}@example.com")
    files = [
        ("files", (f"slice{i}.dcm", b"DICM" + bytes([i + 1]) * (size - 4), "application/dicom"))
        for i in range(slices)
    ]
    created = await client.post(
        f"/families/{unit}/collections",
        data={"member_id": me, "name": "Study", "document_type": "imaging"},
        files=files,
        headers=auth(token),
    )
    assert created.status_code == 201, created.text
    collection = created.json()["id"]
    link = await client.post(
        f"/families/{unit}/collections/{collection}/share-links",
        json={"expires_in_days": 7, "password_protect": False},
        headers=auth(token),
    )
    assert link.status_code == 201, link.text
    raw = link_token(link.json()["url"])
    return {"collection": collection, "unit": unit, "token": raw, "id": link.json()["id"]}


def _bounds(monkeypatch, member: int, total: int) -> None:
    from app.services import share_link

    monkeypatch.setattr(
        "app.api.public.public_plaintext_bounds",
        lambda: share_link.PlaintextBounds(member, total),
    )


def test_public_zip_bounds_are_the_portable_archive_ceilings(monkeypatch):
    from app.config import get_settings
    from app.export.portable import ARCHIVE_TOTAL_CAP_MULTIPLIER
    from app.services.share_link import PlaintextBounds, public_plaintext_bounds

    monkeypatch.setattr(get_settings(), "max_archive_mb", 3)
    assert public_plaintext_bounds() == PlaintextBounds(
        3 * 1024 * 1024, 3 * 1024 * 1024 * ARCHIVE_TOTAL_CAP_MULTIPLIER
    )


@pytest.mark.parametrize(
    "member,total",
    [(SLICE - 1, 10 * SLICE), (SLICE, 2 * SLICE - 1)],
    ids=["one_entry_over_member_bound", "entries_over_total_bound"],
)
async def test_collection_zip_over_its_declared_bounds_is_413_before_any_read(
    client, store, monkeypatch, member, total
):
    """Stored sizes are checked before any blob is read or decrypted; nothing partial."""
    from app.services import file_snapshot

    case = await _collection_link(client)
    handle = await open_handle(client, "document", case["token"])
    _bounds(monkeypatch, member, total)

    async def no_read(*args, **kwargs):
        raise AssertionError("read a slice past the declared bound")

    monkeypatch.setattr(file_snapshot, "capture_servable_file", no_read)
    monkeypatch.setattr(file_snapshot, "decrypt_file_snapshot", no_read)
    for response in (
        await client.post("/capabilities/document/content", json={}, headers=_h(handle)),
    ):
        assert response.status_code == 413, response.text
        assert response.json()["detail"]["code"] == "content_too_large"
        assert response.headers["cache-control"] == "no-store"
        assert b"PK" not in response.content[:2]


async def test_collection_zip_exactly_at_its_bounds_streams_every_entry(client, store, monkeypatch):
    case = await _collection_link(client)
    handle = await open_handle(client, "document", case["token"])
    _bounds(monkeypatch, SLICE, 2 * SLICE)
    response = await client.post("/capabilities/document/content", json={}, headers=_h(handle))
    assert response.status_code == 200, response.text
    members = zipfile.ZipFile(io.BytesIO(response.content)).infolist()
    assert [m.file_size for m in members] == [SLICE, SLICE]


async def test_understated_entry_size_is_caught_by_the_actual_decoded_bound(
    client, store, monkeypatch
):
    """A stored size that lies low passes the declared check (and, for a compressible slice,
    the ciphertext-length guard); the real decompressed bytes still meet the remaining total
    and the whole archive is refused, never truncated."""
    from app.models.document import Document

    big = 4096  # compresses far below its 200-byte understated size
    case = await _collection_link(client, size=big)
    handle = await open_handle(client, "document", case["token"])
    async with db.SessionLocal() as session:
        docs = list(
            await session.scalars(
                select(Document)
                .where(Document.collection_id == uuid.UUID(case["collection"]))
                .order_by(Document.filename)
            )
        )
        assert len(docs) == 2
        docs[1].size_bytes = 200
        await session.commit()
    _bounds(monkeypatch, big, big + 200)
    response = await client.post("/capabilities/document/content", json={}, headers=_h(handle))
    assert response.status_code == 413, response.text
    assert response.json()["detail"]["code"] == "content_too_large"
    assert b"DICM" not in response.content


# --- intake ------------------------------------------------------------------------------


def _answers() -> dict:
    return {"answers": {"allergies": [{"type": "allergy", "substance": "Penicillin"}]}}


async def _intake(client, *, password: bool) -> dict:
    token, unit, me = await register(client, f"i-{uuid.uuid4().hex[:8]}@example.com")
    person = await client.post(
        f"/families/{unit}/members", json={"display_name": "Gran Example"}, headers=auth(token)
    )
    assert person.status_code == 201, person.text
    link = await client.post(
        f"/families/{unit}/members/{person.json()['id']}/intake-links",
        json={"password_protect": password},
        headers=auth(token),
    )
    assert link.status_code == 201, link.text
    return {
        "owner": token,
        "unit": unit,
        "token": link.json()["url"].rsplit("token=", 1)[-1],
        "password": link.json().get("password"),
    }


async def test_intake_meta_catalog_and_repeatable_pending_submissions(client, store):
    from app.models.intake import IntakeSubmission

    case = await _intake(client, password=True)
    handle = await open_handle(client, "intake", case["token"])
    meta = await client.post("/capabilities/intake/meta", json={}, headers=_h(handle))
    assert meta.status_code == 200, meta.text
    assert meta.json()["requires_password"] is True and meta.json()["family_name"] == ""
    pw = {"X-Share-Password": case["password"]}
    catalog = await client.post("/capabilities/intake/catalog", json={}, headers=_h(handle, **pw))
    assert catalog.status_code == 200, catalog.text
    assert "no-store" in catalog.headers["cache-control"]
    no_password = await client.post(
        "/capabilities/intake/submit", json=_answers(), headers=_h(handle)
    )
    assert no_password.status_code == 401
    for _ in range(2):
        submitted = await client.post(
            "/capabilities/intake/submit", json=_answers(), headers=_h(handle, **pw)
        )
        assert submitted.status_code == 200, submitted.text
        assert submitted.json() == {"ok": True}
    async with db.SessionLocal() as session:
        rows = list(await session.scalars(select(IntakeSubmission)))
        assert len(rows) == 2 and all(row.status == "pending" for row in rows)


async def test_intake_handle_replays_the_exhausting_submit(client, store):
    """A keyed retry of the submit that used a link's last slot replays its ack
    through an already-open handle; a fresh key is the uniform capability refusal."""
    from sqlalchemy import update

    from app.models.intake import IntakeLink, IntakeSubmission

    case = await _intake(client, password=False)
    async with db.SessionLocal() as session:
        await session.execute(update(IntakeLink).values(max_uses=1))
        await session.commit()
    handle = await open_handle(client, "intake", case["token"])
    keyed = _h(handle, **{"Idempotency-Key": "d3-cap-key-0001"})
    for _ in range(2):
        submitted = await client.post("/capabilities/intake/submit", json=_answers(), headers=keyed)
        assert submitted.status_code == 200, submitted.text
        assert submitted.json() == {"ok": True}
    fresh = await client.post(
        "/capabilities/intake/submit",
        json=_answers(),
        headers=_h(handle, **{"Idempotency-Key": "d3-cap-key-0002"}),
    )
    unkeyed = await client.post("/capabilities/intake/submit", json=_answers(), headers=_h(handle))
    for refused in (fresh, unkeyed):
        assert refused.status_code == 404, refused.text
    assert fresh.content == unkeyed.content
    async with db.SessionLocal() as session:
        assert len(list(await session.scalars(select(IntakeSubmission)))) == 1
        assert (await session.scalar(select(IntakeLink.use_count))) == 1


async def test_exhausted_intake_handle_with_a_random_key_does_no_work(client, store, monkeypatch):
    """An exhausted protected link + a key without a receipt is the uniform refusal
    before the password gate or any rate limit; the receipt's own key still replays."""
    from sqlalchemy import update

    from app.api import public
    from app.models.intake import IntakeLink

    case = await _intake(client, password=True)
    async with db.SessionLocal() as session:
        await session.execute(update(IntakeLink).values(max_uses=1))
        await session.commit()
    handle = await open_handle(client, "intake", case["token"])
    pw = {"X-Share-Password": case["password"]}
    first = await client.post(
        "/capabilities/intake/submit",
        json=_answers(),
        headers=_h(handle, **pw, **{"Idempotency-Key": "d3-cap-orc-0001"}),
    )
    assert first.status_code == 200, first.text
    work = []

    def observe(name, real):
        async def wrapped(*args, **kwargs):
            work.append(name)
            return await real(*args, **kwargs)

        return wrapped

    for name in ("_share_password_gate", "rate_limit", "network_rate_limit"):
        monkeypatch.setattr(public, name, observe(name, getattr(public, name)))
    random_key = await client.post(
        "/capabilities/intake/submit",
        json=_answers(),
        headers=_h(handle, **{"Idempotency-Key": "d3-cap-orc-0002"}),
    )
    assert random_key.status_code == 404, random_key.text
    assert random_key.json() == {"detail": {"code": "capability_unavailable"}}
    assert work == []
    replay = await client.post(
        "/capabilities/intake/submit",
        json=_answers(),
        headers=_h(handle, **pw, **{"Idempotency-Key": "d3-cap-orc-0001"}),
    )
    assert replay.status_code == 200, replay.text


async def test_intake_handle_submit_refuses_at_the_pending_cap(client, store):
    """The capability submit runs the same family-wide pending cap (409, nothing
    stored, the link not charged)."""
    from app.models.intake import IntakeLink, IntakeSubmission
    from tests.intake_admission_cases import seed_submissions

    case = await _intake(client, password=False)
    async with db.SessionLocal() as session:
        link = await session.scalar(select(IntakeLink))
        family_id, member_id = link.family_id, link.member_id
    await seed_submissions(family_id, member_id, 100)
    handle = await open_handle(client, "intake", case["token"])
    refused = await client.post("/capabilities/intake/submit", json=_answers(), headers=_h(handle))
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "intake_pending_limit"
    assert refused.headers["cache-control"] == "no-store"
    async with db.SessionLocal() as session:
        assert len(list(await session.scalars(select(IntakeSubmission)))) == 100
        assert (await session.scalar(select(IntakeLink.use_count))) == 0


async def test_intake_submit_body_is_capped_before_parsing(client, store):
    case = await _intake(client, password=False)
    handle = await open_handle(client, "intake", case["token"])
    huge = b'{"answers": {"pad": "' + b"x" * (600 * 1024) + b'"}}'
    response = await client.post(
        "/capabilities/intake/submit",
        content=huge,
        headers=_h(handle, **{"content-type": "application/json"}),
    )
    assert response.status_code == 413


async def test_intake_keeps_its_stricter_256_kib_cap_on_both_routes(client, store):
    """The intake handler streams under 256 KiB, stricter than the 512 KiB public body
    cap that buffers the route first (the baseline was 256).
    Exactly 256 KiB is parsed (JSON whitespace keeps the answers tiny); one byte over is
    a 413 on the handle route (the former token route is retired)."""
    from app.api import public
    from app.main import _PUBLIC_BODY_MAX_BYTES

    assert public._INTAKE_MAX_BYTES == 256 * 1024 < _PUBLIC_BODY_MAX_BYTES
    case = await _intake(client, password=False)
    handle = await open_handle(client, "intake", case["token"])
    body = b'{"answers": {}}'
    inside = body + b" " * (256 * 1024 - len(body))
    over = inside + b" "
    json_h = {"content-type": "application/json"}
    for path, headers in (("/capabilities/intake/submit", _h(handle, **json_h)),):
        ok = await client.post(path, content=inside, headers=headers)
        assert ok.status_code == 200, (path, ok.status_code, ok.text[:200])
        refused = await client.post(path, content=over, headers=headers)
        assert refused.status_code == 413, path
        assert refused.json()["detail"] == "submission too large"


# --- trusted sender ----------------------------------------------------------------------


async def test_sender_landing_confirms_nothing_and_confirm_is_once(client, store, monkeypatch):
    from app.models.inbound_mail import TrustedSender

    monkeypatch.setattr("app.services.inbound_mail.gate.email_in_configured", lambda *a: True)
    monkeypatch.setattr("app.api.capabilities.email_in_configured", lambda *a: True)
    await register(client, f"s-{uuid.uuid4().hex[:8]}@example.com")
    async with db.SessionLocal() as session:
        from app.models.user import User

        user_id = (await session.scalars(select(User.id))).first()
    raw, sender_id = await seed_sender(user_id, expires_in=dt.timedelta(hours=1))
    first = await open_handle(client, "sender_confirmation", raw)
    second = await open_handle(client, "sender_confirmation", raw)
    async with db.SessionLocal() as session:
        assert (await session.get(TrustedSender, sender_id)).confirmed_at is None
    confirmed = await client.post(
        "/capabilities/sender_confirmation/confirm", json={}, headers=_h(first)
    )
    assert confirmed.status_code == 200 and confirmed.json() == {"confirmed": True}
    for handle in (first, second):
        replay = await client.post(
            "/capabilities/sender_confirmation/confirm", json={}, headers=_h(handle)
        )
        assert replay.status_code == 404 and replay.json() == UNAVAILABLE
    async with db.SessionLocal() as session:
        row = await session.get(TrustedSender, sender_id)
        assert row.confirmed_at is not None and row.confirm_token_hash is None


# --- email verification ------------------------------------------------------------------


def _signup_body(email: str) -> dict:
    from tests.account_acceptance import valid_acceptance

    return {
        "email": email,
        "password": PASSWORD,
        "display_name": "Ada",
        "family_name": "Ada's",
        "country": "GB",
        "acceptance": valid_acceptance(),
    }


async def test_signup_link_handle_needs_the_signup_password_and_consumes_once(
    client, store, mail, verification_on
):
    from app.models.email_challenge import EmailChallenge
    from app.models.user import User

    email = f"v-{uuid.uuid4().hex[:8]}@example.com"
    assert (await client.post("/auth/register", json=_signup_body(email))).status_code == 202
    await mail.flush()
    raw = mail.last_link_token(email)
    first = await open_handle(client, "verify_email", raw)
    second = await open_handle(client, "verify_email", raw)
    async with db.SessionLocal() as session:
        ch = await session.scalar(select(EmailChallenge).where(EmailChallenge.email == email))
        assert ch.consumed_at is None and ch.attempts == 0
    missing = await client.post("/capabilities/verify_email/confirm", json={}, headers=_h(first))
    assert missing.status_code == 400
    assert missing.json()["detail"]["code"] == "password_required"
    done = await client.post(
        "/capabilities/verify_email/confirm", json={"password": PASSWORD}, headers=_h(first)
    )
    assert done.status_code == 200, done.text
    assert done.json()["purpose"] == "signup" and done.json()["access_token"]
    replay = await client.post(
        "/capabilities/verify_email/confirm", json={"password": PASSWORD}, headers=_h(second)
    )
    assert replay.status_code == 404 and replay.json() == UNAVAILABLE
    async with db.SessionLocal() as session:
        count = await session.scalar(
            select(func.count()).select_from(User).where(User.email == email)
        )
        assert count == 1


async def test_invite_purpose_challenges_never_open_as_verification(
    client, store, mail, verification_on, monkeypatch
):
    from app.services import email_verification as ev

    async with db.SessionLocal() as session:
        issued = await ev.issue_challenge(
            session,
            purpose=ev.ChallengePurpose.signup,
            email="x@example.com",
            payload={"signup": "x"},
        )
        issued.challenge.purpose = "invite"
        await session.commit()
    response = await client.post(
        "/capabilities/open", json={"purpose": "verify_email", "token": issued.link_token}
    )
    assert response.status_code == 404


# --- owner sign-in -----------------------------------------------------------------------


@pytest.fixture
def link_clock(monkeypatch, memory_auth_policy):
    """The in-memory owner-link twin runs on its own fixed epoch; align the handle clock."""
    from app.services import capabilities

    monkeypatch.setattr(
        capabilities,
        "_now",
        lambda: dt.datetime.fromtimestamp(1700000000 + memory_auth_policy.now // 1000, dt.UTC),
    )


async def test_signin_handle_exchange_shares_the_one_use_core(client, store, mail, link_clock):
    from tests.test_auth_owner_lane import EMAIL, issued
    from tests.test_devices import _register

    await _register(client, EMAIL)
    raw, code = await issued(client, mail)
    first = await open_handle(client, "signin", raw)
    second = await open_handle(client, "signin", raw)
    nonce = secrets.token_urlsafe(32)
    grant = await client.post(
        "/capabilities/signin/exchange",
        json={"preauth_nonce": nonce, "stage": "primary"},
        headers=_h(first),
    )
    assert grant.status_code == 200, grant.text
    assert set(grant.json()) == {"attempt_grant", "expires_in"}
    assert "access_token" not in grant.text
    for again in (
        client.post(
            "/capabilities/signin/exchange",
            json={"preauth_nonce": nonce, "stage": "primary"},
            headers=_h(second),
        ),
        # The pasted code is the same one-use authority (the raw-token body is retired).
        client.post(
            "/auth/signin-link/exchange",
            json={"email": EMAIL, "code": code, "preauth_nonce": nonce, "stage": "primary"},
        ),
    ):
        response = await again
        assert response.status_code in (400, 404)
    retired = await client.post(
        "/auth/signin-link/exchange",
        json={"token": raw, "preauth_nonce": nonce, "stage": "primary"},
    )
    assert retired.status_code == 410
    # The grant still needs the real password: it is never a session.
    login = await client.post(
        "/auth/login",
        json={
            "email": EMAIL,
            "password": PASSWORD,
            "attempt_grant": grant.json()["attempt_grant"],
            "preauth_nonce": nonce,
        },
    )
    assert login.status_code == 200, login.text
    del code


@pytest.mark.usefixtures("enforced_mode")
async def test_own_kind_expired_tokens_open_exactly_like_random_ones(
    client, store, mail, monkeypatch, memory_auth_policy, link_clock
):
    """An EXPIRED token of the purpose's own kind, including sign-in's
    separate hash-lookup → network-budget branch, is refused with the same bytes as a
    random token of that purpose."""
    from app.models.document import DocumentShareLink
    from app.models.inbound_mail import TrustedSender
    from app.models.intake import IntakeLink
    from app.models.report import ProfileShareLink
    from app.services.auth_links import AUTH_SECONDS
    from app.services.share_link import hash_token
    from tests.test_auth_owner_lane import EMAIL, issued
    from tests.test_devices import _register

    def shape(response):  # type: ignore[no-untyped-def]
        return (
            response.status_code,
            response.content,
            response.headers.get("cache-control"),
            response.headers.get("pragma"),
        )

    await _register(client, EMAIL)
    signin_raw, _ = await issued(client, mail)
    report = await _report(client, password=False)
    document = await _document(client, password=False)
    intake = await _intake(client, password=False)
    user_id = (await client.get("/me", headers=auth(report["owner"]))).json()["id"]
    sender_raw, sender_id = await seed_sender(uuid.UUID(user_id), expires_in=dt.timedelta(hours=1))
    monkeypatch.setattr("app.services.inbound_mail.gate.email_in_configured", lambda *a: True)
    past = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1)
    async with db.SessionLocal() as session:
        (await session.get(ProfileShareLink, uuid.UUID(report["id"]))).expires_at = past
        (await session.get(DocumentShareLink, uuid.UUID(document["id"]))).expires_at = past
        link = await session.scalar(
            select(IntakeLink).where(IntakeLink.token_hash == hash_token(intake["token"]))
        )
        link.expires_at = past
        (await session.get(TrustedSender, sender_id)).confirm_expires_at = past
        await session.commit()
    # Live first (so the refusal below is really expiry), then past its 30-minute authority
    # on the owner-link clock.
    await open_handle(client, "signin", signin_raw)
    memory_auth_policy.now += (AUTH_SECONDS + 1) * 1000
    expired = {
        "signin": signin_raw,
        "report": report["token"],
        "document": document["token"],
        "intake": intake["token"],
        "sender_confirmation": sender_raw,
    }
    handles_before = {k for k in store.values if k.startswith("capability:")}
    shapes = set()
    for purpose, token in expired.items():
        for candidate in (token, secrets.token_urlsafe(32)):
            response = await client.post(
                "/capabilities/open", json={"purpose": purpose, "token": candidate}
            )
            shapes.add(shape(response))
    assert shapes == {
        (404, b'{"detail":{"code":"capability_unavailable"}}', "no-store", "no-cache")
    }
    # No handle minted for any refused token (only admission counters may move).
    assert {k for k in store.values if k.startswith("capability:")} == handles_before


async def test_saturated_ordinary_network_still_opens_a_live_signin(
    client, store, mail, memory_auth_policy, link_clock
):
    from unittest.mock import patch

    from app.config import get_settings
    from app.services import ratelimit as limits
    from tests.test_auth_owner_lane import EMAIL, issued
    from tests.test_devices import _register

    await _register(client, EMAIL)
    raw, _ = await issued(client, mail)
    identity = limits.ClientIdentity("127.0.0.1", "direct", True)
    key = f"auth:v1:network:capability_open:{limits.network_bucket(identity)}"
    with patch.object(get_settings(), "client_ip_mode", "direct"):
        memory_auth_policy.counters[key] = (30, 60000)
        live = await client.post("/capabilities/open", json={"purpose": "signin", "token": raw})
        assert live.status_code == 200, live.text
        dead = await client.post(
            "/capabilities/open", json={"purpose": "signin", "token": "A" * 43}
        )
    assert dead.status_code == 429


# --- invitations -------------------------------------------------------------------------


@pytest.fixture
async def invite(client, mail):
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_flow import _register

    owner = await _register(client, "owner@example.com")
    headers = {"Authorization": "Bearer " + owner["access_token"]}
    family = (await client.get("/me", headers=headers)).json()["units"][0]["id"]
    member = (
        await client.post(
            f"/families/{family}/members",
            headers=headers,
            json={"display_name": "Recipient", "relationship_label": "Child"},
        )
    ).json()["id"]
    created = await client.post(
        f"/units/{family}/invitations",
        headers=headers,
        json={"email": "recipient@example.com", "member_id": member},
    )
    assert created.status_code == 201, created.text
    handles = HandleStore()
    app.dependency_overrides[get_redis] = lambda: handles
    return {
        "family_id": family,
        "member_id": member,
        "token": created.json()["token"],
        "email": "recipient@example.com",
        "store": handles,
    }


async def _existing_user(verified: bool) -> dict[str, str]:
    from app.api.auth import _issue_tokens
    from tests.test_invitation_proof import _user

    async with db.SessionLocal() as session:
        user = await _user(session)
        if verified:
            user.email_verified_at = dt.datetime.now(dt.UTC)
        await session.commit()
        return {"Authorization": "Bearer " + _issue_tokens(user).access_token}


def _mail_fragment(mail, email: str) -> dict[str, list[str]]:
    message = mail.to(email)[-1]["text"]
    link = next(line for line in message.splitlines() if "/accept-invite#" in line)
    parsed = urlsplit(link)
    assert parsed.query == ""
    return parse_qs(parsed.fragment)


@pytest.mark.parametrize("verified", [False, True])
@pytest.mark.parametrize("completion", ["code", "raw_link", "proof_handle"])
async def test_handle_existing_account_start_and_complete(
    client, mail, invite, verified, completion
):
    from app.models.email_challenge import EmailChallenge
    from app.models.family import FamilyMember
    from app.models.user import User

    headers = await _existing_user(verified)
    offer = invite.pop("token")
    handle = await open_handle(client, "invite", offer)
    preview = await client.post("/capabilities/invite/preview", json={}, headers=_h(handle))
    assert preview.status_code == 200 and preview.json()["valid"] is True
    no_proof = await client.post(
        "/capabilities/invite/accept", json={}, headers={**headers, **_h(handle)}
    )
    assert no_proof.status_code == 409
    started = await client.post(
        "/invitations/accept/start", headers={**headers, **_h(handle)}, json={}
    )
    assert started.status_code == 202, started.text
    challenge_id = started.json()["challenge_id"]
    await mail.flush()
    fragment = _mail_fragment(mail, invite["email"])
    assert set(fragment) == {"token", "challenge_id", "mode"}
    assert fragment["challenge_id"] == [challenge_id] and fragment["mode"] == ["existing"]
    assert offer not in mail.to(invite["email"])[-1]["text"]
    proof_token = fragment["token"][0]
    body: dict = {"challenge_id": challenge_id}
    action_headers = {**headers, **_h(handle)}
    if completion == "code":
        body["code"] = mail.last_code(invite["email"])
    elif completion == "raw_link":
        # A raw link proof in the body is the retired transport: a fixed 410 that
        # consumes nothing, so the same proof still completes through its own handle.
        retired = await client.post(
            "/capabilities/invite/accept",
            headers=action_headers,
            json={**body, "proof_token": proof_token},
        )
        assert retired.status_code == 410, retired.text
        assert retired.json()["detail"]["code"] == "legacy_link_retired"
        assert "no-store" in retired.headers["cache-control"]
        assert "location" not in retired.headers
        async with db.SessionLocal() as session:
            challenge = await session.get(EmailChallenge, uuid.UUID(challenge_id))
            assert challenge.consumed_at is None and challenge.payload is not None
            member = await session.get(FamilyMember, uuid.UUID(invite["member_id"]))
            assert member.user_id is None
        body = {"challenge_id": challenge_id}
        proof_handle = await open_handle(client, "invite", proof_token)
        action_headers = {**headers, **_h(proof_handle)}
    else:
        proof_handle = await open_handle(client, "invite", proof_token)
        action_headers = {**headers, **_h(proof_handle)}
    accepted = await client.post("/capabilities/invite/accept", headers=action_headers, json=body)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["id"] == invite["family_id"]
    async with db.SessionLocal() as session:
        challenge = await session.get(EmailChallenge, uuid.UUID(challenge_id))
        assert challenge.consumed_at is not None and challenge.payload is None
        user = await session.scalar(select(User).where(User.email == invite["email"]))
        assert user.email_verified_at is not None
        member = await session.get(FamilyMember, uuid.UUID(invite["member_id"]))
        assert member.user_id == user.id


async def test_invite_accept_never_answers_family_access_changed(client, mail, invite, monkeypatch):
    """A family-set change racing the invite's freeze is the signed-in member's retry hint
    elsewhere; on an invite link it reads as the link's one refusal."""
    import app.api.capabilities as capabilities_api
    from app.security.locks import FamilyAccessChanged

    headers = await _existing_user(True)
    handle = await open_handle(client, "invite", invite.pop("token"))
    started = await client.post(
        "/invitations/accept/start", headers={**headers, **_h(handle)}, json={}
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    body = {
        "challenge_id": started.json()["challenge_id"],
        "code": mail.last_code(invite["email"]),
    }

    async def changed(*args, **kwargs):
        raise FamilyAccessChanged()

    monkeypatch.setattr(capabilities_api, "get_valid_invitation_by_hash", changed)
    refused = await client.post(
        "/capabilities/invite/accept", headers={**headers, **_h(handle)}, json=body
    )
    assert refused.status_code == 404, refused.text
    assert refused.json() == UNAVAILABLE


async def test_retired_invite_accept_is_fixed_410_and_consumes_nothing(client, mail, invite):
    """``/invitations/accept`` (raw offer in the body) is retired. Valid offer, valid
    code, signed in: the same fixed 410, nothing consumed, and the handle route still accepts."""
    from app.models.email_challenge import EmailChallenge

    headers = await _existing_user(True)
    handle = await open_handle(client, "invite", invite["token"])
    started = await client.post(
        "/invitations/accept/start", headers={**headers, **_h(handle)}, json={}
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    body = {
        "challenge_id": started.json()["challenge_id"],
        "code": mail.last_code(invite["email"]),
    }
    for token in (invite["token"], secrets.token_urlsafe(32)):
        retired = await client.post(
            "/invitations/accept", headers=headers, json={**body, "token": token}
        )
        assert retired.status_code == 410, retired.text
        assert retired.json()["detail"]["code"] == "legacy_link_retired"
    async with db.SessionLocal() as session:
        challenge = await session.get(EmailChallenge, uuid.UUID(body["challenge_id"]))
        assert challenge.consumed_at is None
    accepted = await client.post(
        "/capabilities/invite/accept", headers={**headers, **_h(handle)}, json=body
    )
    assert accepted.status_code == 200, accepted.text


async def test_proof_handle_refuses_extra_proof_and_mismatched_hint(client, mail, invite):
    headers = await _existing_user(True)
    handle = await open_handle(client, "invite", invite["token"])
    started = await client.post(
        "/invitations/accept/start", headers={**headers, **_h(handle)}, json={}
    )
    await mail.flush()
    proof_handle = await open_handle(
        client, "invite", _mail_fragment(mail, invite["email"])["token"][0]
    )
    both = await client.post(
        "/capabilities/invite/accept",
        headers={**headers, **_h(proof_handle)},
        json={
            "challenge_id": started.json()["challenge_id"],
            "code": mail.last_code(invite["email"]),
        },
    )
    assert both.status_code == 400 and both.json()["detail"]["code"] == "capability_conflict"
    hint = await client.post(
        "/capabilities/invite/accept",
        headers={**headers, **_h(proof_handle)},
        json={"challenge_id": str(uuid.uuid4())},
    )
    assert hint.status_code == 400
    # A proof handle is not an offer: starters refuse it.
    starter = await client.post(
        "/invitations/accept/start", headers={**headers, **_h(proof_handle)}, json={}
    )
    assert starter.status_code == 400
    assert starter.json()["detail"]["code"] == "capability_mismatch"


async def test_body_offer_beside_a_header_is_the_retired_transport(client, mail, invite):
    """A raw body offer next to a valid handle is never silently ignored or preferred: it is
    the retired transport (410). With neither, the modern contract's 422 stands."""
    headers = await _existing_user(True)
    handle = await open_handle(client, "invite", invite["token"])
    response = await client.post(
        "/invitations/accept/start",
        headers={**headers, **_h(handle)},
        json={"token": invite["token"]},
    )
    assert response.status_code == 410
    assert response.json()["detail"]["code"] == "legacy_link_retired"
    neither = await client.post("/invitations/accept/start", headers=headers, json={})
    assert neither.status_code == 422


async def test_new_account_join_completes_from_proof_link_alone(client, mail, invite):
    from tests.account_acceptance import valid_acceptance

    offer = invite.pop("token")
    handle = await open_handle(client, "invite", offer)
    started = await client.post(
        "/auth/register-and-accept",
        headers=_h(handle),
        json={
            "password": "recipient chooses this password",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert started.status_code == 202, started.text
    await mail.flush()
    fragment = _mail_fragment(mail, invite["email"])
    assert fragment["mode"] == ["create"]
    # A second device holds only the proof link: no raw offer, no challenge body field.
    proof_handle = await open_handle(client, "invite", fragment["token"][0])
    wrong = await client.post(
        "/auth/invitations/verify",
        headers=_h(proof_handle),
        json={"password": "recipient chooses this password!"},
    )
    assert wrong.status_code == 400
    done = await client.post(
        "/auth/invitations/verify",
        headers=_h(proof_handle),
        json={"password": "recipient chooses this password"},
    )
    assert done.status_code == 201, done.text
    assert done.json()["kind"] == "accepted" and done.json()["access_token"]
    replay = await client.post(
        "/auth/invitations/verify",
        headers=_h(proof_handle),
        json={"password": "recipient chooses this password"},
    )
    assert replay.status_code == 400


async def test_retired_compound_fragment_never_opens_and_burns_nothing(client, mail, invite):
    """The former compound envelope answers the fixed 410 whether its inner hashes
    are bound or substituted; the proof inside is untouched and still completes through its
    own handle."""
    import json as jsonlib

    headers = await _existing_user(True)
    handle = await open_handle(client, "invite", invite["token"])
    started = await client.post(
        "/invitations/accept/start", headers={**headers, **_h(handle)}, json={}
    )
    await mail.flush()
    proof = _mail_fragment(mail, invite["email"])["token"][0]
    envelope = {
        "invite_token": invite["token"],
        "challenge_id": started.json()["challenge_id"],
        "proof_token": proof,
        "mode": "existing",
    }
    for change in ({}, {"invite_token": "substituted-offer"}, {"challenge_id": str(uuid.uuid4())}):
        retired = await client.post(
            "/capabilities/open",
            json={"purpose": "invite", "token": jsonlib.dumps({**envelope, **change})},
        )
        assert retired.status_code == 410, (change, retired.text)
        assert retired.json()["detail"]["code"] == "legacy_link_retired"
    # Not the strict shape (an unknown key): an ordinary scalar token, the uniform 404.
    extra = await client.post(
        "/capabilities/open",
        json={"purpose": "invite", "token": jsonlib.dumps({**envelope, "extra": "x"})},
    )
    assert extra.status_code == 404
    accepted = await client.post(
        "/capabilities/invite/accept",
        headers={**headers, **_h(await open_handle(client, "invite", proof))},
        json={},
    )
    assert accepted.status_code == 200, accepted.text


def test_retired_body_fields_are_gone():
    from app.schemas import (
        CapabilityInvitationAcceptRequest,
        InvitationAcceptStartRequest,
        InvitationVerifyRequest,
        RegisterAndAcceptRequest,
        RegisterAndGraduateRequest,
        SigninLinkExchangeRequest,
    )

    assert "token" not in InvitationAcceptStartRequest.model_fields
    assert "token" not in RegisterAndAcceptRequest.model_fields
    assert "token" not in RegisterAndGraduateRequest.model_fields
    assert "token" not in SigninLinkExchangeRequest.model_fields
    assert {"invite_token", "proof_token"}.isdisjoint(InvitationVerifyRequest.model_fields)
    assert "proof_token" not in CapabilityInvitationAcceptRequest.model_fields


def test_capability_requests_forbid_extra_fields():
    from pydantic import ValidationError

    from app.schemas import CapabilityEmptyRequest, CapabilityInvitationAcceptRequest

    with pytest.raises(ValidationError):
        CapabilityEmptyRequest.model_validate({"token": "x"})
    with pytest.raises(ValidationError):
        CapabilityInvitationAcceptRequest.model_validate({"token": "x"})
    with pytest.raises(ValidationError):
        CapabilityInvitationAcceptRequest.model_validate({"code": "123456"})
