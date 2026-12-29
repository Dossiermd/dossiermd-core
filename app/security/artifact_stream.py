"""One long file sealed in pieces, so that neither side holds it in memory.

Layout: ``MAGIC (8) || salt (16) || frame...``. Every frame is ``FRAME`` bytes of plaintext
sealed with AES-256-GCM, except the last, which may be shorter (an empty file is one empty
frame). The key is HKDF-SHA256 of the caller's one-use key with the salt, bound to ``context``.
A frame's nonce is its index, and its AAD holds the context, the index and whether it is the
last one. So a frame that was changed, moved, left out, repeated or taken from another file, and
a file that was cut short or added to, all fail to open.
"""

from __future__ import annotations

import os
from typing import IO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"DMSTRM\x00\x01"
FRAME = 1 << 20
_SALT = 16
_TAG = 16


def _cipher(key: bytes, salt: bytes, context: bytes) -> AESGCM:
    if len(key) != 32:
        raise ValueError("key must be 32 bytes")
    info = b"dm-artifact-stream-v1|" + context
    return AESGCM(HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(key))


def _bound(context: bytes, index: int, last: bool) -> tuple[bytes, bytes]:
    """The nonce and the AAD of one frame."""
    number = index.to_bytes(8, "big")
    return b"\x00" * 4 + number, context + b"|" + number + (b"\x01" if last else b"\x00")


def seal_stream(key: bytes, source: IO[bytes], sink: IO[bytes], *, context: bytes) -> None:
    """Seal ``source`` from its current position into ``sink``. ``key`` must be a fresh one,
    and ``source`` a file whose ``read`` returns less than it was asked for only at the end."""
    salt = os.urandom(_SALT)
    cipher = _cipher(key, salt, context)
    sink.write(MAGIC + salt)
    index, piece = 0, source.read(FRAME)
    while True:
        following = source.read(FRAME) if len(piece) == FRAME else b""
        nonce, aad = _bound(context, index, not following)
        sink.write(cipher.encrypt(nonce, piece, aad))
        if not following:
            return
        index, piece = index + 1, following


def open_stream(key: bytes, source: IO[bytes], sink: IO[bytes], *, context: bytes) -> None:
    """Open what :func:`seal_stream` wrote, or raise ``InvalidTag``. ``sink`` holds verified
    pieces of an unverified whole until this returns: release nothing from it before then."""
    header = source.read(len(MAGIC) + _SALT)
    if len(header) != len(MAGIC) + _SALT or not header.startswith(MAGIC):
        raise InvalidTag("not a sealed file")
    cipher = _cipher(key, header[len(MAGIC) :], context)
    index, piece = 0, source.read(FRAME + _TAG)
    while True:
        if len(piece) < _TAG:
            raise InvalidTag("a sealed file was cut short")
        following = source.read(FRAME + _TAG)
        nonce, aad = _bound(context, index, not following)
        sink.write(cipher.decrypt(nonce, piece, aad))
        if not following:
            return
        index, piece = index + 1, following
