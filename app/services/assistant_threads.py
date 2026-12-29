"""Author-only conversational cache, complete provenance, and derived-history erasure."""

from __future__ import annotations

import uuid
from typing import Any, cast

from fastapi import HTTPException
from sqlalchemy import delete, or_, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.assistant import (
    AssistantThread,
    AssistantThreadSource,
    AssistantThreadSubject,
)
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.user import User
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_read_lock
from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy
from app.services.private_egress import SourceRef, processing_sources_eligible

UNAVAILABLE_MESSAGE = "This conversation is no longer available. Start a new conversation."


def unavailable() -> HTTPException:
    return HTTPException(404, "conversation not found")


async def lock_assistant_access(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    user_id: uuid.UUID,
    write: bool,
    erase: bool = False,
) -> None:
    # The complete family set is this one tenant. No source can widen it.
    if write or erase:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
    else:
        await acquire_family_crypto_read_lock(session, family_id)
    if not (
        await evaluate_target_policy(
            session,
            PolicyActor(user_id),
            family_id,
            "assistant",
            PolicyAction("erase" if erase else "write" if write else "read"),
        )
    ).allowed:
        raise unavailable()
    role = await session.scalar(
        select(Membership.role)
        .join(User, User.id == Membership.user_id)
        .join(Family, Family.id == Membership.family_id)
        .where(
            Membership.family_id == family_id,
            Membership.user_id == user_id,
            User.is_active.is_(True),
            Family.erasure_requested_at.is_(None),
        )
    )
    if role is None or (write and role == Role.viewer):
        raise unavailable()
    pending_self = await session.scalar(
        select(FamilyMember.id)
        .where(
            FamilyMember.family_id == family_id,
            FamilyMember.user_id == user_id,
            FamilyMember.erasure_requested_at.is_not(None),
        )
        .limit(1)
    )
    if pending_self is not None:
        raise unavailable()


async def thread_dependencies(
    session: AsyncSession,
    thread: AssistantThread,
) -> tuple[frozenset[uuid.UUID], tuple[SourceRef, ...]]:
    subjects = frozenset(
        await session.scalars(
            select(AssistantThreadSubject.member_id).where(
                AssistantThreadSubject.thread_id == thread.id,
                AssistantThreadSubject.family_id == thread.family_id,
            )
        )
    )
    rows = (
        await session.execute(
            select(
                AssistantThreadSource.source_kind,
                AssistantThreadSource.source_id,
                AssistantThreadSource.member_id,
            ).where(
                AssistantThreadSource.thread_id == thread.id,
                AssistantThreadSource.family_id == thread.family_id,
            )
        )
    ).all()
    return subjects, tuple(SourceRef(*row) for row in rows)


async def _eligible(session: AsyncSession, thread: AssistantThread) -> bool:
    subjects, sources = await thread_dependencies(session, thread)
    if thread.member_id is not None and thread.member_id not in subjects:
        return False
    if any(ref.member_id is not None and ref.member_id not in subjects for ref in sources):
        return False
    return await processing_sources_eligible(
        session, family_id=thread.family_id, sources=sources, member_ids=subjects
    )


async def load_author_thread(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    thread_id: uuid.UUID,
    user_id: uuid.UUID,
    for_update: bool = False,
    for_write: bool = False,
    for_erase: bool = False,
) -> AssistantThread:
    await lock_assistant_access(
        session, family_id=family_id, user_id=user_id, write=for_write, erase=for_erase
    )
    query = (
        select(AssistantThread)
        .where(
            AssistantThread.id == thread_id,
            AssistantThread.family_id == family_id,
            AssistantThread.created_by == user_id,
            AssistantThread.provenance_complete.is_(True),
        )
        .execution_options(populate_existing=True)
    )
    if for_update:
        query = query.with_for_update()
    thread = await session.scalar(query)
    # Eligibility guards reading. Erasing needs only authorship and current access: a
    # conversation hidden because a cited source was deleted or made private still quotes it,
    # and its author must be able to destroy it.
    if thread is None or (not for_erase and not await _eligible(session, thread)):
        raise unavailable()
    return thread


async def list_author_threads(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    user_id: uuid.UUID,
) -> list[AssistantThread]:
    await lock_assistant_access(session, family_id=family_id, user_id=user_id, write=False)
    candidates = list(
        await session.scalars(
            select(AssistantThread)
            .where(
                AssistantThread.family_id == family_id,
                AssistantThread.created_by == user_id,
                AssistantThread.provenance_complete.is_(True),
            )
            .order_by(AssistantThread.updated_at.desc())
            .execution_options(populate_existing=True)
        )
    )
    return [thread for thread in candidates if await _eligible(session, thread)]


async def selected_subjects(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID | None,
) -> frozenset[uuid.UUID]:
    query = select(FamilyMember.id).where(
        FamilyMember.family_id == family_id,
        FamilyMember.erasure_requested_at.is_(None),
    )
    if member_id is not None:
        query = query.where(FamilyMember.id == member_id)
    subjects = frozenset(await session.scalars(query))
    if member_id is not None and member_id not in subjects:
        raise unavailable()
    return subjects


async def record_thread_dependencies(
    session: AsyncSession,
    *,
    thread: AssistantThread,
    member_ids: frozenset[uuid.UUID],
    sources: tuple[SourceRef, ...],
    complete: bool,
    initial: bool = False,
) -> None:
    # All callers hold family then thread locks. Preserve the entire union across turns.
    subjects = member_ids | frozenset(ref.member_id for ref in sources if ref.member_id is not None)
    if not await processing_sources_eligible(
        session, family_id=thread.family_id, sources=sources, member_ids=subjects
    ):
        raise unavailable()
    old_subjects, old_sources = await thread_dependencies(session, thread)
    for mid in sorted(subjects - old_subjects):
        session.add(
            AssistantThreadSubject(family_id=thread.family_id, thread_id=thread.id, member_id=mid)
        )
    known = {(ref.kind, ref.source_id) for ref in old_sources}
    for ref in sorted(set(sources), key=lambda ref: (ref.kind, ref.source_id.hex)):
        if (ref.kind, ref.source_id) not in known:
            session.add(
                AssistantThreadSource(
                    family_id=thread.family_id,
                    thread_id=thread.id,
                    source_kind=ref.kind,
                    source_id=ref.source_id,
                    member_id=ref.member_id,
                )
            )
            known.add((ref.kind, ref.source_id))
    thread.provenance_complete = complete if initial else thread.provenance_complete and complete
    await session.flush()


async def erase_person_threads(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
) -> int:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    result = await session.execute(
        delete(AssistantThread)
        .where(
            AssistantThread.family_id == family_id,
            or_(
                AssistantThread.member_id == member_id,
                AssistantThread.provenance_complete.is_(False),
                AssistantThread.id.in_(
                    select(AssistantThreadSubject.thread_id).where(
                        AssistantThreadSubject.family_id == family_id,
                        AssistantThreadSubject.member_id == member_id,
                    )
                ),
                AssistantThread.id.in_(
                    select(AssistantThreadSource.thread_id).where(
                        AssistantThreadSource.family_id == family_id,
                        AssistantThreadSource.member_id == member_id,
                    )
                ),
            ),
        )
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount
