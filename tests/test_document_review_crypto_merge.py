"""Versioned review stays fenced across the parser's unlocked preparation phase."""

import uuid

import pytest

from app import db
from app.models.document import Document, ParseStatus
from app.security.principal import Principal
from app.services import documents
from app.services.sandbox import ParsedDocument
from tests.test_document_review import review_document
from tests.test_documents import _auth


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_review_completed_during_parse_is_not_overwritten(client, monkeypatch, failed):
    token, family, _, document_id = await review_document(client)
    url = f"/families/{family}/documents/{document_id}"

    async def prepare(*args, **kwargs):
        completed = await client.patch(
            url, json={"extraction_reviewed": True, "review_version": 7}, headers=_auth(token)
        )
        assert completed.status_code == 200, completed.text
        if failed:
            raise ValueError("synthetic parse failure")
        return ParsedDocument(text="Weight 82 kg")

    monkeypatch.setattr(documents, "parse_document_isolated", prepare)
    async with db.SessionLocal() as session:
        result = await documents.parse_document(
            session, uuid.UUID(document_id), Principal.worker("review-merge-test")
        )
        assert result == ParseStatus.parsed
        await session.commit()
    current = (await client.get(url, headers=_auth(token))).json()
    assert current["extraction_review_version"] == 7
    assert current["extraction_review_method"] == "explicit"
    assert current["extraction_reviewed_at"] is not None
    assert current["extracted_count"] == 11
    preview = await client.post(f"{url}/extract", headers=_auth(token))
    assert preview.status_code == 200, preview.text
    assert preview.json()["text_preview"] == "Weight 80 kg"
    assert preview.json()["extraction_review_version"] == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["extract", "lab-extract"])
@pytest.mark.parametrize("stored_text", [True, False])
async def test_review_preview_rechecks_generation_after_preparation(
    client, monkeypatch, operation, stored_text
):
    from app.api import documents as document_api

    token, family, _, document_id = await review_document(client)
    if not stored_text:
        async with db.SessionLocal() as session:
            document = await session.get(Document, uuid.UUID(document_id))
            document.text_ciphertext = None
            await session.commit()

    real = document_api.review_candidates_isolated

    async def prepare(text, *args, **kwargs):
        assert text == "Weight 80 kg"
        async with db.SessionLocal() as session:
            document = await session.get(Document, uuid.UUID(document_id))
            document.content_version = 8
            await session.commit()
        return await real(text, *args, **kwargs)

    # The only preparation left is the candidate merge over STORED text; a NULL
    # extraction refuses before it, so it is never reached.
    monkeypatch.setattr(document_api, "review_candidates_isolated", prepare)
    response = await client.post(
        f"/families/{family}/documents/{document_id}/{operation}", headers=_auth(token)
    )
    assert response.status_code == 409, response.text
    if stored_text:
        assert response.json()["detail"] == "The document changed. Please open it again."
    else:
        assert response.json()["detail"]["code"] == "extraction_not_ready"


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize("operation", ["extract", "lab-extract"])
async def test_review_rechecks_generation_after_candidate_runner(client, monkeypatch, operation):
    from app.api import documents as document_api

    token, family, _, document_id = await review_document(client)
    original = document_api.review_candidates_isolated

    async def candidates(*args, **kwargs):
        result = await original(*args, **kwargs)
        async with db.SessionLocal() as session:
            document = await session.get(Document, uuid.UUID(document_id))
            document.content_version += 1
            await session.commit()
        return result

    monkeypatch.setattr(document_api, "review_candidates_isolated", candidates)
    response = await client.post(
        f"/families/{family}/documents/{document_id}/{operation}", headers=_auth(token)
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "The document changed. Please open it again."
