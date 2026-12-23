"""Document acknowledgement is explicit and independent of saved clinical results."""

import asyncio
import datetime
import uuid

import pytest

from app import db
from app.models.document import Document, ParseStatus
from tests.test_documents import _auth, _ctx, _upload_bytes

STAMP = datetime.datetime(2026, 10, 16, 10, tzinfo=datetime.UTC)


async def review_document(client):
    token, family, member = await _ctx(client, f"review-{uuid.uuid4()}@example.com")
    uploaded = await _upload_bytes(
        client, token, family, member, "synthetic.txt", b"Weight 80 kg", "text/plain"
    )
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()[0]["id"]
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        document.parse_status = ParseStatus.parsed
        document.extracted_count = 11
        document.content_version = 7
        await session.commit()
    return token, family, member, document_id


def panel_body(member, document_id):
    return {
        "member_id": member,
        "document_id": document_id,
        "panel_type": "custom",
        "panel_name": "Synthetic panel",
        "collected_on": "2026-01-05",
        "results": [{"analyte": "ldl", "value": 4.0, "unit": "mmol/L"}],
    }


@pytest.mark.asyncio
async def test_one_of_eleven_panel_save_does_not_complete_review(client):
    token, family, member, document_id = await review_document(client)
    saved = await client.post(
        f"/families/{family}/lab-panels",
        json=panel_body(member, document_id),
        headers={**_auth(token), "Idempotency-Key": "review-partial-panel-0001"},
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["document_id"] == document_id
    document = await client.get(f"/families/{family}/documents/{document_id}", headers=_auth(token))
    assert document.json()["extracted_count"] == 11
    assert document.json()["extraction_reviewed_at"] is None


@pytest.mark.asyncio
async def test_measurement_save_does_not_complete_source_review(client):
    token, family, member, document_id = await review_document(client)
    saved = await client.post(
        f"/families/{family}/measurements",
        json={
            "member_id": member,
            "metric_type": "weight",
            "value": 80,
            "unit": "kg",
            "measured_at": "2026-01-05T10:00:00Z",
            "source": "lab_import",
        },
        headers=_auth(token),
    )
    assert saved.status_code == 201, saved.text
    current = await client.get(f"/families/{family}/documents/{document_id}", headers=_auth(token))
    assert current.json()["extraction_reviewed_at"] is None


@pytest.mark.asyncio
async def test_foreign_document_link_creates_no_panel(client):
    token, family, member, _ = await review_document(client)
    _, _, _, foreign_document = await review_document(client)
    saved = await client.post(
        f"/families/{family}/lab-panels",
        json=panel_body(member, foreign_document),
        headers=_auth(token),
    )
    assert saved.status_code == 404
    assert (await client.get(f"/families/{family}/lab-panels", headers=_auth(token))).json() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("parse_status", ["parsed", "skipped"])
async def test_explicit_complete_reopen_preserves_results(client, parse_status):
    token, family, member, document_id = await review_document(client)
    saved = await client.post(
        f"/families/{family}/lab-panels", json=panel_body(member, document_id), headers=_auth(token)
    )
    assert saved.status_code == 201
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        document.parse_status = ParseStatus(parse_status)
        await session.commit()
    url = f"/families/{family}/documents/{document_id}"
    completed = await client.patch(
        url, json={"extraction_reviewed": True, "review_version": 7}, headers=_auth(token)
    )
    assert completed.status_code == 200, completed.text
    stamp = completed.json()["extraction_reviewed_at"]
    assert stamp is not None
    assert completed.json()["extraction_review_method"] == "explicit"
    assert completed.json()["extraction_review_version"] == 7
    from sqlalchemy import select

    from app.audit.log import AUDIT_FIXED_REASON
    from app.models.audit import AuditAction, AuditLog

    async with db.SessionLocal() as session:
        audit = (
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.family_id == uuid.UUID(family),
                    AuditLog.action == AuditAction.document_update,
                )
            )
        ).one()
        assert audit.resource == document_id
        assert audit.reason == AUDIT_FIXED_REASON
        assert audit.format_version == 1
    repeated = await client.patch(
        url, json={"extraction_reviewed": True, "review_version": 7}, headers=_auth(token)
    )
    assert datetime.datetime.fromisoformat(repeated.json()["extraction_reviewed_at"]).replace(
        tzinfo=datetime.UTC
    ) == datetime.datetime.fromisoformat(stamp).replace(tzinfo=datetime.UTC)
    reopened = await client.patch(url, json={"extraction_reviewed": False}, headers=_auth(token))
    assert reopened.json()["extraction_reviewed_at"] is None
    assert reopened.json()["extraction_review_method"] is None
    assert reopened.json()["extracted_count"] == 11
    assert reopened.json()["extraction_review_version"] == 7
    panels = (await client.get(f"/families/{family}/lab-panels", headers=_auth(token))).json()
    assert panels == [saved.json()]


@pytest.mark.asyncio
async def test_reopen_ignores_generation_and_unsettled_parse_status(client):
    token, family, _, document_id = await review_document(client)
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        document.parse_status = ParseStatus.processing
        document.extraction_reviewed_at = STAMP
        document.extraction_review_method = "explicit"
        await session.commit()
    response = await client.patch(
        f"/families/{family}/documents/{document_id}",
        json={"extraction_reviewed": False, "review_version": 6},
        headers=_auth(token),
    )
    assert response.status_code == 200
    assert response.json()["extraction_reviewed_at"] is None
    assert response.json()["extraction_review_method"] is None
    assert response.json()["extraction_review_version"] == 7
    assert response.json()["extracted_count"] == 11


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [None, "explicit", "legacy_unknown"])
@pytest.mark.parametrize(
    ("parse_status", "version", "code"),
    [
        ("parsed", "omit", "review_upgrade_required"),
        ("parsed", None, "review_upgrade_required"),
        ("parsed", 6, "document_review_changed"),
        ("pending", 7, "document_review_changed"),
        ("processing", 7, "document_review_changed"),
        ("failed", 7, "document_review_changed"),
    ],
)
async def test_completion_refusal_writes_nothing(
    client, monkeypatch, existing, parse_status, version, code
):
    from unittest.mock import AsyncMock

    from app.api import documents as document_api

    token, family, _, document_id = await review_document(client)
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        document.parse_status = ParseStatus(parse_status)
        document.extraction_reviewed_at = STAMP if existing else None
        document.extraction_review_method = existing
        await session.commit()
    url = f"/families/{family}/documents/{document_id}"
    before = (await client.get(url, headers=_auth(token))).json()
    audit, publication = AsyncMock(), AsyncMock()
    monkeypatch.setattr(document_api, "record_audit", audit)
    monkeypatch.setattr(document_api, "publish_change", publication)
    body = {"extraction_reviewed": True, "display_name": "Must not persist"}
    if version != "omit":
        body["review_version"] = version
    response = await client.patch(url, json=body, headers=_auth(token))
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {
        "code": code,
        "message": "Update the app, then mark review complete."
        if code == "review_upgrade_required"
        else "This document changed. Refresh suggestions and review it again.",
    }
    assert (await client.get(url, headers=_auth(token))).json() == before
    audit.assert_not_called()
    publication.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [0, -1, True, "7", 7.5])
async def test_malformed_review_version_is_rejected(client, version):
    token, family, _, document_id = await review_document(client)
    url = f"/families/{family}/documents/{document_id}"
    before = (await client.get(url, headers=_auth(token))).json()
    response = await client.patch(
        url, json={"extraction_reviewed": True, "review_version": version}, headers=_auth(token)
    )
    assert response.status_code == 422
    assert (await client.get(url, headers=_auth(token))).json() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [None, "explicit", "legacy_unknown"])
async def test_legacy_reader_and_metadata_and_panel_writes_preserve_marker(client, method):
    token, family, member, document_id = await review_document(client)
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        document.extraction_reviewed_at = STAMP
        document.extraction_review_method = method
        await session.commit()
    url = f"/families/{family}/documents/{document_id}"
    before = (await client.get(url, headers=_auth(token))).json()
    assert before["extraction_review_method"] == (method or "legacy_unknown")
    listed = (await client.get(f"/families/{family}/documents", headers=_auth(token))).json()
    assert listed == [before]
    saved = await client.post(
        f"/families/{family}/lab-panels", json=panel_body(member, document_id), headers=_auth(token)
    )
    assert saved.status_code == 201
    updated = await client.patch(
        f"/families/{family}/lab-panels/{saved.json()['id']}",
        json={"results": [{"analyte": "ldl", "value": 3.0, "unit": "mmol/L"}]},
        headers=_auth(token),
    )
    assert updated.status_code == 200, updated.text
    metadata = await client.patch(
        url, json={"tags": ["clinic"], "review_version": 6}, headers=_auth(token)
    )
    assert metadata.json() == {**before, "tags": ["clinic"]}
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        assert document.extraction_review_method == method  # GET never repairs the row
    completed = await client.patch(
        url, json={"extraction_reviewed": True, "review_version": 7}, headers=_auth(token)
    )
    assert completed.json()["extraction_review_method"] == "explicit"
    assert (completed.json()["extraction_reviewed_at"] == before["extraction_reviewed_at"]) == (
        method == "explicit"
    )


@pytest.mark.asyncio
async def test_viewer_and_foreign_family_cannot_change_review(client, mail):
    from tests.test_roles import _add_co_member

    token, family, _, document_id = await review_document(client)
    viewer = await _add_co_member(
        client, token, family, "review-viewer@example.com", "viewer", mail=mail
    )
    url = f"/families/{family}/documents/{document_id}"
    for payload in (
        {"extraction_reviewed": True, "review_version": 7},
        {"extraction_reviewed": False},
    ):
        assert (await client.patch(url, json=payload, headers=_auth(viewer))).status_code == 403
    # A valid path family still cannot address another family's document.
    _, _, _, other_doc = await review_document(client)
    response = await client.patch(
        f"/families/{family}/documents/{other_doc}",
        json={"extraction_reviewed": True, "review_version": 7},
        headers=_auth(token),
    )
    assert response.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True])
async def test_parser_replacement_clears_both_markers(client, private, monkeypatch):
    from app.security.principal import Principal
    from app.services import documents

    token, family, _, document_id = await review_document(client)
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        document.extraction_reviewed_at = STAMP
        document.extraction_review_method = "explicit"
        document.exclude_from_processing = private
        await session.commit()
        if private:

            def forbidden(*args, **kwargs):
                raise AssertionError("Private parsing must not open bytes or a cipher")

            monkeypatch.setattr(documents, "open_family_cipher", forbidden)
            monkeypatch.setattr(documents, "load_document_blob", forbidden)
        result = await documents.parse_document(
            session, document.id, Principal.worker("review-test")
        )
        assert result == (ParseStatus.skipped if private else ParseStatus.parsed)
        await session.commit()
    current = (
        await client.get(f"/families/{family}/documents/{document_id}", headers=_auth(token))
    ).json()
    assert current["extraction_reviewed_at"] is None
    assert current["extraction_review_method"] is None


def pause_parsers(monkeypatch):
    from dataclasses import replace

    from app.services import documents

    ready = {name: asyncio.Event() for name in ("first-parser", "second-parser")}
    persist = {name: asyncio.Event() for name in ready}
    original_extract = documents.parse_document_isolated

    async def paused_extract(*args, **kwargs):
        # Execute the real reservation: the broker frees its family slot on
        # result delivery, allowing both parsers to reach the write-side race.
        parsed = await original_extract(*args, **kwargs)
        name = asyncio.current_task().get_name()
        ready[name].set()
        await persist[name].wait()
        return replace(parsed, text="Weight 81 kg" if name == "first-parser" else "Weight 82 kg")

    monkeypatch.setattr(documents, "parse_document_isolated", paused_extract)
    return ready, persist


@pytest.mark.asyncio
@pytest.mark.parametrize("complete_between", [False, True])
async def test_cached_parser_replacement_advances_current_version_and_clears_review(
    client, monkeypatch, complete_between
):
    from app.security.principal import Principal
    from app.services import documents
    from app.services.sandbox import ParsedDocument
    from tests.device_transport import open_family_cipher

    token, family, _, document_id = await review_document(client)
    url = f"/families/{family}/documents/{document_id}"
    texts = iter(("Weight 81 kg", "Weight 82 kg"))

    async def extract(*args, **kwargs):
        return ParsedDocument(text=next(texts))

    monkeypatch.setattr(documents, "parse_document_isolated", extract)
    principal = Principal.worker("review-test")
    async with db.SessionLocal() as first, db.SessionLocal() as second:
        # Both identity maps see version 7 and null markers before either publishes.
        original = await first.get(Document, uuid.UUID(document_id))
        cached = await second.get(Document, uuid.UUID(document_id))
        assert original.content_version == cached.content_version == 7
        assert cached.extraction_reviewed_at is None
        assert cached.extraction_review_method is None
        assert await documents.parse_document(first, original.id, principal) == ParseStatus.parsed
        await first.commit()
        if complete_between:
            completed = await client.patch(
                url, json={"extraction_reviewed": True, "review_version": 8}, headers=_auth(token)
            )
            assert completed.status_code == 200, completed.text
            assert completed.json()["extraction_review_method"] == "explicit"
        assert await documents.parse_document(second, cached.id, principal) == ParseStatus.parsed
        await second.commit()

    async with db.SessionLocal() as observer:
        current = await observer.get(Document, uuid.UUID(document_id))
        await observer.refresh(current, ["text_ciphertext"])
        async with open_family_cipher(
            observer, current.family_id, principal, reason="verify synthetic parse"
        ) as cipher:
            assert cipher.decrypt_str(
                current.text_ciphertext, context=current.aad_context("text_ciphertext")
            ) == ("Weight 82 kg")
        assert current.extraction_reviewed_at is None
        assert current.extraction_review_method is None
        assert current.content_version == 9
    refused = await client.patch(
        url, json={"extraction_reviewed": True, "review_version": 8}, headers=_auth(token)
    )
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "document_review_changed"


@pytest.mark.asyncio
@pytest.mark.parametrize("complete_between", [False, True])
async def test_overlapping_parser_preserves_current_generation_and_review(
    client, monkeypatch, complete_between
):
    from app.security.principal import Principal
    from app.services import documents
    from tests.device_transport import open_family_cipher

    token, family, _, document_id = await review_document(client)
    url = f"/families/{family}/documents/{document_id}"
    ready, persist = pause_parsers(monkeypatch)
    principal = Principal.worker("review-test")
    async with db.SessionLocal() as first, db.SessionLocal() as second:

        async def parse(session):
            cached = await session.get(Document, uuid.UUID(document_id))
            assert cached.content_version == 7
            assert cached.extraction_reviewed_at is None
            assert cached.extraction_review_method is None
            assert (
                await documents.parse_document(session, cached.id, principal) == ParseStatus.parsed
            )
            await session.commit()

        tasks = []
        async with asyncio.timeout(5):
            try:
                tasks = [
                    asyncio.create_task(parse(session), name=name)
                    for name, session in zip(ready, (first, second), strict=True)
                ]
                # Both identity maps retain generation 7 through extraction. SQLite
                # orders writes explicitly; the PG twin proves actual lock blocking.
                await asyncio.gather(*(event.wait() for event in ready.values()))
                persist["first-parser"].set()
                await tasks[0]
                if complete_between:
                    completed = await client.patch(
                        url,
                        json={"extraction_reviewed": True, "review_version": 8},
                        headers=_auth(token),
                    )
                    assert completed.status_code == 200, completed.text
                    assert completed.json()["extraction_review_method"] == "explicit"
                persist["second-parser"].set()
                await tasks[1]
            finally:
                for event in persist.values():
                    event.set()
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async with db.SessionLocal() as observer:
        current = await observer.get(Document, uuid.UUID(document_id))
        await observer.refresh(current, ["text_ciphertext"])
        async with open_family_cipher(
            observer, current.family_id, principal, reason="verify synthetic parse"
        ) as cipher:
            assert cipher.decrypt_str(
                current.text_ciphertext, context=current.aad_context("text_ciphertext")
            ) == ("Weight 81 kg")
        if complete_between:
            assert current.extraction_reviewed_at is not None
            assert current.extraction_review_method == "explicit"
        else:
            assert current.extraction_reviewed_at is None
            assert current.extraction_review_method is None
        assert current.content_version == 8
    refused = await client.patch(
        url, json={"extraction_reviewed": True, "review_version": 7}, headers=_auth(token)
    )
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "document_review_changed"


@pytest.mark.asyncio
async def test_cached_private_parser_clears_intervening_completion(client, monkeypatch):
    from app.security.principal import Principal
    from app.services import documents

    token, family, _, document_id = await review_document(client)
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        document.exclude_from_processing = True
        await session.commit()
        assert document.extraction_reviewed_at is None
        assert document.extraction_review_method is None
        completed = await client.patch(
            f"/families/{family}/documents/{document_id}",
            json={"extraction_reviewed": True, "review_version": 7},
            headers=_auth(token),
        )
        assert completed.status_code == 200, completed.text

        def forbidden(*args, **kwargs):
            raise AssertionError("Private parsing must not open bytes or a cipher")

        monkeypatch.setattr(documents, "load_document_blob", forbidden)
        monkeypatch.setattr(documents, "open_family_cipher", forbidden)
        result = await documents.parse_document(
            session, document.id, Principal.worker("review-test")
        )
        assert result == ParseStatus.skipped
        await session.commit()
    current = (
        await client.get(f"/families/{family}/documents/{document_id}", headers=_auth(token))
    ).json()
    assert current["extraction_reviewed_at"] is None
    assert current["extraction_review_method"] is None
    assert current["extraction_review_version"] == 7


@pytest.mark.asyncio
async def test_private_review_metadata_opens_no_cipher(client, monkeypatch):
    from app.api import documents

    token, family, _, document_id = await review_document(client)
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        document.exclude_from_processing = True
        document.parse_status = ParseStatus.skipped
        await session.commit()

    def forbidden(*args, **kwargs):
        raise AssertionError("Metadata review must not open content")

    monkeypatch.setattr(documents, "open_family_cipher", forbidden)
    monkeypatch.setattr("app.services.documents.load_document_blob", forbidden)
    completed = await client.patch(
        f"/families/{family}/documents/{document_id}",
        json={"extraction_reviewed": True, "review_version": 7},
        headers=_auth(token),
    )
    assert completed.status_code == 200
    assert completed.json()["extraction_review_method"] == "explicit"
    assert completed.json()["exclude_from_processing"] is True


@pytest.mark.asyncio
async def test_reparse_queues_and_clears_both_markers_before_version_bump(client):
    from app.deps import get_dispatcher
    from app.main import app
    from app.tasks import ArqDispatcher

    token, family, member, document_id = await review_document(client)
    saved = await client.post(
        f"/families/{family}/lab-panels", json=panel_body(member, document_id), headers=_auth(token)
    )
    assert saved.status_code == 201
    url = f"/families/{family}/documents/{document_id}"
    completed = await client.patch(
        url, json={"extraction_reviewed": True, "review_version": 7}, headers=_auth(token)
    )
    assert completed.status_code == 200
    jobs = []

    class Pool:
        async def enqueue_job(self, name, *args, **kwargs):
            jobs.append(name)

    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(Pool())
    queued = await client.post(f"{url}/reparse", headers=_auth(token))
    assert queued.status_code == 200, queued.text
    assert jobs == ["ai_queue_wake"]
    assert queued.json()["parse_status"] == "pending"
    assert queued.json()["extraction_review_version"] == 7
    assert queued.json()["extraction_reviewed_at"] is None
    assert queued.json()["extraction_review_method"] is None
    refused = await client.patch(
        url, json={"extraction_reviewed": True, "review_version": 7}, headers=_auth(token)
    )
    assert refused.status_code == 409
    assert (await client.get(f"/families/{family}/lab-panels", headers=_auth(token))).json() == [
        saved.json()
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["extract", "lab-extract"])
@pytest.mark.parametrize("private", [False, True])
async def test_previews_carry_opened_version_and_never_complete(
    client, monkeypatch, operation, private
):
    from pydantic import BaseModel

    from app.api import documents

    token, family, _, document_id = await review_document(client)
    if private:
        async with db.SessionLocal() as session:
            document = await session.get(Document, uuid.UUID(document_id))
            document.exclude_from_processing = True
            await session.commit()

        def forbidden(*args, **kwargs):
            raise AssertionError("Private previews must not open a cipher or parse bytes")

        monkeypatch.setattr(documents, "open_family_cipher", forbidden)
        monkeypatch.setattr("app.services.documents.load_document_blob", forbidden)
        monkeypatch.setattr(documents, "review_candidates_isolated", forbidden)
    url = f"/families/{family}/documents/{document_id}"
    response = await client.post(f"{url}/{operation}", headers=_auth(token))
    if private:
        # A private document is refused before any cipher, blob or extraction work
        # (tests/test_private_processing.py), never answered with an empty preview.
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "private_source"
    else:
        assert response.status_code == 200, response.text
        assert response.json()["extraction_review_version"] == 7

        # An installed older reader ignores the new token and retains its payload.
        class OldPreview(BaseModel):
            member_id: uuid.UUID
            text_preview: str
            candidates: list[dict]

        old = OldPreview.model_validate(response.json())
        assert old.text_preview == "Weight 80 kg"
    current = (await client.get(url, headers=_auth(token))).json()
    assert current["extraction_reviewed_at"] is None
    assert current["extraction_review_method"] is None
    assert (await client.get(f"/families/{family}/lab-panels", headers=_auth(token))).json() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["extract", "lab-extract"])
@pytest.mark.parametrize(("scan", "status"), [("pending", 409), ("blocked", 410)])
async def test_versioned_previews_keep_scan_gate(client, operation, scan, status):
    from app.models.document import ScanStatus

    token, family, _, document_id = await review_document(client)
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        document.scan_status = ScanStatus(scan)
        await session.commit()
    response = await client.post(
        f"/families/{family}/documents/{document_id}/{operation}", headers=_auth(token)
    )
    assert response.status_code == status


@pytest.mark.asyncio
async def test_portable_archive_leaves_review_out_and_relinks_both_panels(client):
    """Review is an operational marker, not clinical data: the portable archive omits it and
    an import starts review open, while two panels from one document re-link to its copy."""
    import io
    import json
    import zipfile

    from tests.recent_auth_cases import proof_headers

    token, family, member, document_id = await review_document(client)
    async with db.SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        document.extraction_reviewed_at = STAMP
        document.extraction_review_method = "explicit"
        await session.commit()
    for n in range(2):
        saved = await client.post(
            f"/families/{family}/lab-panels",
            json=panel_body(member, document_id),
            headers={**_auth(token), "Idempotency-Key": f"review-archive-panel-000{n}"},
        )
        assert saved.status_code == 201, saved.text

    archive = await client.get(
        f"/families/{family}/archive",
        headers=await proof_headers(client, _auth(token), family),
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        rows = json.loads(z.read("data/documents.json"))
    assert [r["id"] for r in rows] == [document_id]
    assert not {k for k in rows[0] if k.startswith("extraction_review")}

    token2, family2, _ = await _ctx(client, f"review-dst-{uuid.uuid4()}@example.com")
    imported = await client.post(
        f"/families/{family2}/archive/import",
        files={"file": ("archive.zip", archive.content, "application/zip")},
        headers=_auth(token2),
    )
    assert imported.status_code == 200, imported.text
    documents = (await client.get(f"/families/{family2}/documents", headers=_auth(token2))).json()
    assert len(documents) == 1 and documents[0]["id"] != document_id
    assert documents[0]["extraction_reviewed_at"] is None
    panels = (await client.get(f"/families/{family2}/lab-panels", headers=_auth(token2))).json()
    assert [p["document_id"] for p in panels] == [documents[0]["id"]] * 2
