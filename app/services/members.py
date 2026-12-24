"""Family-scoped person resolution for live API requests."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from typing import Literal, overload

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.family import FamilyMember


@overload
async def get_member(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    *,
    detail: str = "family member not found",
    named: bool = True,
    allow_missing: Literal[False] = False,
) -> FamilyMember: ...


@overload
async def get_member(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    *,
    detail: str = "family member not found",
    named: bool = True,
    allow_missing: Literal[True],
) -> FamilyMember | None: ...


async def get_member(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    *,
    detail: str = "family member not found",
    named: bool = True,
    allow_missing: bool = False,
) -> FamilyMember | None:
    """Resolve an active person in the addressed family; pending erasure is absent.

    ``named`` puts a self-keyed family's name back in memory, which opens the family key. A
    write that takes its family locks later passes False: the key's audit row would otherwise
    be pending ahead of the locks, which refuse to start over pending work.

    ``allow_missing`` is for a list or download filter. It never reads the name, so checking the
    filter opens no key."""
    member = (
        await session.execute(
            select(FamilyMember)
            .where(
                FamilyMember.id == member_id,
                FamilyMember.family_id == family_id,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if member is None and allow_missing:
        return None  # List/archive filters retain their existing empty-result semantics.
    if member is None or member.erasure_requested_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail)
    if named and not allow_missing and member.display_name_ciphertext:
        from app.security.tno_metadata import hydrate_member_display_names

        await hydrate_member_display_names(session, family_id, [member])
    return member


async def family_names(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_ids: Collection[uuid.UUID],
    *,
    work_done: bool = False,
) -> dict[uuid.UUID, str]:
    """The names of ``member_ids`` in this family, for the labels of an answer.

    A family that holds its own keys seals its names, so the stored column is empty. They are
    opened once here with the key the request carries. Without a key the names are left out: a
    waiting emergency request must show on a device that is still locked. A key that needs
    refreshing gets the usual 428, so the device sends the request again. ``work_done`` is for a
    change that is already saved, which a label must never fail."""
    from app.security.tno_metadata import hydrate_member_display_names

    if not member_ids:
        return {}
    members = list(
        (
            await session.execute(
                select(FamilyMember).where(
                    FamilyMember.family_id == family_id, FamilyMember.id.in_(member_ids)
                )
            )
        ).scalars()
    )
    try:
        await hydrate_member_display_names(session, family_id, members, skip_damaged=True)
    except HTTPException as exc:
        locked = isinstance(exc.detail, dict) and exc.detail.get("code") == "vault_locked"
        if not (work_done or locked):
            raise
    return {m.id: m.display_name for m in members if m.display_name}


def readable_name(member: FamilyMember) -> str | None:
    """The person's name when anyone may read it here; None when it is sealed under keys only the
    family's devices hold. For a caller outside the family, such as an invited login."""
    return None if member.display_name_ciphertext else member.display_name


async def require_member_present(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    *,
    detail: str = "family member not found",
) -> None:
    """``get_member``'s existence rule (in the addressed family, not pending erasure) from
    Tier-0 columns only. For a caller acting on ANOTHER family's person, whose names this
    caller can't decrypt (a device-held family holds that key on its own devices)."""
    found = await session.scalar(
        select(FamilyMember.id).where(
            FamilyMember.id == member_id,
            FamilyMember.family_id == family_id,
            FamilyMember.erasure_requested_at.is_(None),
        )
    )
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail)


def require_person_departure_authority(member: FamilyMember, actor_user_id: uuid.UUID) -> None:
    if member.user_id is not None and member.user_id != actor_user_id:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "code": "person_has_login",
                "message": "This person has their own login. They can leave this family from "
                "Settings → Families and choose what stays.",
            },
        )
