"""Connections between separate family units — the edges of the health tree.

A connection is a two-sided, revocable consent link between two *sovereign*
units (e.g. your household ↔ your parents' household). Connected units do NOT
share encryption keys; the connection is the prerequisite that later lets
specific content be shared via per-share content keys.

Precise *biological* relationships (and the degree that drives hereditary
propagation) live at the person level (``MemberLink``, planned) — a unit-level
``relationship_label`` here is just a human hint ("My parents").
"""

from __future__ import annotations

import enum
import uuid

from sqlalchemy import Enum, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class ConnectionStatus(str, enum.Enum):
    pending = "pending"
    accepted = "accepted"
    rejected = "rejected"
    revoked = "revoked"


# Statuses that block creating another connection between the same pair.
ACTIVE_CONNECTION_STATUSES = (ConnectionStatus.pending, ConnectionStatus.accepted)


class UnitConnection(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "unit_connections"
    # Partial unique index: at most one ACTIVE (pending/accepted) connection per
    # ordered pair. Revoked/rejected rows are kept as history and don't block a
    # fresh connection. The reverse direction is enforced in application code.
    __table_args__ = (
        Index(
            "uq_active_connection_pair",
            "requester_family_id",
            "addressee_family_id",
            unique=True,
            sqlite_where=text("status IN ('pending', 'accepted')"),
            postgresql_where=text("status IN ('pending', 'accepted')"),
        ),
    )

    requester_family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    addressee_family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    # Family consent/history survives its creator's login closure; family erasure still sweeps it.
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    responded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    relationship_label: Mapped[str | None] = mapped_column(String(100), default=None)
    status: Mapped[ConnectionStatus] = mapped_column(
        Enum(ConnectionStatus), default=ConnectionStatus.pending, index=True
    )

    def involves(self, family_id: uuid.UUID) -> bool:
        return family_id in (self.requester_family_id, self.addressee_family_id)

    def other_family(self, family_id: uuid.UUID) -> uuid.UUID:
        return (
            self.addressee_family_id
            if family_id == self.requester_family_id
            else self.requester_family_id
        )
