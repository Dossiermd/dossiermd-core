"""Why a saved journal or cycle day can't be opened: the one rule every reader of them uses."""

from __future__ import annotations

from typing import Literal

from cryptography.exceptions import InvalidTag

from app.security.envelope import (
    ENVELOPE_V2_1,
    MIN_V2_1_LEN,
    SLOT_PRIVATE,
    FamilyCipher,
    LockedPrivateEpochError,
    PrivateSlotUnavailableError,
)

UnreadableReason = Literal["damaged", "locked"]


def unreadable_reason(
    cipher: FamilyCipher, blob: bytes, exc: Exception, *, private: bool = True
) -> UnreadableReason | None:
    """Why the stored day ``blob`` could not be opened, None when ``exc`` is about something else
    and must propagate (a request that still has to unlock the family is an HTTP 428).

    ``locked`` only when a key for it may still exist: the private key isn't granted, or the day is
    whole and names an EARLIER private key. It is never offered for replacement. Anything else is
    ``damaged``: it failed under the family's current key, its header names a key that was never
    made for a journal or cycle day, or it opened and is not a saved day (how a key change keeps a
    damaged one, ``rotation.DAMAGED_PREFIX``). A day that is not ``private`` is under the family's
    one standard key, so there is no other key to wait for."""
    if isinstance(exc, InvalidTag | LockedPrivateEpochError):
        if private and (not cipher.has_private_key or _names_earlier_private_key(cipher, blob)):
            return "locked"
        return "damaged"
    if isinstance(exc, PrivateSlotUnavailableError):
        return "locked"
    return "damaged" if isinstance(exc, ValueError) else None


def _names_earlier_private_key(cipher: FamilyCipher, blob: bytes) -> bool:
    return (
        len(blob) >= MIN_V2_1_LEN
        and blob[0] == ENVELOPE_V2_1
        and blob[1] == SLOT_PRIVATE
        and 0 < int.from_bytes(blob[2:4], "big") < cipher.key_epoch
    )
