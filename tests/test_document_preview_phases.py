"""Interactive extraction reads stored text only; it has no parser phase to release.

Previously a NULL-text preview took a parser reservation and extracted on the fly; this
file pinned that phase's lock release and stale-output fence. The phase no longer exists:
a missing extraction refuses with ``extraction_not_ready`` and privacy/scan refusals keep
their precedence, with no parser call in any case. The candidate runner's own unlocked
phase and generation recheck stay covered by ``test_document_review_crypto_merge.py``.
"""

import uuid

import pytest
from sqlalchemy import update

from app import db
from app.models.document import Document
from app.services import documents
from tests.test_documents import _auth, _ctx, _upload_bytes

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("endpoint", ["extract", "lab-extract"])
@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ("unchanged", 409, "extraction_not_ready"),
        ("private", 409, "private_source"),
        ("blocked", 410, None),
    ],
)
async def test_null_text_preview_never_parses_and_keeps_refusal_precedence(
    client, monkeypatch, endpoint, change, status, code
):
    token, family, member = await _ctx(client, "preview-phase@example.com")
    uploaded = await _upload_bytes(
        client, token, family, member, "synthetic.txt", b"Weight: 70 kg", "text/plain"
    )
    assert uploaded.status_code == 201
    document_id = uuid.UUID(uploaded.json()[0]["id"])
    values = {"text_ciphertext": None}
    if change == "private":
        values["exclude_from_processing"] = True
    elif change == "blocked":
        values["scan_status"] = "blocked"
    async with db.SessionLocal() as session:
        await session.execute(update(Document).where(Document.id == document_id).values(**values))
        await session.commit()

    async def forbidden(*args, **kwargs):
        raise AssertionError("a preview must never extract text on demand")

    monkeypatch.setattr(documents, "extract_text_isolated", forbidden)
    monkeypatch.setattr(documents, "parse_document_isolated", forbidden)
    response = await client.post(
        f"/families/{family}/documents/{document_id}/{endpoint}", headers=_auth(token)
    )
    assert response.status_code == status, response.text
    if code is not None:
        assert response.json()["detail"]["code"] == code
    assert "70" not in response.text
