"""Persisted assistant conversations — so chat history syncs across the user's devices
(web + Android) instead of living in volatile component state.

Tiering mirrors the rest of the app. Tier-0: which family/member a thread belongs to,
the author, message role + ordering, timestamps (so threads list/order without a key).
**Tier-1**: the thread title and every message's content + citation labels — they quote
the user's own records, so they're as sensitive as the records themselves and are
AES-GCM encrypted under the family DEK, AAD-bound to the row.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class AssistantThread(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "assistant_threads"

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # Author (a co-member's threads are their own); the thread is still family-scoped for crypto.
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None, index=True
    )
    # Optional person the conversation is scoped to (the assistant grounds in their data).
    member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="SET NULL"), default=None, index=True
    )
    # Legacy history cannot prove its full subject/source set from ciphertext.
    provenance_complete: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )

    # --- Tier 1: the human-readable title (auto-derived from the first question) ---
    title_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)

    messages: Mapped[list[AssistantMessage]] = relationship(
        back_populates="thread",
        cascade="all, delete-orphan",
        order_by="AssistantMessage.position",
    )

    def aad_context(self, column: str) -> bytes:
        return field_aad("assistant_thread", self.id, column)


class AssistantThreadSubject(UUIDPrimaryKey, Base):
    __tablename__ = "assistant_thread_subjects"
    __table_args__ = (UniqueConstraint("thread_id", "member_id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    thread_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assistant_threads.id", ondelete="CASCADE"), index=True
    )
    # No person FK: deleting an original must not erase the cleanup dependency.
    member_id: Mapped[uuid.UUID] = mapped_column(index=True)


class AssistantThreadSource(UUIDPrimaryKey, Base):
    __tablename__ = "assistant_thread_sources"
    __table_args__ = (UniqueConstraint("thread_id", "source_kind", "source_id"),)

    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    thread_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assistant_threads.id", ondelete="CASCADE"), index=True
    )
    source_kind: Mapped[str] = mapped_column(String(40))
    # Source/person IDs deliberately survive deletion until thread cleanup.
    source_id: Mapped[uuid.UUID] = mapped_column(index=True)
    member_id: Mapped[uuid.UUID | None] = mapped_column(default=None, index=True)


class AssistantMessage(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "assistant_messages"

    thread_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assistant_threads.id", ondelete="CASCADE"), index=True
    )
    # --- Tier 0: role + ordering ---
    role: Mapped[str] = mapped_column(String(16))  # "user" | "assistant"
    position: Mapped[int] = mapped_column(Integer, default=0)
    sent_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), index=True)

    # --- Tier 1: the message text + citation labels (JSON) ---
    content_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    citations_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)

    thread: Mapped[AssistantThread] = relationship(back_populates="messages")

    def aad_context(self, column: str) -> bytes:
        return field_aad("assistant_message", self.id, column)
