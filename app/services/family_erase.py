"""Family-erasure shared types and the solely occupied family lookup."""

from __future__ import annotations

import dataclasses
import uuid

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family import Membership, Role
from app.services.erasure.guard import pending_login_erasure
from app.services.erasure.sweep import (  # noqa: F401 - compatibility for existing callers/tests
    ERASE_EXCLUDED_TABLES,
)
from app.services.erasure.sweep import erase_bridge_rows as _erase_bridge_rows  # noqa: F401
from app.services.erasure.sweep import erase_tables as _erase_tables  # noqa: F401


@dataclasses.dataclass
class ReprovisionedUser:
    """An active survivor left without a family who received a fresh personal unit."""

    user_id: uuid.UUID
    email: str
    new_family_id: uuid.UUID


async def login_memberships(
    session: AsyncSession, user_id: uuid.UUID, *, lock: bool = False
) -> dict[uuid.UUID, list[Membership]]:
    """Read one membership view; preflight callers use it without row locks."""
    # Lock the caller and their co-members in one ordered view, so competing
    # closures acquire the same rows in the same order.
    statement = (
        select(Membership)
        .where(
            or_(Membership.user_id == user_id, ~pending_login_erasure(Membership.user_id)),
            Membership.family_id.in_(
                select(Membership.family_id).where(Membership.user_id == user_id)
            ),
        )
        .order_by(Membership.family_id, Membership.id)
        .execution_options(populate_existing=True)
    )
    if lock:
        statement = statement.with_for_update(of=Membership)
    memberships = list((await session.execute(statement)).scalars())
    my_families = {
        membership.family_id for membership in memberships if membership.user_id == user_id
    }
    by_family: dict[uuid.UUID, list[Membership]] = {}
    for membership in memberships:
        if membership.family_id in my_families:
            by_family.setdefault(membership.family_id, []).append(membership)
    return by_family


def membership_signature(
    by_family: dict[uuid.UUID, list[Membership]],
) -> tuple[tuple[uuid.UUID, uuid.UUID, uuid.UUID, Role, Role | None], ...]:
    """Value snapshot: ORM rows may refresh while password verification is parked."""
    return tuple(
        (m.family_id, m.id, m.user_id, m.role, m.pending_role)
        for family_id in sorted(by_family)
        for m in by_family[family_id]
    )


async def locked_login_memberships(
    session: AsyncSession, user_id: uuid.UUID
) -> dict[uuid.UUID, list[Membership]]:
    """Classify a login's families and choices from one locked membership view."""
    return await login_memberships(session, user_id, lock=True)


async def sole_owner_family_ids(session: AsyncSession, user_id: uuid.UUID) -> list[uuid.UUID]:
    """Every family where `user_id` is the ONLY membership; locks last until commit."""
    by_family = await locked_login_memberships(session, user_id)
    return [family_id for family_id, memberships in by_family.items() if len(memberships) == 1]
