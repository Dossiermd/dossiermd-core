"""Background malware scan of STORED files.

An upload is stored ``pending`` and answered at once; this module owns what happens next.
The scan job decrypts the file through the audited boundary, streams it to clamd and applies
the verdict:

- ``clean`` → ``clean``; a document still waiting to be parsed is handed to the parser.
- a scan limit or exhausted interruption allowance → ``blocked``.
- a signature → ``blocked``: the row becomes a tombstone (bytes, extracted text and search
  chunks gone; filename and type kept so it explains itself), audited, plus a family-scoped
  ``file_blocked`` notification.
- clamd unreachable → the row stays ``pending``; the job retries and the sweep re-enqueues.
- no scanner configured → ``not_scanned`` (a row left pending when ``DM_CLAMAV_HOST`` was
  removed); ``rescan`` queues it again once a scanner is configured.

**The row is the queue**: ``pending`` rows are the durable record, so ``enqueue_due_scans``
repairs a lost ARQ job or one that ran out of tries. An external blob is deleted only AFTER
the tombstone commits (``purge_blocked_blobs``), never before.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import ColumnElement, delete, event, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from app.audit.log import record_audit
from app.config import get_settings
from app.models.audit import AuditAction
from app.models.document import Document, ParseStatus, ScanStatus
from app.models.embedding import DocumentChunk
from app.models.family import FamilyMember
from app.models.family_key import FamilyKey
from app.models.schedule import Notification
from app.realtime import publish_change
from app.security.boundary import open_family_cipher
from app.security.locks import acquire_family_crypto_lock, transaction_scopes
from app.security.principal import Principal
from app.services.blob_codec import decompress_blob
from app.services.blobstore import BACKEND_DB, blob_store_for
from app.services.documents import load_document_blob
from app.services.malware import (
    MalwareFound,
    MalwareScanner,
    ScanInterrupted,
    ScannerUnavailable,
)
from app.services.photo import load_photo_ciphertext
from app.services.scan_gate import scanner_off

if TYPE_CHECKING:
    from app.tasks import TaskDispatcher

ScanKind = Literal["document", "member_photo"]
# "locked": the file could not be read because the family's keys were not available to the
# scanner (a locked ``tno_v3`` family, or a scan ticket that could not be opened). The row
# stays pending; it is a recorded outcome, not a scanner outage.
ScanOutcome = Literal["clean", "not_scanned", "blocked", "unreachable", "gone", "locked"]

#: Scans that ended "locked", by file kind (process-lifetime; each is also logged).
LOCKED_SCAN_COUNTS: dict[str, int] = {}


async def _note_locked_scan(
    session: AsyncSession, kind: ScanKind, file_id: uuid.UUID, reason: str
) -> None:
    """Count and log (ids only, no file name) a scan skipped for want of family keys."""
    model = Document if kind == "document" else FamilyMember
    family_id = await session.scalar(select(model.family_id).where(model.id == file_id))
    await session.rollback()
    LOCKED_SCAN_COUNTS[kind] = LOCKED_SCAN_COUNTS.get(kind, 0) + 1
    log.warning(
        "malware scan skipped: family keys unavailable kind=%s family=%s file=%s reason=%s",
        kind,
        family_id,
        file_id,
        reason,
    )


# Tests flip this off to drive scan_stored_file themselves; InlineDispatcher.scan_file honours it.
INLINE_SCAN = True
# A scan dropped after clamd accepted it (a restart/reload drops the backlog too) is retried
# like an outage until it has been INTERRUPTED this many times; then it counts as a scan limit.
# Counted per file in Redis (``scan_interrupt:<kind>:<id>``), never from ARQ's job_try, which
# also counts the retries of an outage.
SCAN_INTERRUPT_MAX_TRIES = 5
_INTERRUPT_TTL_SECONDS = 24 * 3600
_REDIS_TIMEOUT_S = 2.0
SCAN_PRINCIPAL = Principal.worker("malware-scan")
NOTIFY_FILE_BLOCKED = "file_blocked"
_STALE_REFS = "file_scan_stale_refs"
_SWEEP_BATCH = 500
_ALARM_EVERY_SECONDS = 3600
# Last "pending too long" alarm per kind (monotonic seconds): one ERROR an hour, not one per
# 2-minute sweep.
_last_alarm: dict[str, float] = {}

log = logging.getLogger("mm.file_scan")


@dataclass
class _Loaded:
    row: Document | FamilyMember
    family_id: uuid.UUID
    member_id: uuid.UUID
    filename: str
    read_plaintext: Callable[[], Awaitable[bytes]]
    tombstone: Callable[[], Awaitable[None]]


def _stale_refs(session: AsyncSession) -> set[tuple[str, str]]:
    """``(backend, ref)`` pairs: a blob is deleted from the store its row recorded."""
    refs: set[tuple[str, str]] = session.info.setdefault(_STALE_REFS, set())
    return refs


def defer_file_blob_delete(session: AsyncSession, backend: str, ref: str) -> None:
    _stale_refs(session).add((backend, ref))
    session.info.setdefault("file_ref_scopes", {})[(backend, ref)] = transaction_scopes(
        session.sync_session
    )


async def delete_stale_blob(backend: str, ref: str) -> None:
    """Best-effort removal after commit; physical deletion cannot be rolled back."""
    try:
        await blob_store_for(backend).delete(ref)
    except Exception:  # noqa: BLE001 - never fail a purge on the object store
        log.warning("could not delete a replaced or blocked file blob")


@event.listens_for(Session, "after_commit")
def _commit_blob_refs(session: Session) -> None:
    if not session.in_nested_transaction():
        refs = session.info.pop(_STALE_REFS, set())
        if refs:
            session.info.setdefault("committed_file_refs", set()).update(refs)


@event.listens_for(Session, "after_transaction_end")
def _end_blob_refs(session: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is None:
        session.info.pop(_STALE_REFS, None)
        session.info.pop("file_ref_scopes", None)


@event.listens_for(Session, "after_soft_rollback")
def _discard_rolled_back_refs(session: Session, transaction: SessionTransaction) -> None:
    scopes = session.info.get("file_ref_scopes", {})
    if transaction.parent is None:
        session.info.pop(_STALE_REFS, None)
        session.info.pop("file_ref_scopes", None)
    else:
        for ref, owners in list(scopes.items()):
            if transaction in owners:
                session.info.get(_STALE_REFS, set()).discard(ref)
                del scopes[ref]


async def _load(
    session: AsyncSession,
    kind: ScanKind,
    file_id: uuid.UUID,
    *,
    family_id: uuid.UUID | None = None,
    worker_ticket: str | None = None,
) -> _Loaded | None:
    """Take family then target, refreshing the pending file in either short phase."""
    model = Document if kind == "document" else FamilyMember
    if family_id is None:
        with session.no_autoflush:
            family_id = await session.scalar(select(model.family_id).where(model.id == file_id))
        await session.rollback()
    if family_id is None:
        return None
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    if kind == "document":
        doc = (
            await session.execute(
                select(Document)
                .where(Document.id == file_id, Document.family_id == family_id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        # A metadata-only import has nothing to scan; it keeps its source state.
        if doc is None or doc.scan_status is not ScanStatus.pending or not doc.file_available:
            return None

        async def read_document() -> bytes:
            blob = await load_document_blob(session, doc)
            if doc.wrapped_file_dek is not None:
                from app.security.envelope import decrypt_with_file_dek
                from app.security.worker_ticket import ensure_opening_key, open_file_dek_ticket

                if worker_ticket is not None:
                    await ensure_opening_key(worker_ticket)
                    opened = open_file_dek_ticket(
                        worker_ticket,
                        expected_family_id=doc.family_id,
                        expected_file_id=doc.id,
                        expected_kind="document",
                    )
                    try:
                        pt = decrypt_with_file_dek(
                            bytes(opened.file_dek),
                            blob,
                            family_id=str(doc.family_id),
                            doc_id=doc.id,
                        )
                    finally:
                        opened.zeroize()
                    await record_audit(
                        session,
                        actor_type=SCAN_PRINCIPAL.actor_type,
                        actor_id=SCAN_PRINCIPAL.actor_id,
                        action=AuditAction.key_unwrap,
                        family_id=doc.family_id,
                        resource=str(doc.id),
                        reason="malware scan (file-dek ticket)",
                    )
                    return pt
                async with open_family_cipher(
                    session, doc.family_id, SCAN_PRINCIPAL, reason="malware scan", for_write=False
                ) as cipher:
                    fdek = cipher.unwrap_file_dek(doc.wrapped_file_dek, doc_id=doc.id)
                    return decrypt_with_file_dek(
                        fdek, blob, family_id=str(doc.family_id), doc_id=doc.id
                    )
            async with open_family_cipher(
                session, doc.family_id, SCAN_PRINCIPAL, reason="malware scan", for_write=False
            ) as cipher:
                return cipher.decrypt(blob, context=doc.aad_context("content_ciphertext"))

        async def tombstone_document() -> None:
            if doc.storage_backend != BACKEND_DB and doc.storage_ref:
                _stale_refs(session).add((doc.storage_backend, doc.storage_ref))
            doc.content_ciphertext = b""
            doc.storage_backend = BACKEND_DB
            doc.storage_ref = None
            doc.size_bytes = 0  # storage usage is summed from size_bytes: the quota refunds
            doc.text_ciphertext = None
            doc.extraction_metadata_ciphertext = None
            doc.llm_candidates_ciphertext = None
            doc.extracted_count = 0
            doc.scan_status = ScanStatus.blocked
            # The indexer only purges chunks of PRIVATE documents, so a reindex would leave a
            # blocked file's text in search and the assistant.
            await session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == doc.id))

        return _Loaded(
            doc,
            doc.family_id,
            doc.member_id,
            doc.filename,
            read_document,
            tombstone_document,
        )

    member = (
        await session.execute(
            select(FamilyMember)
            .where(FamilyMember.id == file_id, FamilyMember.family_id == family_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if member is None or member.photo_scan_status is not ScanStatus.pending:
        return None

    async def read_photo() -> bytes:
        from app.security.worker_ticket import ensure_opening_key, with_worker_vault_ticket

        blob = await load_photo_ciphertext(session, member)
        if blob is None:
            raise LookupError("photo has no stored bytes")
        await ensure_opening_key(worker_ticket)
        with with_worker_vault_ticket(
            worker_ticket,
            purpose="malware-scan-photo",
            family_id=member.family_id,
            resource_id=member.id,
            burn_on_success=False,
        ):
            async with open_family_cipher(
                session,
                member.family_id,
                SCAN_PRINCIPAL,
                reason="malware scan photo",
                for_write=False,
            ) as cipher:
                return cipher.decrypt(blob, context=member.photo_aad("photo_ciphertext"))

    async def tombstone_photo() -> None:
        if member.photo_storage_backend != BACKEND_DB and member.photo_storage_ref:
            _stale_refs(session).add((member.photo_storage_backend, member.photo_storage_ref))
        member.photo_ciphertext = None
        member.photo_storage_backend = BACKEND_DB
        member.photo_storage_ref = None
        member.has_photo = False
        member.photo_size_bytes = 0
        member.photo_content_type = None
        member.photo_scan_status = ScanStatus.blocked

    return _Loaded(member, member.family_id, member.id, "photo", read_photo, tombstone_photo)


def _resource(kind: ScanKind) -> str:
    return "documents" if kind == "document" else "members"


def _interrupt_key(kind: ScanKind, file_id: uuid.UUID) -> str:
    return f"scan_interrupt:{kind}:{file_id}"


async def _count_interruption(redis: Any | None, kind: ScanKind, file_id: uuid.UUID) -> int:
    """Count one more dropped stream for this file; 0 without Redis (the inline scan inside an
    upload leaves the row pending for the sweep) or when Redis can't answer (then the row stays
    pending rather than risk calling a clean file a limit)."""
    if redis is None:
        return 0
    key = _interrupt_key(kind, file_id)
    try:
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            count = int(await redis.incr(key))
            await redis.expire(key, _INTERRUPT_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001 — a missing count only delays the limit
        log.warning("scan interruption count unavailable", extra={"error": type(exc).__name__})
        return 0
    return count


async def _forget_interruptions(redis: Any | None, kind: ScanKind, file_id: uuid.UUID) -> None:
    """A verdict ends the count (best-effort: the key expires on its own after 24 h)."""
    if redis is None:
        return
    try:
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            await redis.delete(_interrupt_key(kind, file_id))
    except Exception:  # noqa: BLE001
        log.debug("scan interruption count not cleared")


@dataclass(frozen=True)
class ScanRevision:
    family_id: uuid.UUID
    key_id: uuid.UUID
    key_version: int
    fields: tuple[tuple[str, Any], ...]


@dataclass(frozen=True)
class ScanSnapshot:
    kind: ScanKind
    file_id: uuid.UUID
    revision: ScanRevision
    filename: str
    compressed: bytes


@dataclass(frozen=True)
class ScanVerdict:
    status: str
    signature: str | None = None


async def _scan_revision(
    session: AsyncSession,
    kind: ScanKind,
    file_id: uuid.UUID,
) -> ScanRevision | None:
    model = Document if kind == "document" else FamilyMember
    row = (
        await session.execute(select(*model.__table__.columns).where(model.id == file_id))
    ).first()
    if row is None:
        return None
    key = (
        await session.execute(
            select(FamilyKey.id, FamilyKey.key_version).where(FamilyKey.family_id == row.family_id)
        )
    ).first()
    if key is None:
        return None
    fields = tuple(
        (name, hashlib.sha256(value).digest() if isinstance(value, bytes) else value)
        for name, value in row._mapping.items()
    )
    return ScanRevision(row.family_id, key.id, key.key_version, fields)


async def read_scan_snapshot(
    session: AsyncSession,
    kind: ScanKind,
    file_id: uuid.UUID,
    *,
    worker_ticket: str | None = None,
) -> ScanSnapshot | None:
    if session.new or session.dirty or session.deleted or session.info.get("family_crypto_locks"):
        raise RuntimeError("scan must run after its producer commits")
    # Discovery owns no mutations; end it before taking family then target.
    await session.rollback()
    loaded = await _load(session, kind, file_id, worker_ticket=worker_ticket)
    if loaded is None:
        await session.rollback()
        return None
    revision = await _scan_revision(session, kind, file_id)
    if revision is None:
        await session.rollback()
        return None
    data = await loaded.read_plaintext()
    snapshot = ScanSnapshot(kind, file_id, revision, loaded.filename, data)
    await session.commit()  # durable unwrap attribution, no lease survives into scanning
    return snapshot


async def apply_scan_verdict(
    session: AsyncSession,
    snapshot: ScanSnapshot,
    verdict: ScanVerdict,
    *,
    dispatcher: TaskDispatcher,
    redis: Any | None = None,
) -> ScanOutcome:
    loaded = await _load(
        session, snapshot.kind, snapshot.file_id, family_id=snapshot.revision.family_id
    )
    if (
        loaded is None
        or await _scan_revision(session, snapshot.kind, snapshot.file_id) != snapshot.revision
    ):
        await session.rollback()
        return "gone"
    status = verdict.status
    if status == "interrupted":
        # Count only a matching version's interruption; a stale verdict consumes no allowance.
        if (
            await _count_interruption(redis, snapshot.kind, snapshot.file_id)
            < SCAN_INTERRUPT_MAX_TRIES
        ):
            await session.rollback()
            return "unreachable"
        status = "limit"
    if status not in {"clean", "blocked", "limit"} and not (
        status == "not_scanned" and scanner_off()
    ):
        await session.rollback()
        return "unreachable"
    if status in {"blocked", "limit"}:
        return await _block(
            session,
            snapshot.kind,
            loaded,
            verdict.signature or "scan limit (fail-closed)",
            commit=True,
            redis=redis,
        )
    scan_status = ScanStatus.clean if status == "clean" else ScanStatus.not_scanned
    if isinstance(loaded.row, Document):
        loaded.row.scan_status = scan_status
        if (
            not loaded.row.exclude_from_processing
            and loaded.row.parse_status is ParseStatus.pending
        ):
            await dispatcher.parse_document(session, loaded.row)
    else:
        loaded.row.photo_scan_status = scan_status
    from app.tasks import commit_and_run_followups

    await commit_and_run_followups(session)
    await publish_change(redis, snapshot.revision.family_id, _resource(snapshot.kind))
    await _forget_interruptions(redis, snapshot.kind, snapshot.file_id)
    return "clean" if scan_status is ScanStatus.clean else "not_scanned"


async def scan_stored_file(
    session: AsyncSession,
    kind: ScanKind,
    file_id: uuid.UUID,
    *,
    scanner: MalwareScanner,
    dispatcher: TaskDispatcher,
    commit: bool = True,
    redis: Any | None = None,
    worker_ticket: str | None = None,
) -> ScanOutcome:
    """Read/copy and audit, scan unlocked, then fence the verdict in a new transaction.

    A producer passing commit=False stages execution only; it never scans or commits.
    """
    from fastapi import HTTPException

    from app.security.worker_ticket import WorkerTicketError, clear_scan_ticket, fetch_scan_ticket

    if not commit:
        await dispatcher.scan_file(session, kind, file_id, scanner=scanner)
        return "unreachable"
    effective_ticket = worker_ticket
    if effective_ticket is None:
        effective_ticket = await fetch_scan_ticket(redis, kind, file_id)
    try:
        snapshot = await read_scan_snapshot(session, kind, file_id, worker_ticket=effective_ticket)
    except WorkerTicketError:
        await session.rollback()
        await _note_locked_scan(session, kind, file_id, "ticket_unusable")
        return "locked"
    except HTTPException as exc:
        if exc.status_code == 428:
            await session.rollback()
            detail = exc.detail
            code = detail.get("code") if isinstance(detail, dict) else None
            await _note_locked_scan(
                session, kind, file_id, code if isinstance(code, str) else "vault_locked"
            )
            return "locked"
        raise
    if snapshot is None:
        return "gone"
    data = await asyncio.to_thread(decompress_blob, snapshot.compressed)
    try:
        status = await scanner.verdict(data, snapshot.filename)
        verdict = ScanVerdict(status)
    except MalwareFound as exc:
        verdict = ScanVerdict("blocked", exc.signature)
    except ScannerUnavailable:
        verdict = ScanVerdict("unreachable")
    except ScanInterrupted:
        verdict = ScanVerdict("interrupted")
    outcome = await apply_scan_verdict(
        session, snapshot, verdict, dispatcher=dispatcher, redis=redis
    )
    if outcome in ("clean", "not_scanned", "blocked"):
        await clear_scan_ticket(redis, kind, file_id)
    return outcome


async def _block(
    session: AsyncSession,
    kind: ScanKind,
    loaded: _Loaded,
    reason: str,
    *,
    commit: bool,
    redis: Any | None,
) -> ScanOutcome:
    await loaded.tombstone()
    await record_audit(
        session,
        actor_type=SCAN_PRINCIPAL.actor_type,
        actor_id=SCAN_PRINCIPAL.actor_id,
        action=(
            AuditAction.document_malware_blocked
            if kind == "document"
            else AuditAction.member_photo_malware_blocked
        ),
        family_id=loaded.family_id,
        resource=str(loaded.row.id),
    )
    # One bell row per file: replace an earlier one (a rescan blocks the same file again).
    await session.execute(
        delete(Notification).where(
            Notification.family_id == loaded.family_id,
            Notification.kind == NOTIFY_FILE_BLOCKED,
            Notification.source_record_id == loaded.row.id,
        )
    )
    session.add(
        Notification(
            family_id=loaded.family_id,
            kind=NOTIFY_FILE_BLOCKED,
            source_record_id=loaded.row.id,
            member_id=loaded.member_id,
            due_on=datetime.datetime.now(tz=datetime.UTC).date(),
        )
    )
    if commit:
        await commit_and_purge(session)
        await publish_change(redis, loaded.family_id, _resource(kind))
        await publish_change(redis, loaded.family_id, "notifications")
    await _forget_interruptions(redis, kind, loaded.row.id)
    return "blocked"


async def commit_and_purge(session: AsyncSession) -> None:
    """Commit a transaction that may hold a tombstone, then purge the blocked blobs. Every
    upload that dispatched an inline scan commits through this. A failed commit drops the
    queued refs: the tombstone did not land, the rolled-back row still points at those bytes,
    and nothing may purge them later."""
    try:
        from app.tasks import commit_and_run_followups

        await commit_and_run_followups(session)
    except BaseException:
        session.info.pop(_STALE_REFS, None)
        raise
    await purge_blocked_blobs(session)


async def purge_blocked_blobs(session: AsyncSession) -> None:
    """Best-effort delete of the external blobs of files blocked in this session. Call it
    ONLY after the tombstone transaction commits (the ``purge_inbound_blobs`` precedent): a
    blob deleted before a commit that then fails would leave a pending row pointing at
    missing bytes. A crash between the two leaves an orphaned ciphertext blob nothing reads."""
    session.info.pop("file_ref_scopes", None)
    for backend, ref in session.info.pop("committed_file_refs", set()):
        await delete_stale_blob(backend, ref)


_KINDS: tuple[tuple[ScanKind, Any, Any], ...] = (
    ("document", Document, Document.scan_status),
    ("member_photo", FamilyMember, FamilyMember.photo_scan_status),
)


def _has_original(model: Any) -> ColumnElement[bool]:
    """Rows whose original bytes exist. Metadata-only imports never queue or alarm."""
    return Document.file_available.is_(True) if model is Document else true()


@dataclass(frozen=True)
class RescanBatch:
    queued: tuple[tuple[ScanKind, uuid.UUID], ...]
    after: dict[ScanKind, uuid.UUID]
    found: bool
    skipped: bool


async def queue_rescan_batch(
    session: AsyncSession,
    *,
    family_id: uuid.UUID | None,
    after: dict[ScanKind, uuid.UUID] | None = None,
) -> RescanBatch:
    """One ID-keyset batch per kind. The caller commits before dispatching work.

    Discover without row locks, acquire ALL family leases in order, then refresh
    candidates under SKIP LOCKED. Busy families are retried by a later sweep.
    """
    cursors = dict(after or {})
    candidates: dict[ScanKind, list[Any]] = {}
    with session.no_autoflush:
        for kind, model, status_col in _KINDS:
            query = select(model.id, model.family_id).where(
                status_col == ScanStatus.not_scanned, _has_original(model)
            )
            if family_id is not None:
                query = query.where(model.family_id == family_id)
            if kind in cursors:
                query = query.where(model.id > cursors[kind])
            rows = list((await session.execute(query.order_by(model.id).limit(_SWEEP_BATCH))).all())
            candidates[kind] = rows
            if rows:
                cursors[kind] = rows[-1].id
        families = {row.family_id for rows in candidates.values() for row in rows}
        locked = set()
        for candidate_family in sorted(families, key=str):
            if await acquire_family_crypto_lock(session, candidate_family, blocking=False):
                locked.add(candidate_family)
        queued: list[tuple[ScanKind, uuid.UUID]] = []
        for kind, model, status_col in _KINDS:
            ids = [row.id for row in candidates[kind] if row.family_id in locked]
            if not ids:
                continue
            locked_rows = await session.scalars(
                select(model)
                .where(
                    model.id.in_(ids),
                    model.family_id.in_(locked),
                    status_col == ScanStatus.not_scanned,
                    _has_original(model),
                )
                .order_by(model.id)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
            for row in locked_rows:
                setattr(row, status_col.key, ScanStatus.pending)
                queued.append((kind, row.id))
    await session.flush()
    return RescanBatch(
        tuple(queued),
        cursors,
        any(candidates.values()),
        len(queued) < sum(len(rows) for rows in candidates.values()),
    )


_legacy_cursor: dict[ScanKind, uuid.UUID] = {}


async def enqueue_due_scans(
    session: AsyncSession, pool: Any, *, older_than: datetime.timedelta
) -> int:
    """Bounded legacy repair and stale-pending retry; enqueue only after commit."""
    now = datetime.datetime.now(tz=datetime.UTC)
    stuck_before = now - datetime.timedelta(seconds=get_settings().scan_stuck_alarm_seconds)
    jobs: list[tuple[ScanKind, uuid.UUID]] = []
    if get_settings().deployment_kind == "hosted":
        batch = await queue_rescan_batch(session, family_id=None, after=_legacy_cursor)
        _legacy_cursor.clear()
        if batch.found:
            _legacy_cursor.update(batch.after)
        jobs.extend(batch.queued)
    for kind, model, status_col in _KINDS:
        fresh = [file_id for job_kind, file_id in jobs if job_kind == kind]
        ids = await session.scalars(
            select(model.id)
            .where(
                status_col == ScanStatus.pending,
                _has_original(model),
                model.updated_at < now - older_than,
                model.id.not_in(fresh),
            )
            .order_by(model.id)
            .limit(_SWEEP_BATCH - len(fresh))
        )
        jobs.extend((kind, file_id) for file_id in ids)
        stuck = await session.scalar(
            select(func.count())
            .select_from(model)
            .where(
                status_col == ScanStatus.pending,
                _has_original(model),
                model.updated_at < stuck_before,
            )
        )
        last = _last_alarm.get(kind)
        if stuck and (last is None or time.monotonic() - last >= _ALARM_EVERY_SECONDS):
            _last_alarm[kind] = time.monotonic()
            log.error("scan pending too long", extra={"kind": kind, "count": stuck})
    await session.commit()
    for kind, file_id in jobs:
        await pool.enqueue_job(
            "scan_file_job", kind, str(file_id), _job_id=f"scan:{kind}:{file_id}"
        )
    return len(jobs)


async def queue_rescan(session: AsyncSession, *, family_id: uuid.UUID | None) -> int:
    """Queue at most 500 rows per kind; caller commits each batch."""
    return len((await queue_rescan_batch(session, family_id=family_id)).queued)
