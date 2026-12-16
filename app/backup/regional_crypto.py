"""Bounded framed encryption for regional backup objects.

Each object is ``HEADER`` (magic + 16 random object bytes) followed by frames of
``uint32 ciphertext length || AES-256-GCM ciphertext``. A per-object subkey is derived with
HKDF-SHA256 from the object's random 32-byte data key, the object salt and the caller's
context (the object's key in the backup bucket). Each frame's nonce is its
index; the AAD binds header, index and a final flag. Decryption refuses a frame length over
``FRAME_PLAINTEXT_MAX + 16`` BEFORE allocating, and any bad, truncated, reordered,
duplicated, missing-final or trailing frame. Callers write decrypted output only to private
storage and treat it as unauthenticated until the call returns.

``archive_crypto.unwrap_stream`` is deliberately not reused: its header, associated data and
phrase KDF are a different format, and random data keys need no phrase KDF.
"""

from __future__ import annotations

import hashlib
import os
import struct
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"DMRB\x01\x00\x00\x00"
SALT_SIZE = 16
HEADER_SIZE = len(MAGIC) + SALT_SIZE
FRAME_PLAINTEXT_MAX = 1024 * 1024
TAG_SIZE = 16
FRAME_CIPHERTEXT_MAX = FRAME_PLAINTEXT_MAX + TAG_SIZE
KEY_SIZE = 32
CUSTODY_MIN_BITS = 3072
_LENGTH = struct.Struct(">I")


class RegionalCryptoError(ValueError):
    """Fixed-code refusal; never carries key material or plaintext."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _subkey(key: bytes, salt: bytes, context: bytes) -> AESGCM:
    if len(key) != KEY_SIZE:
        raise RegionalCryptoError("regional_key_invalid")
    derived = HKDF(
        algorithm=hashes.SHA256(),
        length=KEY_SIZE,
        salt=salt,
        info=b"dossiermd-regional\x00" + context,
    ).derive(key)
    return AESGCM(derived)


def _nonce(index: int) -> bytes:
    return index.to_bytes(12, "big")


def _aad(header: bytes, index: int, final: bool) -> bytes:
    return header + index.to_bytes(8, "big") + (b"\x01" if final else b"\x00")


def _read_exact(src: BinaryIO, size: int) -> bytes:
    chunks, remaining = [], size
    while remaining:
        chunk = src.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def encrypt_stream(src: BinaryIO, dst: BinaryIO, *, key: bytes, context: bytes) -> tuple[int, str]:
    """Encrypt ``src`` to ``dst``; returns (ciphertext bytes written, ciphertext SHA-256)."""
    header = MAGIC + os.urandom(SALT_SIZE)
    aead = _subkey(key, header[len(MAGIC) :], context)
    digest = hashlib.sha256(header)
    dst.write(header)
    written = len(header)
    index = 0
    current = _read_exact(src, FRAME_PLAINTEXT_MAX)
    while True:
        following = (
            _read_exact(src, FRAME_PLAINTEXT_MAX) if len(current) == FRAME_PLAINTEXT_MAX else b""
        )
        final = not following
        sealed = aead.encrypt(_nonce(index), current, _aad(header, index, final))
        frame = _LENGTH.pack(len(sealed)) + sealed
        dst.write(frame)
        digest.update(frame)
        written += len(frame)
        if final:
            return written, digest.hexdigest()
        current, index = following, index + 1


def decrypt_stream(src: BinaryIO, dst: BinaryIO, *, key: bytes, context: bytes) -> tuple[int, str]:
    """Authenticate and decrypt; returns (plaintext bytes, plaintext SHA-256)."""
    header = _read_exact(src, HEADER_SIZE)
    if len(header) != HEADER_SIZE or not header.startswith(MAGIC):
        raise RegionalCryptoError("regional_header_invalid")
    aead = _subkey(key, header[len(MAGIC) :], context)
    digest = hashlib.sha256()
    total = index = 0
    while True:
        raw = _read_exact(src, _LENGTH.size)
        if len(raw) != _LENGTH.size:
            raise RegionalCryptoError("regional_truncated")
        (length,) = _LENGTH.unpack(raw)
        if length < TAG_SIZE or length > FRAME_CIPHERTEXT_MAX:
            raise RegionalCryptoError("regional_frame_length")
        sealed = _read_exact(src, length)
        if len(sealed) != length:
            raise RegionalCryptoError("regional_truncated")
        final = False
        try:
            plain = aead.decrypt(_nonce(index), sealed, _aad(header, index, False))
        except InvalidTag:
            try:
                plain = aead.decrypt(_nonce(index), sealed, _aad(header, index, True))
            except InvalidTag:
                raise RegionalCryptoError("regional_frame_invalid") from None
            final = True
        dst.write(plain)
        digest.update(plain)
        total += len(plain)
        if final:
            if src.read(1):
                raise RegionalCryptoError("regional_trailing_data")
            return total, digest.hexdigest()
        if len(plain) != FRAME_PLAINTEXT_MAX:
            raise RegionalCryptoError("regional_frame_invalid")
        index += 1


def _public(public_pem: bytes) -> rsa.RSAPublicKey:
    try:
        key = serialization.load_pem_public_key(public_pem)
    except (ValueError, TypeError):
        raise RegionalCryptoError("custody_key_invalid") from None
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < CUSTODY_MIN_BITS:
        raise RegionalCryptoError("custody_key_invalid")
    return key


_OAEP = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)


def check_custody_public_key(public_pem: bytes) -> None:
    """Raise ``RegionalCryptoError`` unless ``public_pem`` is an RSA public key of ≥3072 bits."""
    _public(public_pem)


def seal_key(public_pem: bytes, key: bytes) -> bytes:
    """RSA-OAEP-SHA256 seal of a 32-byte data key to the owner's ≥3072-bit custody key."""
    if len(key) != KEY_SIZE:
        raise RegionalCryptoError("regional_key_invalid")
    return _public(public_pem).encrypt(key, _OAEP)


def load_custody_key(private_pem: bytes) -> rsa.RSAPrivateKey:
    """Recovery operator only: parse the custody PRIVATE key once (the worker never holds it)."""
    try:
        private = serialization.load_pem_private_key(private_pem, password=None)
    except (ValueError, TypeError):
        raise RegionalCryptoError("custody_key_invalid") from None
    if not isinstance(private, rsa.RSAPrivateKey) or private.key_size < CUSTODY_MIN_BITS:
        raise RegionalCryptoError("custody_key_invalid")
    return private


def open_key(private: bytes | rsa.RSAPrivateKey, sealed: bytes) -> bytes:
    """Open a sealed 32-byte data key with the custody private key (PEM, or loaded once with
    :func:`load_custody_key` for many objects)."""
    if isinstance(private, bytes):
        private = load_custody_key(private)
    try:
        key = private.decrypt(sealed, _OAEP)
    except ValueError:
        raise RegionalCryptoError("custody_open_failed") from None
    if len(key) != KEY_SIZE:
        raise RegionalCryptoError("custody_open_failed")
    return key
