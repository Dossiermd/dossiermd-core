"""The offline unlock page (``viewer/unlock/``) reads what ``archive_crypto`` writes.

``tests/fixtures/archive_unlock_v1.json`` holds archives wrapped by the real writer with a pinned
salt and nonce prefix; ``viewer/scripts/unlock-archive.test.ts`` opens the same ones. A change to the
wrapper fails here first, because every page already handed out would stop working.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path
from urllib.parse import quote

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
    passphrase = archive_crypto.passphrase_from_header(case["header"])
    assert passphrase == case["typed"]
    assert archive_crypto.canonical_passphrase(passphrase) == case["key_text"]
    wrapped = _wrap(plain, archive_crypto._derive(passphrase, SALT), monkeypatch)
    assert base64.b64encode(wrapped).decode() == case["wrapped"]

    opened = io.BytesIO()
    archive_crypto.unwrap_stream(io.BytesIO(wrapped), opened, passphrase)
    assert opened.getvalue() == plain


@pytest.mark.parametrize("typed", [*FIXTURE["long_enough"], "\ufdfa", "\U0001f600" * 256])
def test_accepted_passphrases(typed):
    assert archive_crypto.passphrase_from_header(quote(typed, safe="")) == typed


@pytest.mark.parametrize(
    "header",
    [
        *(quote(typed, safe="") for typed in FIXTURE["too_short"]),
        quote("\U0001f600" * 257, safe=""),
        # Not percent-encoded UTF-8: a plus for a space, raw text, broken escapes, a lone surrogate.
        "abc+defgh",
        "abc defgh",
        "caf\u00e9 du matin",
        "%zzabcdefgh",
        "abcdefgh%4",
        "%C3abcdefgh",
        "%ED%A0%80abcdefgh",
        # Control characters and one no Unicode version has assigned.
        "abcd%00efgh",
        "abcd%09efgh",
        "abcd%0Aefgh",
        quote("abcdefgh\u0378", safe=""),
    ],
)
def test_refused_passphrases(header):
    with pytest.raises(archive_crypto.ArchivePassphraseError):
        archive_crypto.passphrase_from_header(header)


def test_opening_accepts_a_character_newer_than_this_unicode_version():
    """An app on a newer device protects its archive itself; the import must still open it."""
    header = quote("abcdefgh\u0378", safe="")
    assert archive_crypto.passphrase_from_header(header, new=False) == "abcdefgh\u0378"


@pytest.mark.parametrize("case", FIXTURE["sizes"], ids=lambda case: str(case["plain_bytes"]))
def test_frame_boundaries(case, monkeypatch):
    """The page's tests build these files themselves and compare the same digests."""
    size = case["plain_bytes"]
    plain = (bytes(range(251)) * (size // 251 + 1))[:size]
    wrapped = _wrap(plain, bytes.fromhex(FIXTURE["size_key"]), monkeypatch)
    assert hashlib.sha256(wrapped).hexdigest() == case["wrapped_sha256"]
