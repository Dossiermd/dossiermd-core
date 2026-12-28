"""Why a saved journal or cycle day can't be opened: the one rule every reader of them uses."""

from __future__ import annotations

from typing import Literal

from cryptography.exceptions import InvalidTag

from app.security.envelope import (
    ENVELOPE_V2_1,
    ENVELOPE_V3,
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

    ``damaged`` only when no key opens it: it failed under the family's CURRENT key, or it opened
    and is not a saved day (how a key change keeps a damaged one, ``rotation.DAMAGED_PREFIX``). A
    day under another key epoch or an ungranted private key, or one the cipher refused without
    trying a key, is ``locked``: a key for it may still exist, so it is never offered for
    replacement. A day that is not ``private`` is under the family's one standard key, so there is
    no other key to wait for."""
    if not private and isinstance(exc, InvalidTag | LockedPrivateEpochError):
        return "damaged"
    if private and isinstance(exc, InvalidTag) and not cipher.has_private_key:
        return "locked"  # damage in its header hides which key it is under
    if isinstance(exc, LockedPrivateEpochError | PrivateSlotUnavailableError):
        return "locked"
    if isinstance(exc, InvalidTag):
        if blob[0] == ENVELOPE_V2_1:
            tried = int.from_bytes(blob[2:4], "big") == cipher.key_epoch
        else:
            # A strict cipher tries its key only on versioned blobs; a batch key may not be loaded.
            tried = blob[0] != ENVELOPE_V3 and (blob[0] in (1, 2) or not cipher.strict_versioned)
        return "damaged" if tried else "locked"
    return "damaged" if isinstance(exc, ValueError) else None
