"""Per-family encryption key custody, member key wraps, and Envelope v3 PQ batches.

Supports both TNO v3 zero-standing-key custody (``custody_mode == "tno_v3"``, where
``wrapped_dek == b""`` and no server process holds standing family DEKs) and legacy
test-harness compatibility (``custody_mode == "legacy_kms"``).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.expression import ColumnElement

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class _EmptyBytesDefault(ColumnElement[bytes]):
    inherit_cache = True


@compiles(_EmptyBytesDefault, "postgresql")
def _compile_empty_bytes_pg(element: _EmptyBytesDefault, compiler: object, **kw: object) -> str:
    return "''::bytea"


@compiles(_EmptyBytesDefault)
def _compile_empty_bytes_default(
    element: _EmptyBytesDefault, compiler: object, **kw: object
) -> str:
    return "x''"


class FamilyKey(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "family_keys"

    family_id: Mapped[uuid.UUID] = mapped_column(unique=True, index=True)
    # Empty (b"") on TNO v3 zero-standing-key vaults; KMS-wrapped DEK in legacy test mode.
    wrapped_dek: Mapped[bytes] = mapped_column(
        LargeBinary, default=b"", server_default=_EmptyBytesDefault()
    )
    key_version: Mapped[int] = mapped_column(Integer, default=1)
    custody_mode: Mapped[str] = mapped_column(
        String(20), default="legacy_kms", server_default="legacy_kms"
    )
    key_epoch: Mapped[int] = mapped_column(Integer, default=1, server_default="1")

    # One-way PQ X-Wing public keys for headless background writers (Envelope v3).
    # Dual-authenticated by Owner Ed25519 signature + khs Server_Seal_Key MAC.
    pub_vault: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    pub_vault_sig: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    pub_vault_private: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    pub_vault_private_sig: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    # Optional 72-hour isolated recovery-hsm escrow of Tier-1 ONLY (DK_Standard + Priv_Vault;
    # never DK_Private or VK_Journal). NULL when Strict Zero-Knowledge Mode is ON or on
    # self-hosted installs without recovery-hsm configured.
    recovery_hsm_wrapped: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # The copy names the owner who sealed it and that owner's sign-in address at the time, and
    # the recovery service refuses a hold for anyone else. An email change marks that owner's
    # copies out of date until their device seals them again under the new address
    # (``POST /auth/strict-tno``). NULL owner: sealed before this was recorded.
    recovery_escrow_owner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    recovery_escrow_stale: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    strict_tno: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    # 24-word BIP39 recovery wrap (covers full bundle in v3, enabling disaster-recovery
    # backup restore without server keys).
    recovery_salt: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    recovery_wrapped_dek: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    recovery_holder_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    recovery_phrase_disclosed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )

    # Per-epoch key commitments (app/security/key_commitment.py): let the server tell
    # this family's real keys from any other keys at the current epoch, holding neither. Stored
    # when the keys are made (sent at sign-up, or by the server where it builds them); NULL means
    # read-only. Never serialized.
    kc_std: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    kc_priv: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    # Set when a login that held these keys leaves; cleared when the keys change. Owners are
    # then offered a key change (app/services/key_change.py).
    rotation_recommended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )


class FamilyMemberKey(UUIDPrimaryKey, Timestamps, Base):
    """Wraps a family's ``VK[key_epoch]`` bundle to one login member's ``Pub_User_KEM``."""

    __tablename__ = "family_member_keys"
    __table_args__ = (
        UniqueConstraint("family_id", "user_id", "key_epoch", name="uq_family_member_keys_epoch"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    key_epoch: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    wrapped_vk: Mapped[bytes] = mapped_column(LargeBinary)
    signer_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    signature: Mapped[bytes] = mapped_column(
        LargeBinary, default=b"", server_default=_EmptyBytesDefault()
    )


class VaultBatch(UUIDPrimaryKey, Timestamps, Base):
    """One X-Wing KEM encapsulation (1,120 B) shared across an ``Envelope v3`` ingest batch.

    Pre-loaded synchronously inside ``open_family_cipher`` so ``FamilyCipher.decrypt``
    reads ``0x03`` rows with 46-byte per-row overhead instead of 1,157 bytes per reading.
    """

    __tablename__ = "vault_batches"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), default=None, index=True
    )
    slot: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    kem_capsule: Mapped[bytes] = mapped_column(LargeBinary)
    commit_tag: Mapped[bytes] = mapped_column(LargeBinary)
    # The batch's KEM secret sealed to the person's pending graduation link, when there is one
    # (``Invitation.graduation_key``). It goes with the batch when a keyed request folds it.
    graduation_wrap: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # Written by an outsider (forwarded mail, public intake, another family's share): counted
    # against its own smaller pending allowance, never the family's.
    outsider: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
