"""Encrypted derived artifacts; opaque source links are invalidation aids, never grants."""

from __future__ import annotations

import uuid

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class RecordExplanation(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "record_explanations"
    __table_args__ = (
        CheckConstraint(
            "state IN ('queued','working','ready','basic','historical','stale','failed')",
            name="ck_record_explanation_state",
        ),
        CheckConstraint(
            "inference_attempts >= 0 AND inference_attempts <= 2",
            name="ck_record_explanation_attempts",
        ),
        Index("ix_record_explanation_selection", "family_id", "selection_key", "created_at"),
    )

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    state: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    safe_reason: Mapped[str | None] = mapped_column(String(40), default=None)
    generation_token: Mapped[uuid.UUID] = mapped_column(default=uuid.uuid4)
    inference_attempts: Mapped[int] = mapped_column(Integer, default=0)
    # Only opaque source/block identifiers, mode and version tuple; never source revisions.
    selection_key: Mapped[str] = mapped_column(String(64))
    schema_version: Mapped[int] = mapped_column(Integer)
    prompt_version: Mapped[str] = mapped_column(String(100))
    library_version: Mapped[str] = mapped_column(String(100))
    evidence_builder_version: Mapped[str] = mapped_column(String(100))
    request_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    payload_ciphertext: Mapped[bytes | None] = mapped_column(
        LargeBinary, deferred=True, default=None
    )

    def aad_context(self, column: str) -> bytes:
        return field_aad("record_explanation", self.id, column)


class RecordExplanationSource(UUIDPrimaryKey, Base):
    __tablename__ = "record_explanation_sources"
    __table_args__ = (
        UniqueConstraint(
            "explanation_id", "kind", "source_id", name="uq_record_explanation_source"
        ),
        Index("ix_record_explanation_source_lookup", "family_id", "kind", "source_id"),
    )

    explanation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("record_explanations.id", ondelete="CASCADE")
    )
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))
    source_id: Mapped[uuid.UUID] = mapped_column()
    ordinal: Mapped[int] = mapped_column(Integer)
