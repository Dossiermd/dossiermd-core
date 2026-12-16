"""The lower raw-file cap retains structured refusal semantics."""

import pytest

from tests.upload_harness import upload_harness as upload_harness

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("entry", ["session", "pat"])
async def test_raw_cap_fast_rejection_has_parser_code(upload_harness, monkeypatch, entry):
    harness = upload_harness
    monkeypatch.setattr(harness.settings, "max_upload_mb", 26)
    before = await harness.stored_snapshot()
    response = await harness.upload(
        ("opaque.bin", b"x" * (26 * 1024**2), "application/octet-stream"), entry=entry
    )
    assert response.status_code == 413
    body = response.json()
    detail = body.get("detail", body.get("error"))
    assert isinstance(detail, dict), detail
    assert detail["code"] == "input_limit_exceeded"
    assert await harness.stored_snapshot() == before
    assert harness.effect_counts() == {"store": 0, "scan": 0, "parse": 0}
