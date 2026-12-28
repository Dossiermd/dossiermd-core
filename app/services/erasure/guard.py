"""Access and restore safeguards for erasure cuts."""

from __future__ import annotations

import uuid
from collections.abc import Collection

from sqlalchemy import and_, delete, false, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

from app.models.erasure import ErasureRequest
from app.models.family import Family, FamilyMember
from app.services.erasure.ledger_index import find_family_erasure
from app.services.erasure.restore import replay_incomplete_predicate

SUBJECT_DELETING_STATUS = "Paused: the person is being deleted."


def _open_request() -> ColumnElement[bool]:
    # Either marker of an unfinished request keeps it authoritative.
    return or_(ErasureRequest.completed_at.is_(None), ErasureRequest.status != "completed")


def pending_erasure_predicate(
    *,
    family_id: uuid.UUID | InstrumentedAttribute[uuid.UUID] | ColumnElement[uuid.UUID],
    member_id: uuid.UUID
    | InstrumentedAttribute[uuid.UUID]
    | ColumnElement[uuid.UUID]
    | None = None,
) -> ColumnElement[bool]:
    """The ONE pending-erasure decision: true denies every new release.

    A missing or foreign family/person, a family/person pending timestamp, any open
    family/person request, an open login request for the person's current login, or an
    unfinished restore/replay generation for the family.
    Family existence is checked even for a person selector. Metadata only; SQL member
    expressions correlate the same rule into source queries before materialization.
    """
    # The nested checks compare with Family.id: SQLAlchemy correlates only with the query right
    # around them, so a caller's column there would read as every row of the caller's table.
    family_live = (
        select(Family.id)
        .where(
            Family.id == family_id,
            Family.erasure_requested_at.is_(None),
            ~select(ErasureRequest.id)
            .where(
                ErasureRequest.scope == "family",
                ErasureRequest.target_family_id == Family.id,
                _open_request(),
            )
            .exists(),
            ~replay_incomplete_predicate(Family.id),
        )
        .exists()
    )
    if member_id is None:
        return ~family_live
    person = FamilyMember.__table__.alias()
    person_live = (
        select(person.c.id)
        .where(
            person.c.id == member_id,
            person.c.family_id == family_id,
            person.c.erasure_requested_at.is_(None),
            ~select(ErasureRequest.id)
            .where(
                _open_request(),
                or_(
                    and_(
                        ErasureRequest.scope == "person",
                        ErasureRequest.target_member_id == person.c.id,
                    ),
                    and_(
                        ErasureRequest.scope == "login",
                        person.c.user_id.is_not(None),
                        ErasureRequest.target_user_id == person.c.user_id,
                    ),
                ),
            )
            .correlate(person)
            .exists(),
        )
        .exists()
    )
    return ~and_(family_live, person_live)


async def removed_completely(
    session: AsyncSession, member_ids: Collection[uuid.UUID]
) -> set[uuid.UUID]:
    """The people among ``member_ids`` whose waiting deletion takes their place in the tree too.
    Anything but an open request that keeps the place counts as removed. Read from the database,
    so a caller that holds the family locks sees every accepted deletion."""
    going = set(
        await session.scalars(
            select(FamilyMember.id).where(
                FamilyMember.id.in_(member_ids), FamilyMember.erasure_requested_at.is_not(None)
            )
        )
    )
    if not going:
        return going
    rows = await session.execute(
        select(ErasureRequest.target_member_id, ErasureRequest.options).where(
            ErasureRequest.scope == "person",
            ErasureRequest.target_member_id.in_(going),
            _open_request(),
        )
    )
    keeps_place: dict[uuid.UUID, bool] = {}
    for member_id, options in rows:
        keeps = (options or {}).get("stays") in (
            "placeholder",
            "placeholder_hereditary",
            "everything",
        )
        keeps_place[member_id] = keeps and keeps_place.get(member_id, True)
    return {member_id for member_id in going if not keeps_place.get(member_id, False)}


async def subject_erasure_pending(
    session: AsyncSession, *, family_id: uuid.UUID, member_id: uuid.UUID | None = None
) -> bool:
    """Current, uncached decision under the caller's complete sorted family freeze.

    Family then person SHARE locks fence raw marker writers outside the advisory
    protocol until the caller's transaction ends. Never projects ciphertext.
    """
    with session.no_autoflush:
        if (
            await session.scalar(
                select(Family.id).where(Family.id == family_id).with_for_update(read=True)
            )
            is None
        ):
            return True
        if member_id is not None and (
            await session.scalar(
                select(FamilyMember.id)
                .where(FamilyMember.id == member_id, FamilyMember.family_id == family_id)
                .with_for_update(read=True)
            )
            is None
        ):
            return True
        return bool(
            await session.scalar(
                select(pending_erasure_predicate(family_id=family_id, member_id=member_id))
            )
        )


async def cancel_subject_report_egress(
    session: AsyncSession, *, family_id: uuid.UUID, member_id: uuid.UUID | None = None
) -> None:
    """Retire unreleased report intents for an erasing subject (family scope: all of them).

    Metadata only and idempotent; the caller holds the complete family freeze and owns
    the commit, so a rollback restores the cut and this retirement together. Runs before
    the cut's capability/grant deletion: requests carry no member column of their own.
    """
    from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
    from app.models.report import ProfileShareLink, ReportSchedule, ReportTemplate
    from app.models.schedule import Notification
    from app.services.share_link import _now

    now = _now()
    grants = select(BreakGlassGrant.id).where(BreakGlassGrant.family_id == family_id)
    links = select(ProfileShareLink.id).where(ProfileShareLink.family_id == family_id)
    templates = select(ReportTemplate.id).where(ReportTemplate.family_id == family_id)
    if member_id is not None:
        grants = grants.where(BreakGlassGrant.member_id == member_id)
        links = links.where(ProfileShareLink.member_id == member_id)
        templates = templates.where(ReportTemplate.member_id == member_id)
    with session.no_autoflush:
        requests = list(
            await session.scalars(
                select(BreakGlassRequest.id).where(
                    BreakGlassRequest.grant_id.in_(grants),
                    or_(
                        BreakGlassRequest.status == "pending",
                        BreakGlassRequest.released_link_id.in_(links),
                    ),
                )
            )
        )
    await session.execute(
        update(BreakGlassRequest)
        .where(BreakGlassRequest.id.in_(requests), BreakGlassRequest.status == "pending")
        .values(status="cancelled")
        .execution_options(synchronize_session="fetch")
    )
    await session.execute(
        delete(Notification)
        .where(
            Notification.kind == "break_glass",
            Notification.source_record_id.in_(requests) if requests else false(),
        )
        .execution_options(synchronize_session="fetch")
    )
    await session.execute(
        update(ReportSchedule)
        .where(ReportSchedule.template_id.in_(templates), ReportSchedule.active.is_(True))
        .values(active=False, last_status=SUBJECT_DELETING_STATUS)
        .execution_options(synchronize_session="fetch")
    )
    await session.execute(
        update(ProfileShareLink)
        .where(ProfileShareLink.id.in_(links), ProfileShareLink.revoked_at.is_(None))
        .values(revoked_at=now)
        .execution_options(synchronize_session="fetch")
    )
    # Device-sealed copies (ADR-0061): every copy about the subject, or naming them in its
    # manifest, is tombstoned with the cut; the sweep removes offloaded bytes with receipts.
    from app.models.outward import OutwardBlob
    from app.services.outward import retire_blobs, retire_member_blobs

    if member_id is None:
        family_blobs = await session.scalars(
            select(OutwardBlob.id).where(OutwardBlob.family_id == family_id)
        )
        await retire_blobs(session, set(family_blobs), reason="erasure", family_id=family_id)
    else:
        await retire_member_blobs(
            session, family_id=family_id, member_id=member_id, reason="erasure"
        )


def pending_login_erasure(
    user_id: uuid.UUID | InstrumentedAttribute[uuid.UUID],
) -> ColumnElement[bool]:
    """A pending login cut remains authoritative even if is_active becomes stale."""
    return (
        select(ErasureRequest.id)
        .where(
            ErasureRequest.scope == "login",
            ErasureRequest.target_user_id == user_id,
            ErasureRequest.status != "completed",
        )
        .exists()
    )


class ErasedFamilyError(ValueError):
    def __init__(self, family_id: uuid.UUID, accepted_at: str) -> None:
        super().__init__(
            f"family {family_id} was erased on {accepted_at[:10]}; "
            "erased families cannot be restored"
        )
        self.family_id = family_id


async def assert_not_erased(session: AsyncSession, family_id: uuid.UUID) -> None:
    row = (
        await session.execute(
            select(ErasureRequest)
            .where(ErasureRequest.scope == "family", ErasureRequest.target_family_id == family_id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is not None:
        raise ErasedFamilyError(family_id, row.accepted_at.isoformat())
    # The indexed ledger: a hit always refuses; an absence counts only when the
    # index is verified complete and current, else LedgerIndexUnavailable (fail closed).
    entry = await find_family_erasure(session, family_id)
    if entry is not None:
        raise ErasedFamilyError(family_id, str(entry["accepted_at"]))
