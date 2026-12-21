"""Recovery keys: the bridge between encryption, backup, and account recovery.

A family's DEK is normally wrapped by the KMS master key. That alone makes
backups fragile (lose the master key → data is unrecoverable) and gives no
account-recovery story (forgot password → locked out forever).

So in addition to the KMS wrap, we keep a SECOND wrapping of the same DEK under
a **recovery key** derived from a high-entropy *recovery phrase* shown to the
user exactly once. This single mechanism delivers three things at once:

* **Account recovery** — re-derive the DEK from the recovery phrase.
* **Portable backup** — a backup archive carries the recovery-wrapped DEK, so it
  can be restored onto a brand-new instance (with a fresh KMS) using only the
  recovery phrase. The backup never needs the old master key.
* **Progressive disclosure** — the everyday user just "saves a recovery phrase";
  the cryptography (Argon2id KDF + AES-256-GCM key wrap) is invisible to them.

The phrase is a **BIP39 mnemonic** (24 words = 256 bits of entropy — matching every
other key in the hierarchy, so the phrase that outlives the server is no longer the
weakest link: it sits at 128-bit-post-Grover like the DEK, master key, and capability
tokens, not the old 80-bit-post-Grover of a 160-bit phrase). Words are a friendly,
checksummed encoding of the same randomness. The phrase is the user's responsibility and
is never stored server-side in a reversible form; we store only the KDF salt and the
wrapped DEK.

**Crypto-agility:** the wrapped blob is framed ``version(1) || nonce(12) || ciphertext``,
where the version selects the Argon2id KDF profile used to derive the wrapping key. So the
KDF parameters can be strengthened in a future version as a localized change here — old
wraps keep unwrapping under their own recorded profile (``unwrap_dek`` dual-reads the
legacy unversioned framing too). The version rides inside the wrapped bytes, so it travels
through backups/restore/rotation automatically with no schema change.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from threading import Lock
from typing import Self

from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from mnemonic import Mnemonic
from sqlalchemy.ext.asyncio import AsyncEngine

from app.security.opaque import normalize_recovery_key
from app.services.cost_admission import run_kdf

_NONCE_LEN = 12
_SALT_LEN = 16

# Argon2id KDF profiles keyed by version. Add a stronger profile as a new version and bump
# _CURRENT_KDF_VERSION to have NEW wraps use it; existing wraps keep their recorded version.
_KDF_PROFILES: dict[int, dict] = {
    1: dict(time_cost=3, memory_cost=64 * 1024, parallelism=4, hash_len=32, type=Type.ID),
}
_CURRENT_KDF_VERSION = 1
_KNOWN_KDF_VERSIONS = frozenset(_KDF_PROFILES)
# Separate the legacy framing candidate even when it uses the current profile:
# negative account-recovery paths must retain the same framing-matched KDF work.
_LEGACY_KDF_CANDIDATE = 0

# 256 bits of entropy -> a 24-word mnemonic (matches the AES-256 DEK / capability-token bar).
RECOVERY_STRENGTH_BITS = 256
_mnemonic = Mnemonic("english")


def generate_recovery_code() -> str:
    """A 24-word BIP39 recovery phrase, e.g. ``ribbon ... lunar`` (256-bit)."""
    return _mnemonic.generate(strength=RECOVERY_STRENGTH_BITS)


def normalize_recovery_code(code: str) -> str:
    """Canonical form: lowercase words separated by single spaces, by the one rule every
    platform shares (``opaque.normalize_recovery_key``)."""
    return normalize_recovery_key(code)


def is_valid_recovery_code(code: str) -> bool:
    """True if the phrase is a well-formed BIP39 mnemonic (checksum passes)."""
    try:
        return _mnemonic.check(normalize_recovery_code(code))
    except Exception:
        return False


def _normalize(code: str) -> bytes:
    return normalize_recovery_code(code).encode("ascii")


def _aad(family_id: uuid.UUID) -> bytes:
    return f"recovery:family:{family_id}".encode()


def _derive_key(code: str, salt: bytes, version: int) -> bytes:
    return hash_secret_raw(_normalize(code), salt, **_KDF_PROFILES[version])


@dataclass
class PreparedRecoveryWrap:
    family_id: uuid.UUID
    phrase: str = field(repr=False)
    salt: bytes = field(repr=False)
    version: int
    derived_key: bytearray = field(repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def close(self) -> None:
        self._closed = True
        self.derived_key[:] = b"\x00" * len(self.derived_key)
        self.phrase = ""

    def __enter__(self) -> Self:
        if self._closed:
            raise RuntimeError("recovery material is no longer active")
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


@dataclass
class PreparedRecoveryUnwrap:
    family_id: uuid.UUID
    salt: bytes = field(repr=False)
    wrapped: bytes = field(repr=False)
    derived_keys: dict[int, bytearray] = field(repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def close(self) -> None:
        self._closed = True
        for key in self.derived_keys.values():
            key[:] = b"\x00" * len(key)

    def __enter__(self) -> Self:
        if self._closed:
            raise RuntimeError("recovery material is no longer active")
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def _prepare_wrap(family_id: uuid.UUID, code: str) -> PreparedRecoveryWrap:
    salt = os.urandom(_SALT_LEN)
    version = _CURRENT_KDF_VERSION
    return PreparedRecoveryWrap(
        family_id, code, salt, version, bytearray(_derive_key(code, salt, version))
    )


def _prepare_unwrap(
    family_id: uuid.UUID, code: str, salt: bytes, wrapped: bytes
) -> PreparedRecoveryUnwrap:
    versions = {_LEGACY_KDF_CANDIDATE: 1}
    if wrapped and wrapped[0] in _KNOWN_KDF_VERSIONS:
        versions[wrapped[0]] = wrapped[0]
    keys: dict[int, bytearray] = {}
    try:
        for candidate, version in versions.items():
            keys[candidate] = bytearray(_derive_key(code, salt, version))
        return PreparedRecoveryUnwrap(family_id, salt, wrapped, keys)
    except BaseException:
        for key in keys.values():
            key[:] = b"\x00" * len(key)
        raise


async def _prepare_async[Prepared: (PreparedRecoveryWrap, PreparedRecoveryUnwrap)](
    operation: Callable[[], Prepared],
    family_id: uuid.UUID,
    family_engine: AsyncEngine | None,
    kdf: Callable[[Callable[[], Prepared]], Awaitable[Prepared]] | None = None,
) -> Prepared:
    # Keep admission until the thread ends, and erase a completed result even if
    # its waiter was cancelled before it could take ownership of the material.
    ownership = Lock()
    completed: list[Prepared] = []
    discarded = False

    def prepare() -> Prepared:
        material = operation()
        with ownership:
            if discarded:
                material.close()
            else:
                completed.append(material)
        return material

    task = asyncio.create_task(
        kdf(prepare)
        if kdf is not None
        else run_kdf(
            prepare,
            family_id=family_id if family_engine is not None else None,
            family_engine=family_engine,
        )
    )
    try:
        return await asyncio.shield(task)
    except BaseException:
        with ownership:
            discarded = True
            for material in completed:
                material.close()
            completed.clear()
        # Admission may fail after derivation, withholding the successful result.
        # Observe its exception while cleanup follows the actual produced object.
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        raise


async def prepare_recovery_wrap(
    family_id: uuid.UUID,
    *,
    family_engine: AsyncEngine | None = None,
    kdf: Callable[[Callable[[], PreparedRecoveryWrap]], Awaitable[PreparedRecoveryWrap]]
    | None = None,
) -> PreparedRecoveryWrap:
    code = generate_recovery_code()
    return await _prepare_async(
        lambda: _prepare_wrap(family_id, code), family_id, family_engine, kdf
    )


async def prepare_recovery_unwrap(
    family_id: uuid.UUID,
    code: str,
    salt: bytes,
    wrapped: bytes,
    *,
    family_engine: AsyncEngine | None = None,
) -> PreparedRecoveryUnwrap:
    return await _prepare_async(
        lambda: _prepare_unwrap(family_id, code, salt, wrapped), family_id, family_engine
    )


def wrap_dek_prepared(dek: bytes, prepared: PreparedRecoveryWrap) -> tuple[bytes, bytes]:
    if prepared._closed:
        raise RuntimeError("recovery material is no longer active")
    nonce = os.urandom(_NONCE_LEN)
    wrapped = (
        bytes([prepared.version])
        + nonce
        + AESGCM(prepared.derived_key).encrypt(nonce, dek, _aad(prepared.family_id))
    )
    return prepared.salt, wrapped


def unwrap_dek_prepared(prepared: PreparedRecoveryUnwrap) -> bytes:
    if prepared._closed:
        raise RuntimeError("recovery material is no longer active")
    wrapped, aad = prepared.wrapped, _aad(prepared.family_id)
    if wrapped and wrapped[0] in _KNOWN_KDF_VERSIONS:
        try:
            return AESGCM(prepared.derived_keys[wrapped[0]]).decrypt(
                wrapped[1 : 1 + _NONCE_LEN], wrapped[1 + _NONCE_LEN :], aad
            )
        except InvalidTag:
            pass
    return AESGCM(prepared.derived_keys[_LEGACY_KDF_CANDIDATE]).decrypt(
        wrapped[:_NONCE_LEN], wrapped[_NONCE_LEN:], aad
    )


def wrap_dek(dek: bytes, code: str, family_id: uuid.UUID) -> tuple[bytes, bytes]:
    """Wrap a DEK under the recovery code with the current KDF version. Returns
    ``(salt, version||nonce||ciphertext)``."""
    with _prepare_wrap(family_id, code) as prepared:
        return wrap_dek_prepared(dek, prepared)


def unwrap_dek(wrapped: bytes, code: str, salt: bytes, family_id: uuid.UUID) -> bytes:
    """Recover the DEK from the recovery code. Raises on a wrong code.

    Reads the versioned framing first (leading byte = KDF version → derive the key with that
    profile, decrypt the remainder); on GCM auth failure, falls back to the LEGACY unversioned
    framing (whole blob = nonce||ciphertext, KDF v1) — mirroring the field envelope, and safe
    because a mis-framing fails authentication at the 2**-128 tag bound."""
    with _prepare_unwrap(family_id, code, salt, wrapped) as prepared:
        return unwrap_dek_prepared(prepared)


async def wrap_dek_async(
    dek: bytes, code: str, family_id: uuid.UUID, *, family_engine: AsyncEngine | None = None
) -> tuple[bytes, bytes]:
    """:func:`wrap_dek` off the event loop — the Argon2id KDF (64 MiB) would
    otherwise stall every in-flight request (argon2-cffi releases the GIL)."""
    with await _prepare_async(
        lambda: _prepare_wrap(family_id, code), family_id, family_engine
    ) as prepared:
        return wrap_dek_prepared(dek, prepared)


async def unwrap_dek_async(
    wrapped: bytes,
    code: str,
    salt: bytes,
    family_id: uuid.UUID,
    *,
    family_engine: AsyncEngine | None = None,
) -> bytes:
    """:func:`unwrap_dek` off the event loop — see :func:`wrap_dek_async`."""
    with await prepare_recovery_unwrap(
        family_id, code, salt, wrapped, family_engine=family_engine
    ) as prepared:
        return unwrap_dek_prepared(prepared)
