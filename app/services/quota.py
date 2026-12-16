"""Per-unit quotas: member seats and storage.

A family unit may cap how many tracked people it holds (seats) and how many bytes
of uploaded files it stores. ``None`` means **unlimited** (the self-hosting
default); a hosted deployment stamps per-plan limits at unit creation
(``DM_DEFAULT_MEMBER_SEATS`` / ``DM_DEFAULT_STORAGE_MB``). Enforcement lives here
so member-creation and document-upload share one definition.

:func:`admit_quota` is the ONLY member/user/storage algorithm; refusals are
the typed 409/413 of ``app/schemas/quota.py`` (never 401/403). Storage is LOGICAL accepted
bytes (documents ``len(raw)``, profile photos the accepted bytes, meal photos the sanitized
JPEG, routes the exact UTF-8 of the canonical route JSON); the size columns carry
``>= 0`` checks. :func:`admit_person_creation` is the durable 20-new-people/user/UTC-day
bound.
"""

from __future__ import annotations

import datetime
import math
import uuid
from dataclasses import dataclass
from typing import Any, cast

from fastapi import HTTPException, status
from sqlalchemy import Table, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document
from app.models.exercise import WorkoutSession
from app.models.family import Family, FamilyMember, Membership
from app.models.nutrition import MealPhoto
from app.models.quota import PERSON_CREATION_DAILY_LIMIT, PersonCreationDaily
from app.schemas.quota import QUOTA_MESSAGES, QUOTA_STATUS, QuotaCode
from app.security.locks import acquire_family_crypto_lock


@dataclass
class Usage:
    members_used: int
    member_seats: int | None  # None == unlimited
    users_used: int  # login accounts (memberships) in this unit
    user_seats: int | None  # None == unlimited
    storage_used_bytes: int
    storage_quota_bytes: int | None  # None == unlimited


async def _storage_used(session: AsyncSession, family_id: uuid.UUID) -> int:
    """Total stored bytes for a unit: uploaded documents + member profile photos + workout
    GPS routes + meal photos. Photo/route sizes are metered via their Tier-0 size columns
    (set at write time) so they count regardless of blob backend — under the "fs" object
    store the ``*_ciphertext`` columns are empty, so ``length()`` on them would
    under-count."""
    docs = (
        await session.execute(
            select(func.coalesce(func.sum(Document.size_bytes), 0)).where(
                Document.family_id == family_id,
                # A metadata-only import stores no bytes.
                Document.file_available.is_(True),
            )
        )
    ).scalar_one()
    photos = (
        await session.execute(
            select(func.coalesce(func.sum(FamilyMember.photo_size_bytes), 0)).where(
                FamilyMember.family_id == family_id, FamilyMember.has_photo.is_(True)
            )
        )
    ).scalar_one()
    routes = (
        await session.execute(
            select(func.coalesce(func.sum(WorkoutSession.route_size_bytes), 0)).where(
                WorkoutSession.family_id == family_id, WorkoutSession.has_route.is_(True)
            )
        )
    ).scalar_one()
    meal_photos = (
        await session.execute(
            select(func.coalesce(func.sum(MealPhoto.image_size_bytes), 0)).where(
                MealPhoto.family_id == family_id
            )
        )
    ).scalar_one()
    return int(docs) + int(photos) + int(routes) + int(meal_photos)


async def get_usage(session: AsyncSession, family: Family) -> Usage:
    members = (
        await session.execute(
            select(func.count())
            .select_from(FamilyMember)
            .where(FamilyMember.family_id == family.id)
        )
    ).scalar_one()
    users = (
        await session.execute(
            select(func.count()).select_from(Membership).where(Membership.family_id == family.id)
        )
    ).scalar_one()
    storage = await _storage_used(session, family.id)
    return Usage(
        members_used=int(members),
        member_seats=family.member_seats,
        users_used=int(users),
        user_seats=family.user_seats,
        storage_used_bytes=int(storage),
        storage_quota_bytes=family.storage_quota_bytes,
    )


async def lock_family(session: AsyncSession, family_id: uuid.UUID) -> None:
    """Take a row lock on the family so a check-then-insert (seat/storage) can't be raced
    by a concurrent request in another transaction: the second caller blocks here until the
    first commits, then counts the first's row and is bounded correctly. The lock is held to
    end-of-transaction (``get_session`` commits on success). No-op on SQLite (tests), which
    has no row-level locking — production is Postgres.

    The family crypto advisory lock comes FIRST (the documented order: the sorted family
    lock set before target row locks). A seat/edge writer that later opens a write cipher
    must never hold this row while it waits for that advisory lock: report reads, the
    erasure guard and the family cut take the advisory lock, then a row lock on this same
    family row, and the two orders deadlock. Re-entrant when the caller froze the family.
    An absent family is the ordinary 404 "unit not found"."""
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    found = (
        await session.execute(
            select(Family.id).where(Family.id == family_id).with_for_update(key_share=True)
        )
    ).scalar_one_or_none()
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unit not found")


def quota_refusal(code: QuotaCode, *, retry_after: int | None = None) -> HTTPException:
    """The ONE typed quota/family/churn refusal (``app/schemas/quota.py`` table). Never a
    JSON 401/403. Only the daily person limit carries a (dynamic) ``Retry-After``."""
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
    return HTTPException(
        QUOTA_STATUS[code], {"code": code, "message": QUOTA_MESSAGES[code]}, headers=headers
    )


def _check_amount(amount: object) -> int:
    if type(amount) is not int or amount < 0:
        raise ValueError("invalid quota amount")
    return amount


async def admit_quota(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    members: int = 0,
    users: int = 0,
    new_bytes: int = 0,
    replaced_bytes: int = 0,
) -> None:
    """The ONE atomic member/user/storage admission.

    ``new_bytes`` is the caller's actual accepted logical payload; ``replaced_bytes`` the
    stored size of the resource it replaces, read by the caller from the freshly locked,
    family-scoped row — never from a request. Every amount is a non-negative int (a negative
    declaration is an internal error, never credit). Under the family freeze the limit
    columns are re-read (no cached "unlimited" shortcut can miss a concurrent quota change)
    and usage counted without autoflush, so an unadmitted pending row is never counted as
    already admitted. Growth must fit; an equal or shrinking replacement and every removal
    are admitted even above a newly reduced quota. Never commits."""
    for amount in (members, users, new_bytes, replaced_bytes):
        _check_amount(amount)
    with session.no_autoflush:
        await lock_family(session, family_id)
        family = await session.get(Family, family_id)
        if family is None:  # pragma: no cover - lock_family already refused
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unit not found")
        await session.refresh(family, ["member_seats", "user_seats", "storage_quota_bytes"])
        member_seats, user_seats = family.member_seats, family.user_seats
        storage_quota = family.storage_quota_bytes
        if members and member_seats is not None:
            used = (
                await session.execute(
                    select(func.count())
                    .select_from(FamilyMember)
                    .where(FamilyMember.family_id == family_id)
                )
            ).scalar_one()
            if int(used) + members > member_seats:
                raise quota_refusal("member_limit_reached")
        if users and user_seats is not None:
            used = (
                await session.execute(
                    select(func.count())
                    .select_from(Membership)
                    .where(Membership.family_id == family_id)
                )
            ).scalar_one()
            if int(used) + users > user_seats:
                raise quota_refusal("user_limit_reached")
        if new_bytes or replaced_bytes:
            stored = await _storage_used(session, family_id)
            if replaced_bytes > stored:
                raise ValueError("invalid replacement charge")
            if (
                new_bytes > replaced_bytes
                and storage_quota is not None
                and stored - replaced_bytes + new_bytes > storage_quota
            ):
                raise quota_refusal("storage_limit_reached")


async def ensure_member_seat(session: AsyncSession, family: Family, *, incoming: int = 1) -> None:
    """409 ``member_limit_reached`` if ``incoming`` more people would exceed the seats.

    ``incoming`` > 1 is the bulk case, checked once up front so a partial import can never
    land. Delegates to :func:`admit_quota`."""
    await admit_quota(session, family.id, members=incoming)


async def ensure_user_seat(session: AsyncSession, family: Family) -> None:
    """409 ``user_limit_reached`` if one more login would exceed the user seats."""
    await admit_quota(session, family.id, users=1)


async def ensure_storage(session: AsyncSession, family: Family, incoming_bytes: int) -> None:
    """413 ``storage_limit_reached`` if ``incoming_bytes`` more would exceed the quota."""
    await admit_quota(session, family.id, new_bytes=incoming_bytes)


@dataclass(frozen=True)
class AcceptedQuota:
    """Accepted facts of an aggregate import, computed from validated content (people
    actually created, logical bytes actually stored) — never from a request or an archive
    declaration."""

    members: int = 0
    storage_bytes: int = 0


async def admit_accepted_quota(
    session: AsyncSession, family_id: uuid.UUID, accepted: AcceptedQuota
) -> None:
    """One admission for a whole import, before its first insert."""
    await admit_quota(
        session, family_id, members=accepted.members, new_bytes=accepted.storage_bytes
    )


class PersonActorRequired(RuntimeError):
    """An import that creates people was run without an initiating login (internal misuse:
    the CLI and workers must name one)."""

    def __init__(self) -> None:
        super().__init__("an import that creates people needs an initiating login")


@dataclass(frozen=True)
class QuotaBaseline:
    """Family usage at the start of an aggregate import, read under the family freeze."""

    family_id: uuid.UUID
    members_used: int
    storage_used: int


async def quota_baseline(session: AsyncSession, family_id: uuid.UUID) -> QuotaBaseline:
    """Freeze the family and record its usage BEFORE an import writes anything."""
    await lock_family(session, family_id)
    with session.no_autoflush:
        members = (
            await session.execute(
                select(func.count())
                .select_from(FamilyMember)
                .where(FamilyMember.family_id == family_id)
            )
        ).scalar_one()
        storage = await _storage_used(session, family_id)
    return QuotaBaseline(family_id, int(members), int(storage))


async def admit_import_growth(
    session: AsyncSession,
    baseline: QuotaBaseline,
    *,
    actor_user_id: uuid.UUID | None,
    relocation: bool = False,
) -> AcceptedQuota:
    """All-or-nothing capacity for an aggregate import (portable archive, move-out copy),
    measured from what the import ACTUALLY wrote — people created, logical bytes stored
    (document ``len(raw)``, profile photos, sanitized meal photos once each, routes) — never
    from archive declarations. Called after the import's final flush, in the SAME
    transaction and under the family freeze :func:`quota_baseline` took, so nothing else can
    grow the family in between and a refusal rolls the entire import back.

    ``actor_user_id`` spends the daily new-person allowance for every created person.
    ``relocation=True`` is only for identity-preserving moves of already-owned people
    (self move-out, graduation, a leave copy): they still need seats, never the allowance."""
    await session.flush()
    now = await quota_baseline(session, baseline.family_id)
    accepted = AcceptedQuota(
        members=max(0, now.members_used - baseline.members_used),
        storage_bytes=max(0, now.storage_used - baseline.storage_used),
    )
    family = await session.get(Family, baseline.family_id)
    if family is None:  # pragma: no cover - quota_baseline already refused
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unit not found")
    await session.refresh(family, ["member_seats", "storage_quota_bytes"])
    if (
        accepted.members
        and family.member_seats is not None
        and now.members_used > family.member_seats
    ):
        raise quota_refusal("member_limit_reached")
    if (
        accepted.storage_bytes
        and family.storage_quota_bytes is not None
        and now.storage_used > family.storage_quota_bytes
    ):
        raise quota_refusal("storage_limit_reached")
    if accepted.members and not relocation:
        if actor_user_id is None:
            # A person-producing import needs a real initiating login: an unattributed
            # worker/CLI import can never become an unmetered source of new people.
            raise PersonActorRequired()
        await admit_person_creation(session, actor_user_id=actor_user_id, incoming=accepted.members)
    return accepted


def _seconds_to_utc_midnight(now: datetime.datetime) -> int:
    tomorrow = (now + datetime.timedelta(days=1)).date()
    midnight = datetime.datetime.combine(tomorrow, datetime.time(), tzinfo=datetime.UTC)
    return max(1, math.ceil((midnight - now).total_seconds()))


async def admit_person_creation(
    session: AsyncSession,
    *,
    actor_user_id: uuid.UUID,
    incoming: int,
    now: datetime.datetime | None = None,
) -> None:
    """Spend ``incoming`` of ``actor_user_id``'s 20 new people for the current UTC day.

    One conditional upsert, in the caller's write transaction: the counter only moves when
    the result stays within the limit, so concurrent creators in different families are
    bounded by this row, not a family lock. Deletion never refunds it; erasure, survivor
    reprovisioning and identity-preserving recovery never call it. Call it AFTER the
    family freeze and idempotency replay, before the first new-person insert. Refusal is
    429 ``person_creation_limit`` with ``Retry-After`` = seconds to the next UTC midnight."""
    _check_amount(incoming)
    if incoming == 0:
        return
    at = now if now is not None else datetime.datetime.now(datetime.UTC)
    if at.tzinfo is None:
        raise ValueError("naive instant")
    at = at.astimezone(datetime.UTC)
    day = at.date()
    refuse = quota_refusal("person_creation_limit", retry_after=_seconds_to_utc_midnight(at))
    if incoming > PERSON_CREATION_DAILY_LIMIT:
        raise refuse
    dialect = session.get_bind().dialect.name
    insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
    table = cast(Table, PersonCreationDaily.__table__)
    stmt: Any = insert_fn(table).values(
        actor_user_id=actor_user_id, utc_day=day, created_count=incoming
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[table.c.actor_user_id, table.c.utc_day],
        set_={"created_count": table.c.created_count + incoming},
        where=table.c.created_count + incoming <= PERSON_CREATION_DAILY_LIMIT,
    ).returning(table.c.created_count)
    with session.no_autoflush:
        admitted = (await session.execute(stmt)).scalar_one_or_none()
    if admitted is None:
        raise refuse


async def get_family(session: AsyncSession, family_id: uuid.UUID) -> Family:
    family = await session.get(Family, family_id)
    if family is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unit not found")
    return family
