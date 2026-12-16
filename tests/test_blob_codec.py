"""Blob at-rest compression codec (app/services/blob_codec.py).

Runs with NO DB/Redis (like test_crypto.py): pure bytes in/out plus a round-trip
through FamilyCipher to prove compress-before-encrypt / decrypt-before-decompress.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from app.security.envelope import FamilyCipher, generate_dek
from app.services import blob_codec
from app.services.blob_codec import _MAGIC, compress_blob, decompress_blob

# Highly compressible: repeated text (a stand-in for a text/CSV/XML/uncompressed-DICOM blob).
COMPRESSIBLE = b"the quick brown fox jumps over the lazy dog. " * 5000
# Incompressible: random bytes (a stand-in for JPEG/PNG/zip/compressed-PDF content).
INCOMPRESSIBLE = os.urandom(200_000)


def test_compressible_round_trips_and_shrinks() -> None:
    packed = compress_blob(COMPRESSIBLE)
    assert packed.startswith(_MAGIC)
    assert len(packed) < len(COMPRESSIBLE)  # actually saved space
    assert decompress_blob(packed) == COMPRESSIBLE


def test_incompressible_is_stored_verbatim() -> None:
    # Random data can't shrink; the codec must store it raw (never larger, no magic).
    packed = compress_blob(INCOMPRESSIBLE)
    assert packed == INCOMPRESSIBLE
    assert not packed.startswith(_MAGIC)
    assert decompress_blob(packed) == INCOMPRESSIBLE


def test_legacy_bytes_pass_through_unchanged() -> None:
    # A blob written before compression existed has no magic prefix — decode is a no-op.
    legacy = b"%PDF-1.7 some legacy uncompressed document bytes"
    assert decompress_blob(legacy) == legacy


def test_empty_bytes() -> None:
    assert compress_blob(b"") == b""
    assert decompress_blob(b"") == b""


def test_magic_collision_on_non_zstd_bytes_returns_unchanged() -> None:
    # Astronomically unlikely, but a raw blob that starts with the magic yet isn't a valid
    # zstd frame must still read back byte-for-byte (decompress falls back to the raw bytes).
    hostile = _MAGIC + b"this is not a zstd frame"
    assert decompress_blob(hostile) == hostile


def test_disabled_flag_skips_compression(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(blob_codec, "get_settings", lambda: SimpleNamespace(blob_compression=False))
    # Even a highly compressible blob is stored raw when the operator disabled compression...
    assert compress_blob(COMPRESSIBLE) == COMPRESSIBLE
    # ...but a read still transparently handles blobs compressed while it was enabled.
    monkeypatch.undo()
    assert decompress_blob(compress_blob(COMPRESSIBLE)) == COMPRESSIBLE


# Named ids: INCOMPRESSIBLE is random, so an id derived from the bytes differs in every process —
# and pytest-xdist refuses a run whose workers collected different test ids.
@pytest.mark.parametrize(
    "data",
    [COMPRESSIBLE, INCOMPRESSIBLE, b"", b"small"],
    ids=["compressible", "incompressible", "empty", "small"],
)
def test_end_to_end_through_family_cipher(data: bytes) -> None:
    # The real call shape at every producer/consumer: compress -> encrypt, decrypt -> decompress.
    cipher = FamilyCipher(family_id="fam-1", _dek=bytearray(generate_dek()))
    ctx = b"document:abc"
    blob = cipher.encrypt(compress_blob(data), context=ctx)
    assert decompress_blob(cipher.decrypt(blob, context=ctx)) == data


def test_legacy_ciphertext_reads_without_compression() -> None:
    # A blob encrypted the OLD way (no compression) must still decode after the change:
    # decrypt yields the raw plaintext, decompress_blob sees no magic and passes it through.
    cipher = FamilyCipher(family_id="fam-1", _dek=bytearray(generate_dek()))
    ctx = b"member-photo:xyz"
    legacy_blob = cipher.encrypt(COMPRESSIBLE, context=ctx)  # no compress_blob()
    assert decompress_blob(cipher.decrypt(legacy_blob, context=ctx)) == COMPRESSIBLE


# The bounded public read never trusts a frame's declared size.
def test_bounded_decompress_returns_content_within_the_bound() -> None:
    packed = compress_blob(COMPRESSIBLE)
    assert decompress_blob(packed, max_output_bytes=len(COMPRESSIBLE)) == COMPRESSIBLE


@pytest.mark.parametrize("declared", [True, False])
def test_bounded_decompress_refuses_excess_whatever_the_frame_header_says(declared) -> None:
    import zstandard

    compressor = zstandard.ZstdCompressor(write_content_size=declared)
    packed = _MAGIC + compressor.compress(COMPRESSIBLE)
    with pytest.raises(blob_codec.BlobTooLargeError):
        decompress_blob(packed, max_output_bytes=len(COMPRESSIBLE) - 1)


def test_bounded_raw_and_collision_bytes_never_fall_through() -> None:
    with pytest.raises(blob_codec.BlobTooLargeError):
        decompress_blob(INCOMPRESSIBLE, max_output_bytes=len(INCOMPRESSIBLE) - 1)
    collision = _MAGIC + b"not a zstd frame at all"
    assert decompress_blob(collision, max_output_bytes=len(collision)) == collision
    with pytest.raises(blob_codec.BlobTooLargeError):
        decompress_blob(collision, max_output_bytes=len(collision) - 1)
    # Unbounded callers keep their behaviour.
    assert decompress_blob(collision) == collision
