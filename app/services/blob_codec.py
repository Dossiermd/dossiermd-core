"""Transparent at-rest compression for large encrypted blobs.

**Compression MUST precede encryption.** A correct cipher's output is indistinguishable
from random noise (maximum entropy), so ciphertext does not compress — the only place
redundancy exists is the *plaintext*. So the flow is ``raw -> compress -> encrypt -> store``
(the same rule ``measurement_codec`` already follows for device time-series chunks).

Everything here operates *inside* the encrypt→decrypt envelope: a file's family cipher
encrypts the COMPRESSED bytes, and readers decompress after decrypting. Because compression
lives entirely within the plaintext the cipher sees, every path that copies ciphertext
opaquely — the encrypted backup archive (``app/backup/archive.py``) and DEK rotation
(``app/security/rotation.py``) — needs **no** changes: it round-trips the compressed-then-
encrypted bytes unchanged. Only the true producers (upload/import) and the true consumers
of the raw file bytes (download, parse, share-link serve, portable export) call these helpers.

**Self-describing framing — no schema/column change.** A compressed plaintext is prefixed
with an 8-byte magic; :func:`decompress_blob` strips it and zstd-decompresses. A blob that
was NOT compressed (all legacy data, or content that didn't shrink) is stored verbatim and
decompresses to itself. The magic is long enough that a raw file coincidentally starting
with it is astronomically unlikely (~2⁻⁶⁴), and even then decode only decompresses when the
following bytes are a valid zstd frame — otherwise it returns the bytes unchanged. So a read
is always correct whether or not a given blob was ever compressed, which is what makes this
safe to roll out (and to toggle off) without migrating existing data.

**Opportunistic.** The compressed form is kept only when it is actually smaller, so an
already-compressed input (JPEG/PNG, most PDFs, zip/office docs, compressed DICOM) is stored
raw and costs only a single discarded compression pass.
"""

from __future__ import annotations

import zstandard

from app.config import get_settings

# 8-byte marker prefixed to a compressed plaintext. Deliberately not a prefix any real file
# format starts with; long enough that a raw blob coincidentally leading with it is ~2⁻⁶⁴.
_MAGIC = b"\x00dmZstd\x00"

# zstd level for at-rest blobs: a one-time write cost, so favour ratio a little over speed
# while staying fast (~level 10 ≈ tens of MB/s, still well within the CPU budget offloaded
# to a thread on the upload path). measurement_codec uses the default (3) for hot chunking;
# here the blob is written once and read rarely, so a higher level pays off.
_LEVEL = 10

# Hard ceiling on a single decompressed blob — defence-in-depth against a decompression bomb.
# Forging a compressed blob requires the family DEK (the magic + frame live inside the
# ciphertext), so a bomb implies key compromise; this cap just bounds our own worst case and
# comfortably exceeds any real upload (max_upload_mb is tens of MB).
_MAX_DECOMPRESSED = 1024 * 1024 * 1024  # 1 GiB


def compress_blob(raw: bytes) -> bytes:
    """Compress a plaintext blob before it is encrypted, opportunistically.

    Returns the self-describing compressed form (``magic || zstd-frame``) only when it is
    strictly smaller than the input; otherwise returns ``raw`` unchanged. Gated by
    ``DM_BLOB_COMPRESSION`` (default on) — when off, always returns ``raw``. Empty input is
    returned as-is. The result is what should be handed to ``FamilyCipher.encrypt``.
    """
    if not raw or not get_settings().blob_compression:
        return raw
    packed = _MAGIC + zstandard.ZstdCompressor(level=_LEVEL).compress(raw)
    # Keep the compressed form only if it actually saved space (already-compressed inputs
    # grow slightly under zstd + the magic — store those verbatim).
    return packed if len(packed) < len(raw) else raw


class BlobTooLargeError(ValueError):
    """A bounded read produced (or would produce) more bytes than its caller allows."""


def _bounded_decompress(frame: bytes, limit: int) -> bytes:
    # Stream-read at most limit + 1 bytes: a frame header's declared content size is
    # never trusted to pass (or fail) the ceiling on its own.
    reader = zstandard.ZstdDecompressor().stream_reader(frame, read_across_frames=True)
    chunks: list[bytes] = []
    remaining = limit + 1
    with reader:
        while remaining > 0:
            chunk = reader.read(min(remaining, 1024 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    data = b"".join(chunks)
    if len(data) > limit:
        raise BlobTooLargeError("decompressed blob exceeds its bound")
    return data


def decompress_blob(data: bytes, *, max_output_bytes: int | None = None) -> bytes:
    """Reverse :func:`compress_blob`: the plaintext just produced by ``FamilyCipher.decrypt``.

    A blob without the magic prefix (legacy data, or content that wasn't compressed) is
    returned unchanged. A magic-prefixed blob is zstd-decompressed under a hard size bound;
    if that fails (an impossibly-rare magic collision on non-zstd bytes), the original bytes
    are returned so the read still yields the true content.

    ``max_output_bytes`` (public capability reads) bounds BOTH a raw blob's length and the
    actual decompressed output, raising :class:`BlobTooLargeError` on excess. A size-limit
    failure never falls through to the magic-collision fallback.
    """
    if max_output_bytes is not None and max_output_bytes < 0:
        raise ValueError("max_output_bytes must not be negative")
    if not data.startswith(_MAGIC):
        if max_output_bytes is not None and len(data) > max_output_bytes:
            raise BlobTooLargeError("blob exceeds its bound")
        return data
    if max_output_bytes is not None:
        try:
            return _bounded_decompress(
                data[len(_MAGIC) :], min(max_output_bytes, _MAX_DECOMPRESSED)
            )
        except zstandard.ZstdError:
            if len(data) > max_output_bytes:
                raise BlobTooLargeError("blob exceeds its bound") from None
            return data
    try:
        return zstandard.ZstdDecompressor().decompress(
            data[len(_MAGIC) :], max_output_size=_MAX_DECOMPRESSED
        )
    except zstandard.ZstdError:
        return data


__all__ = ["BlobTooLargeError", "compress_blob", "decompress_blob"]
