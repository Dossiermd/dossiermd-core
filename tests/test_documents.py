"""End-to-end tests for document storage, links, filtering, backup, and zips."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True])
async def test_keyed_upload_scans_nothing_in_the_request_and_locks_before_idempotency_insert(
    client, monkeypatch, private
):
    """With a scanner configured the upload stores the file pending and hands it to the
    background scan: no scanner call runs in the request. The family
    lock still comes before the receipt INSERT."""
    from sqlalchemy import event

    import app.db as db
    from app.api import documents as document_api
    from app.config import get_settings
    from app.deps import get_dispatcher
    from app.main import app
    from app.services.malware import get_scanner
    from app.tasks import ArqDispatcher

    calls = []

    class RecordingScanner:
        async def scan(self, data, filename="file"):
            calls.append("scan")

        async def verdict(self, data, filename="file"):
            calls.append("verdict")
            return "clean"

    class Pool:  # the production dispatcher's ARQ pool
        async def enqueue_job(self, name, *args, **kwargs):
            calls.append(name)

    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
    # Cleared by the client fixture.
    app.dependency_overrides[get_scanner] = lambda: RecordingScanner()
    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(Pool())
    token, unit_id, member_id = await _ctx(client, "keyed-upload-order@example.com")
    events = []
    original_lock = document_api.lock_source_egress_families

    async def observe_lock(*args, **kwargs):
        events.append("crypto lock requested")
        return await original_lock(*args, **kwargs)

    def observe_insert(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO IDEMPOTENCY_KEYS "):
            events.append("idempotency insert")

    monkeypatch.setattr(document_api, "lock_source_egress_families", observe_lock)
    engine = db.SessionLocal.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", observe_insert)
    try:
        response = await client.post(
            f"/families/{unit_id}/documents",
            files={"file": ("synthetic.txt", b"Haemoglobin 135 g/L", "text/plain")},
            data={"member_id": member_id, "exclude_from_processing": str(private).lower()},
            headers={**_auth(token), "Idempotency-Key": "keyed-upload-order-0001"},
        )
        assert response.status_code == 201
        assert response.json()[0]["exclude_from_processing"] == private
        assert response.json()[0]["scan_status"] == "pending"
    finally:
        event.remove(engine, "before_cursor_execute", observe_insert)
    assert calls == ["scan_file_job"]  # enqueued for the worker; no scanner call in the request
    assert events.count("idempotency insert") == 1
    assert events.index("crypto lock requested") < events.index("idempotency insert"), events


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["reparse", "upload", "collection"])
async def test_inline_parse_route_locks_before_document_write(client, monkeypatch, entry):
    from sqlalchemy import event

    import app.db as db
    from app.api import documents as document_api
    from app.services import documents

    token, unit_id, member_id = await _ctx(client, "parse-order@example.com")
    uploaded = await _upload_bytes(
        client, token, unit_id, member_id, "synthetic.txt", b"Haemoglobin 135 g/L", "text/plain"
    )
    assert uploaded.status_code == 201
    events = []
    original = documents.lock_source_egress_families

    async def observe_lock(*args, **kwargs):
        result = await original(*args, **kwargs)
        events.append("crypto lock")
        return result

    def observe_write(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith(("UPDATE DOCUMENTS ", "INSERT INTO DOCUMENTS ")):
            events.append("document write")

    monkeypatch.setattr(document_api, "lock_source_egress_families", observe_lock)
    monkeypatch.setattr(documents, "lock_source_egress_families", observe_lock)
    engine = db.SessionLocal.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", observe_write)
    try:
        if entry == "reparse":
            response = await client.post(
                f"/families/{unit_id}/documents/{uploaded.json()[0]['id']}/reparse",
                headers=_auth(token),
            )
            assert response.status_code == 200
            # Reparse queues durable work; it never parses in the request.
            assert response.json()["parse_status"] == "pending"
        elif entry == "upload":
            response = await _upload_bytes(
                client,
                token,
                unit_id,
                member_id,
                "synthetic.txt",
                b"Haemoglobin 135 g/L",
                "text/plain",
            )
            assert response.status_code == 201
            assert response.json()[0]["parse_status"] == "parsed"
        else:
            response = await client.post(
                f"/families/{unit_id}/collections",
                files={"files": ("synthetic.txt", b"Haemoglobin 135 g/L", "text/plain")},
                data={"member_id": member_id, "name": "Synthetic collection"},
                headers=_auth(token),
            )
            assert response.status_code == 201
            assert response.json()["documents"][0]["parse_status"] == "parsed"
    finally:
        event.remove(engine, "before_cursor_execute", observe_write)
    assert "document write" in events
    assert events[0] == "crypto lock", events


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["parsed", "failed", "skipped"])
async def test_parser_producer_commits_before_deferred_execution(client, monkeypatch, outcome):
    from uuid import UUID

    from sqlalchemy import event

    import app.db as db
    from app.models.document import Document, ParseStatus
    from app.services import documents
    from app.tasks import InlineDispatcher, commit_and_run_followups

    token, unit_id, member_id = await _ctx(client, "dirty-parser@example.com")
    uploaded = await _upload_bytes(
        client, token, unit_id, member_id, "synthetic.txt", b"Haemoglobin 135 g/L", "text/plain"
    )
    assert uploaded.status_code == 201
    doc_id = UUID(uploaded.json()[0]["id"])
    events = []
    original = documents.acquire_family_crypto_lock

    async def observe_lock(*args, **kwargs):
        result = await original(*args, **kwargs)
        events.append("crypto lock")
        return result

    async def fail_extraction(*args, **kwargs):
        raise ValueError("synthetic extraction failure")

    def observe_update(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("UPDATE DOCUMENTS "):
            events.append("document update")

    monkeypatch.setattr(documents, "acquire_family_crypto_lock", observe_lock)
    if outcome == "failed":
        monkeypatch.setattr(documents, "parse_document_isolated", fail_extraction)
    engine = db.SessionLocal.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", observe_update)
    try:
        async with db.SessionLocal() as session:
            await documents.acquire_family_crypto_lock(session, UUID(unit_id), blocking=True)
            doc = await session.get(Document, doc_id)
            doc.parse_status = ParseStatus.pending
            doc.extracted_count = 0
            doc.exclude_from_processing = outcome == "skipped"
            await InlineDispatcher().parse_document(session, doc)
            await commit_and_run_followups(session)
            assert doc.parse_status == ParseStatus(outcome)
    finally:
        event.remove(engine, "before_cursor_execute", observe_update)
    assert "document update" in events
    assert events[0] == "crypto lock", events


@pytest.mark.asyncio
@pytest.mark.parametrize("second_reader", [False, True])
async def test_parser_persistence_refreshes_key_rotated_during_extraction(
    client, monkeypatch, second_reader
):
    from uuid import UUID

    from sqlalchemy import select
    from sqlalchemy.orm import undefer

    import app.db as db
    from app.models.document import Document, ParseStatus
    from app.models.family_key import FamilyKey
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from app.security.rotation import purge_rotation_blobs, rotate_family_dek
    from app.services import documents, extract_llm
    from app.services.extract import LabCandidate

    token, unit_id, member_id = await _ctx(client, "parser-rotation@example.com")
    response = await _upload_bytes(
        client, token, unit_id, member_id, "synthetic.txt", b"Haemoglobin 135 g/L", "text/plain"
    )
    assert response.status_code == 201
    doc_id = UUID(response.json()[0]["id"])
    original = documents.parse_document_isolated
    rotated = False

    async def rotate_during_extraction(*args, **kwargs):
        nonlocal rotated
        parsed = await original(*args, **kwargs)
        if not rotated:
            rotated = True
            async with db.SessionLocal() as rotation_session:
                await rotate_family_dek(
                    rotation_session, UUID(unit_id), Principal.worker("synthetic rotation")
                )
                await rotation_session.commit()
                await purge_rotation_blobs(rotation_session)
        return parsed

    async def second_read(text, *, family_id):
        return [], [LabCandidate("haemoglobin", "Haemoglobin", 135, "g/L")]

    monkeypatch.setattr(documents, "parse_document_isolated", rotate_during_extraction)
    monkeypatch.setattr(extract_llm, "llm_second_read_enabled", lambda: second_reader)
    monkeypatch.setattr(extract_llm, "second_read", second_read)
    async with db.SessionLocal() as session:
        cached = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == UUID(unit_id)))
        assert cached.key_version == 1
        assert (
            await documents.parse_document(session, doc_id, Principal.worker("synthetic parser"))
            == ParseStatus.parsed
        )
        await session.commit()
    async with db.SessionLocal() as session:
        doc = await session.scalar(
            select(Document)
            .where(Document.id == doc_id)
            .options(
                undefer(Document.text_ciphertext),
                undefer(Document.extraction_metadata_ciphertext),
                undefer(Document.llm_candidates_ciphertext),
            )
        )
        async with open_family_cipher(
            session,
            UUID(unit_id),
            Principal.worker("synthetic verification"),
            reason="verify parser fields",
        ) as cipher:
            assert (
                cipher.decrypt_str(doc.text_ciphertext, context=doc.aad_context("text_ciphertext"))
                == "Haemoglobin 135 g/L"
            )
            assert cipher.decrypt_str(
                doc.extraction_metadata_ciphertext,
                context=doc.aad_context("extraction_metadata_ciphertext"),
            )
            payload = documents.load_llm_candidates(
                doc.llm_candidates_ciphertext, cipher, doc.aad_context("llm_candidates_ciphertext")
            )
            from parser_runner.algorithms import candidate_operation

            labs = candidate_operation("", payload, mode="review").labs
            assert len(labs) == (1 if second_reader else 0)
            if second_reader:
                assert labs[0].value == 135


def _make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


async def _upload_bytes(client, token, unit_id, member_id, name, data, content_type):
    return await client.post(
        f"/families/{unit_id}/documents",
        files={"file": (name, data, content_type)},
        data={"member_id": member_id, "document_type": "other"},
        headers=_auth(token),
    )


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _ctx(client, email: str):
    token = (await _register(client, email))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


@pytest.mark.asyncio
async def test_ket_uploads_as_text_previewable(client):
    """A Kettering (.ket) report uploaded with a generic/absent MIME (as browsers send for
    unknown extensions) is stored + served as text/plain, so the in-app text preview works.
    Regression guard: niche text formats must not lose their preview by being left octet-stream."""
    token, unit_id, self_id = await _ctx(client, "kettering@example.com")
    up = await _upload_bytes(
        client,
        token,
        unit_id,
        self_id,
        "2026-02-05 15-45-24-609.ket",
        b"CONSULTATION\nBP 120/80\n",
        "application/octet-stream",
    )
    assert up.status_code == 201, up.text
    doc = up.json()[0]
    assert doc["content_type"] == "text/plain"
    content = await client.get(
        f"/families/{unit_id}/documents/{doc['id']}/content", headers=_auth(token)
    )
    assert content.status_code == 200
    assert content.headers["content-type"].startswith("text/plain")
    assert content.content == b"CONSULTATION\nBP 120/80\n"


async def _upload(
    client,
    token,
    unit_id,
    self_id,
    *,
    name="report.pdf",
    dtype="sleep_study",
    date="2023-05-01",
    data=b"%PDF-1.4 fake sleep study",
    exclude=False,
):
    return await client.post(
        f"/families/{unit_id}/documents",
        files={"file": (name, data, "application/pdf")},
        data={
            "member_id": self_id,
            "document_type": dtype,
            "document_date": date,
            "exclude_from_processing": str(exclude).lower(),
        },
        headers=_auth(token),
    )


@pytest.mark.asyncio
async def test_upload_and_download_roundtrip(client):
    token, unit_id, self_id = await _ctx(client, "ada@example.com")
    payload = b"%PDF-1.4 confidential sleep study results"
    up = await _upload(client, token, unit_id, self_id, data=payload)
    assert up.status_code == 201, up.text
    assert len(up.json()) == 1  # a single file → one document
    doc = up.json()[0]
    assert doc["filename"] == "report.pdf"
    assert doc["document_type"] == "sleep_study"
    assert doc["size_bytes"] == len(payload)

    # Download returns the exact original bytes (decrypted with the family key).
    content = await client.get(
        f"/families/{unit_id}/documents/{doc['id']}/content", headers=_auth(token)
    )
    assert content.status_code == 200
    assert content.content == payload
    assert content.headers["content-type"].startswith("application/pdf")


@pytest.mark.asyncio
async def test_list_filters_by_member_type_and_year(client):
    token, unit_id, self_id = await _ctx(client, "bea@example.com")
    await _upload(client, token, unit_id, self_id, name="a.pdf", dtype="letter", date="2021-03-01")
    await _upload(
        client, token, unit_id, self_id, name="b.pdf", dtype="lab_report", date="2023-09-01"
    )

    all_docs = (await client.get(f"/families/{unit_id}/documents", headers=_auth(token))).json()
    assert len(all_docs) == 2
    # Newest first by default.
    assert all_docs[0]["document_date"] == "2023-09-01"

    by_type = (
        await client.get(
            f"/families/{unit_id}/documents?document_type=letter", headers=_auth(token)
        )
    ).json()
    assert [d["filename"] for d in by_type] == ["a.pdf"]

    by_year = (
        await client.get(f"/families/{unit_id}/documents?year=2023", headers=_auth(token))
    ).json()
    assert [d["filename"] for d in by_year] == ["b.pdf"]


@pytest.mark.asyncio
async def test_year_filter_keeps_undated_documents(client):
    """Regression: a document uploaded with no date used to vanish under the Documents page's
    default year filter (both after upload and on refresh). Undated docs are 'unfiled' and
    must stay visible under any year filter; only docs dated in *another* year are excluded."""
    token, unit_id, self_id = await _ctx(client, "undated@example.com")
    await _upload(client, token, unit_id, self_id, name="dated.pdf", date="2023-04-01")
    await _upload(client, token, unit_id, self_id, name="old.pdf", date="2010-01-01")
    # Upload with NO document_date (the field is optional at upload, like the web dialog).
    up = await client.post(
        f"/families/{unit_id}/documents",
        files={"file": ("undated.pdf", b"%PDF-1.4 x", "application/pdf")},
        data={"member_id": self_id, "document_type": "letter"},
        headers=_auth(token),
    )
    assert up.status_code == 201, up.text
    assert up.json()[0]["document_date"] is None

    listed = (
        await client.get(f"/families/{unit_id}/documents?year=2023", headers=_auth(token))
    ).json()
    names = {d["filename"] for d in listed}
    assert "undated.pdf" in names  # undated is always shown …
    assert "dated.pdf" in names  # … alongside the selected year …
    assert "old.pdf" not in names  # … but a doc in another year is still filtered out


@pytest.mark.asyncio
async def test_link_document_to_condition(client):
    token, unit_id, self_id = await _ctx(client, "cleo@example.com")
    record = await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "condition", "title": "Sleep apnoea"},
        headers=_auth(token),
    )
    record_id = record.json()["id"]
    doc = (await _upload(client, token, unit_id, self_id)).json()[0]

    linked = await client.post(
        f"/families/{unit_id}/documents/{doc['id']}/links",
        json={"record_id": record_id},
        headers=_auth(token),
    )
    assert linked.status_code == 201
    assert record_id in linked.json()["linked_record_ids"]

    # The web from the condition's side.
    for_record = (
        await client.get(f"/families/{unit_id}/records/{record_id}/documents", headers=_auth(token))
    ).json()
    assert [d["id"] for d in for_record] == [doc["id"]]

    # And filtering documents by the linked record.
    by_record = (
        await client.get(
            f"/families/{unit_id}/documents?record_id={record_id}", headers=_auth(token)
        )
    ).json()
    assert [d["id"] for d in by_record] == [doc["id"]]

    # Unlink.
    unlink = await client.delete(
        f"/families/{unit_id}/documents/{doc['id']}/links/{record_id}", headers=_auth(token)
    )
    assert unlink.status_code == 204


@pytest.mark.asyncio
async def test_cannot_link_document_to_another_persons_condition(client):
    token, unit_id, self_id = await _ctx(client, "wrongperson@example.com")
    # A second person with their own condition.
    mum = (
        await client.post(
            f"/families/{unit_id}/members", json={"display_name": "Mum"}, headers=_auth(token)
        )
    ).json()
    mum_condition = (
        await client.post(
            f"/families/{unit_id}/records",
            json={"member_id": mum["id"], "record_type": "condition", "title": "Hypertension"},
            headers=_auth(token),
        )
    ).json()
    # A document that belongs to *me*.
    doc = (await _upload(client, token, unit_id, self_id)).json()[0]

    # Linking my document to Mum's condition is rejected.
    bad = await client.post(
        f"/families/{unit_id}/documents/{doc['id']}/links",
        json={"record_id": mum_condition["id"]},
        headers=_auth(token),
    )
    assert bad.status_code == 400, bad.text


@pytest.mark.asyncio
async def test_records_list_endpoint_returns_decrypted_titles(client):
    token, unit_id, self_id = await _ctx(client, "dan@example.com")
    await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "condition", "title": "Asthma"},
        headers=_auth(token),
    )
    records = (await client.get(f"/families/{unit_id}/records", headers=_auth(token))).json()
    assert any(r["title"] == "Asthma" for r in records)


@pytest.mark.asyncio
async def test_private_document_is_not_parsed(client):
    token, unit_id, self_id = await _ctx(client, "evan@example.com")
    up = await _upload(client, token, unit_id, self_id, exclude=True)
    assert up.status_code == 201
    # Excluded documents are never handed to the parser.
    assert up.json()[0]["parse_status"] == "pending"


@pytest.mark.asyncio
async def test_oversize_upload_rejected(client, monkeypatch):
    from app.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("DM_MAX_UPLOAD_MB", "0")
    try:
        token, unit_id, self_id = await _ctx(client, "fae@example.com")
        resp = await _upload(client, token, unit_id, self_id, data=b"x" * 1024)
        assert resp.status_code == 413
    finally:
        monkeypatch.delenv("DM_MAX_UPLOAD_MB", raising=False)
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_backup_includes_documents(client):
    token, unit_id, self_id = await _ctx(client, "gus@example.com")
    await _upload(client, token, unit_id, self_id)
    resp = await client.get(
        f"/families/{unit_id}/backup", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        manifest = json.loads(z.read("manifest.json"))
        docs = manifest["tables"]["documents"]
        assert len(docs) == 1
        # The raw ciphertext travels as its own zip member, not inline base64.
        path = docs[0]["content_path"]
        assert path == f"documents/{docs[0]['id']}.bin"
        assert z.read(path)  # ciphertext travels in the archive


@pytest.mark.asyncio
async def test_delete_document(client):
    token, unit_id, self_id = await _ctx(client, "hana@example.com")
    doc = (await _upload(client, token, unit_id, self_id)).json()[0]
    resp = await client.delete(f"/families/{unit_id}/documents/{doc['id']}", headers=_auth(token))
    assert resp.status_code == 204
    after = (await client.get(f"/families/{unit_id}/documents", headers=_auth(token))).json()
    assert after == []


@pytest.mark.asyncio
async def test_zip_is_unpacked_into_documents(client):
    token, unit_id, self_id = await _ctx(client, "zoe@example.com")
    archive = _make_zip({"letter.txt": b"a clinic letter", "scan.pdf": b"%PDF-1.4 scan"})
    up = await _upload_bytes(
        client, token, unit_id, self_id, "bundle.zip", archive, "application/zip"
    )
    assert up.status_code == 201, up.text
    docs = up.json()
    assert {d["filename"] for d in docs} == {"letter.txt", "scan.pdf"}

    listed = (await client.get(f"/families/{unit_id}/documents", headers=_auth(token))).json()
    assert len(listed) == 2
    # A PDF unpacked from a zip carries no MIME on its entry — it must still be labelled
    # application/pdf, else the in-app iframe preview + inline share viewers render it blank
    # (regression: it was stored as octet-stream).
    by_name = {d["filename"]: d for d in listed}
    assert by_name["scan.pdf"]["content_type"] == "application/pdf"
    pdf_content = await client.get(
        f"/families/{unit_id}/documents/{by_name['scan.pdf']['id']}/content", headers=_auth(token)
    )
    assert pdf_content.headers["content-type"].startswith("application/pdf")
    # The unpacked files are independently downloadable with their real content.
    for d in listed:
        content = await client.get(
            f"/families/{unit_id}/documents/{d['id']}/content", headers=_auth(token)
        )
        assert content.status_code == 200
        assert content.content in (b"a clinic letter", b"%PDF-1.4 scan")


def test_safe_header_filename_strips_quotes_and_control_chars():
    from app.services.documents import safe_header_filename

    # A quote would break the quoted Content-Disposition filename param; CR/LF must never
    # survive into a header value; backslash is a quoted-string escape.
    assert safe_header_filename('x";evil="y.pdf') == "x;evil=y.pdf"
    assert safe_header_filename("a\r\nb.pdf") == "ab.pdf"
    assert safe_header_filename("a\\b.pdf") == "ab.pdf"
    assert safe_header_filename("normal.pdf") == "normal.pdf"
    assert safe_header_filename("") == "file"
    assert safe_header_filename(None) == "file"


@pytest.mark.asyncio
async def test_download_sanitizes_disposition_filename(client):
    # A filename with a double-quote must not corrupt the Content-Disposition header.
    token, unit_id, self_id = await _ctx(client, "quinn@example.com")
    up = await _upload_bytes(client, token, unit_id, self_id, 'evil".txt', b"hi", "text/plain")
    assert up.status_code == 201, up.text
    doc_id = up.json()[0]["id"]
    content = await client.get(
        f"/families/{unit_id}/documents/{doc_id}/content", headers=_auth(token)
    )
    assert content.status_code == 200
    disposition = content.headers["content-disposition"]
    assert f'filename="{doc_id}.' in disposition and "filename*=UTF-8''" in disposition
    assert "evil" not in disposition and disposition.count('"') == 2


@pytest.mark.asyncio
async def test_zip_downgrades_active_content_types(client):
    # An html/svg inside an uploaded zip must be stored as octet-stream, not its active MIME,
    # so it can never be served as executable content (stored-XSS defence, parity with the
    # loose-upload path).
    token, unit_id, self_id = await _ctx(client, "quill@example.com")
    archive = _make_zip({"page.html": b"<script>1</script>", "vec.svg": b"<svg/>"})
    up = await _upload_bytes(client, token, unit_id, self_id, "b.zip", archive, "application/zip")
    assert up.status_code == 201, up.text
    by_name = {d["filename"]: d for d in up.json()}
    assert by_name["page.html"]["content_type"] == "application/octet-stream"
    assert by_name["vec.svg"]["content_type"] == "application/octet-stream"


@pytest.mark.asyncio
async def test_zip_skips_junk_and_directories(client):
    token, unit_id, self_id = await _ctx(client, "yan@example.com")
    archive = _make_zip(
        {
            "reports/": b"",
            "__MACOSX/x": b"junk",
            "._resourcefork": b"junk",
            "reports/real.txt": b"keep me",
        }
    )
    up = await _upload_bytes(client, token, unit_id, self_id, "b.zip", archive, "application/zip")
    assert up.status_code == 201, up.text
    docs = up.json()
    assert [d["filename"] for d in docs] == ["real.txt"]  # basename, junk skipped


@pytest.mark.asyncio
async def test_office_doc_is_not_unpacked(client):
    # .docx is a zip container, but the user didn't upload a .zip — store as one file.
    token, unit_id, self_id = await _ctx(client, "xia@example.com")
    docx_bytes = _make_zip({"word/document.xml": b"<xml/>"})
    up = await _upload_bytes(
        client,
        token,
        unit_id,
        self_id,
        "letter.docx",
        docx_bytes,
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert up.status_code == 201, up.text
    docs = up.json()
    assert [d["filename"] for d in docs] == ["letter.docx"]  # not exploded into parts


@pytest.mark.asyncio
async def test_zip_too_many_files_rejected(client, monkeypatch):
    from app.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("DM_MAX_ZIP_FILES", "1")
    try:
        token, unit_id, self_id = await _ctx(client, "wes@example.com")
        archive = _make_zip({"a.txt": b"1", "b.txt": b"2"})
        up = await _upload_bytes(
            client, token, unit_id, self_id, "b.zip", archive, "application/zip"
        )
        assert up.status_code == 413
        assert up.json()["detail"]["code"] == "input_limit_exceeded"
    finally:
        monkeypatch.delenv("DM_MAX_ZIP_FILES", raising=False)
        get_settings.cache_clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["extract", "lab-extract"])
async def test_opening_the_extracted_data_review_audits_a_document_read(client, operation):
    """The review decrypts the stored extraction, so it writes its `document_read` entry
    (foreground preparation moved it to stored text and dropped the entry; the owner required it back)."""
    from sqlalchemy import select

    import app.db as db
    from app.models.audit import AuditAction, AuditLog

    token, unit_id, self_id = await _ctx(client, f"review-audit-{operation}@example.com")
    body = b"Visit notes\nBlood pressure 128/82 mmHg\nWeight 80 kg\n"
    up = await _upload_bytes(client, token, unit_id, self_id, "notes.txt", body, "text/plain")
    assert up.status_code == 201, up.text
    doc_id = up.json()[0]["id"]

    async def reads() -> list[AuditLog]:
        async with db.SessionLocal() as session:
            return list(
                await session.scalars(
                    select(AuditLog).where(
                        AuditLog.action == AuditAction.document_read,
                        AuditLog.resource == doc_id,
                    )
                )
            )

    before = len(await reads())
    opened = await client.post(
        f"/families/{unit_id}/documents/{doc_id}/{operation}", headers=_auth(token)
    )
    assert opened.status_code == 200, opened.text
    written = await reads()
    assert len(written) == before + 1
    assert str(written[-1].family_id) == unit_id


@pytest.mark.asyncio
async def test_parser_extracts_candidate_readings(client):
    token, unit_id, self_id = await _ctx(client, "parse@example.com")
    # A text document with recognisable vitals (parsed inline via InlineDispatcher).
    body = b"Visit notes\nBlood pressure 128/82 mmHg\nWeight 80 kg\nPulse 66 bpm\n"
    up = await _upload_bytes(client, token, unit_id, self_id, "notes.txt", body, "text/plain")
    assert up.status_code == 201, up.text
    doc = up.json()[0]
    assert doc["parse_status"] == "parsed"
    assert doc["extracted_count"] >= 2  # BP + weight (+ pulse)

    # The on-demand extract endpoint surfaces the candidates for review.
    ex = (
        await client.post(
            f"/families/{unit_id}/documents/{doc['id']}/extract",
            headers=_auth(token),
        )
    ).json()
    kinds = {c["metric_type"] for c in ex["candidates"]}
    assert "blood_pressure" in kinds
    # Each candidate carries the surrounding line as context for supervised review.
    bp = next(c for c in ex["candidates"] if c["metric_type"] == "blood_pressure")
    assert "Blood pressure" in bp["context"]

    # The extracted text is now searchable — a word in the body (not the filename)
    # surfaces the document via global search.
    res = (
        await client.get(f"/families/{unit_id}/search", params={"q": "Visit"}, headers=_auth(token))
    ).json()
    doc_hits = [h for h in res["hits"] if h["kind"] == "document" and h["id"] == doc["id"]]
    assert doc_hits, res

    # Re-parse queues ONE durable extraction job; the worker drain parses it.
    import app.db as db
    from app.services.ai_queue import process_next_ai_job

    rep = await client.post(
        f"/families/{unit_id}/documents/{doc['id']}/reparse", headers=_auth(token)
    )
    assert rep.status_code == 200, rep.text
    assert rep.json()["parse_status"] == "pending"
    assert await process_next_ai_job(db.SessionLocal) is True
    drained = await client.get(f"/families/{unit_id}/documents/{doc['id']}", headers=_auth(token))
    assert drained.json()["parse_status"] == "parsed"


@pytest.mark.asyncio
@pytest.mark.parametrize("scan", [False, True])
async def test_blood_report_counts_labs_and_offers_review_without_saving(client, monkeypatch, scan):
    from pathlib import Path

    from app.config import get_settings
    from app.main import app
    from app.services.malware import NoopScanner, get_scanner

    scanned = []

    class CleanScanner(NoopScanner):
        async def verdict(self, data, filename="file"):
            scanned.append(data)
            return "clean"

    if scan:
        monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
        app.dependency_overrides[get_scanner] = lambda: CleanScanner()

    token, unit_id, self_id = await _ctx(client, "lab-review@example.com")
    body = (Path(__file__).parent / "fixtures/lab_report.txt").read_bytes()
    up = await _upload_bytes(client, token, unit_id, self_id, "blood-tests.txt", body, "text/plain")
    assert up.status_code == 201, up.text
    doc = up.json()[0]
    assert doc["parse_status"] == "parsed"
    assert doc["extracted_count"] == 6
    assert doc["scan_status"] == ("clean" if scan else "not_scanned")
    assert scanned == ([body] if scan else [])

    async def no_reocr(*args, **kwargs):
        raise AssertionError("Review must reuse stored text")

    monkeypatch.setattr("app.services.documents.extract_text_isolated", no_reocr)
    readings = await client.post(
        f"/families/{unit_id}/documents/{doc['id']}/extract", headers=_auth(token)
    )
    assert readings.status_code == 200
    assert readings.json()["candidates"] == []  # blood analytes aren't vital signs
    labs = await client.post(
        f"/families/{unit_id}/documents/{doc['id']}/lab-extract", headers=_auth(token)
    )
    assert labs.status_code == 200, labs.text
    result = labs.json()
    assert len(result["candidates"]) == 6
    assert result["collected_on"] == "2025-06-05"
    hba1c = next(c for c in result["candidates"] if c["analyte"] == "hba1c")
    assert hba1c["unit"] == "mmol/mol"
    assert "HbA1c" in hba1c["context"]
    panels_url = f"/families/{unit_id}/lab-panels"
    assert (await client.get(panels_url, headers=_auth(token))).json() == []

    saved = await client.post(
        panels_url,
        headers=_auth(token),
        json={
            "member_id": self_id,
            "document_id": doc["id"],
            "panel_type": result["panel_type_guess"],
            "panel_name": "Blood tests",
            "collected_on": result["collected_on"],
            "results": [{k: hba1c[k] for k in ("analyte", "value", "unit", "ref_low", "ref_high")}],
        },
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["document_id"] == doc["id"]
    reviewed = await client.get(f"/families/{unit_id}/documents/{doc['id']}", headers=_auth(token))
    assert reviewed.json()["extraction_reviewed_at"] is None


@pytest.mark.asyncio
async def test_cdax_document_parses_to_narrative(client):
    """An NHS CDA / .cdax XML document is labelled, parsed XXE-safely to its narrative,
    and that narrative is searchable + viewable (preview)."""
    token, unit_id, self_id = await _ctx(client, "cdax@example.com")
    cda = (
        b'<?xml version="1.0"?>\n'
        b'<ClinicalDocument xmlns="urn:hl7-org:v3"><title>NHS 111 Report</title>'
        b"<component><structuredBody><component><section>"
        b"<title>Disposition</title><text>Ambulance dispatched to patient.</text>"
        b"</section></component></structuredBody></component></ClinicalDocument>"
    )
    up = await _upload_bytes(
        client, token, unit_id, self_id, "report.cdax", cda, "application/octet-stream"
    )
    assert up.status_code == 201, up.text
    doc = up.json()[0]
    assert doc["content_type"] == "application/x-cdax"  # labelled, not octet-stream
    assert doc["parse_status"] == "parsed"

    res = (
        await client.get(
            f"/families/{unit_id}/search", params={"q": "Ambulance"}, headers=_auth(token)
        )
    ).json()
    assert any(h["kind"] == "document" and h["id"] == doc["id"] for h in res["hits"]), res


@pytest.mark.asyncio
async def test_reparse_rejects_excluded_document(client):
    token, unit_id, self_id = await _ctx(client, "reparse@example.com")
    up = await client.post(
        f"/families/{unit_id}/documents",
        files={"file": ("private.txt", b"secret", "text/plain")},
        data={"member_id": self_id, "document_type": "other", "exclude_from_processing": "true"},
        headers=_auth(token),
    )
    doc = up.json()[0]
    rep = await client.post(
        f"/families/{unit_id}/documents/{doc['id']}/reparse", headers=_auth(token)
    )
    assert rep.status_code == 409, rep.text


@pytest.mark.asyncio
async def test_extract_respects_date_format_preference(client):
    """The date-format preference disambiguates dates like 05/06/2025 in the document."""
    token, unit_id, self_id = await _ctx(client, "datefmt@example.com")
    body = b"Glucose 5.4 mmol/L on 05/06/2025\n"
    up = await _upload_bytes(client, token, unit_id, self_id, "cgm.txt", body, "text/plain")
    doc = up.json()[0]

    dmy = (
        await client.post(
            f"/families/{unit_id}/documents/{doc['id']}/extract?date_format=dmy",
            headers=_auth(token),
        )
    ).json()
    mdy = (
        await client.post(
            f"/families/{unit_id}/documents/{doc['id']}/extract?date_format=mdy",
            headers=_auth(token),
        )
    ).json()
    assert dmy["candidates"][0]["measured_at"].startswith("2025-06-05")  # day-first → 5 June
    assert mdy["candidates"][0]["measured_at"].startswith("2025-05-06")  # month-first → 6 May


@pytest.mark.asyncio
async def test_document_patch_rejects_required_null_without_writing(client):
    import uuid

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select

    from app import db
    from app.main import app
    from app.models.document import Document

    token, unit_id, self_id = await _ctx(client, "doc-null@example.com")
    uploaded = await _upload_bytes(
        client, token, unit_id, self_id, "synthetic.txt", b"Synthetic document", "text/plain"
    )
    assert uploaded.status_code == 201, uploaded.text
    document = uploaded.json()[0]
    url = f"/families/{unit_id}/documents/{document['id']}"
    query = select(Document.__table__).where(Document.id == uuid.UUID(document["id"]))
    async with db.SessionLocal() as session:
        before = (await session.execute(query)).mappings().one()
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as requests:
        response = await requests.patch(
            url,
            json={"document_type": None, "document_date": "2026-01-01", "tags": ["unsaved"]},
            headers=_auth(token),
        )
    assert response.status_code == 422, response.text
    assert any(
        error["loc"] == ["body", "document_type"]
        and "This field cannot be null. Omit it to leave it unchanged." in error["msg"]
        for error in response.json()["detail"]
    )
    async with db.SessionLocal() as session:
        assert (await session.execute(query)).mappings().one() == before
    assert (await client.get(url, headers=_auth(token))).json() == document


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["document_date", "tags", "extraction_reviewed"])
async def test_document_patch_preserves_nullable_field_behavior(client, field):
    token, unit_id, self_id = await _ctx(client, "doc-nullable@example.com")
    uploaded = await _upload_bytes(
        client, token, unit_id, self_id, "synthetic.txt", b"Synthetic document", "text/plain"
    )
    assert uploaded.status_code == 201, uploaded.text
    url = f"/families/{unit_id}/documents/{uploaded.json()[0]['id']}"
    response = await client.patch(
        url,
        json={
            "document_date": "2026-01-01",
            "tags": ["clinic"],
            "extraction_reviewed": True,
            "review_version": uploaded.json()[0]["extraction_review_version"],
        },
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    before = (await client.get(url, headers=_auth(token))).json()
    response = await client.patch(url, json={field: None}, headers=_auth(token))
    assert response.status_code == 200, response.text
    expected = {**before, "document_date": None} if field == "document_date" else before
    assert response.json() == expected
    assert (await client.get(url, headers=_auth(token))).json() == expected


@pytest.mark.asyncio
async def test_document_patch_omitted_fields_stay_unchanged(client):
    token, unit_id, self_id = await _ctx(client, "doc-omitted@example.com")
    uploaded = await _upload_bytes(
        client, token, unit_id, self_id, "synthetic.txt", b"Synthetic document", "text/plain"
    )
    assert uploaded.status_code == 201, uploaded.text
    document = uploaded.json()[0]
    response = await client.patch(
        f"/families/{unit_id}/documents/{document['id']}", json={}, headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    assert response.json() == document


@pytest.mark.asyncio
async def test_document_patch_date_and_uploaded_sort(client):
    """PATCH edits a document's own date; sort_by=uploaded orders by upload time (with the
    document-date sort putting undated docs last)."""
    token, unit_id, self_id = await _ctx(client, "docsort@example.com")
    # Two docs: 'a' uploaded first with a LATER document_date; 'b' uploaded second, undated.
    await _upload(client, token, unit_id, self_id, name="a.pdf", date="2025-01-01")
    b = (await _upload(client, token, unit_id, self_id, name="b.pdf", date="2020-01-01")).json()[0]

    # PATCH b's document date.
    r = await client.patch(
        f"/families/{unit_id}/documents/{b['id']}",
        json={"document_date": "2024-06-15"},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["document_date"] == "2024-06-15"

    # sort_by=document_date, newest → a (2025) before b (2024).
    by_doc = (
        await client.get(
            f"/families/{unit_id}/documents",
            params={"sort": "newest", "sort_by": "document_date"},
            headers=_auth(token),
        )
    ).json()
    assert [d["filename"] for d in by_doc][:2] == ["a.pdf", "b.pdf"]

    # sort_by=uploaded orders by upload time (not document_date) — the endpoint accepts it and
    # returns both docs. (Exact tie-break needs sub-second created_at, i.e. Postgres, not SQLite.)
    by_up = (
        await client.get(
            f"/families/{unit_id}/documents",
            params={"sort": "newest", "sort_by": "uploaded"},
            headers=_auth(token),
        )
    ).json()
    assert {d["filename"] for d in by_up} == {"a.pdf", "b.pdf"}

    # A JSON null clears the document date.
    r = await client.patch(
        f"/families/{unit_id}/documents/{b['id']}",
        json={"document_date": None},
        headers=_auth(token),
    )
    assert r.json()["document_date"] is None


@pytest.mark.asyncio
async def test_extract_merges_stored_second_reader_candidates(client):
    """The review endpoint must merge the LLM second reader's STORED candidates with a fresh
    regex pass, stamping provenance — and must never lose a regex candidate doing it.

    Covers the whole storage path (encrypt under the family DEK -> decrypt -> decode -> merge),
    which the pure merge unit tests in tests/test_extract_llm.py deliberately don't touch.
    """
    import dataclasses
    import json
    import uuid

    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.document import Document
    from app.security.boundary import open_family_cipher
    from app.services.extract import Candidate
    from app.tasks import DOCUMENT_PARSER_PRINCIPAL

    token, unit_id, self_id = await _ctx(client, "secondreader@example.com")
    body = b"Glucose 5.4 mmol/L\n"
    up = await _upload_bytes(client, token, unit_id, self_id, "labs.txt", body, "text/plain")
    doc_id = up.json()[0]["id"]

    # Stand in for the async parse job's second-reader pass: one AGREEING reading and one the
    # regexes cannot see (no unit, phrased in prose).
    async with SessionLocal() as session:
        document = (
            await session.execute(select(Document).where(Document.id == uuid.UUID(doc_id)))
        ).scalar_one()
        payload = json.dumps(
            {
                "measurements": [
                    dataclasses.asdict(
                        Candidate(
                            metric_type="blood_glucose",
                            value=5.4,
                            value2=None,
                            unit="mmol/L",
                            label="5.4",
                            context="Glucose 5.4 mmol/L",
                            source="llm",
                            confidence=0.5,
                        )
                    ),
                    dataclasses.asdict(
                        Candidate(
                            metric_type="weight",
                            value=82.0,
                            value2=None,
                            unit="kg",
                            label="82",
                            context="weighed eighty-two kilos",
                            source="llm",
                            confidence=0.5,
                        )
                    ),
                ],
                "labs": [],
            }
        )
        async with open_family_cipher(
            session, document.family_id, DOCUMENT_PARSER_PRINCIPAL, reason="test"
        ) as cipher:
            document.llm_candidates_ciphertext = cipher.encrypt_str(
                payload, context=document.aad_context("llm_candidates_ciphertext")
            )
        await session.commit()

    res = await client.post(f"/families/{unit_id}/documents/{doc_id}/extract", headers=_auth(token))
    assert res.status_code == 200, res.text
    by_metric = {c["metric_type"]: c for c in res.json()["candidates"]}

    # Agreed on by both readers: ONE row, marked as such — not duplicated.
    assert by_metric["blood_glucose"]["source"] == "both"
    assert by_metric["blood_glucose"]["confidence"] == 1.0
    # Seen only by the second reader: surfaced, but low confidence so the UI leaves it excluded.
    assert by_metric["weight"]["source"] == "llm"
    assert by_metric["weight"]["confidence"] < 1.0


@pytest.mark.asyncio
async def test_extract_ignores_unreadable_second_reader_blob(client):
    """A stored blob from an older/incompatible shape must degrade to the regex result, not
    500 the review — the second reader is an upgrade, never a dependency."""
    import uuid

    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.document import Document

    token, unit_id, self_id = await _ctx(client, "badblob@example.com")
    up = await _upload_bytes(
        client, token, unit_id, self_id, "labs.txt", b"Glucose 5.4 mmol/L\n", "text/plain"
    )
    doc_id = up.json()[0]["id"]

    async with SessionLocal() as session:
        document = (
            await session.execute(select(Document).where(Document.id == uuid.UUID(doc_id)))
        ).scalar_one()
        document.llm_candidates_ciphertext = b"not-even-ciphertext"
        await session.commit()

    res = await client.post(f"/families/{unit_id}/documents/{doc_id}/extract", headers=_auth(token))
    assert res.status_code == 200, res.text
    metrics = [c["metric_type"] for c in res.json()["candidates"]]
    assert "blood_glucose" in metrics, "the regex pass must still be returned"


@pytest.mark.asyncio
async def test_lab_extract_withholds_llm_only_candidates(client):
    """The lab dialog seeds a panel with no per-row include control, so an LLM-only candidate
    would arrive pre-filled and be SAVED by default — an unconfirmed AI reading written without
    anyone opting in. The measurement reviewer can exclude per row; this path cannot, so the
    server withholds them."""
    import dataclasses
    import json
    import uuid

    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.document import Document
    from app.security.boundary import open_family_cipher
    from app.services.extract import LabCandidate
    from app.tasks import DOCUMENT_PARSER_PRINCIPAL

    token, unit_id, self_id = await _ctx(client, "labllm@example.com")
    body = b"Haemoglobin 14.2 g/dL (13.0 - 17.0)\n"
    up = await _upload_bytes(client, token, unit_id, self_id, "labs.txt", body, "text/plain")
    doc_id = up.json()[0]["id"]

    async with SessionLocal() as session:
        document = (
            await session.execute(select(Document).where(Document.id == uuid.UUID(doc_id)))
        ).scalar_one()
        payload = json.dumps(
            {
                "measurements": [],
                "labs": [
                    dataclasses.asdict(
                        LabCandidate(
                            analyte="vitamin_d",
                            analyte_label="Vitamin D",
                            value=72.0,
                            unit="nmol/L",
                            source="llm",
                            confidence=0.5,
                        )
                    )
                ],
            }
        )
        async with open_family_cipher(
            session, document.family_id, DOCUMENT_PARSER_PRINCIPAL, reason="test"
        ) as cipher:
            document.llm_candidates_ciphertext = cipher.encrypt_str(
                payload, context=document.aad_context("llm_candidates_ciphertext")
            )
        await session.commit()

    res = await client.post(
        f"/families/{unit_id}/documents/{doc_id}/lab-extract", headers=_auth(token)
    )
    assert res.status_code == 200, res.text
    analytes = [c["analyte"] for c in res.json()["candidates"]]
    assert "hemoglobin" in analytes, "the regex pass must still be returned"
    assert "vitamin_d" not in analytes, "an LLM-only lab row must not be seeded for saving"


@pytest.mark.asyncio
async def test_lab_extract_returns_the_reports_flag_and_one_sided_range(client):
    token, unit_id, self_id = await _ctx(client, "labflags@example.com")
    body = b"ALT 52 U/L < 41 H\nSodium 142 mmol/L 135 145\n"
    up = await _upload_bytes(client, token, unit_id, self_id, "labs.txt", body, "text/plain")
    res = await client.post(
        f"/families/{unit_id}/documents/{up.json()[0]['id']}/lab-extract", headers=_auth(token)
    )
    assert res.status_code == 200, res.text
    keys = ("analyte", "value", "ref_low", "ref_high", "report_flag", "range_unread")
    assert [tuple(c[k] for k in keys) for c in res.json()["candidates"]] == [
        ("alt", 52, None, 41, "high", False),
        ("sodium", 142, None, None, None, True),
    ]


@pytest.mark.asyncio
async def test_extraction_review_marker(client):
    """Regression: a document stayed in Home's "Waiting on you" after its readings were
    confirmed — nothing recorded that the review happened. PATCH extraction_reviewed stamps
    it, other edits leave it alone, false clears it, and a re-parse (which can find new
    readings) makes the document wait again."""
    token, unit_id, self_id = await _ctx(client, "reviewed@example.com")
    body = b"Blood pressure 128/82 mmHg\nWeight 80 kg\n"
    up = await _upload_bytes(client, token, unit_id, self_id, "notes.txt", body, "text/plain")
    doc = up.json()[0]
    assert doc["extraction_reviewed_at"] is None
    url = f"/families/{unit_id}/documents/{doc['id']}"

    r = await client.patch(
        url,
        json={"extraction_reviewed": True, "review_version": doc["extraction_review_version"]},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["extraction_reviewed_at"] is not None

    r = await client.patch(url, json={"tags": ["clinic"]}, headers=_auth(token))
    assert r.json()["extraction_reviewed_at"] is not None
    listed = (await client.get(f"/families/{unit_id}/documents", headers=_auth(token))).json()
    assert next(d for d in listed if d["id"] == doc["id"])["extraction_reviewed_at"] is not None

    r = await client.patch(url, json={"extraction_reviewed": False}, headers=_auth(token))
    assert r.json()["extraction_reviewed_at"] is None

    await client.patch(
        url,
        json={"extraction_reviewed": True, "review_version": doc["extraction_review_version"]},
        headers=_auth(token),
    )
    rep = await client.post(f"{url}/reparse", headers=_auth(token))
    assert rep.status_code == 200, rep.text
    assert rep.json()["extraction_reviewed_at"] is None


@pytest.mark.asyncio
async def test_lab_panel_from_document_keeps_review_open(client):
    """Saving a lab panel acknowledges only those saved results, not the whole document."""
    token, unit_id, self_id = await _ctx(client, "labreviewed@example.com")
    body = b"LDL 4.0 mmol/L\nBlood pressure 128/82 mmHg\n"
    up = await _upload_bytes(client, token, unit_id, self_id, "labs.txt", body, "text/plain")
    doc = up.json()[0]
    assert doc["extraction_reviewed_at"] is None

    r = await client.post(
        f"/families/{unit_id}/lab-panels",
        json={
            "member_id": self_id,
            "panel_type": "lipid",
            "panel_name": "Lipid panel",
            "collected_on": "2026-01-05",
            "document_id": doc["id"],
            "results": [{"analyte": "ldl", "value": 4.0, "unit": "mmol/L", "ref_high": 3.0}],
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    listed = (await client.get(f"/families/{unit_id}/documents", headers=_auth(token))).json()
    assert next(d for d in listed if d["id"] == doc["id"])["extraction_reviewed_at"] is None


@pytest.mark.asyncio
async def test_a_replayed_lab_panel_does_not_re_mark_a_re_parsed_document(client):
    """Regression from a merge: the review stamp ran BEFORE the idempotency
    reservation, so a late retry of a panel saved from a document — replayed from the first
    attempt's receipt — re-marked the document reviewed after a re-parse had cleared the stamp
    for readings nobody has reviewed. A replay writes nothing (reserve's contract)."""
    token, unit_id, self_id = await _ctx(client, "labreplay@example.com")
    body = b"LDL 4.0 mmol/L\nBlood pressure 128/82 mmHg\n"
    up = await _upload_bytes(client, token, unit_id, self_id, "labs.txt", body, "text/plain")
    doc = up.json()[0]
    panel = {
        "member_id": self_id,
        "panel_type": "lipid",
        "panel_name": "Lipid panel",
        "collected_on": "2026-01-05",
        "document_id": doc["id"],
        "results": [{"analyte": "ldl", "value": 4.0, "unit": "mmol/L", "ref_high": 3.0}],
    }
    keyed = {**_auth(token), "Idempotency-Key": "lab-panel-replay-0001"}
    first = await client.post(f"/families/{unit_id}/lab-panels", json=panel, headers=keyed)
    assert first.status_code == 201, first.text

    url = f"/families/{unit_id}/documents/{doc['id']}"
    rep = await client.post(f"{url}/reparse", headers=_auth(token))
    assert rep.status_code == 200, rep.text
    assert rep.json()["extraction_reviewed_at"] is None

    retry = await client.post(f"/families/{unit_id}/lab-panels", json=panel, headers=keyed)
    assert retry.status_code in (200, 201), retry.text
    assert retry.json()["id"] == first.json()["id"]
    listed = (await client.get(f"/families/{unit_id}/documents", headers=_auth(token))).json()
    assert next(d for d in listed if d["id"] == doc["id"])["extraction_reviewed_at"] is None


@pytest.mark.parametrize("fail", [False, True])
async def test_parser_unlocked_preparation_cannot_resurrect_blocked_source(
    client, monkeypatch, fail
):
    from uuid import UUID

    import app.db as db
    from app.models.document import Document, ScanStatus
    from app.security.principal import Principal
    from app.services import documents

    token, unit_id, member_id = await _ctx(client, "parse-fence@example.com")
    response = await _upload_bytes(
        client, token, unit_id, member_id, "synthetic.txt", b"Haemoglobin 135 g/L", "text/plain"
    )
    assert response.status_code == 201, response.text
    doc_id = UUID(response.json()[0]["id"])
    original = documents.parse_document_isolated
    async with db.SessionLocal() as parsing:

        async def replace(*args, **kwargs):
            assert not parsing.in_transaction()
            async with db.SessionLocal() as other:
                document = await other.get(Document, doc_id)
                document.scan_status = ScanStatus.blocked
                document.text_ciphertext = None
                document.extraction_metadata_ciphertext = None
                document.llm_candidates_ciphertext = None
                document.extracted_count = 0
                await other.commit()
            if fail:
                raise ValueError("synthetic parser failure")
            return await original(*args, **kwargs)

        monkeypatch.setattr(documents, "parse_document_isolated", replace)
        await documents.parse_document(parsing, doc_id, Principal.worker("synthetic parser"))
        await parsing.commit()
    async with db.SessionLocal() as session:
        from sqlalchemy import select

        row = (
            await session.execute(
                select(
                    Document.scan_status,
                    Document.text_ciphertext,
                    Document.extraction_metadata_ciphertext,
                    Document.llm_candidates_ciphertext,
                    Document.extracted_count,
                ).where(Document.id == doc_id)
            )
        ).one()
        assert row == (ScanStatus.blocked, None, None, None, 0)


async def test_valid_docx_original_survives_runner_upload(client):
    import io
    import zipfile

    from tests.test_documents import _auth, _ctx, _upload_bytes

    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as archive:
        for name, content in {
            "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
            "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
            "word/document.xml": '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Synthetic clinical report</w:t></w:r></w:p></w:body></w:document>',
        }.items():
            entry = zipfile.ZipInfo(name, date_time=(2026, 10, 16, 12, 0, 0))
            archive.writestr(entry, content)
    data = raw.getvalue()
    token, family, member = await _ctx(client, "docx-runner@example.com")
    response = await _upload_bytes(
        client,
        token,
        family,
        member,
        "report.docx",
        data,
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert response.status_code == 201 and len(response.json()) == 1, response.text
    ident = response.json()[0]["id"]
    downloaded = await client.get(
        f"/families/{family}/documents/{ident}/content", headers=_auth(token)
    )
    assert downloaded.status_code == 200 and downloaded.content == data


@pytest.mark.asyncio
async def test_private_upload_audit_keeps_uuid_without_filename_or_extraction(client, caplog):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.audit import AuditAction, AuditLog

    token, family, member = await _ctx(client, "private-audit@example.com")
    response = await _upload(
        client,
        token,
        family,
        member,
        name="PRIVATE_FILENAME_SENTINEL.pdf",
        data=b"%PDF-1.4 PRIVATE_EXTRACTION_SENTINEL",
        exclude=True,
    )
    assert response.status_code == 201
    document = response.json()[0]
    assert document["filename"] == "PRIVATE_FILENAME_SENTINEL.pdf"
    assert document["exclude_from_processing"] is True
    async with db.SessionLocal() as session:
        rows = (
            (await session.execute(select(AuditLog).where(AuditLog.family_id == uuid.UUID(family))))
            .scalars()
            .all()
        )
        created = next(r for r in rows if r.action == AuditAction.document_create)
        assert created.resource == document["id"] and created.reason == "Action recorded."
        assert all("SENTINEL" not in ((r.resource or "") + (r.reason or "")) for r in rows)
    assert "SENTINEL" not in caplog.text


@pytest.mark.security_foundation
async def test_optional_candidate_serialization_overflow_preserves_parse(client, monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import UUID

    from sqlalchemy import select

    from app import db
    from app.models.document import Document, ParseStatus
    from app.services import documents, extract_llm
    from app.services.extract import Candidate
    from app.tasks import DOCUMENT_PARSER_PRINCIPAL

    token, family, member = await _ctx(client, "candidate-storage-overflow@example.com")
    uploaded = await _upload_bytes(
        client, token, family, member, "report.txt", b"Weight 82 kg", "text/plain"
    )
    assert uploaded.status_code == 201, uploaded.text
    document_id = UUID(uploaded.json()[0]["id"])
    async with db.SessionLocal() as session:
        doc = await session.get(Document, document_id)
        doc.llm_candidates_ciphertext = b"stale"
        await session.commit()
    monkeypatch.setattr(extract_llm, "llm_second_read_enabled", lambda: True)
    monkeypatch.setattr(
        extract_llm,
        "second_read",
        AsyncMock(
            return_value=(
                [
                    Candidate("weight", 82, None, "kg", "weight", context="x" * 60000)
                    for _ in range(4)
                ],
                [],
            )
        ),
    )
    async with db.SessionLocal() as session:
        assert (
            await documents.parse_document(session, document_id, DOCUMENT_PARSER_PRINCIPAL)
            == ParseStatus.parsed
        )
        await session.commit()
    async with db.SessionLocal() as session:
        stored = (
            await session.execute(
                select(Document.llm_candidates_ciphertext, Document.extracted_count).where(
                    Document.id == document_id
                )
            )
        ).one()
        assert stored == (None, 1)


# --- Scoped reverse reads and durable link receipts -------------------------------


async def _linked_record(client, token, family, member, title="Asthma"):
    response = await client.post(
        f"/families/{family}/records",
        json={"member_id": member, "record_type": "condition", "title": title},
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _linked_study(client, token, family, member, name="Synthetic study"):
    response = await client.post(
        f"/families/{family}/collections",
        data={"member_id": member, "name": name},
        files=[("files", ("slice.txt", b"Synthetic slice", "text/plain"))],
        headers=_auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _linked_join(client, token, family, role):
    """Give ``token``'s login a membership in ``family`` (a second unit it can open)."""
    import uuid

    import app.db as db
    from app.models.family import Membership, Role

    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=uid, family_id=uuid.UUID(family), role=Role(role)))
        await session.commit()


@pytest.mark.asyncio
async def test_combined_record_links_and_legacy_array_remain_compatible(client):
    token, family, member = await _ctx(client, "links-p07@example.com")
    base = f"/families/{family}"
    headers = _auth(token)
    rid = await _linked_record(client, token, family, member)
    uploaded = await _upload_bytes(
        client, token, family, member, "letter.txt", b"Synthetic letter", "text/plain"
    )
    did = uploaded.json()[0]["id"]
    assert uploaded.json()[0]["file_available"] is True
    cid = await _linked_study(client, token, family, member)
    for target in (f"documents/{did}", f"collections/{cid}"):
        for _ in range(2):
            linked = await client.post(
                f"{base}/{target}/links", json={"record_id": rid}, headers=headers
            )
            assert linked.status_code == 201
            assert linked.json()["linked_record_ids"] == [rid]
    combined = await client.get(f"{base}/records/{rid}/document-links", headers=headers)
    assert combined.status_code == 200
    payload = combined.json()
    assert [d["id"] for d in payload["documents"]] == [did]
    assert [c["id"] for c in payload["collections"]] == [cid]
    assert payload["collections"][0]["linked_record_ids"] == [rid]
    assert "content_ciphertext" not in str(payload)
    old = await client.get(f"{base}/records/{rid}/documents", headers=headers)
    assert old.status_code == 200
    assert [d["id"] for d in old.json()] == [did]
    for target in (f"documents/{did}", f"collections/{cid}"):
        response = await client.delete(f"{base}/{target}/links/{rid}", headers=headers)
        assert response.status_code == 204
    empty = await client.get(f"{base}/records/{rid}/document-links", headers=headers)
    assert empty.json() == {"documents": [], "collections": []}


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["documents", "document-links"])
async def test_reverse_links_validate_source_before_listing(client, monkeypatch, suffix):
    import datetime
    import uuid

    from sqlalchemy import update

    import app.api.documents as document_api
    import app.db as db
    from app.models.family import FamilyMember
    from app.models.record import MedicalRecord

    token, family, member = await _ctx(client, f"source-{suffix}@example.com")
    other_token, other_family, other_member = await _ctx(
        client, f"source-other-{suffix}@example.com"
    )
    await _linked_join(client, token, other_family, "owner")
    headers = _auth(token)
    foreign = await _linked_record(client, other_token, other_family, other_member)
    valid = await _linked_record(client, token, family, member)
    child = (
        await client.post(
            f"/families/{family}/members", json={"display_name": "Erasing"}, headers=headers
        )
    ).json()["id"]
    erasing = await _linked_record(client, token, family, child, title="Erasing record")
    moved = await _linked_record(client, token, family, member, title="Moved record")
    async with db.SessionLocal() as session:
        await session.execute(
            update(FamilyMember)
            .where(FamilyMember.id == uuid.UUID(child))
            .values(erasure_requested_at=datetime.datetime(2020, 4, 3, tzinfo=datetime.UTC))
        )
        # A corrupt row: the record's member belongs to another family.
        await session.execute(
            update(MedicalRecord)
            .where(MedicalRecord.id == uuid.UUID(moved))
            .values(member_id=uuid.UUID(other_member))
        )
        await session.commit()

    def forbidden(*args, **kwargs):
        raise AssertionError("a metadata read opened the crypto boundary")

    monkeypatch.setattr(document_api, "open_family_cipher", forbidden)
    for rid in (foreign, str(uuid.uuid4()), erasing, moved):
        response = await client.get(f"/families/{family}/records/{rid}/{suffix}", headers=headers)
        assert response.status_code == 404, (rid, response.text)
        assert response.json()["detail"] == "record not found"
    ok = await client.get(f"/families/{family}/records/{valid}/{suffix}", headers=headers)
    assert ok.status_code == 200
    assert ok.json() == ([] if suffix == "documents" else {"documents": [], "collections": []})


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["document", "collection"])
async def test_link_mutations_refuse_other_people_and_other_families(client, kind):
    token, family, member = await _ctx(client, f"mutation-scope-{kind}@example.com")
    other_token, other_family, other_member = await _ctx(
        client, f"mutation-scope-other-{kind}@example.com"
    )
    await _linked_join(client, token, other_family, "owner")
    headers = _auth(token)
    base = f"/families/{family}"
    if kind == "document":
        uploaded = await _upload_bytes(client, token, family, member, "a.txt", b"A", "text/plain")
        target = uploaded.json()[0]["id"]
        uploaded = await _upload_bytes(
            client, other_token, other_family, other_member, "b.txt", b"B", "text/plain"
        )
        foreign_target = uploaded.json()[0]["id"]
        path, foreign_path = f"documents/{target}", f"documents/{foreign_target}"
    else:
        target = await _linked_study(client, token, family, member)
        foreign_target = await _linked_study(client, other_token, other_family, other_member)
        path, foreign_path = f"collections/{target}", f"collections/{foreign_target}"
    mine = await _linked_record(client, token, family, member)
    foreign = await _linked_record(client, other_token, other_family, other_member)
    sibling = (
        await client.post(f"{base}/members", json={"display_name": "Sam"}, headers=headers)
    ).json()["id"]
    theirs = await _linked_record(client, token, family, sibling, title="Sam condition")

    cross_family = await client.post(
        f"{base}/{path}/links", json={"record_id": foreign}, headers=headers
    )
    assert cross_family.status_code == 404
    foreign_target_response = await client.post(
        f"{base}/{foreign_path}/links", json={"record_id": mine}, headers=headers
    )
    assert foreign_target_response.status_code == 404
    other_person = await client.post(
        f"{base}/{path}/links", json={"record_id": theirs}, headers=headers
    )
    assert other_person.status_code == 400
    response = await client.delete(f"{base}/{path}/links/{foreign}", headers=headers)
    assert response.status_code == 404
    # An absent link between two valid resources stays an idempotent 204.
    response = await client.delete(f"{base}/{path}/links/{mine}", headers=headers)
    assert response.status_code == 204
    # The other family's link survives a request addressed through this family.
    other_link = await client.post(
        f"/families/{other_family}/{foreign_path}/links",
        json={"record_id": foreign},
        headers=_auth(other_token),
    )
    assert other_link.status_code == 201
    response = await client.delete(f"{base}/{foreign_path}/links/{foreign}", headers=headers)
    assert response.status_code == 404
    still = await client.get(
        f"/families/{other_family}/records/{foreign}/document-links", headers=_auth(other_token)
    )
    key = "documents" if kind == "document" else "collections"
    assert [row["id"] for row in still.json()[key]] == [foreign_target]


@pytest.mark.asyncio
async def test_viewer_reads_reverse_links_but_cannot_change_them(client):
    owner, family, member = await _ctx(client, "links-owner@example.com")
    viewer, _, _ = await _ctx(client, "links-viewer@example.com")
    await _linked_join(client, viewer, family, "viewer")
    rid = await _linked_record(client, owner, family, member)
    uploaded = await _upload_bytes(client, owner, family, member, "a.txt", b"A", "text/plain")
    did = uploaded.json()[0]["id"]
    cid = await _linked_study(client, owner, family, member)
    base = f"/families/{family}"
    for target in (f"documents/{did}", f"collections/{cid}"):
        linked = await client.post(
            f"{base}/{target}/links", json={"record_id": rid}, headers=_auth(owner)
        )
        assert linked.status_code == 201
    for suffix in ("documents", "document-links"):
        read = await client.get(f"{base}/records/{rid}/{suffix}", headers=_auth(viewer))
        assert read.status_code == 200
    for target in (f"documents/{did}", f"collections/{cid}"):
        post = await client.post(
            f"{base}/{target}/links", json={"record_id": rid}, headers=_auth(viewer)
        )
        assert post.status_code == 403
        delete = await client.delete(f"{base}/{target}/links/{rid}", headers=_auth(viewer))
        assert delete.status_code == 403
    combined = await client.get(f"{base}/records/{rid}/document-links", headers=_auth(viewer))
    assert [d["id"] for d in combined.json()["documents"]] == [did]
    assert [c["id"] for c in combined.json()["collections"]] == [cid]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,method",
    [
        ("document", "post"),
        ("document", "delete"),
        ("collection", "post"),
        ("collection", "delete"),
    ],
)
async def test_link_commit_precedes_publication(client, monkeypatch, kind, method):
    """SQLite shares one connection, so this pins ORDER (commit, then publish) and the
    published state; the PG race tests pin cross-connection visibility."""
    import uuid

    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import AsyncSession

    import app.api.documents as document_api
    import app.db as db
    from app.models.document import RecordDocumentLink

    token, family, member = await _ctx(client, f"publish-{kind}-{method}@example.com")
    headers = _auth(token)
    rid = await _linked_record(client, token, family, member)
    if kind == "document":
        uploaded = await _upload_bytes(client, token, family, member, "a.txt", b"A", "text/plain")
        path = f"/families/{family}/documents/{uploaded.json()[0]['id']}/links"
    else:
        path = f"/families/{family}/collections/{await _linked_study(client, token, family, member)}/links"
    if method == "delete":
        linked = await client.post(path, json={"record_id": rid}, headers=headers)
        assert linked.status_code == 201

    async def link_rows() -> int:
        async with db.SessionLocal() as session:
            return await session.scalar(
                select(func.count()).where(RecordDocumentLink.record_id == uuid.UUID(rid))
            )

    events: list[object] = []
    original_commit = AsyncSession.commit

    async def observed_commit(self):
        events.append("commit")
        return await original_commit(self)

    async def observed_publish(redis, family_id, resource):
        events.append(("publish", str(family_id), resource, await link_rows()))

    monkeypatch.setattr(AsyncSession, "commit", observed_commit)
    monkeypatch.setattr(document_api, "publish_change", observed_publish)
    if method == "post":
        response = await client.post(path, json={"record_id": rid}, headers=headers)
        assert response.status_code == 201
    else:
        response = await client.delete(f"{path}/{rid}", headers=headers)
        assert response.status_code == 204
    published = [e for e in events if isinstance(e, tuple)]
    assert published == [("publish", family, "documents", 1 if method == "post" else 0)]
    assert events.index("commit") < events.index(published[0])

    # A refused mutation publishes nothing and changes nothing.
    events.clear()
    missing = str(uuid.uuid4())
    if method == "post":
        refused = await client.post(path, json={"record_id": missing}, headers=headers)
    else:
        refused = await client.delete(f"{path}/{missing}", headers=headers)
    assert refused.status_code == 404
    assert not [e for e in events if isinstance(e, tuple)]

    # An injected commit failure publishes nothing and keeps the previous rows.
    async def failing_commit(self):
        raise RuntimeError("synthetic commit failure")

    monkeypatch.setattr(AsyncSession, "commit", failing_commit)
    if method == "post":
        failed = await client.delete(f"{path}/{rid}", headers=headers)
    else:
        failed = await client.post(path, json={"record_id": rid}, headers=headers)
    assert failed.status_code == 500
    monkeypatch.setattr(AsyncSession, "commit", original_commit)
    assert not [e for e in events if isinstance(e, tuple)]
    assert await link_rows() == (1 if method == "post" else 0)


@pytest.mark.asyncio
async def test_link_maps_ignore_rows_from_another_family(client):
    """A corrupt link row whose family is not its target's own never surfaces in a
    document's or collection's ``linked_record_ids``."""
    import uuid

    import app.db as db
    from app.models.document import RecordDocumentLink

    token, family, member = await _ctx(client, "linkmap-scope@example.com")
    other_token, other_family, other_member = await _ctx(client, "linkmap-other@example.com")
    foreign = await _linked_record(client, other_token, other_family, other_member)
    did = (await _upload_bytes(client, token, family, member, "a.txt", b"A", "text/plain")).json()[
        0
    ]["id"]
    cid = await _linked_study(client, token, family, member)
    async with db.SessionLocal() as session:
        for target in ({"document_id": uuid.UUID(did)}, {"collection_id": uuid.UUID(cid)}):
            session.add(
                RecordDocumentLink(
                    family_id=uuid.UUID(other_family), record_id=uuid.UUID(foreign), **target
                )
            )
        await session.commit()
    base = f"/families/{family}"
    document = await client.get(f"{base}/documents/{did}", headers=_auth(token))
    assert document.json()["linked_record_ids"] == []
    collection = await client.get(f"{base}/collections/{cid}", headers=_auth(token))
    assert collection.json()["linked_record_ids"] == []
    listed = await client.get(f"{base}/collections", headers=_auth(token))
    assert [c["linked_record_ids"] for c in listed.json()] == [[]]


# --- Previews read stored extraction only ----------------------------------

EXTRACTION_NOT_READY_BODY = {
    "detail": {
        "code": "extraction_not_ready",
        "message": "Text is not ready. Prepare this document to extract readings.",
    }
}

#: Every real seam that could start extraction work for a preview, by effect kind.
_PREPARATION_SEAMS = {
    "raw_file": (
        ("app.services.documents", "load_document_blob"),
        ("app.services.documents", "load_document_ciphertext"),
    ),
    "parser": (
        ("app.services.documents", "extract_text_isolated"),
        ("app.services.documents", "parse_document_isolated"),
        ("app.services.documents", "prepare_document_parse"),
        ("app.services.parser_client", "extraction_reservation"),
    ),
    "ocr": (("app.services.documents", "vision_read"),),
    "model": (("app.services.extract_llm", "second_read"),),
    "queue": (
        ("app.services.ai_queue", "enqueue_ai_job"),
        ("app.services.document_preparation", "enqueue_document_parse"),
    ),
    "dispatch": (
        ("app.tasks", "InlineDispatcher.parse_document"),
        ("app.services.ai_queue", "process_next_ai_job"),
    ),
}
#: Modules that import some of those names directly; their aliases are patched too.
_PREPARATION_ALIASES = (
    "app.api.documents",
    "app.tasks",
    "app.services.ai_queue",
    "app.services.document_preparation",
)


def _spy_preparation_effects(monkeypatch) -> dict[str, int]:
    """Count actual calls of every extraction seam (patched at the defining module AND at
    every importing alias, so a router alias can't hide a call)."""
    import importlib

    effects = dict.fromkeys(_PREPARATION_SEAMS, 0)

    def counting(kind, real):
        def spy(*args, **kwargs):
            effects[kind] += 1
            return real(*args, **kwargs)

        return spy

    for kind, seams in _PREPARATION_SEAMS.items():
        for module_name, dotted in seams:
            try:
                target = importlib.import_module(module_name)
            except ImportError:
                continue
            owner, _, name = dotted.rpartition(".")
            if owner:
                target = getattr(target, owner)
            real = getattr(target, name, None)
            if real is None:
                continue
            spy = counting(kind, real)
            monkeypatch.setattr(target, name, spy)
            for alias in _PREPARATION_ALIASES:
                try:
                    aliased = importlib.import_module(alias)
                except ImportError:
                    continue
                if getattr(aliased, name, None) is real:
                    monkeypatch.setattr(aliased, name, spy)
    return effects


async def _clear_extraction(document_id: str, **values) -> None:
    import uuid

    from sqlalchemy import update

    import app.db as db
    from app.models.document import Document

    async with db.SessionLocal() as session:
        await session.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(text_ciphertext=None, llm_candidates_ciphertext=None, **values)
        )
        await session.commit()


@pytest.fixture
async def null_text_document(client, monkeypatch):
    """A processable document whose stored extraction is missing (a legacy NULL row).
    The spies go in AFTER setup, so the upload's own parse is not counted."""
    token, family_id, member_id = await _ctx(client, "null-text@example.com")
    uploaded = await _upload_bytes(
        client, token, family_id, member_id, "synthetic.txt", b"Weight 70 kg", "text/plain"
    )
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()[0]["id"]
    await _clear_extraction(document_id)
    effects = _spy_preparation_effects(monkeypatch)
    return token, family_id, document_id, effects


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["extract", "lab-extract"])
async def test_missing_stored_text_never_starts_work(client, null_text_document, route):
    import asyncio

    token, family_id, document_id, effects = null_text_document
    responses = await asyncio.gather(
        *(
            client.post(
                f"/families/{family_id}/documents/{document_id}/{route}",
                headers=_auth(token),
            )
            for _ in range(12)
        )
    )
    assert {response.status_code for response in responses} == {409}
    assert all(response.json() == EXTRACTION_NOT_READY_BODY for response in responses)
    assert set(effects) == {"raw_file", "parser", "ocr", "model", "queue", "dispatch"}
    assert effects == dict.fromkeys(effects, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["extract", "lab-extract"])
async def test_missing_stored_text_sequential_repeats_change_nothing(
    client, null_text_document, route
):
    token, family_id, document_id, effects = null_text_document
    for _ in range(3):
        response = await client.post(
            f"/families/{family_id}/documents/{document_id}/{route}", headers=_auth(token)
        )
        assert response.status_code == 409
        assert response.json() == EXTRACTION_NOT_READY_BODY
    assert effects == dict.fromkeys(effects, 0)
    document = await client.get(
        f"/families/{family_id}/documents/{document_id}", headers=_auth(token)
    )
    assert document.json()["parse_status"] == "parsed"  # no reset, nothing queued


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["extract", "lab-extract"])
async def test_missing_text_refusal_decrypts_nothing(
    client, null_text_document, monkeypatch, route
):
    """The missing-text decision runs before the family cipher opens."""
    from app.api import documents as document_api

    token, family_id, document_id, _ = null_text_document

    def forbidden(*args, **kwargs):
        raise AssertionError("a NULL-text preview must not open the family cipher")

    monkeypatch.setattr(document_api, "open_family_cipher", forbidden)
    response = await client.post(
        f"/families/{family_id}/documents/{document_id}/{route}", headers=_auth(token)
    )
    assert response.status_code == 409
    assert response.json() == EXTRACTION_NOT_READY_BODY


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["extract", "lab-extract"])
@pytest.mark.parametrize("stored", ["encrypted_empty", "skipped_null"])
async def test_stored_empty_extraction_is_a_valid_empty_preview(client, monkeypatch, route, stored):
    """An available empty extraction is not missing: encrypted "" and the parser's own
    "no extractable text" record (NULL + parse_status skipped) both answer 200 empty."""
    import uuid

    import app.db as db
    from app.models.document import Document, ParseStatus
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, family_id, member_id = await _ctx(client, f"empty-{stored}-{route}@example.com")
    uploaded = await _upload_bytes(
        client, token, family_id, member_id, "synthetic.txt", b"Weight 70 kg", "text/plain"
    )
    document_id = uploaded.json()[0]["id"]
    if stored == "skipped_null":
        await _clear_extraction(document_id, parse_status=ParseStatus.skipped)
    else:
        async with db.SessionLocal() as session:
            document = await session.get(Document, uuid.UUID(document_id))
            async with open_family_cipher(
                session, uuid.UUID(family_id), Principal.worker("test"), reason="synthetic"
            ) as cipher:
                document.text_ciphertext = cipher.encrypt_str(
                    "", context=document.aad_context("text_ciphertext")
                )
            document.llm_candidates_ciphertext = None
            await session.commit()
    effects = _spy_preparation_effects(monkeypatch)
    response = await client.post(
        f"/families/{family_id}/documents/{document_id}/{route}", headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    assert response.json()["text_preview"] == ""
    assert response.json()["candidates"] == []
    assert effects == dict.fromkeys(effects, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["extract", "lab-extract"])
@pytest.mark.parametrize("origin", ["policy_denied", "portable_import"])
async def test_skipped_without_a_parser_run_still_needs_preparation(
    client, monkeypatch, route, origin
):
    """NULL + skipped is an available empty extraction ONLY when the parser
    ran (it always stores extraction metadata). The policy-denied mark and a portable
    import write NULL + skipped without parsing — those still offer preparation."""
    from app.models.document import ParseStatus

    token, family_id, member_id = await _ctx(client, f"skipped-{origin}-{route}@example.com")
    uploaded = await _upload_bytes(
        client, token, family_id, member_id, "synthetic.txt", b"Weight 70 kg", "text/plain"
    )
    document_id = uploaded.json()[0]["id"]
    await _clear_extraction(
        document_id, parse_status=ParseStatus.skipped, extraction_metadata_ciphertext=None
    )
    effects = _spy_preparation_effects(monkeypatch)
    response = await client.post(
        f"/families/{family_id}/documents/{document_id}/{route}", headers=_auth(token)
    )
    assert response.status_code == 409, response.text
    assert response.json() == EXTRACTION_NOT_READY_BODY
    assert effects == dict.fromkeys(effects, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["extract", "lab-extract"])
async def test_private_null_text_preview_keeps_existing_refusal(
    client, null_text_document, monkeypatch, route
):
    """Privacy is decided before the missing-text check: a private NULL-text document keeps
    the existing private-source refusal with zero decryption and never offers preparation."""
    import uuid

    import app.db as db
    from app.api import documents as document_api
    from app.models.document import Document

    token, family_id, document_id, effects = null_text_document
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        document.exclude_from_processing = True
        await session.commit()

    def forbidden(*args, **kwargs):
        raise AssertionError("a private preview must not open the family cipher")

    monkeypatch.setattr(document_api, "open_family_cipher", forbidden)
    response = await client.post(
        f"/families/{family_id}/documents/{document_id}/{route}", headers=_auth(token)
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "private_source"
    assert effects == dict.fromkeys(effects, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["extract", "lab-extract"])
@pytest.mark.parametrize(("scan", "status"), [("pending", 409), ("blocked", 410)])
async def test_null_text_scan_refusals_precede_preparation(
    client, null_text_document, route, scan, status
):
    import uuid

    import app.db as db
    from app.models.document import Document, ScanStatus

    token, family_id, document_id, effects = null_text_document
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        document.scan_status = ScanStatus(scan)
        await session.commit()
    response = await client.post(
        f"/families/{family_id}/documents/{document_id}/{route}", headers=_auth(token)
    )
    assert response.status_code == status
    assert "extraction_not_ready" not in response.text
    assert effects == dict.fromkeys(effects, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["extract", "lab-extract"])
async def test_null_text_cross_family_preview_is_not_found(client, null_text_document, route):
    _, _family_id, document_id, effects = null_text_document
    other_token, other_family, _ = await _ctx(client, f"null-text-other-{route}@example.com")
    foreign = await client.post(
        f"/families/{other_family}/documents/{document_id}/{route}", headers=_auth(other_token)
    )
    assert foreign.status_code == 404
    assert "extraction_not_ready" not in foreign.text
    assert effects == dict.fromkeys(effects, 0)


@pytest.mark.asyncio
async def test_stored_preview_keeps_candidates_and_date_preference(client):
    """Stored text still yields merged candidates and honours the date preference."""
    token, family_id, member_id = await _ctx(client, "stored-preview@example.com")
    body = b"Visit 05/06/2025\nBlood pressure 128/82 mmHg\nWeight 80 kg\n"
    up = await _upload_bytes(client, token, family_id, member_id, "notes.txt", body, "text/plain")
    url = f"/families/{family_id}/documents/{up.json()[0]['id']}/extract"
    dmy = await client.post(f"{url}?date_format=dmy", headers=_auth(token))
    mdy = await client.post(f"{url}?date_format=mdy", headers=_auth(token))
    assert dmy.status_code == mdy.status_code == 200
    assert {"blood_pressure", "weight"} <= {c["metric_type"] for c in dmy.json()["candidates"]}
    assert "Blood pressure" in dmy.json()["text_preview"]
