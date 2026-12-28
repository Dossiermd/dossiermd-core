"""Cross-unit identity links — "this person here is that person there".

A :class:`MemberLink` asserts that a ``FamilyMember`` in one unit and a
``FamilyMember`` in a *connected* unit are the **same biological person** (e.g.
the "Brother" I track in my unit is the "self" of my brother's own unit). This
is what lets two sovereign units' genetic graphs merge into one logical tree
without sharing encryption keys.

Two-sided by construction:
* the proposing unit's admin offers one of *their* members (``a_member``),
* the other unit's admin confirms with one of *their* members (``b_member``).

It requires an **accepted** ``UnitConnection`` between the two units. Removing a
link severs the identity assertion; it does not touch either unit's data.
"""

from __future__ import annotations

import enum
import uuid

from sqlalchemy import Enum, ForeignKey, Index, LargeBinary, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey
from app.security.field_aad import field_aad


class LinkStatus(str, enum.Enum):
    pending = "pending"
    confirmed = "confirmed"
    removed = "removed"


ACTIVE_LINK_STATUSES = (LinkStatus.pending, LinkStatus.confirmed)
_ACTIVE_SQL = text("status IN ('pending', 'confirmed')")


class MemberLink(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "member_links"
    # One active link per person per connection, on each side. A person proposed from their own
    # unit in one link and confirmed into another sits in both columns, which no unique index
    # can compare: that case is refused by propose/confirm under the connection's row lock.
    __table_args__ = (
        Index(
            "uq_member_links_active_a_member",
            "connection_id",
            "a_member_id",
            unique=True,
            postgresql_where=_ACTIVE_SQL,
            sqlite_where=_ACTIVE_SQL,
        ),
        Index(
            "uq_member_links_active_b_member",
            "connection_id",
            "b_member_id",
            unique=True,
            postgresql_where=_ACTIVE_SQL,
            sqlite_where=_ACTIVE_SQL,
        ),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("unit_connections.id", ondelete="CASCADE"), index=True
    )
    # Proposer side.
    a_family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    a_member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    # Other side (filled in on confirmation).
    b_family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    b_member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), default=None, index=True
    )
    # Each person's name, sealed to the OTHER family's key (app/services/link_names.py): a's is
    # read by b's family and b's by a's. Null when stored in clear, or once the link ended.
    a_name_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    b_name_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    # The proposer's *suggested* counterpart in the other unit — pre-fills the
    # confirmer's choice but does not assert the link (b_member_id stays null until
    # the other unit confirms). SET NULL if that member is later deleted.
    suggested_b_member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="SET NULL"), default=None
    )

    # The families' identity link survives the confirmer's login closure.
    confirmed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    status: Mapped[LinkStatus] = mapped_column(
        Enum(LinkStatus), default=LinkStatus.pending, index=True
    )

    def aad_context(self, column: str) -> bytes:
        return field_aad("member_link", self.id, column)

    def other_family(self, family_id: uuid.UUID) -> uuid.UUID:
        return self.b_family_id if family_id == self.a_family_id else self.a_family_id
