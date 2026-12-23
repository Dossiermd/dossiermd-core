"""The lower raw-file cap retains structured refusal semantics."""

import uuid

import pytest

from app.services.parser_client import preparation_header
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


@pytest.mark.parametrize(
    ("upload_mb", "unpacked_mb", "zip_files"), [(25, 100, 200), (5, 40, 20), (60, 500, 900)]
)
async def test_usage_states_the_limits_an_upload_is_held_to(
    upload_harness, monkeypatch, upload_mb, unpacked_mb, zip_files
):
    harness = upload_harness
    monkeypatch.setattr(harness.settings, "max_upload_mb", upload_mb)
    monkeypatch.setattr(harness.settings, "max_unpacked_mb", unpacked_mb)
    monkeypatch.setattr(harness.settings, "max_zip_files", zip_files)
    usage = await harness.client.get(
        f"/families/{harness.family_id}/usage", headers=harness.headers()
    )
    held_to = preparation_header(uuid.uuid4(), 1).limits
    assert usage.json()["upload_limits"] == {
        "file_bytes": held_to.input_file_bytes,
        "total_bytes": held_to.input_total_bytes,
        "files": held_to.max_files,
    }
