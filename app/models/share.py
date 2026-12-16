"""Shared records — per-share content-key encryption across units.

When unit A shares a record with unit B, the shared content is encrypted under a
fresh **content-encryption key (CEK)**, and that CEK is wrapped twice: once under
A's DEK (so the owner retains access) and once under B's DEK (so B can read it
with *its own* key, never A's).

Revoking a share nulls ``cek_wrapped_recipient`` — B can no longer derive the CEK
and therefore cannot decrypt the payload going forward. The ciphertext is left in
place (history), but it is inert without the wrapped key.
"""

from __future__ import annotations

import enum
import uuid

from sqlalchemy import Enum, ForeignKey, LargeBinary
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class ShareStatus(str, enum.Enum):
    active = "active"
    revoked = "revoked"


class SharedRecord(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "shared_records"

    source_record_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("medical_records.id", ondelete="CASCADE"), index=True
    )
    owner_family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    recipient_family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # The owner-unit person the shared record is about (Tier-0; lets the recipient
    # attach the shared history to the right node in the tree via member links).
    source_member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE")
    )
    # Creator provenance: login closure must preserve shared copies when the subject chose keep.
    shared_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    status: Mapped[ShareStatus] = mapped_column(
        Enum(ShareStatus), default=ShareStatus.active, index=True
    )

    # Title/body/provenance encrypted under the per-share CEK.
    payload_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    # The CEK, wrapped under each side's family DEK. The recipient copy is nulled
    # on revoke so the recipient loses the ability to decrypt.
    cek_wrapped_owner: Mapped[bytes] = mapped_column(LargeBinary)
    cek_wrapped_recipient: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    def cek_context(self, column: str) -> bytes:
        """Bind a wrapped CEK to this specific share (defends against key reuse)."""
        return field_aad("cek", self.id, column)
