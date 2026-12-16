"""Installed-client password prompts keep their session and PAT envelopes."""

import pytest

from tests.upload_harness import encrypted_zip
from tests.upload_harness import upload_harness as upload_harness

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("entry", ["session", "pat"])
@pytest.mark.parametrize("case", ["zip_missing", "pdf_missing", "pdf_incorrect"])
async def test_original_password_prompt_contract(upload_harness, entry, case):
    from tests.test_document_password import _encrypted_pdf

    harness = upload_harness
    zipped = case == "zip_missing"
    raw = encrypted_zip() if zipped else _encrypted_pdf("correct")
    part = (
        ("protected.zip", raw, "application/zip")
        if zipped
        else ("protected.pdf", raw, "application/pdf")
    )
    before = await harness.stored_snapshot()
    response = await harness.upload(
        part, entry=entry, password="wrong" if case == "pdf_incorrect" else None
    )
    assert response.status_code == 422, response.text
    code = "password_incorrect" if case == "pdf_incorrect" else "password_required"
    assert response.json() == (
        {"detail": code}
        if entry == "session"
        else {"error": {"code": "validation_error", "message": code}}
    )
    assert await harness.stored_snapshot() == before
    assert harness.effect_counts() == {"store": 0, "scan": 0, "parse": 0}
