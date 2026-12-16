"""Per-epoch key commitments for ``tno_v3`` families.

The server holds no family key, so on its own it cannot tell a family's real keys from any other
keys a device sends at the right epoch number. A commitment fixes that without revealing a key:

    kc_std  = HMAC-SHA256(HKDF-SHA256(dk_standard, info="dm-kc-v1|std"),  fid ‖ epoch)
    kc_priv = HMAC-SHA256(HKDF-SHA256(dk_private,  info="dm-kc-v1|priv"), fid ‖ epoch)

``fid`` is the family id as 16 raw UUID bytes and ``epoch`` a big-endian u16, as in the v2.1
envelope header. The web, Android and iOS twins read ``tests/fixtures/key_commitments_v1.json``.
"""

from __future__ import annotations

import hashlib
import hmac
import struct
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

if TYPE_CHECKING:
    from app.models.family_key import FamilyKey
    from app.security.vault_grant import VaultKeyBundle

COMMITMENT_LEN = 32
_KEY_LEN = 32
_LABEL_STANDARD = b"dm-kc-v1|std"
_LABEL_PRIVATE = b"dm-kc-v1|priv"


def _commit(label: bytes, key: bytes | bytearray, family_id: uuid.UUID, epoch: int) -> bytes:
    if len(key) != _KEY_LEN:
        raise ValueError("a family key is 32 bytes")
    if not 1 <= epoch <= 0xFFFF:
        raise ValueError("key epoch must fit an unsigned 16-bit number, from 1")
    mac_key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=label).derive(bytes(key))
    message = family_id.bytes + struct.pack(">H", epoch)
    return hmac.new(mac_key, message, hashlib.sha256).digest()


def commit_standard(dk_standard: bytes | bytearray, family_id: uuid.UUID, epoch: int) -> bytes:
    """The commitment to a family's standard-slot key at ``epoch``."""
    return _commit(_LABEL_STANDARD, dk_standard, family_id, epoch)


def commit_private(dk_private: bytes | bytearray, family_id: uuid.UUID, epoch: int) -> bytes:
    """The commitment to a family's private-slot key at ``epoch``."""
    return _commit(_LABEL_PRIVATE, dk_private, family_id, epoch)


def commitment_matches(stored: bytes | None, computed: bytes) -> bool:
    """Constant-time equality of two commitments; anything not 32 bytes never matches."""
    if stored is None or len(stored) != COMMITMENT_LEN or len(computed) != COMMITMENT_LEN:
        return False
    return hmac.compare_digest(stored, computed)


# --- The check --------------------------------------------------------------------------------
#
# ``ensure_vault_bundle_checked`` in :mod:`app.security.grant_context` runs this for every bundle
# before anything reads it. A stored commitment must match. Commitments are stored when a family's
# keys are made: the device that made them sends them at sign-up, and the server computes them
# wherever it builds or receives the keys (a server-built family, rotation, restore, a demo
# family). Nothing records them later: a family missing one
# can read but never write (``vault_keys_not_recorded``).


class KeysUnrecognisedError(Exception):
    """The bundle's keys are not this family's at that epoch."""


@dataclass(frozen=True)
class CommitmentGaps:
    """Which slots of a checked bundle have no stored commitment yet."""

    standard: bool
    private: bool

    def __bool__(self) -> bool:
        return self.standard or self.private


def check_bundle(row: FamilyKey, bundle: VaultKeyBundle) -> CommitmentGaps:
    """Check ``bundle``'s keys against the family's stored commitments. The epoch is the
    caller's check.

    The vault seeds are not compared here: a seed only decapsulates one-way batches, and each
    batch carries its own commitment tag, so a wrong seed reads and writes nothing. Comparing it
    with an unauthenticated ``pub_vault`` would instead let a database edit lock honest readers out.

    Raises :class:`KeysUnrecognisedError` when a key fails its stored commitment. Returns the
    slots still without a commitment.
    """
    fid, epoch = row.family_id, row.key_epoch
    missing_std = row.kc_std is None
    if not missing_std and not commitment_matches(
        row.kc_std, commit_standard(bundle.dk_standard, fid, epoch)
    ):
        raise KeysUnrecognisedError("standard key")
    missing_priv = False
    if bundle.dk_private is not None:
        missing_priv = row.kc_priv is None
        if not missing_priv and not commitment_matches(
            row.kc_priv, commit_private(bundle.dk_private, fid, epoch)
        ):
            raise KeysUnrecognisedError("private key")
    return CommitmentGaps(standard=missing_std, private=missing_priv)
