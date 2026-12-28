"""Metadata-only source closure shared by processing, public egress and authorized copies.

Purpose never grants authority: callers first authorize the actor and target dataset.
The fixed graph is acyclic: records do not depend on their attached documents.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum
from itertools import batched
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import and_, false, or_, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import FromClause

from app.models.assessment import Assessment
from app.models.cycle import CycleLog
from app.models.document import Document, DocumentCollection, RecordDocumentLink, ScanStatus
from app.models.episode import Episode
from app.models.erasure import ErasureRequest
from app.models.exercise import WorkoutSession
from app.models.family import Family, FamilyMember
from app.models.hub import Hub
from app.models.immunization import Immunization
from app.models.lab import LabPanel, LabResult
from app.models.lifestyle import SocialHistory
from app.models.measurement import Measurement
from app.models.nutrition import FoodEntry
from app.models.record import MedicalRecord
from app.models.schedule import CalendarEvent, Notification
from app.models.sleep import SleepEntry
from app.models.supplement import Supplement
from app.models.treatment import TreatmentCycle
from app.security.envelope import LockedPrivateEpochError
from app.security.locks import FamilyAccessChanged
from app.services.erasure.guard import pending_erasure_predicate


@dataclass(frozen=True)
class SourceRef:
    kind: str
    source_id: uuid.UUID
    member_id: uuid.UUID | None


class EgressPurpose(StrEnum):
    PROCESSING = "processing"
    PUBLIC_SHARE = "public_share"
    COPY_OF_RECORD = "copy_of_record"


PRIVATE_SOURCE_MESSAGE = "This item contains private information and cannot be shared."


async def require_public_sources(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    sources: tuple[SourceRef, ...],
    member_ids: frozenset[uuid.UUID],
) -> None:
    """Authenticated explicit selection: unavailable references differ from private ones.

    The caller has authorized the target and frozen the complete family set. Copy purpose
    here only classifies the refusal; it never permits a public release.
    """
    if not await sources_eligible(
        session,
        family_id=family_id,
        sources=sources,
        member_ids=member_ids,
        purpose=EgressPurpose.COPY_OF_RECORD,
        check_scan=False,
    ):
        raise HTTPException(404, "item not available")
    if not await sources_eligible(
        session,
        family_id=family_id,
        sources=sources,
        member_ids=member_ids,
        purpose=EgressPurpose.PUBLIC_SHARE,
        check_scan=False,
    ):
        raise HTTPException(409, {"code": "private_source", "message": PRIVATE_SOURCE_MESSAGE})


async def require_processing_sources(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    sources: tuple[SourceRef, ...],
    member_ids: frozenset[uuid.UUID],
) -> None:
    """Explicit review classifies missing references before the common processing gate."""
    if not await sources_eligible(
        session,
        family_id=family_id,
        sources=sources,
        member_ids=member_ids,
        purpose=EgressPurpose.COPY_OF_RECORD,
    ):
        raise HTTPException(404, "item not available")
    if not await processing_sources_eligible(
        session,
        family_id=family_id,
        sources=sources,
        member_ids=member_ids,
    ):
        raise HTTPException(
            409,
            {
                "code": "private_source",
                "message": "This document contains private information and cannot be processed.",
            },
        )


def capability_egress_guard(
    *,
    kind: Literal["document", "report"],
    link_id: uuid.UUID,
    family_id: uuid.UUID,
    creator_id: uuid.UUID | None,
    schedule_id: uuid.UUID | None = None,
) -> Callable[[], AbstractAsyncContextManager[bool]]:
    """Fresh current-source transaction inside the admitted, bounded send coroutine.

    Only immutable bindings leave the HTTP/schedule transaction. Locks survive the yield
    through actual transport, never through admission or a queued wait.
    """

    @asynccontextmanager
    async def guard() -> AsyncIterator[bool]:
        from app.db import SessionLocal
        from app.models.document import DocumentShareLink
        from app.models.family import Membership
        from app.models.report import ProfileShareLink, ReportSchedule
        from app.services.feature_flags import POLICY_DENIED
        from app.services.report_share import current_report_link
        from app.services.share_link import _now, require_link_servable

        async with SessionLocal() as session:
            await lock_source_egress_families(session, family_id=family_id, sources=())
            link: DocumentShareLink | ProfileShareLink | None
            if kind == "document":
                link = await session.get(DocumentShareLink, link_id)
            else:
                link = await session.get(ProfileShareLink, link_id)
            allowed = bool(
                creator_id is not None
                and link is not None
                and link.family_id == family_id
                and link.created_by_user_id == creator_id
            )
            if allowed:
                if isinstance(link, ProfileShareLink):
                    allowed = await current_report_link(session, link) is not None
                elif isinstance(link, DocumentShareLink):
                    try:
                        await require_link_servable(session, link)
                    except HTTPException as exc:
                        if exc.status_code != 404:
                            raise
                        allowed = False
            schedule = None
            if schedule_id is not None:
                schedule = await session.get(ReportSchedule, schedule_id, populate_existing=True)
                allowed = allowed and bool(
                    link is not None
                    and schedule is not None
                    and schedule.family_id == family_id
                    and schedule.active
                    and schedule.created_by_user_id == creator_id
                    and schedule.auth_verifier == link.auth_verifier
                )
                allowed = (
                    allowed
                    and await session.scalar(
                        select(Membership.pending_role).where(
                            Membership.family_id == family_id, Membership.user_id == creator_id
                        )
                    )
                    is None
                )
            if not allowed:
                if link is not None and link.family_id == family_id:
                    link.revoked_at = link.revoked_at or _now()
                # An already paused schedule keeps its own status: the erasure cut's
                # "Paused: the person is being deleted." is never rewritten as a denial.
                # A password or recipient changed since the mint retires only this link: the
                # schedule goes on under the new one, with the status that change gave it.
                if (
                    schedule is not None
                    and schedule.family_id == family_id
                    and schedule.active
                    and not (link is not None and schedule.auth_verifier != link.auth_verifier)
                ):
                    schedule.active = False
                    schedule.last_status = POLICY_DENIED
                await session.commit()
            yield allowed

    return guard


# Keep the A3b registry name for provenance consumers. No dynamic table lookup.
PROCESSING_SOURCES = {
    model.__tablename__: model.__table__
    for model in (
        MedicalRecord,
        Document,
        Supplement,
        TreatmentCycle,
        CalendarEvent,
        LabPanel,
        LabResult,
        Measurement,
        CycleLog,
        SleepEntry,
        WorkoutSession,
        FoodEntry,
        Immunization,
        Hub,
        DocumentCollection,
        Episode,
        Assessment,
        SocialHistory,
        Notification,
    )
}
EVENT_PARENTS = {
    "record_id": "medical_records",
    "document_id": "documents",
    "supplement_id": "supplements",
    "treatment_cycle_id": "treatment_cycles",
}
PARENTS = {
    "calendar_events": EVENT_PARENTS,
    "lab_results": {"panel_id": "lab_panels"},
    "lab_panels": {"document_id": "documents"},
    "hubs": {"record_id": "medical_records"},
}


def _family_live(family_id: uuid.UUID | ColumnElement[uuid.UUID]) -> ColumnElement[bool]:
    # The one L9 pending-erasure definition (app/services/erasure/guard.py).
    return ~pending_erasure_predicate(family_id=family_id)


def _subject_live(
    member_id: Any, family_id: uuid.UUID | ColumnElement[uuid.UUID]
) -> ColumnElement[bool]:
    return ~pending_erasure_predicate(family_id=family_id, member_id=member_id)


def _record_links(table: FromClause, kind: str) -> tuple[FromClause, ColumnElement[bool]]:
    link = RecordDocumentLink.__table__.alias()
    target = (
        link.c.collection_id == table.c.id
        if kind == "document_collections"
        else or_(
            link.c.document_id == table.c.id,
            and_(table.c.collection_id.is_not(None), link.c.collection_id == table.c.collection_id),
        )
    )
    return link, target


# These source-free notices contain operational IDs, not clinical source references.
_OPERATIONAL_NOTICES = (
    "security",
    "security_api_token",
    "security_reset_hold",
    "security_export",
    "share_used",
    "sharing_policy",
    "session_reuse",
    "twofa_enable",
    "twofa_disable",
    "twofa_reissue",
    "support",
    "connection_request",
    "link_request",
    "teen_handover",
    "intake_submitted",
    "break_glass",
    "key_change",
    "emergency_key_change",
    "moved_out",
    "connection_accepted",
    "link_confirmed",
    "schedule_unprepared",
)
# Inbox staging belongs to one login, can be private or held without consent, and has
# no family-visible clinical source. Its bell stays available to that login; a family
# digest must not disclose its existence. Unknown new kinds also fail closed.
_EXCLUDED_NOTICES = {
    "inbox": "Login-private inbound staging is not a family processing source.",
    "inbox_held": "Held inbound mail has not been accepted for processing or family disclosure.",
}
_NOTIFICATION_SOURCES = {
    "reminder": ("event_id", "calendar_events"),
    "adherence_drop": ("source_record_id", "supplements"),
    # Refill alerts (supply.find_supply_alerts): an item made private after one fired drops it.
    "supply_low": ("source_record_id", "supplements"),
    "supply_out": ("source_record_id", "supplements"),
    "file_blocked": ("source_record_id", "documents"),
    "family_history": ("source_record_id", "medical_records"),
}


def _notification_predicate(
    table: FromClause,
    family_id: uuid.UUID | ColumnElement[uuid.UUID],
    purpose: EgressPurpose,
    *,
    check_scan: bool,
) -> ColumnElement[bool]:
    from app.models.connection import ConnectionStatus, UnitConnection
    from app.models.member_link import LinkStatus, MemberLink
    from app.models.policy import SharingPolicy
    from app.models.user import User
    from app.services.connection_authority import unproved_connections, unproved_links

    alternatives = [
        table.c.kind.in_(_OPERATIONAL_NOTICES),
        and_(table.c.kind == "file_blocked", table.c.source_record_id.is_(None)),
    ]
    for notice, (column, kind) in _NOTIFICATION_SOURCES.items():
        parent = PROCESSING_SOURCES[kind].alias()
        owner = parent.c.family_id if notice == "family_history" else family_id
        conditions = [
            parent.c.id == table.c[column],
            _predicate(
                kind,
                parent,
                owner,
                purpose,
                check_scan=check_scan if notice != "file_blocked" else False,
            ),
        ]
        if notice == "family_history":
            connection, bridge = UnitConnection.__table__, MemberLink.__table__
            conditions.extend(
                [
                    parent.c.is_hereditary.is_(True),
                    select(connection.c.id)
                    .where(
                        connection.c.status == ConnectionStatus.accepted,
                        ~unproved_connections(),
                        or_(
                            and_(
                                connection.c.requester_family_id == family_id,
                                connection.c.addressee_family_id == owner,
                            ),
                            and_(
                                connection.c.addressee_family_id == family_id,
                                connection.c.requester_family_id == owner,
                            ),
                        ),
                        select(bridge.c.id)
                        .where(
                            bridge.c.connection_id == connection.c.id,
                            bridge.c.status == LinkStatus.confirmed,
                            ~unproved_links(),
                            _subject_live(bridge.c.a_member_id, bridge.c.a_family_id),
                            _subject_live(bridge.c.b_member_id, bridge.c.b_family_id),
                        )
                        .correlate(connection)
                        .exists(),
                    )
                    .correlate(parent, table)
                    .exists(),
                    ~select(SharingPolicy.id)
                    .where(
                        SharingPolicy.family_id == family_id,
                        SharingPolicy.receive_history_alerts.is_(False),
                    )
                    .exists(),
                ]
            )
        else:
            conditions.append(parent.c.member_id == table.c.member_id)
        alternatives.append(
            and_(
                table.c.kind == notice,
                select(parent.c.id).where(*conditions).correlate(table).exists(),
            )
        )
    recipient = or_(
        table.c.user_id.is_(None),
        select(User.id)
        .where(
            User.id == table.c.user_id,
            User.is_active.is_(True),
            ~select(ErasureRequest.id)
            .where(
                ErasureRequest.scope == "login",
                ErasureRequest.target_user_id == User.id,
                ErasureRequest.completed_at.is_(None),
            )
            .correlate(User)
            .exists(),
        )
        .correlate(table)
        .exists(),
    )
    return and_(recipient, or_(*alternatives))


async def notification_dependencies_many(
    session: AsyncSession,
    family_id: uuid.UUID,
    refs: tuple[SourceRef, ...],
) -> dict[SourceRef, tuple[tuple[uuid.UUID, SourceRef], ...]]:
    """Resolve typed notice parents in bounded batches, including external owners."""
    notices = {ref.source_id: ref for ref in refs if ref.kind == "notifications"}
    parents: dict[str, dict[uuid.UUID, list[SourceRef]]] = defaultdict(lambda: defaultdict(list))
    for batch in batched(sorted(notices), 400):
        rows = await session.execute(
            select(
                Notification.id,
                Notification.kind,
                Notification.event_id,
                Notification.source_record_id,
            ).where(Notification.id.in_(batch), Notification.family_id == family_id)
        )
        for row in rows:
            source = _NOTIFICATION_SOURCES.get(row.kind)
            if source is not None:
                column, kind = source
                if (sid := getattr(row, column)) is not None:
                    parents[kind][sid].append(notices[row.id])
    dependencies: dict[SourceRef, tuple[tuple[uuid.UUID, SourceRef], ...]] = {}
    for kind, by_id in sorted(parents.items()):
        parent = PROCESSING_SOURCES[kind]
        for batch in batched(sorted(by_id), 400):
            rows = await session.execute(
                select(parent.c.id, parent.c.family_id, parent.c.member_id).where(
                    parent.c.id.in_(batch)
                )
            )
            for row in rows:
                for ref in by_id[row.id]:
                    dependencies[ref] = ((row.family_id, SourceRef(kind, row.id, row.member_id)),)
    return dependencies


def _predicate(
    kind: str,
    table: FromClause,
    family_id: uuid.UUID | ColumnElement[uuid.UUID],
    purpose: EgressPurpose,
    *,
    collection_children: bool = True,
    privacy_only: bool = False,
    check_scan: bool = True,
) -> ColumnElement[bool]:
    clauses = [table.c.family_id == family_id]
    if not privacy_only:
        clauses.extend((_family_live(family_id), _subject_live(table.c.member_id, family_id)))
    if purpose != EgressPurpose.COPY_OF_RECORD:
        for name in ("exclude_from_processing", "inherited_private", "files_left_out"):
            if name in table.c:
                clauses.append(table.c[name].is_(False))
    if "scan_status" in table.c and not privacy_only and check_scan:
        clauses.append(table.c.scan_status.in_((ScanStatus.clean, ScanStatus.not_scanned)))
    for column, parent_kind in PARENTS.get(kind, {}).items():
        parent = PROCESSING_SOURCES[parent_kind].alias()
        valid = (
            select(parent.c.id)
            .where(
                parent.c.id == table.c[column],
                parent.c.member_id == table.c.member_id,
                _predicate(
                    parent_kind,
                    parent,
                    family_id,
                    purpose,
                    privacy_only=privacy_only,
                    check_scan=check_scan,
                ),
            )
            .correlate(table)
            .exists()
        )
        clauses.append(or_(table.c[column].is_(None), valid))
    if kind in ("documents", "document_collections"):
        link, target = _record_links(table, kind)
        record = MedicalRecord.__table__.alias()
        valid = (
            select(record.c.id)
            .where(
                record.c.id == link.c.record_id,
                record.c.member_id == table.c.member_id,
                _predicate(
                    "medical_records",
                    record,
                    family_id,
                    purpose,
                    privacy_only=privacy_only,
                    check_scan=check_scan,
                ),
            )
            .correlate(link, table)
            .exists()
        )
        clauses.append(
            ~select(link.c.id)
            .where(
                target,
                or_(link.c.family_id != family_id, ~valid),
            )
            .correlate(table)
            .exists()
        )
    if kind == "documents":
        collection = DocumentCollection.__table__.alias()
        clauses.append(
            or_(
                table.c.collection_id.is_(None),
                select(collection.c.id)
                .where(
                    collection.c.id == table.c.collection_id,
                    collection.c.family_id == family_id,
                    collection.c.member_id == table.c.member_id,
                )
                .correlate(table)
                .exists(),
            )
        )
    if kind == "document_collections" and collection_children:
        document = Document.__table__.alias()
        clauses.append(
            ~select(document.c.id)
            .where(
                document.c.collection_id == table.c.id,
                or_(
                    document.c.member_id != table.c.member_id,
                    ~_predicate(
                        "documents",
                        document,
                        family_id,
                        purpose,
                        privacy_only=privacy_only,
                        check_scan=check_scan,
                    ),
                ),
            )
            .correlate(table)
            .exists()
        )
    if kind == "notifications":
        clauses.append(_notification_predicate(table, family_id, purpose, check_scan=check_scan))
    return and_(*clauses)


def source_predicate(
    kind: str,
    *,
    family_id: uuid.UUID,
    purpose: EgressPurpose = EgressPurpose.PROCESSING,
    check_scan: bool = True,
) -> ColumnElement[bool]:
    """Apply before selecting ciphertext, limits or aggregates, including parent closure."""
    table = PROCESSING_SOURCES.get(kind)
    if table is None or purpose not in tuple(EgressPurpose):
        return false()
    return _predicate(kind, table, family_id, purpose, check_scan=check_scan)


def _source_batches(sources: set[SourceRef]) -> Iterator[tuple[str, tuple[SourceRef, ...]]]:
    grouped: dict[str, list[SourceRef]] = defaultdict(list)
    for ref in sources:
        grouped[ref.kind].append(ref)
    for kind in sorted(grouped):
        for batch in batched(sorted(grouped[kind], key=lambda ref: ref.source_id.hex), 400):
            yield kind, batch


async def _metadata(
    session: AsyncSession, family_id: uuid.UUID, refs: set[SourceRef], *, lock: bool = False
) -> dict[SourceRef, RowMapping]:
    rows: dict[SourceRef, RowMapping] = {}
    if any(
        ref.kind not in PROCESSING_SOURCES or not isinstance(ref.source_id, uuid.UUID)
        for ref in refs
    ):
        return rows
    for kind, batch in _source_batches(refs):
        table = PROCESSING_SOURCES[kind]
        names = {"id", "member_id", *PARENTS.get(kind, {})}
        if kind == "notifications":
            names.update(("kind", "event_id", "source_record_id"))
        if kind == "documents":
            names.add("collection_id")
        query = (
            select(*(table.c[name] for name in sorted(names)))
            .where(
                table.c.id.in_([ref.source_id for ref in batch]),
                table.c.family_id == family_id,
            )
            .order_by(table.c.id)
        )
        if lock:
            query = query.with_for_update(read=True)
        for row in (await session.execute(query)).mappings():
            ref = SourceRef(kind, row["id"], row["member_id"])
            if ref in refs:
                rows[ref] = row
    return rows


async def _dependencies(
    session: AsyncSession, family_id: uuid.UUID, rows: dict[SourceRef, RowMapping]
) -> dict[SourceRef, set[SourceRef]]:
    parents = {
        ref: {
            SourceRef(kind, row[column], ref.member_id)
            for column, kind in PARENTS.get(ref.kind, {}).items()
            if row[column] is not None
        }
        for ref, row in rows.items()
    }
    for kind, batch in _source_batches(set(rows)):
        if kind == "notifications":
            dependencies = await notification_dependencies_many(session, family_id, batch)
            for ref in batch:
                parents[ref].update(
                    parent for owner, parent in dependencies.get(ref, ()) if owner == family_id
                )
        if kind not in ("documents", "document_collections"):
            continue
        documents: dict[uuid.UUID, set[SourceRef]] = defaultdict(set)
        collections: dict[uuid.UUID, set[SourceRef]] = defaultdict(set)
        for ref in batch:
            if kind == "document_collections":
                collections[ref.source_id].add(ref)
            else:
                documents[ref.source_id].add(ref)
                if rows[ref]["collection_id"] is not None:
                    collections[rows[ref]["collection_id"]].add(ref)
        link = RecordDocumentLink.__table__
        for did, cid, rid in await session.execute(
            select(link.c.document_id, link.c.collection_id, link.c.record_id).where(
                or_(link.c.document_id.in_(documents), link.c.collection_id.in_(collections))
            )
        ):
            for ref in documents.get(did, set()) | collections.get(cid, set()):
                parents[ref].add(SourceRef("medical_records", rid, ref.member_id))
        if kind == "document_collections":
            for cid, did in await session.execute(
                select(Document.collection_id, Document.id).where(
                    Document.collection_id.in_(collections)
                )
            ):
                if cid is not None:
                    for ref in collections[cid]:
                        parents[ref].add(SourceRef("documents", did, ref.member_id))
    return parents


async def sources_eligible(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    sources: tuple[SourceRef, ...],
    member_ids: frozenset[uuid.UUID],
    purpose: EgressPurpose = EgressPurpose.PROCESSING,
    check_scan: bool = True,
) -> bool:
    """Discover without ciphertext, lock parents before derived rows, then reread closure.

    Caller owns the complete family freeze and current dataset authority. Raw SQL privacy
    transitions conflict with these SHARE locks too. Expanded/rebound graphs fail closed.
    """
    if purpose not in tuple(EgressPurpose):
        return False
    with session.no_autoflush:
        graph: dict[SourceRef, set[SourceRef]] = {}
        blocked_notices: set[SourceRef] = set()
        pending = set(sources)
        while pending:
            rows = await _metadata(session, family_id, pending)
            if set(rows) != pending or any(ref.member_id not in member_ids for ref in rows):
                return False
            dependencies = await _dependencies(session, family_id, rows)
            graph.update(dependencies)
            blocked_notices.update(
                ref
                for ref, row in rows.items()
                if ref.kind == "notifications" and row["kind"] == "file_blocked"
            )
            pending = {
                parent for parents in dependencies.values() for parent in parents
            } - graph.keys()
        # Match _notification_predicate: counting a blocked-file notice does not serve
        # the file. Keep the exception on that edge; a direct/file-derived root still
        # requires a safe scan even when the same document also backs a notice.
        # A study named beside one of its files comes with that file's copy: only that file must
        # be safe, so one blocked file does not stop the others.
        files = {ref for ref in sources if ref.kind == "documents"}
        scan_required = {
            ref
            for ref in sources
            if check_scan and not (ref.kind == "document_collections" and graph[ref] & files)
        }
        pending = scan_required.copy()
        while pending:
            ref = pending.pop()
            if ref not in blocked_notices:
                pending.update(graph[ref] - scan_required)
                scan_required.update(graph[ref])
        if (
            await session.scalar(
                select(Family.id)
                .where(Family.id == family_id, _family_live(family_id))
                .with_for_update(read=True)
            )
            is None
        ):
            return False
        subjects = set(member_ids) | {ref.member_id for ref in graph if ref.member_id is not None}
        for member_batch in batched(sorted(subjects), 400):
            live = set(
                await session.scalars(
                    select(FamilyMember.id)
                    .where(
                        FamilyMember.id.in_(member_batch),
                        _subject_live(FamilyMember.id, family_id),
                    )
                    .order_by(FamilyMember.id)
                    .with_for_update(read=True)
                )
            )
            if live != set(member_batch):
                return False
        external = await notification_dependencies_many(session, family_id, tuple(graph))
        by_owner: dict[uuid.UUID, set[SourceRef]] = defaultdict(set)
        for notice_parents in external.values():
            for owner, parent in notice_parents:
                if owner != family_id:
                    by_owner[owner].add(parent)
        for owner, parents in sorted(by_owner.items()):
            if not await sources_eligible(
                session,
                family_id=owner,
                sources=tuple(parents),
                member_ids=frozenset(p.member_id for p in parents if p.member_id),
                purpose=purpose,
                check_scan=check_scan,
            ):
                return False
        locked: set[SourceRef] = set()
        while len(locked) < len(graph):
            ready = {
                ref for ref, parents in graph.items() if ref not in locked and parents <= locked
            }
            if not ready:
                return False
            rows = await _metadata(session, family_id, ready, lock=True)
            if set(rows) != ready or await _dependencies(session, family_id, rows) != {
                ref: graph[ref] for ref in ready
            }:
                return False
            if any(
                ref.kind == "notifications"
                and (row["kind"] == "file_blocked") != (ref in blocked_notices)
                for ref, row in rows.items()
            ):
                return False
            locked.update(ready)
        for require_scan in (False, True):
            for kind, batch in _source_batches(
                {ref for ref in graph if (ref in scan_required) == require_scan}
            ):
                table = PROCESSING_SOURCES[kind]
                ids = {ref.source_id for ref in batch}
                eligible = set(
                    await session.scalars(
                        select(table.c.id).where(
                            table.c.id.in_(ids),
                            source_predicate(
                                kind, family_id=family_id, purpose=purpose, check_scan=require_scan
                            ),
                        )
                    )
                )
                if eligible != ids:
                    return False
    return True


async def processing_sources_eligible(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    sources: tuple[SourceRef, ...],
    member_ids: frozenset[uuid.UUID],
) -> bool:
    return await sources_eligible(
        session,
        family_id=family_id,
        sources=sources,
        member_ids=member_ids,
        purpose=EgressPurpose.PROCESSING,
    )


async def lock_source_egress_families(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    sources: tuple[SourceRef, ...],
    additional_family_ids: frozenset[uuid.UUID] = frozenset(),
    source_family_ids: frozenset[uuid.UUID] = frozenset(),
) -> tuple[uuid.UUID, ...]:
    from app.models.connection import UnitConnection
    from app.models.share import SharedRecord
    from app.services.profile_sync import lock_profile_families

    async def discover() -> set[uuid.UUID]:
        # Include every connected destination: source/link membership may change while waiting.
        with session.no_autoflush:
            dependencies = await notification_dependencies_many(session, family_id, sources)
            notification_families = {
                owner for parents in dependencies.values() for owner, _ in parents
            }
            connected = (
                await session.execute(
                    select(
                        UnitConnection.requester_family_id, UnitConnection.addressee_family_id
                    ).where(
                        or_(
                            UnitConnection.requester_family_id.in_({family_id, *source_family_ids}),
                            UnitConnection.addressee_family_id.in_({family_id, *source_family_ids}),
                        )
                    )
                )
            ).all()
            recipients = set(
                await session.scalars(
                    select(SharedRecord.recipient_family_id).where(
                        SharedRecord.owner_family_id.in_({family_id, *source_family_ids})
                    )
                )
            )
        return {
            family_id,
            *additional_family_ids,
            *source_family_ids,
            *notification_families,
            *recipients,
            *(fid for pair in connected for fid in pair),
        }

    for _ in range(3):
        discovered = await discover()
        frozen = await lock_profile_families(
            session, source_family_ids=discovered, acting_user_id=None
        )
        if await discover() <= set(frozen):
            return frozen
        if session.new or session.dirty or session.deleted:
            break
        await session.rollback()
    raise FamilyAccessChanged()


async def creation_private(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    explicit: bool | None,
    member_id: uuid.UUID | None = None,
) -> bool:
    value = await session.scalar(
        select(Family.default_private).where(Family.id == family_id, _family_live(family_id))
    )
    if value is None:
        raise HTTPException(404, "family not found")
    if member_id is not None and not await session.scalar(
        select(FamilyMember.id).where(
            FamilyMember.id == member_id, _subject_live(FamilyMember.id, family_id)
        )
    ):
        raise HTTPException(404, "member not found")
    return value if explicit is None else explicit


async def retire_source_egress(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    source: SourceRef,
) -> frozenset[uuid.UUID]:
    """Monotone metadata retirement. Caller owns complete freezes and the commit."""
    import contextlib
    import datetime

    from sqlalchemy import delete, update
    from sqlalchemy.orm import undefer

    from app.models.document import DocumentShareLink
    from app.models.embedding import DocumentChunk
    from app.models.lab import LabResult
    from app.models.report import ProfileShareLink
    from app.models.share import SharedRecord, ShareStatus
    from app.security.tno_metadata import (
        open_private_latch_cipher,
        private_latch_needs_key,
    )

    now = datetime.datetime.now(datetime.UTC)
    affected = {family_id}
    must_reencrypt = False

    def _before_latch() -> None:
        # A row flagged private must also move to the private slot, or it stays
        # readable with the standard key: refuse (428) BEFORE the first flag is written when
        # this request can be asked for the private key and did not bring it.
        nonlocal must_reencrypt
        must_reencrypt = private_latch_needs_key(family_id)

    documents: set[uuid.UUID] = set()
    collections: set[uuid.UUID] = set()
    latched_hub_ids: set[uuid.UUID] = set()
    latched_event_record_id: uuid.UUID | None = None
    latch_private = True
    if source.kind == "medical_records":
        private = await session.scalar(
            select(MedicalRecord.exclude_from_processing).where(
                MedicalRecord.id == source.source_id,
                MedicalRecord.family_id == family_id,
            )
        )
        affected.update(
            await session.scalars(
                select(SharedRecord.recipient_family_id).where(
                    SharedRecord.source_record_id == source.source_id,
                    SharedRecord.owner_family_id == family_id,
                )
            )
        )
        await session.execute(
            update(SharedRecord)
            .where(
                SharedRecord.source_record_id == source.source_id,
                SharedRecord.owner_family_id == family_id,
            )
            .values(status=ShareStatus.revoked, cek_wrapped_recipient=None)
        )
        if private:
            _before_latch()
            latched_event_record_id = source.source_id
            hub_ids = list(
                await session.scalars(
                    select(Hub.id).where(
                        Hub.family_id == family_id, Hub.record_id == source.source_id
                    )
                )
            )
            latched_hub_ids.update(hub_ids)
            await session.execute(
                update(Hub).where(Hub.id.in_(hub_ids)).values(inherited_private=True)
            )
            await session.execute(
                update(ProfileShareLink)
                .where(
                    ProfileShareLink.family_id == family_id,
                    ProfileShareLink.revoked_at.is_(None),
                    or_(
                        ("," + ProfileShareLink.condition_ids + ",").contains(
                            f",{source.source_id},"
                        ),
                        ProfileShareLink.hub_ref.in_(
                            [str(i) for i in hub_ids] + [str(source.source_id)]
                        ),
                        ProfileShareLink.hub_ref.like(f"r:{source.source_id}:%"),
                    ),
                )
                .values(revoked_at=now)
            )
            links = (
                await session.execute(
                    select(RecordDocumentLink.document_id, RecordDocumentLink.collection_id).where(
                        RecordDocumentLink.family_id == family_id,
                        RecordDocumentLink.record_id == source.source_id,
                    )
                )
            ).all()
            documents.update(d for d, _ in links if d is not None)
            collections.update(c for _, c in links if c is not None)
            documents.update(
                await session.scalars(
                    select(Document.id).where(
                        Document.family_id == family_id, Document.collection_id.in_(collections)
                    )
                )
            )
    elif source.kind == "documents":
        documents.add(source.source_id)
        latch_private = await source_inherits_private(session, family_id=family_id, source=source)
    elif source.kind == "hubs":
        _before_latch()
        latched_hub_ids.add(source.source_id)
        await session.execute(
            update(Hub)
            .where(Hub.family_id == family_id, Hub.id == source.source_id)
            .values(inherited_private=True)
        )
        await session.execute(
            update(ProfileShareLink)
            .where(
                ProfileShareLink.family_id == family_id,
                ProfileShareLink.hub_ref == str(source.source_id),
                ProfileShareLink.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
    if documents:
        collections.update(
            c
            for c in await session.scalars(
                select(Document.collection_id).where(
                    Document.family_id == family_id, Document.id.in_(documents)
                )
            )
            if c is not None
        )
        if latch_private:
            _before_latch()
            await session.execute(
                update(Document)
                .where(Document.family_id == family_id, Document.id.in_(documents))
                .values(exclude_from_processing=True)
            )
            await session.execute(
                update(LabPanel)
                .where(LabPanel.family_id == family_id, LabPanel.document_id.in_(documents))
                .values(exclude_from_processing=True)
            )
            await session.execute(
                update(CalendarEvent)
                .where(
                    CalendarEvent.family_id == family_id, CalendarEvent.document_id.in_(documents)
                )
                .values(exclude_from_processing=True)
            )
            with contextlib.suppress(Exception):
                await session.execute(
                    delete(DocumentChunk).where(
                        DocumentChunk.family_id == family_id,
                        DocumentChunk.document_id.in_(documents),
                    )
                )
    latched_docs = documents if latch_private else set()
    if latched_hub_ids or latched_docs or latched_event_record_id is not None:
        tc = await open_private_latch_cipher(session, family_id, required=must_reencrypt)
        if tc is not None:
            try:
                if latched_hub_ids:
                    for hub in await session.scalars(
                        select(Hub)
                        .where(Hub.family_id == family_id, Hub.id.in_(latched_hub_ids))
                        .execution_options(populate_existing=True)
                    ):
                        # Sealed to an older private key is private already.
                        if hub.payload_ciphertext:
                            with contextlib.suppress(LockedPrivateEpochError):
                                pt_h = tc.decrypt(
                                    hub.payload_ciphertext,
                                    context=hub.aad_context("payload_ciphertext"),
                                )
                                hub.payload_ciphertext = tc.encrypt(
                                    pt_h,
                                    context=hub.aad_context("payload_ciphertext"),
                                    private=True,
                                )
                if latched_docs:
                    for doc in await session.scalars(
                        select(Document)
                        .where(Document.family_id == family_id, Document.id.in_(latched_docs))
                        .options(
                            undefer(Document.text_ciphertext),
                            undefer(Document.extraction_metadata_ciphertext),
                            undefer(Document.llm_candidates_ciphertext),
                        )
                        .execution_options(populate_existing=True)
                    ):
                        # Sealed to an older private key is private already.
                        if doc.wrapped_file_dek:
                            with contextlib.suppress(LockedPrivateEpochError):
                                doc.wrapped_file_dek = tc.rewrap_file_dek(
                                    doc.wrapped_file_dek, doc_id=doc.id, private=True
                                )
                        for attr in (
                            "filename_ciphertext",
                            "text_ciphertext",
                            "extraction_metadata_ciphertext",
                            "llm_candidates_ciphertext",
                        ):
                            blob = getattr(doc, attr)
                            if blob is not None:
                                with contextlib.suppress(LockedPrivateEpochError):
                                    pt_b = tc.decrypt(blob, context=doc.aad_context(attr))
                                    setattr(
                                        doc,
                                        attr,
                                        tc.encrypt(
                                            pt_b, context=doc.aad_context(attr), private=True
                                        ),
                                    )
                    panels = list(
                        await session.scalars(
                            select(LabPanel)
                            .where(
                                LabPanel.family_id == family_id,
                                LabPanel.document_id.in_(latched_docs),
                            )
                            .execution_options(populate_existing=True)
                        )
                    )
                    for p in panels:
                        for pattr in (
                            "panel_name_ciphertext",
                            "lab_name_ciphertext",
                            "notes_ciphertext",
                        ):
                            pblob = getattr(p, pattr)
                            if pblob:
                                pt_p = tc.decrypt(pblob, context=p.aad_context(pattr))
                                setattr(
                                    p,
                                    pattr,
                                    tc.encrypt(pt_p, context=p.aad_context(pattr), private=True),
                                )
                    if panels:
                        for lr in await session.scalars(
                            select(LabResult)
                            .where(LabResult.panel_id.in_([p.id for p in panels]))
                            .execution_options(populate_existing=True)
                        ):
                            pt_r = tc.decrypt(
                                lr.data_ciphertext, context=lr.aad_context("data_ciphertext")
                            )
                            lr.data_ciphertext = tc.encrypt(
                                pt_r, context=lr.aad_context("data_ciphertext"), private=True
                            )
                ev_clauses: list[ColumnElement[bool]] = []
                if latched_docs:
                    ev_clauses.append(CalendarEvent.document_id.in_(latched_docs))
                if latched_event_record_id is not None:
                    ev_clauses.append(CalendarEvent.record_id == latched_event_record_id)
                if ev_clauses:
                    for ev in await session.scalars(
                        select(CalendarEvent)
                        .where(CalendarEvent.family_id == family_id, or_(*ev_clauses))
                        .execution_options(populate_existing=True)
                    ):
                        for eattr in (
                            "title_ciphertext",
                            "notes_ciphertext",
                            "location_ciphertext",
                        ):
                            eblob = getattr(ev, eattr)
                            if eblob:
                                pt_e = tc.decrypt(eblob, context=ev.aad_context(eattr))
                                setattr(
                                    ev,
                                    eattr,
                                    tc.encrypt(pt_e, context=ev.aad_context(eattr), private=True),
                                )
            finally:
                tc.close()
    if documents or collections:
        await session.execute(
            update(DocumentShareLink)
            .where(
                DocumentShareLink.family_id == family_id,
                DocumentShareLink.revoked_at.is_(None),
                or_(
                    DocumentShareLink.document_id.in_(documents),
                    DocumentShareLink.collection_id.in_(collections),
                ),
            )
            .values(revoked_at=now)
        )
    # ADR-0061: device-sealed copies built from any of these sources go too, in this
    # transaction, with the sealed links the updates above have just revoked.
    from app.services.outward import retire_sealed_for_sources

    await retire_sealed_for_sources(
        session,
        family_id=family_id,
        refs=[
            source,
            *(SourceRef("documents", d, None) for d in documents),
            *(SourceRef("document_collections", c, None) for c in collections),
            *(SourceRef("hubs", h, None) for h in latched_hub_ids),
        ],
    )
    return frozenset(affected)


async def source_inherits_private(
    session: AsyncSession, *, family_id: uuid.UUID, source: SourceRef
) -> bool:
    """Preserve ancestry before a derived row detaches; scanning is not a privacy latch.

    Canonical callers own the family freeze. The common walker locks old source parents
    before the derived row is modified, even when a scan currently makes it ineligible.
    Missing or mismatched references cannot establish public ancestry.
    """
    table = PROCESSING_SOURCES.get(source.kind)
    if table is None or source.member_id is None:
        return True
    await sources_eligible(
        session,
        family_id=family_id,
        sources=(source,),
        member_ids=frozenset({source.member_id}),
        purpose=EgressPurpose.COPY_OF_RECORD,
    )
    with session.no_autoflush:
        known_public = await session.execute(
            select(table.c.id).where(
                table.c.id == source.source_id,
                table.c.member_id == source.member_id,
                _predicate(
                    source.kind, table, family_id, EgressPurpose.PUBLIC_SHARE, privacy_only=True
                ),
            )
        )
        return known_public.scalar_one_or_none() is None


async def live_processing_members(session: AsyncSession, family_id: uuid.UUID) -> set[uuid.UUID]:
    """SQL-only directory filter; callers lock selected subjects before releasing PHI."""
    return set(
        await session.scalars(
            select(FamilyMember.id).where(
                FamilyMember.family_id == family_id,
                _family_live(family_id),
                _subject_live(FamilyMember.id, family_id),
            )
        )
    )


async def eligible_processing_sources(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    sources: tuple[SourceRef, ...],
    member_ids: frozenset[uuid.UUID],
) -> frozenset[SourceRef]:
    """Batch a local processing read, retaining each independently eligible root.

    The caller holds the family's crypto lock (shared for read-only search). Like the
    explicit-selection guard, discover metadata, SHARE-lock parents before children,
    and recheck edges and the common SQL predicate before selecting ciphertext. Missing,
    rebound or private roots invalidate their dependants, never unrelated public rows.
    Notifications use their separate cross-family dispatch guard, not this local reader.
    """
    roots = {
        ref
        for ref in sources
        if ref.kind in PROCESSING_SOURCES
        and ref.kind != "notifications"
        and isinstance(ref.source_id, uuid.UUID)
        and ref.member_id in member_ids
    }
    if not roots:
        return frozenset()
    with session.no_autoflush:
        graph: dict[SourceRef, set[SourceRef]] = {}
        seen: set[SourceRef] = set()
        pending = roots.copy()
        while pending:
            seen.update(pending)
            rows = await _metadata(session, family_id, pending)
            dependencies = await _dependencies(session, family_id, rows)
            graph.update(dependencies)
            pending = {parent for parents in dependencies.values() for parent in parents} - seen
        if (
            await session.scalar(
                select(Family.id)
                .where(Family.id == family_id, _family_live(family_id))
                .with_for_update(read=True)
            )
            is None
        ):
            return frozenset()
        subjects = {ref.member_id for ref in graph if ref.member_id is not None}
        live: set[uuid.UUID] = set()
        for member_batch in batched(sorted(subjects), 400):
            live.update(
                await session.scalars(
                    select(FamilyMember.id)
                    .where(
                        FamilyMember.id.in_(member_batch),
                        _subject_live(FamilyMember.id, family_id),
                    )
                    .order_by(FamilyMember.id)
                    .with_for_update(read=True)
                )
            )
        checked: set[SourceRef] = set()
        allowed: set[SourceRef] = set()
        while len(checked) < len(graph):
            ready = {
                ref for ref, parents in graph.items() if ref not in checked and parents <= checked
            }
            if not ready:
                break  # Missing parents/cycles deny only the roots depending on them.
            rows = await _metadata(session, family_id, ready, lock=True)
            current = await _dependencies(session, family_id, rows)
            stable = {
                ref
                for ref in rows
                if ref.member_id in live and current[ref] == graph[ref] and graph[ref] <= allowed
            }
            for kind, batch in _source_batches(stable):
                table = PROCESSING_SOURCES[kind]
                ids = set(
                    await session.scalars(
                        select(table.c.id).where(
                            table.c.id.in_([ref.source_id for ref in batch]),
                            source_predicate(kind, family_id=family_id),
                        )
                    )
                )
                allowed.update(ref for ref in batch if ref.source_id in ids)
            checked.update(ready)
    return frozenset(roots & allowed)
