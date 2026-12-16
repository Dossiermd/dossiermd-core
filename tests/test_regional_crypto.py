"""Regional backups: bounded framed encryption for backup objects (synthetic data only)."""

from __future__ import annotations

import io
import os
import struct

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.backup.regional_crypto import (
    FRAME_PLAINTEXT_MAX,
    HEADER_SIZE,
    RegionalCryptoError,
    check_custody_public_key,
    decrypt_stream,
    encrypt_stream,
    open_key,
    seal_key,
)

KEY = bytes(range(32))
CONTEXT = b"set:00000000-0000-4000-8000-000000000001/database.dump"


def _encrypt(data: bytes, *, key: bytes = KEY, context: bytes = CONTEXT) -> bytes:
    out = io.BytesIO()
    encrypt_stream(io.BytesIO(data), out, key=key, context=context)
    return out.getvalue()


def _decrypt(data: bytes, *, key: bytes = KEY, context: bytes = CONTEXT) -> bytes:
    out = io.BytesIO()
    decrypt_stream(io.BytesIO(data), out, key=key, context=context)
    return out.getvalue()


def _frames(blob: bytes) -> tuple[bytes, list[bytes]]:
    header, rest, frames = blob[:HEADER_SIZE], blob[HEADER_SIZE:], []
    while rest:
        (length,) = struct.unpack(">I", rest[:4])
        frames.append(rest[: 4 + length])
        rest = rest[4 + length :]
    return header, frames


@pytest.mark.parametrize(
    "size", [0, 1, FRAME_PLAINTEXT_MAX - 1, FRAME_PLAINTEXT_MAX, FRAME_PLAINTEXT_MAX + 1]
)
def test_round_trip_including_zero_bytes_and_frame_edges(size):
    data = os.urandom(size)
    out = io.BytesIO()
    written, digest = encrypt_stream(io.BytesIO(data), out, key=KEY, context=CONTEXT)
    blob = out.getvalue()
    assert written == len(blob)
    import hashlib

    assert digest == hashlib.sha256(blob).hexdigest()
    plain = io.BytesIO()
    count, plain_digest = decrypt_stream(io.BytesIO(blob), plain, key=KEY, context=CONTEXT)
    assert plain.getvalue() == data
    assert count == size
    assert plain_digest == hashlib.sha256(data).hexdigest()


def test_sentinel_plaintext_absent_from_ciphertext():
    sentinel = b"alex.synthetic@example.invalid Synthetic Title Sentinel"
    assert sentinel not in _encrypt(sentinel * 50)


def test_two_objects_under_one_key_never_share_keystream():
    a, b = _encrypt(b"\x00" * 64), _encrypt(b"\x00" * 64)
    assert a != b


@pytest.mark.parametrize(
    "mutate",
    [
        "wrong_key",
        "wrong_context",
        "bit_flip",
        "truncated_mid_frame",
        "missing_final",
        "reordered",
        "duplicated",
        "trailing",
        "header",
        "oversized_length",
        "final_then_more",
    ],
)
def test_tampering_is_refused(mutate):
    blob = _encrypt(os.urandom(FRAME_PLAINTEXT_MAX * 2 + 10))
    header, frames = _frames(blob)
    key, context = KEY, CONTEXT
    if mutate == "wrong_key":
        key = bytes(32)
    elif mutate == "wrong_context":
        context = CONTEXT + b"x"
    elif mutate == "bit_flip":
        blob = blob[:-5] + bytes([blob[-5] ^ 1]) + blob[-4:]
    elif mutate == "truncated_mid_frame":
        blob = blob[:-7]
    elif mutate == "missing_final":
        blob = header + b"".join(frames[:-1])
    elif mutate == "reordered":
        blob = header + frames[1] + frames[0] + frames[2]
    elif mutate == "duplicated":
        blob = header + frames[0] + frames[0] + frames[1] + frames[2]
    elif mutate == "trailing":
        blob = blob + b"\x00"
    elif mutate == "header":
        blob = b"X" + blob[1:]
    elif mutate == "oversized_length":
        blob = header + struct.pack(">I", FRAME_PLAINTEXT_MAX + 17) + b"\x00" * 8
    elif mutate == "final_then_more":
        # A complete one-object stream followed by a valid-looking frame of another.
        other = _encrypt(b"y")
        blob = _encrypt(b"x") + _frames(other)[1][0]
    with pytest.raises(RegionalCryptoError):
        _decrypt(blob, key=key, context=context)


def test_frame_length_is_capped_before_allocation(monkeypatch):
    header = _encrypt(b"")[:HEADER_SIZE]
    blob = header + struct.pack(">I", 0xFFFFFFFF)

    class Guard(io.BytesIO):
        def read(self, n=-1):
            assert n is None or n < 0 or n <= FRAME_PLAINTEXT_MAX + 16 + 4 + HEADER_SIZE
            return super().read(n)

    with pytest.raises(RegionalCryptoError):
        decrypt_stream(Guard(blob), io.BytesIO(), key=KEY, context=CONTEXT)


def test_short_or_wrong_size_key_refused():
    with pytest.raises(RegionalCryptoError):
        _encrypt(b"x", key=b"short")


def _rsa(bits: int) -> tuple[bytes, bytes]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=bits)
    return (
        private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ),
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


def test_seal_and_open_with_3072_bit_custody_key():
    public, private = _rsa(3072)
    sealed = seal_key(public, KEY)
    assert KEY not in sealed
    assert open_key(private, sealed) == KEY
    other_public, other_private = _rsa(3072)
    with pytest.raises(RegionalCryptoError):
        open_key(other_private, sealed)


def test_weak_custody_key_refused():
    public, _ = _rsa(2048)
    with pytest.raises(RegionalCryptoError):
        seal_key(public, KEY)
    with pytest.raises(RegionalCryptoError):
        check_custody_public_key(public)


def test_a_private_key_or_garbage_is_not_a_custody_public_key():
    public, private = _rsa(3072)
    check_custody_public_key(public)
    for bad in (private, b"not a key", b""):
        with pytest.raises(RegionalCryptoError):
            check_custody_public_key(bad)
