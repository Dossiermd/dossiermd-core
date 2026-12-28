"""The recovery phrase: the one key to a family's data that is never on the server.

A family's keys are held by its members' devices. The **recovery phrase** is the way back when
every device is gone. The family's whole key bundle is sealed under a key derived from the phrase
and stored in ``FamilyKey.recovery_wrapped_dek``. That one mechanism gives:

* **Account recovery**: the phrase opens the bundle on a new device.
* **Portable backup**: a backup carries the sealed bundle, so it can be restored onto a new
  installation with only the phrase.
* **Progressive disclosure**: the everyday user just "saves a recovery phrase"; the
  cryptography (Argon2id, then AES-256-GCM) is invisible to them.

The phrase is a **BIP39 mnemonic**: 24 words, 256 bits of entropy, as strong as every other key in
the hierarchy. It is shown once and never stored. The server keeps only the salt and the sealed
bundle, whose format (``0x04``) lives in :mod:`app.security.opaque`.

This module makes a phrase and derives its key BEFORE any family lock is taken
(:func:`prepare_recovery_wrap`), so the slow step never runs while others wait.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from threading import Lock
from typing import Self

from mnemonic import Mnemonic
from sqlalchemy.ext.asyncio import AsyncEngine

from app.security.opaque import derive_recovery_key, seal_recovery_v4
from app.services.cost_admission import run_kdf

_NONCE_LEN = 12
_SALT_LEN = 16

# 256 bits of entropy -> a 24-word mnemonic (matches the AES-256 keys it protects).
RECOVERY_STRENGTH_BITS = 256
_mnemonic = Mnemonic("english")


def generate_recovery_code() -> str:
    """A 24-word BIP39 recovery phrase, e.g. ``ribbon ... lunar`` (256-bit)."""
    return _mnemonic.generate(strength=RECOVERY_STRENGTH_BITS)


@dataclass
class PreparedRecoveryWrap:
    """A fresh phrase for one family with its wrapping key already derived; used once, then
    erased."""

    family_id: uuid.UUID
    phrase: str = field(repr=False)
    salt: bytes = field(repr=False)
    derived_key: bytearray = field(repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def seal(self, raw_128: bytes) -> tuple[bytes, bytes]:
        """Seal the family's 128-byte key bundle -> ``(salt, blob)``."""
        if self._closed:
            raise RuntimeError("recovery material is no longer active")
        nonce = os.urandom(_NONCE_LEN)
        return self.salt, seal_recovery_v4(
            self.family_id, bytes(self.derived_key), self.salt, nonce, raw_128
        )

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


def _prepare_wrap(family_id: uuid.UUID, code: str) -> PreparedRecoveryWrap:
    salt = os.urandom(_SALT_LEN)
    return PreparedRecoveryWrap(family_id, code, salt, bytearray(derive_recovery_key(code, salt)))


async def prepare_recovery_wrap(
    family_id: uuid.UUID,
    *,
    family_engine: AsyncEngine | None = None,
    kdf: Callable[[Callable[[], PreparedRecoveryWrap]], Awaitable[PreparedRecoveryWrap]]
    | None = None,
) -> PreparedRecoveryWrap:
    code = generate_recovery_code()
    # Keep admission until the thread ends, and erase a completed result even if
    # its waiter was cancelled before it could take ownership of the material.
    ownership = Lock()
    completed: list[PreparedRecoveryWrap] = []
    discarded = False

    def prepare() -> PreparedRecoveryWrap:
        material = _prepare_wrap(family_id, code)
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
