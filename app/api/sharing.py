"""Record-sharing endpoints (per-share content keys).

Hereditary conditions are shared automatically with a *connected* unit, which reads
them in its family history via its own key. Owners (owner/admin role) can revoke a
share, which drops the recipient's wrapped CEK. See app/services/sharing.py.
"""

from __future__ import annotations

import contextlib
import datetime
import uuid
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import CurrentUser, get_redis, require_family_access, require_family_admin
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.document import Document, DocumentCollection, DocumentShareLink
from app.models.family import Family, FamilyMember
from app.models.report import ProfileShareLink, ReportSchedule, ReportTemplate
from app.models.share import SharedRecord, ShareStatus
from app.models.user import User
from app.realtime import publish_change
from app.schemas import (
    ReportScheduleOverviewItem,
    SharedRecordSummary,
    ShareOverviewItem,
    SharesOverview,
)
from app.security.envelope import PrivateSlotUnavailableError
from app.security.principal import Principal
from app.security.tno_metadata import (
    REDACTED_FILENAME,
    hydrate_document_names_with_cipher,
    hydrate_member_names_with_cipher,
    open_tno_grant_cipher,
)
from app.services.link_revoke import link_revoke_rights, may_revoke_link
from app.services.report_sections import REVIEW_REQUIRED_STATUS, link_review_required
from app.services.sharing import (
    revoke_share,
)

router = APIRouter(prefix="/families/{family_id}", tags=["sharing"])


async def _publish_shares(redis: Any, shared: SharedRecord) -> None:
    """Tell the owner and the recipient that a record share changed (their Family history /
    Sharing views refetch). Call only AFTER commit, so a refetch can't read the old state;
    both families come from the committed share row, never from the request."""
    for fid in (shared.owner_family_id, shared.recipient_family_id):
        await publish_change(redis, fid, "shares")


async def _open_sealed_names(
    session: AsyncSession,
    family_id: uuid.UUID,
    principal: Principal,
    docs: list[Document],
    people: list[FamilyMember],
) -> None:
    """Put the sealed names of a device-held family's documents and people back in memory.

    Opens the cipher only when something is sealed. Without usable vault keys (locked, stale,
    unrecognised) the names stay sealed and the overview keeps its fallback titles, so a person can
    still see and revoke every link."""
    if not any(d.filename_ciphertext for d in docs) and not any(
        p.display_name_ciphertext for p in people
    ):
        return
    try:
        cipher = await open_tno_grant_cipher(session, family_id, principal)
    except HTTPException as exc:
        # Any refusal of the request's vault keys (locked, stale, unrecognised) keeps the
        # names sealed; only a server fault fails the page.
        if exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
            raise
        return
    try:
        for d in docs:
            with contextlib.suppress(PrivateSlotUnavailableError, KeyError):
                hydrate_document_names_with_cipher(cipher, d)
        for p in people:
            hydrate_member_names_with_cipher(cipher, p)
    finally:
        cipher.close()


@router.get("/shares/overview", response_model=SharesOverview)
async def shares_overview(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> SharesOverview:
    """Every active OUTBOUND grant of access this unit has made, in one place — public
    document/collection links, physician report links and schedules, connected units, and shared
    records — so the user can review and revoke from a single screen. Tier-0 metadata, plus
    the file and person names a device-held family keeps sealed (opened with the request's
    vault grant, when it carries one); revoke via the per-kind endpoints (see
    ShareOverviewItem)."""
    items: list[ShareOverviewItem] = []
    report_schedules: list[ReportScheduleOverviewItem] = []

    now = datetime.datetime.now(tz=datetime.UTC)
    # A link's Revoke is offered only to its creator or an owner/admin.
    can_write, is_admin = await link_revoke_rights(session, family_id, current.user_id)

    def _can_revoke(created_by: uuid.UUID | None) -> bool:
        return may_revoke_link(created_by, current.user_id, can_write=can_write, is_admin=is_admin)

    def _link_status(
        revoked_at: datetime.datetime | None, expires_at: datetime.datetime | None
    ) -> str:
        if revoked_at is not None:
            return "revoked"
        if expires_at is not None:
            exp = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=datetime.UTC)
            if exp < now:
                return "expired"
        return "active"

    # Public document / collection share links (active + expired/revoked history).
    dl_rows = list(
        (
            await session.execute(
                select(DocumentShareLink).where(
                    DocumentShareLink.family_id == family_id,
                    DocumentShareLink.activated_at.is_not(None),  # never finished: no link yet
                )
            )
        ).scalars()
    )
    doc_ids = {lnk.document_id for lnk in dl_rows if lnk.document_id}
    col_ids = {lnk.collection_id for lnk in dl_rows if lnk.collection_id}
    docs = (
        list(
            (
                await session.execute(
                    select(Document).where(
                        Document.id.in_(doc_ids), Document.family_id == family_id
                    )
                )
            ).scalars()
        )
        if doc_ids
        else []
    )
    # Physician profile report links (active + expired/revoked history).
    rl_rows = list(
        (
            await session.execute(
                select(ProfileShareLink).where(
                    ProfileShareLink.family_id == family_id,
                    ProfileShareLink.activated_at.is_not(None),
                )
            )
        ).scalars()
    )

    # Standing report sends remain visible even before their first link is minted, and a
    # review-paused schedule stays listed so the migration pause never hides it.
    schedules = (
        await session.execute(
            select(
                ReportSchedule,
                ReportTemplate.member_id,
                User.display_name,
            )
            .join(ReportTemplate, ReportTemplate.id == ReportSchedule.template_id)
            .join(FamilyMember, FamilyMember.id == ReportTemplate.member_id)
            .outerjoin(User, User.id == ReportSchedule.created_by_user_id)
            .where(
                ReportSchedule.family_id == family_id,
                ReportTemplate.family_id == family_id,
                FamilyMember.family_id == family_id,
                ReportSchedule.active.is_(True)
                | (ReportSchedule.last_status == REVIEW_REQUIRED_STATUS),
            )
        )
    ).all()

    # Individual records actively shared with another unit (this unit is the owner).
    sr_rows = list(
        (
            await session.execute(
                select(SharedRecord).where(
                    SharedRecord.owner_family_id == family_id,
                    SharedRecord.status == ShareStatus.active,
                )
            )
        ).scalars()
    )

    # A device-held (tno_v3) family keeps file and person names only as ciphertext; the SQL
    # columns say "redacted.bin" and "". Open them once, in memory.
    person_ids = (
        {lnk.member_id for lnk in rl_rows}
        | {person_id for _, person_id, _ in schedules}
        | {s.source_member_id for s in sr_rows}
    )
    people = (
        list(
            (
                await session.execute(
                    select(FamilyMember).where(
                        FamilyMember.id.in_(person_ids), FamilyMember.family_id == family_id
                    )
                )
            ).scalars()
        )
        if person_ids
        else []
    )
    await _open_sealed_names(session, family_id, current.principal, docs, people)
    # A private file stays sealed without the private key: no name then.
    doc_names = {
        d.id: name
        for d in docs
        if (name := d.display_name or d.filename) and name != REDACTED_FILENAME
    }
    person_names = {p.id: p.display_name for p in people}
    col_names = (
        dict(
            (
                await session.execute(
                    select(DocumentCollection.id, DocumentCollection.name).where(
                        DocumentCollection.id.in_(col_ids)
                    )
                )
            ).all()
        )
        if col_ids
        else {}
    )
    for lnk in dl_rows:
        title = (
            doc_names.get(lnk.document_id) if lnk.document_id else col_names.get(lnk.collection_id)
        ) or "Shared file"
        items.append(
            ShareOverviewItem(
                kind="document_link",
                id=lnk.id,
                title=title,
                subtitle="Public document link"
                if lnk.document_id
                else "Public scan-collection link",
                status=_link_status(lnk.revoked_at, lnk.expires_at),
                created_at=lnk.created_at,
                expires_at=lnk.expires_at,
                access_count=lnk.access_count,
                last_accessed_at=lnk.last_accessed_at,
                password_protected=lnk.auth_verifier is not None,
                can_revoke=_can_revoke(lnk.created_by_user_id),
            )
        )

    for lnk in rl_rows:
        secs = lnk.sections or "all sections"
        items.append(
            ShareOverviewItem(
                kind="report_link",
                id=lnk.id,
                title=person_names.get(lnk.member_id) or "Profile report",
                subtitle=f"Report link · {secs}",
                status=_link_status(lnk.revoked_at, lnk.expires_at),
                created_at=lnk.created_at,
                expires_at=lnk.expires_at,
                access_count=lnk.access_count,
                last_accessed_at=lnk.last_accessed_at,
                password_protected=lnk.auth_verifier is not None,
                # rl_rows holds ProfileShareLink; `lnk` was first bound by the document loop.
                review_required=link_review_required(cast(ProfileShareLink, lnk)),
                can_revoke=_can_revoke(lnk.created_by_user_id),
            )
        )

    for sched, person_id, creator_name in schedules:
        report_schedules.append(
            ReportScheduleOverviewItem(
                id=sched.id,
                title=person_names.get(person_id, ""),
                created_at=sched.created_at,
                created_by_name=creator_name,
                member_id=person_id,
                cadence=sched.cadence,
                recipient_email=sched.recipient_email,
                password_protected=sched.auth_verifier is not None,
                template_id=sched.template_id,
                active=sched.active,
                last_status=sched.last_status or "",
            )
        )

    # Connected units (a standing two-way data relationship — listed so the user can
    # disconnect from here too), plus pending requests in either direction: the client
    # cancels one it sent and declines one it received.
    conn_rows = list(
        (
            await session.execute(
                select(UnitConnection).where(
                    (UnitConnection.requester_family_id == family_id)
                    | (UnitConnection.addressee_family_id == family_id),
                    UnitConnection.status.in_(
                        [ConnectionStatus.accepted, ConnectionStatus.pending]
                    ),
                )
            )
        ).scalars()
    )
    other_ids = {c.other_family(family_id) for c in conn_rows}
    other_names = (
        dict(
            (
                await session.execute(
                    select(Family.id, Family.name).where(Family.id.in_(other_ids))
                )
            ).all()
        )
        if other_ids
        else {}
    )
    for c in conn_rows:
        items.append(
            ShareOverviewItem(
                kind="connection",
                id=c.id,
                title=other_names.get(c.other_family(family_id), "Connected unit"),
                subtitle=(
                    "Connected family"
                    if c.status == ConnectionStatus.accepted
                    else "Connection pending"
                ),
                created_at=c.created_at,
                # Disconnecting is owner/admin (revoke_connection).
                can_revoke=can_write and is_admin,
            )
        )

    for s in sr_rows:
        items.append(
            ShareOverviewItem(
                kind="record_share",
                id=s.id,
                title=person_names.get(s.source_member_id) or "Shared record",
                subtitle="Health record shared with a connected unit",
                created_at=s.created_at,
                # Revoking a record share is owner/admin (require_family_admin).
                can_revoke=can_write and is_admin,
            )
        )

    items.sort(key=lambda i: i.created_at, reverse=True)
    report_schedules.sort(key=lambda i: i.created_at, reverse=True)
    return SharesOverview(items=items, report_schedules=report_schedules)


@router.post("/shares/{shared_id}/revoke", response_model=SharedRecordSummary)
async def revoke(
    family_id: uuid.UUID,
    shared_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
    redis: Any = Depends(get_redis),
) -> SharedRecord:
    shared = await session.get(SharedRecord, shared_id)
    if shared is None or shared.owner_family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "shared record not found for this unit")
    from app.services.private_egress import SourceRef, lock_source_egress_families

    # Take the same sorted family crypto locks as a concurrent share refresh, then
    # re-read the share under its row lock, so revoke and refresh serialise (never interleave).
    await lock_source_egress_families(
        session,
        family_id=family_id,
        sources=(SourceRef("medical_records", shared.source_record_id, shared.source_member_id),),
        additional_family_ids=frozenset({shared.recipient_family_id}),
    )
    shared = await session.scalar(
        select(SharedRecord)
        .where(SharedRecord.id == shared_id, SharedRecord.owner_family_id == family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if shared is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "shared record not found for this unit")
    if shared.status == ShareStatus.active:
        await revoke_share(session, shared, current.principal)
        await session.commit()
        await _publish_shares(redis, shared)
    return shared


def _is_dead(link, now: datetime.datetime) -> bool:
    """A share link that's revoked or past its expiry — i.e. history, safe to clear."""
    return link.revoked_at is not None or (link.expires_at is not None and link.expires_at < now)


@router.delete("/share-history/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def clear_share_history_item(
    family_id: uuid.UUID,
    link_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
) -> None:
    """Permanently delete one expired/revoked share link (document or report). Only
    history can be cleared — an active link must be revoked first."""
    now = datetime.datetime.now(tz=datetime.UTC)
    doc = await session.get(DocumentShareLink, link_id)
    if doc is not None and doc.family_id == family_id:
        if not _is_dead(doc, now):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "revoke the active link first")
        await session.delete(doc)
        await session.commit()
        return
    rep = await session.get(ProfileShareLink, link_id)
    if rep is not None and rep.family_id == family_id:
        if not _is_dead(rep, now):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "revoke the active link first")
        await session.delete(rep)
        await session.commit()
        return
    raise HTTPException(status.HTTP_404_NOT_FOUND, "share link not found for this unit")


@router.post("/share-history/clear", status_code=status.HTTP_204_NO_CONTENT)
async def clear_share_history(
    family_id: uuid.UUID,
    current: CurrentUser = Depends(require_family_admin),
    session: AsyncSession = Depends(get_session),
) -> None:
    """Permanently delete all expired/revoked document + report links for this unit."""
    now = datetime.datetime.now(tz=datetime.UTC)
    dead = or_(
        DocumentShareLink.revoked_at.is_not(None),
        DocumentShareLink.expires_at < now,
    )
    await session.execute(
        delete(DocumentShareLink).where(DocumentShareLink.family_id == family_id, dead)
    )
    dead_r = or_(
        ProfileShareLink.revoked_at.is_not(None),
        ProfileShareLink.expires_at < now,
    )
    await session.execute(
        delete(ProfileShareLink).where(ProfileShareLink.family_id == family_id, dead_r)
    )
    await session.commit()
