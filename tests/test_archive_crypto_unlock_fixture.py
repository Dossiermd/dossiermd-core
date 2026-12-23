"""The offline unlock page (``viewer/unlock/``) reads what ``archive_crypto`` writes.

``tests/fixtures/archive_unlock_v1.json`` holds archives wrapped by the real writer with a pinned
salt and nonce prefix; ``viewer/unlock/unwrap.test.ts`` opens the same ones. A change to the
wrapper fails here first, because every page already handed out would stop working.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path

import pytest

from app.export import archive_crypto

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "archive_unlock_v1.json").read_text(encoding="utf-8")
)
SALT = bytes.fromhex(FIXTURE["salt"])
PREFIX = bytes.fromhex(FIXTURE["nonce_prefix"])


def _wrap(plain: bytes, key: bytes, monkeypatch: pytest.MonkeyPatch) -> bytes:
    monkeypatch.setattr(archive_crypto.os, "urandom", lambda n: PREFIX[:n])
    out = io.BytesIO()
    with archive_crypto.PreparedArchiveKey(SALT, bytearray(key)) as prepared:
        archive_crypto.wrap_stream_prepared(io.BytesIO(plain), out, prepared)
    return out.getvalue()


@pytest.mark.parametrize("case", FIXTURE["archives"], ids=lambda case: case["name"])
def test_the_writer_still_makes_the_archives_the_page_opens(case, monkeypatch):
    plain = base64.b64decode(FIXTURE["zip"])
    wrapped = _wrap(plain, archive_crypto._derive(case["server_passphrase"], SALT), monkeypatch)
    assert base64.b64encode(wrapped).decode() == case["wrapped"]

    opened = io.BytesIO()
    archive_crypto.unwrap_stream(io.BytesIO(wrapped), opened, case["server_passphrase"])
    assert opened.getvalue() == plain


@pytest.mark.parametrize("case", FIXTURE["sizes"], ids=lambda case: str(case["plain_bytes"]))
def test_frame_boundaries(case, monkeypatch):
    """The page's tests build these files themselves and compare the same digests."""
    size = case["plain_bytes"]
    plain = (bytes(range(251)) * (size // 251 + 1))[:size]
    wrapped = _wrap(plain, bytes.fromhex(FIXTURE["size_key"]), monkeypatch)
    assert hashlib.sha256(wrapped).hexdigest() == case["wrapped_sha256"]
