"""Biological relationships between people — the genetic edges of the tree.

Edges connect two :class:`FamilyMember` rows *within one unit* (a unit's own view
of its family structure). Cross-unit identity is established separately by
``MemberLink`` (planned), which lets two units' graphs merge into one logical
tree without sharing keys.

Only ``PARENT`` and ``SIBLING`` are genetic and drive degree-of-relatedness;
``PARTNER`` is recorded for completeness (e.g. to attach a non-blood spouse to
the tree) but is ignored by hereditary reasoning. ``CHILD`` is just the inverse
of ``PARENT`` and is never stored — record the parent→child direction.
"""

from __future__ import annotations

import enum
import uuid

from sqlalchemy import Boolean, CheckConstraint, Enum, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPrimaryKey


class RelationType(str, enum.Enum):
    parent = "parent"  # from_member is the parent of to_member
    sibling = "sibling"  # symmetric
    partner = "partner"  # symmetric, non-genetic

    @property
    def is_genetic(self) -> bool:
        return self in (RelationType.parent, RelationType.sibling)

    @property
    def is_symmetric(self) -> bool:
        return self in (RelationType.sibling, RelationType.partner)


class MemberRelationship(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "member_relationships"
    __table_args__ = (
        UniqueConstraint(
            "from_member_id", "to_member_id", "relation_type", name="uq_relationship_edge"
        ),
        CheckConstraint("from_member_id <> to_member_id", name="ck_relationship_distinct"),
    )

    # Scopes the edge to a unit; both members must belong to this family.
    family_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("families.id", ondelete="CASCADE"), index=True
    )
    from_member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    to_member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), index=True
    )
    relation_type: Mapped[RelationType] = mapped_column(Enum(RelationType))
    note: Mapped[str | None] = mapped_column(String(200), default=None)
    # Sibling edges only: a half-/step-sibling does NOT share a full parent set, so
    # shared-parentage propagation skips them (no parent union on create, and a
    # parent added later doesn't reach them). They're still degree-1 relatives for
    # hereditary reasoning, but the degree walk never continues from them into their
    # OTHER parent (compute_tree walks a half move only through the shared parent).
    half: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Is this a *genetic* link? False = adoptive/step/social (an adopted child, a
    # step-parent, a non-blood sibling). A non-biological edge is shown in the tree
    # (it's a real relationship) and spans generations for layout, but is EXCLUDED
    # from degree-of-relatedness and hereditary reach — no heritable variant travels
    # it. The opposite of `half`, which still counts: adoptive shares *no* blood.
    biological: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
