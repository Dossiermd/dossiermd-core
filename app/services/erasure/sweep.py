"""Shared row sweeps and external-file collection for family and person erasure.

The mapper walks preserve the existing family erase and placeholder move-out
semantics. Callers own transactions, auditing and re-provisioning; worker sweeps
enqueue blob cleanup in the same transaction as the row deletion.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any, cast

from sqlalchemy import Column, Table, and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.backup.archive import BACKUP_TABLES
from app.extensions import erasure_participants
from app.models import Base
from app.models.breakglass import BreakGlassGrant
from app.models.connection import UnitConnection
from app.models.family import Family, FamilyMember
from app.models.member_link import MemberLink
from app.models.share import SharedRecord
from app.security.locks import acquire_family_crypto_lock, acquire_family_crypto_locks
from app.security.principal import Principal
from app.services.blobstore import BACKEND_DB
from app.services.erasure.outbox import enqueue_side_effect
from app.services.event_privacy import preserve_linked_event_privacy
from app.services.measurement import listed_once, mark_rollups_stale

# Persists the cumulative counts, refreshes the request's heartbeat and commits.
Checkpoint = Callable[[dict[str, int]], Awaitable[None]]

# Tables deliberately outside family erasure, including account auth state, with reasons.
# Checked by the drift tests (tests/test_family_erase.py, tests/test_scaling_backup.py).
ERASE_EXCLUDED_TABLES: dict[str, str] = {
    "auth_sessions": (
        "Account authentication state; login/operator deletion and session pruning own its "
        "lifecycle, not family erasure or exports."
    ),
    "refresh_credentials": (
        "Account authentication state; cascades with its session and is never family "
        "erasure/export data."
    ),
    "browser_auth_contexts": (
        "Account authentication state; bounded session pruning owns contexts, never family "
        "erasure or exports."
    ),
    "totp_used_steps": (
        "Account authentication state; login deletion and session pruning own spent steps, "
        "never family erasure or exports."
    ),
    "auth_security_notices": (
        "Account authentication state; login deletion cascades notice intents and retention "
        "prunes delivered ones, never family erasure or exports."
    ),
    "account_rescue_links": (
        "Account authentication state; login deletion cascades rescue links and retention "
        "prunes them after expiry, never family erasure or exports."
    ),
    "password_reset_holds": (
        "Account authentication state; login deletion cascades held resets and the release "
        "cron removes them, never family erasure or exports."
    ),
    "password_reset_authorities": (
        "Account authentication state; login deletion cascades reset links and retention "
        "prunes them after their original expiry, never family erasure or exports."
    ),
    "sse_tickets": (
        "Account authentication state; login/session/device deletion cascades stream "
        "tickets and the minute prune deletes them, never family erasure or exports."
    ),
    "audit_logs": (
        "append-only audit/security trail — survives by design (the same precedent as "
        "AuditLog.actor_id outliving a deleted user). This is what "
        "proves the erasure happened; the closing family_erase row lands in this same, "
        "un-swept table"
    ),
}

# Models that DO carry family_id + member_id but must survive a purge, with the reason.
# (Note the by-construction non-matches, which need no entry and are exactly the
# placeholder semantics we want: member_links keys on a_/b_member_id, member_relationships
# on from_/to_member_id — so the person keeps their place in the tree and their bridge to
# the new family.)
PURGE_EXCLUDED_MEMBER_TABLES: dict[str, str] = {
    "assistant_threads": "erase_person_threads removes derived parents before source rows",
    "assistant_thread_subjects": "dependency evidence is removed only with its thread parent",
    "assistant_thread_sources": "dependency evidence is removed only with its thread parent",
    "family_members": "the placeholder person itself — retention keeps this row by definition",
    "invitations": (
        "claim/graduation bookkeeping tied to a login; the accepting invitation row must "
        "survive its own accept"
    ),
}

PERSON_SWEEP_EXCLUDED: dict[str, str] = {
    "invitations": PURGE_EXCLUDED_MEMBER_TABLES["invitations"],
}

BRIDGE_TABLES = frozenset({"shared_records", "member_links", "unit_connections"}).union(
    *(participant.bridge_tables for participant in erasure_participants())
)

BLOB_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("documents", "storage_backend", "storage_ref"),
    ("workout_sessions", "route_storage_backend", "route_storage_ref"),
    ("meal_photos", "image_storage_backend", "image_storage_ref"),
    ("family_members", "photo_storage_backend", "photo_storage_ref"),
    ("export_jobs", "storage_backend", "artifact_ref"),
    ("inbound_messages", "raw_storage_backend", "raw_storage_ref"),
    ("outward_blobs", "storage_backend", "storage_ref"),
)
_CAPABILITY_COLUMNS = frozenset({"token", "token_hash"})

# Parents-before-children in the backup dump, so reversing it deletes children first.
_BACKUP_POSITION = {
    model.__tablename__: i for i, (model, _excl, _undefer) in enumerate(BACKUP_TABLES)
}


def erase_tables() -> list[Table]:
    """Every mapped table carrying a literal `family_id` column, ordered
    children-before-parents, swept by a whole-family erase. `families` itself is
    handled last, explicitly, by the caller."""
    seen: dict[str, Table] = {}
    for mapper in Base.registry.mappers:
        table = mapper.local_table
        if not isinstance(table, Table) or table.name in seen:
            continue
        if table.name == "families" or "family_id" not in table.c:
            continue
        if table.name not in ERASE_EXCLUDED_TABLES:
            seen[table.name] = table
    return sorted(
        seen.values(),
        key=lambda t: (
            (0, -_BACKUP_POSITION[t.name]) if t.name in _BACKUP_POSITION else (1, 0),
            t.name,
        ),
    )


def purge_tables() -> list[Table]:
    """Every mapped table swept by a purge, ordered children-before-parents.

    Ordering is the reverse of the backup dump's FK-safe order; tables the backup doesn't
    carry (derived caches, capability tokens, operational rows) sort last, since nothing
    swept depends on them."""
    seen: dict[str, Table] = {}
    for mapper in Base.registry.mappers:
        table = mapper.local_table
        if not isinstance(table, Table) or table.name in seen:
            continue
        if "family_id" in table.c and "member_id" in table.c:
            if table.name not in PURGE_EXCLUDED_MEMBER_TABLES:
                seen[table.name] = table
    return sorted(
        seen.values(),
        key=lambda t: (
            (0, -_BACKUP_POSITION[t.name]) if t.name in _BACKUP_POSITION else (1, 0),
            t.name,
        ),
    )


def capability_tables() -> list[Table]:
    """Family-scoped tables holding a capability token (share/report/intake links,
    invitations, PATs, …). These bypass membership, so the synchronous family cut must
    delete them before it returns."""
    out: dict[str, Table] = {}
    for mapper in Base.registry.mappers:
        table = mapper.local_table
        if not isinstance(table, Table) or "family_id" not in table.c:
            continue
        if _CAPABILITY_COLUMNS & set(table.c.keys()):
            out[table.name] = table
    return sorted(out.values(), key=lambda t: t.name)


def person_fk_columns() -> list[tuple[Table, Column[Any]]]:
    """Every FK to a person, regardless of its name or ON DELETE behaviour."""
    return [
        (table, col)
        for table in Base.metadata.tables.values()
        if table.name != "family_members"
        for col in table.c
        if any(fk.column.table.name == "family_members" for fk in col.foreign_keys)
    ]


def cascade_children(table: Table) -> list[tuple[Table, Column[Any], Column[Any]]]:
    """``(child_table, child_fk_column, referenced_column)`` for every ON DELETE CASCADE
    foreign key pointing at ``table``. Self-references are skipped (``measurements.origin_id``
    is a profile-sync mirror; delete_rows detaches copies in other families first)."""
    out: list[tuple[Table, Column[Any], Column[Any]]] = []
    for mapper in Base.registry.mappers:
        child = mapper.local_table
        if not isinstance(child, Table) or child is table:
            continue
        for col in child.columns:
            for fk in col.foreign_keys:
                if fk.column.table is table and (fk.ondelete or "").upper() == "CASCADE":
                    out.append((child, col, fk.column))
    return out


def child_deletes(child: Table, predicate: Any, seen: frozenset[str]) -> list[tuple[str, Any]]:
    """DELETE statements for ``child`` rows matching ``predicate``, grandchildren first."""
    stmts: list[tuple[str, Any]] = []
    for grandchild, gfk_col, child_col in cascade_children(child):
        if grandchild.name in seen:
            continue
        ids = select(child_col).where(predicate)
        stmts.extend(child_deletes(grandchild, gfk_col.in_(ids), seen | {grandchild.name}))
    stmts.append((child.name, delete(child).where(predicate)))
    return stmts


async def _queue_unrecorded_outward(
    session: AsyncSession, request_id: uuid.UUID, rows: Any
) -> None:
    """A sealed copy whose upload wrote its object but never committed has no recorded ref:
    the object sits at the blob's deterministic ref (``store_upload``), so queue that too
    when the configured store offloads. Deleting a missing object is a no-op."""
    from app.services.blobstore import get_blob_store
    from app.services.outward import storage_ref

    active = get_blob_store().backend
    if active == BACKEND_DB:
        return
    for _backend, ref, family_id, blob_id in rows:
        if ref is None:
            await enqueue_side_effect(
                session,
                request_id,
                "blob_delete",
                {"backend": active, "ref": storage_ref(family_id, blob_id)},
            )


async def delete_rows(
    session: AsyncSession, stmt: Any, *, request_id: uuid.UUID | None = None
) -> int:
    """Delete rows, recording their external files atomically for an erasure request."""
    if stmt.table.name in {"medical_records", "documents"}:
        cohort = await preserve_linked_event_privacy(session, stmt.table, stmt.whereclause)
        stmt = stmt.where(cohort)
    if stmt.table.name == "measurements":
        table = stmt.table
        primaries = select(table.c.id, table.c.family_id).where(stmt.whereclause).subquery()
        copied = (
            select(primaries.c.id)
            .where(
                primaries.c.id == table.c.origin_id,
                primaries.c.family_id != table.c.family_id,
            )
            .exists()
        )
        # A copy that the other family doesn't list, because it has the reading itself, would
        # turn into a duplicate there.
        await session.execute(delete(table).where(copied, ~listed_once(own_only=True)))
        # Other families own their encrypted copies. Promote them in the deleting
        # transaction before origin_id's CASCADE can remove them with the primary.
        promoted = (
            await session.execute(
                select(table.c.family_id, func.min(table.c.measured_at))
                .where(copied)
                .group_by(table.c.family_id)
                .order_by(table.c.family_id)
            )
        ).all()
        await session.execute(update(table).where(copied).values(origin_id=None))
        for family_id, first in promoted:
            # One that a third unit's copy hid is listed from now on.
            await mark_rollups_stale(session, family_id, since=first.date())
    if request_id is not None:
        for table_name, backend_col, ref_col in BLOB_COLUMNS:
            if stmt.table.name != table_name:
                continue
            table = Base.metadata.tables[table_name]
            # RETURNING captures precisely the deleted rows, even when an upload
            # commits after the cut or while the sweep is running.
            outward = table_name == "outward_blobs"
            extra = (table.c.family_id, table.c.id) if outward else ()
            rows = (
                await session.execute(
                    stmt.returning(table.c[backend_col], table.c[ref_col], *extra)
                )
            ).all()
            for backend, ref, *_ in rows:
                if backend and backend != BACKEND_DB and ref:
                    await enqueue_side_effect(
                        session, request_id, "blob_delete", {"backend": backend, "ref": ref}
                    )
            if outward:
                await _queue_unrecorded_outward(session, request_id, rows)
            return len(rows)
    result = await session.execute(stmt)
    return int(result.rowcount)  # type: ignore[attr-defined]  # CursorResult, not Result


async def delete_where(
    session: AsyncSession,
    table: Table,
    predicate: Any,
    counts: dict[str, int],
    *,
    request_id: uuid.UUID | None = None,
) -> None:
    """Delete matching rows after their CASCADE children, accumulating nonzero counts."""
    await delete_children(session, table, predicate, counts, request_id=request_id)
    deleted = await delete_rows(session, delete(table).where(predicate), request_id=request_id)
    if deleted:
        counts[table.name] = counts.get(table.name, 0) + deleted


async def delete_children(
    session: AsyncSession,
    table: Table,
    predicate: Any,
    counts: dict[str, int],
    *,
    request_id: uuid.UUID | None = None,
    checkpoint: Checkpoint | None = None,
) -> None:
    """Delete the CASCADE children of matching rows, grandchildren first.

    With a ``checkpoint``, which commits after each table, a child that has children of its own
    is left for a later call without one: a row that arrived under it between two commits would
    go by the database's cascade, and its stored file would never be queued for deletion."""
    for child, fk_col, parent_col in cascade_children(table):
        parent_ids = select(parent_col).where(predicate)
        for name, stmt in child_deletes(
            child, fk_col.in_(parent_ids), frozenset({table.name, child.name})
        ):
            if checkpoint is not None and cascade_children(stmt.table):
                continue
            deleted = await delete_rows(session, stmt, request_id=request_id)
            if deleted:
                counts[name] = counts.get(name, 0) + deleted
            if checkpoint is not None:
                await checkpoint(counts)


async def erase_bridge_rows(session: AsyncSession, family_id: uuid.UUID) -> dict[str, int]:
    """Two-sided tables that reference a family via a non-`family_id`-named column.
    Deleted BEFORE the generic sweep (harmless if a DB-level CASCADE already took
    some of them: the DELETE just matches zero rows)."""
    counts: dict[str, int] = {}
    for table, predicate in (
        (
            SharedRecord.__table__,
            or_(
                SharedRecord.owner_family_id == family_id,
                SharedRecord.recipient_family_id == family_id,
            ),
        ),
        (
            MemberLink.__table__,
            or_(MemberLink.a_family_id == family_id, MemberLink.b_family_id == family_id),
        ),
        (
            UnitConnection.__table__,
            or_(
                UnitConnection.requester_family_id == family_id,
                UnitConnection.addressee_family_id == family_id,
            ),
        ),
    ):
        deleted = await delete_rows(session, delete(table).where(predicate))
        if deleted:
            counts[table.name] = counts.get(table.name, 0) + deleted
    for participant in erasure_participants():
        if participant.on_family_bridge_sweep is not None:
            await participant.on_family_bridge_sweep(session, family_id, counts)
    return counts


async def _end_emergency_access(session: AsyncSession, family_id: uuid.UUID) -> None:
    """End the emergency access between this family and every other, as a disconnect does. The
    grants and requests go with the connection, and a released report link that outlived its
    request would open like an ordinary one. Takes the lock of each of those families, in the
    usual order."""
    from app.services.breakglass import sever_emergency_access

    others = {
        fid
        for sides in await session.execute(
            select(UnitConnection.requester_family_id, UnitConnection.addressee_family_id)
            .join(BreakGlassGrant, BreakGlassGrant.connection_id == UnitConnection.id)
            .where(
                or_(
                    UnitConnection.requester_family_id == family_id,
                    UnitConnection.addressee_family_id == family_id,
                )
            )
        )
        for fid in sides
    } - {family_id}
    # No emergency access is given to or by a family that is being deleted, so the list can't grow.
    await acquire_family_crypto_locks(session, {family_id, *others})
    for other in sorted(others, key=str):
        await sever_emergency_access(
            session,
            family_a=family_id,
            family_b=other,
            principal=Principal.worker("erasure"),
            veto=False,
        )


async def sweep_family(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    request_id: uuid.UUID | None = None,
    initial_counts: dict[str, int] | None = None,
    checkpoint: Checkpoint | None = None,
) -> dict[str, int]:
    """Sweep bridge rows, all family-owned tables and finally the family itself.

    The engine supplies the request id for transactional blob cleanup and a
    checkpoint to persist cumulative counts and commit after each table batch.
    Direct row-only sweeps (e.g. disaster-recovery tests) need no erasure request.
    """
    await _end_emergency_access(session, family_id)
    counts = dict(initial_counts or {})
    for name, n in (await erase_bridge_rows(session, family_id)).items():
        counts[name] = counts.get(name, 0) + n
    if checkpoint is not None:
        await checkpoint(counts)

    for table in erase_tables():
        # Checkpoints commit each batch, releasing its transaction-scoped lock.
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        predicate = table.c.family_id == family_id
        await delete_where(session, table, predicate, counts, request_id=request_id)
        if checkpoint is not None:
            await checkpoint(counts)

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    deleted = await delete_rows(
        session, delete(Family.__table__).where(Family.__table__.c.id == family_id)
    )
    counts["families"] = counts.get("families", 0) + deleted
    if checkpoint is not None:
        await checkpoint(counts)
    return counts


async def _lock_person(session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID) -> None:
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    # Block child-source insertions before selecting any rows. Otherwise a late source
    # could escape marking and then be removed by the final person's FK cascade.
    await session.execute(
        select(FamilyMember.id)
        .where(FamilyMember.family_id == family_id, FamilyMember.id == member_id)
        .with_for_update()
    )


async def sweep_person_rows(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    *,
    keep_hereditary_records: bool,
    request_id: uuid.UUID | None = None,
    initial_counts: dict[str, int] | None = None,
    checkpoint: Checkpoint | None = None,
) -> dict[str, int]:
    """Sweep one member's rows, retaining the placeholder and optional hereditary records.

    Commits only through ``checkpoint``, after each table; without one the caller owns the
    whole transaction. Does not retire sidecar grants; records files for the supplied request.
    """
    await _lock_person(session, family_id, member_id)
    counts = dict(initial_counts or {})
    from app.services.assistant_threads import erase_person_threads

    counts["assistant_threads"] = counts.get("assistant_threads", 0) + await erase_person_threads(
        session, family_id=family_id, member_id=member_id
    )
    for table in purge_tables():
        if checkpoint is not None:
            await checkpoint(counts)
            await _lock_person(session, family_id, member_id)
        clauses = [table.c.family_id == family_id, table.c.member_id == member_id]
        if table.name == "notifications":
            # The departure announcement is operational, contains only ids, and must
            # survive a placeholder purge. Removing the person itself deletes it below.
            clauses.append(table.c.kind != "moved_out")
        if keep_hereditary_records and table.name == "medical_records":
            # IS NOT TRUE, not "== False": a NULL flag is not hereditary.
            clauses.append(table.c.is_hereditary.is_not(True))
        predicate = and_(*clauses)
        await delete_where(session, table, predicate, counts, request_id=request_id)
    return counts


async def _sweep_person_tables(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    stays: str,
    request_id: uuid.UUID | None,
    counts: dict[str, int],
    checkpoint: Checkpoint | None,
) -> dict[str, int]:
    counts = await sweep_person_rows(
        session,
        family_id,
        member_id,
        keep_hereditary_records=stays == "placeholder_hereditary",
        request_id=request_id,
        initial_counts=counts,
        checkpoint=checkpoint,
    )
    already_swept = {(table.name, "member_id") for table in purge_tables()}
    for table, col in person_fk_columns():
        if table.name in PERSON_SWEEP_EXCLUDED or (table.name, col.name) in already_swept:
            continue
        # The placeholder keeps tree edges, its cross-family identity bridge and any
        # shares attached to the hereditary records it retained.
        if stays != "nothing" and table.name in {
            "member_relationships",
            "member_links",
            "shared_records",
        }:
            continue
        if checkpoint is not None:
            await checkpoint(counts)
            await _lock_person(session, family_id, member_id)
        predicate = col == member_id
        if "family_id" in table.c:
            predicate = and_(predicate, table.c.family_id == family_id)
        await delete_where(session, table, predicate, counts, request_id=request_id)
    return counts


async def sweep_person(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    *,
    stays: str,
    request_id: uuid.UUID | None = None,
    initial_counts: dict[str, int] | None = None,
    checkpoint: Checkpoint | None = None,
) -> dict[str, int]:
    """Sweep all person FKs, retaining only the subject's chosen placeholder data.

    With a ``checkpoint`` every table is first swept in a transaction of its own, so a long
    sweep keeps its heartbeat. Each commit lets writers back in, so the whole sweep then runs
    again in ONE transaction, which the caller commits with the request's completion: a row
    that arrived in an already swept table goes there, before the person is removed or shown
    again as a placeholder.
    """
    if stays == "everything":
        return {}
    counts = dict(initial_counts or {})
    if checkpoint is not None:
        counts = await _sweep_person_tables(
            session, family_id, member_id, stays, request_id, counts, checkpoint
        )
        await checkpoint(counts)
    if stays != "nothing":
        # The person's name is sealed under the families linked to them. Hold their locks too,
        # or a key change that has already read the name writes it back after it is cleared here.
        # No link is added to a person who is being deleted, so the list can't grow.
        links = (
            await session.scalars(
                select(MemberLink).where(
                    or_(MemberLink.a_member_id == member_id, MemberLink.b_member_id == member_id)
                )
            )
        ).all()
        families = {family_id, *(link.other_family(family_id) for link in links)}
        for locked in sorted(families, key=str):
            await acquire_family_crypto_lock(session, locked, blocking=True)
    counts = await _sweep_person_tables(
        session, family_id, member_id, stays, request_id, counts, None
    )
    if stays == "nothing":
        await delete_where(
            session,
            cast(Table, FamilyMember.__table__),
            and_(FamilyMember.id == member_id, FamilyMember.family_id == family_id),
            counts,
            # Only stays="nothing" deletes the photo-bearing person row.
            request_id=request_id,
        )
    else:
        member = await session.get(FamilyMember, member_id)
        if member is not None and member.family_id == family_id:
            from app.services.journal import release_unused_journal

            await release_unused_journal(session, member)
            if member.birth_year is None and member.birth_date is not None:
                member.birth_year = member.birth_date.year  # the year is promised to stay
            # The placeholder keeps its links; the other family's copy of the name goes.
            for person, name in (
                (MemberLink.a_member_id, MemberLink.a_name_ciphertext),
                (MemberLink.b_member_id, MemberLink.b_name_ciphertext),
            ):
                await session.execute(
                    update(MemberLink).where(person == member_id).values({name: None})
                )
            member.birth_date = None
            member.blood_type = None
            member.sleep_target_min = None
            member.deceased_on = None
            member.deceased_on_approximate = False
            # The access cut hides a pending person; the completed, retained placeholder
            # must be readable again, together with the chosen hereditary history.
            member.erasure_requested_at = None
    return counts
