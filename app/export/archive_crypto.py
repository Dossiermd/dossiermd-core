"""Optional outer passphrase for the portable archive.

The portable archive (``dossiermd.archive.v2``) is a decrypted, browsable ZIP by design —
longevity over secrecy. This adds an *opt-in* second layer: if the user supplies a
passphrase on export, the whole ZIP is wrapped in an Argon2id + AES-256-GCM container so a
leaked file is useless without the passphrase. It's independent of the family DEK and the
KMS master key — the passphrase alone opens it (self-custody), so at-rest protection of an
exported copy no longer rests entirely on the user's own disk hygiene.

**Streaming + bounded memory.** The archive is built to spill past ~16 MB and is never held
whole in RAM. To preserve that, the wrapper encrypts in fixed 1 MiB chunks, each its own
AES-GCM frame; the per-chunk AAD carries the chunk index + a final-chunk flag, so truncating
or reordering the file fails authentication (a whole-file GCM tag wouldn't stream).
"""

from __future__ import annotations

import asyncio
import os
import re
import struct
import unicodedata
import uuid
from dataclasses import dataclass, field
from threading import Lock
from typing import IO, Self
from urllib.parse import unquote_to_bytes

from argon2.low_level import Type, hash_secret_raw
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy.ext.asyncio import AsyncEngine

MAGIC = b"DMARC1\x00\x00"  # 8 bytes — identifies a passphrase-wrapped archive
_SALT_LEN = 16
_NONCE_PREFIX_LEN = 4  # per-file random; per-chunk nonce = prefix || 8-byte counter
_CHUNK = 1024 * 1024  # 1 MiB plaintext per frame
_TAG_LEN = 16

# Argon2id KDF profile (memory-hard). Matches the bar used elsewhere in the app.
_KDF = {"time_cost": 3, "memory_cost": 64 * 1024, "parallelism": 4, "hash_len": 32, "type": Type.ID}


def looks_encrypted(head: bytes) -> bool:
    """True if the first bytes are a passphrase-wrapped archive (vs a plain ZIP, ``PK\\x03``)."""
    return head[: len(MAGIC)] == MAGIC


def canonical_passphrase(passphrase: str) -> str:
    """The form of a typed passphrase the key is made from. TWIN: ``canonicalPassphrase`` in
    ``viewer/unlock/unwrap.ts``; both read ``tests/fixtures/archive_unlock_v1.json``.

    NFKC, as for an account password, so an accented letter gives the same key however a device
    composes it. Then the quotes and dashes a phone puts in while someone types go back to the
    keys they pressed: an iPhone turns ``--`` into a dash. Nothing is trimmed or lowercased."""
    text = unicodedata.normalize("NFKC", passphrase)
    text = re.sub("[\u2018-\u201b]", "'", text)
    text = re.sub("[\u201c-\u201f\u00ab\u00bb]", '"', text)
    return re.sub("[\u2013\u2014]", "--", text)


_HEADER_FORM = re.compile(r"(?:[A-Za-z0-9._~!*'()-]|%[0-9A-Fa-f]{2})*")
_MIN_PASSPHRASE = 8
_MAX_PASSPHRASE = 256


def passphrase_from_header(value: str, *, new: bool = True) -> str:
    """The passphrase a client sent in ``X-Archive-Passphrase``: its UTF-8, percent-encoded,
    because a header can't carry every character. Raises :class:`ArchivePassphraseError` for
    any other form, a bad length, and for a ``new`` archive control or unassigned characters
    (another Unicode version could normalise an unassigned one differently). A device with a
    newer Unicode version than this one makes archives too, so opening one accepts them."""
    try:
        if not _HEADER_FORM.fullmatch(value):
            raise ValueError
        passphrase = unquote_to_bytes(value).decode("utf-8")
    except ValueError:
        raise ArchivePassphraseError("malformed passphrase header") from None
    if len(passphrase) > _MAX_PASSPHRASE or len(canonical_passphrase(passphrase)) < _MIN_PASSPHRASE:
        raise ArchivePassphraseError("passphrase length")
    if new and any(unicodedata.category(char) in ("Cc", "Cn") for char in passphrase):
        raise ArchivePassphraseError("passphrase character")
    return passphrase


def _derive(passphrase: str, salt: bytes) -> bytes:
    return hash_secret_raw(canonical_passphrase(passphrase).encode("utf-8"), salt, **_KDF)


def _chunk_nonce(prefix: bytes, index: int) -> bytes:
    return prefix + struct.pack(">Q", index)


#: The largest frame the writer emits: one full plaintext chunk plus its GCM tag. Checked
#: BEFORE a frame is read or allocated.
_MAX_FRAME = _CHUNK + _TAG_LEN


@dataclass
class PreparedArchiveKey:
    """An Argon2id-derived archive key, prepared through the shared admitted KDF lane. Zeroed on
    ``close``; use as a context manager."""

    salt: bytes = field(repr=False)
    key: bytearray = field(repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def close(self) -> None:
        self._closed = True
        self.key[:] = b"\x00" * len(self.key)

    def __enter__(self) -> Self:
        if self._closed:
            raise RuntimeError("archive key is no longer active")
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def new_archive_salt() -> bytes:
    return os.urandom(_SALT_LEN)


async def prepare_archive_key(
    passphrase: str,
    salt: bytes,
    *,
    family_id: uuid.UUID | None,
    family_engine: AsyncEngine | None,
) -> PreparedArchiveKey:
    """Exactly one admitted derive (two per process, one per known family, 503 when busy).
    A completed key whose waiter was cancelled is zeroed instead of left behind."""
    from app.services.cost_admission import run_kdf

    ownership = Lock()
    completed: list[PreparedArchiveKey] = []
    discarded = False

    def derive() -> PreparedArchiveKey:
        prepared = PreparedArchiveKey(salt, bytearray(_derive(passphrase, salt)))
        with ownership:
            if discarded:
                prepared.close()
            else:
                completed.append(prepared)
        return prepared

    known = family_id is not None and family_engine is not None
    task = asyncio.create_task(
        run_kdf(
            derive,
            family_id=family_id if known else None,
            family_engine=family_engine if known else None,
        )
    )
    try:
        return await asyncio.shield(task)
    except BaseException:
        with ownership:
            discarded = True
            for prepared in completed:
                prepared.close()
            completed.clear()
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        raise


def read_archive_salt(src: IO[bytes]) -> bytes:
    """Validate the fixed header and return its salt, rewinding ``src`` so the prepared
    unwrap core reads the same header again."""
    start = src.tell()
    try:
        if src.read(len(MAGIC)) != MAGIC:
            raise ArchivePassphraseError("not a passphrase-protected archive")
        salt = src.read(_SALT_LEN)
        prefix = src.read(_NONCE_PREFIX_LEN)
        if len(salt) != _SALT_LEN or len(prefix) != _NONCE_PREFIX_LEN:
            raise ArchivePassphraseError("truncated archive header")
        return salt
    finally:
        src.seek(start)


def wrap_stream(src: IO[bytes], dst: IO[bytes], passphrase: str) -> None:
    """Synchronous compatibility utility: derive inline, then :func:`wrap_stream_prepared`.
    Async HTTP/worker/CLI entry points use :func:`prepare_archive_key` instead."""
    salt = new_archive_salt()
    with PreparedArchiveKey(salt, bytearray(_derive(passphrase, salt))) as prepared:
        wrap_stream_prepared(src, dst, prepared)


def wrap_stream_prepared(src: IO[bytes], dst: IO[bytes], prepared: PreparedArchiveKey) -> None:
    """Read the plain ZIP from ``src`` and write the encrypted container to ``dst``.

    Container: ``MAGIC || salt(16) || nonce_prefix(4) || [ len(4) || ciphertext ]*``. Each
    ciphertext frame is AES-GCM over one <=1 MiB plaintext chunk; AAD = ``index(8) || final(1)``."""
    salt = prepared.salt
    prefix = os.urandom(_NONCE_PREFIX_LEN)
    aes = AESGCM(bytes(prepared.key))
    dst.write(MAGIC)
    dst.write(salt)
    dst.write(prefix)
    index = 0
    plain = src.read(_CHUNK)
    while True:
        nxt = src.read(_CHUNK)
        final = 1 if not nxt else 0
        aad = struct.pack(">QB", index, final)
        ct = aes.encrypt(_chunk_nonce(prefix, index), plain, aad)
        dst.write(struct.pack(">I", len(ct)))
        dst.write(ct)
        if final:
            break
        plain = nxt
        index += 1


class ArchivePassphraseError(ValueError):
    """Wrong passphrase, or a corrupt/tampered encrypted archive."""


def unwrap_stream(src: IO[bytes], dst: IO[bytes], passphrase: str) -> None:
    """Synchronous compatibility utility: derive inline, then :func:`unwrap_stream_prepared`."""
    salt = read_archive_salt(src)
    with PreparedArchiveKey(salt, bytearray(_derive(passphrase, salt))) as prepared:
        unwrap_stream_prepared(src, dst, prepared)


def unwrap_stream_prepared(src: IO[bytes], dst: IO[bytes], prepared: PreparedArchiveKey) -> None:
    """Decrypt a container written by :func:`wrap_stream_prepared` into ``dst`` (a plain ZIP).

    Raises :class:`ArchivePassphraseError` on a wrong passphrase or any tamper/truncation."""
    if src.read(len(MAGIC)) != MAGIC:
        raise ArchivePassphraseError("not a passphrase-protected archive")
    salt = src.read(_SALT_LEN)
    prefix = src.read(_NONCE_PREFIX_LEN)
    if len(salt) != _SALT_LEN or len(prefix) != _NONCE_PREFIX_LEN:
        raise ArchivePassphraseError("truncated archive header")
    if salt != prepared.salt:
        raise ArchivePassphraseError("archive header changed after key preparation")
    aes = AESGCM(bytes(prepared.key))
    index = 0
    seen_final = False
    while True:
        raw_len = src.read(4)
        if not raw_len:
            break  # clean EOF
        if len(raw_len) != 4:
            raise ArchivePassphraseError("truncated frame length")
        (clen,) = struct.unpack(">I", raw_len)
        if clen < _TAG_LEN or clen > _MAX_FRAME:
            raise ArchivePassphraseError("corrupt frame")
        ct = src.read(clen)
        if len(ct) != clen:
            raise ArchivePassphraseError("truncated frame")
        # Try both final-flags for THIS index — the writer set final=1 only on the last chunk,
        # and GCM authenticates the AAD, so exactly one verifies (and only for the real last chunk).
        for final in (0, 1):
            try:
                aad = struct.pack(">QB", index, final)
                dst.write(aes.decrypt(_chunk_nonce(prefix, index), ct, aad))
                seen_final = bool(final)
                break
            except Exception:  # noqa: BLE001 — try the other flag, else it's a bad passphrase
                if final == 1:
                    raise ArchivePassphraseError("wrong passphrase or corrupt archive") from None
        if seen_final:
            # A trailing frame after the authenticated final chunk = truncation/tamper attempt.
            if src.read(1):
                raise ArchivePassphraseError("trailing data after final frame")
            break
        index += 1
    if not seen_final:
        raise ArchivePassphraseError("archive ended before its final frame")
