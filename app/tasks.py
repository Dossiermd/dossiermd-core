"""Background-task dispatch seam.

Request handlers should not block on heavy follow-up work (hereditary
propagation can fan out across many connected units). They hand the work to a
:class:`TaskDispatcher`, which has two implementations:

* :class:`ArqDispatcher` (production) — enqueues an ARQ job; the worker runs it.
  Execution is staged until the producer commits.
* :class:`InlineDispatcher` (tests, or when Redis is unavailable) — runs the
  work after commit in a fresh session, preserving behaviour without a worker.

Pick the implementation once at startup (``app/main.py``); inject it via
``app/deps.get_dispatcher``.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Protocol, cast

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction
from sqlalchemy.orm.attributes import set_committed_value

from app.models.document import Document
from app.models.record import MedicalRecord
from app.realtime import publish_change
from app.security.locks import transaction_scopes
from app.security.principal import Principal
from app.services.malware import MalwareScanner
from app.services.propagation import family_history_alerted, propagate_record

# Worker runs propagation as this principal; the originating user is still
# recorded as the share's author (so account-closure revocation works).
PROPAGATION_PRINCIPAL = Principal.worker("propagation")
DOCUMENT_PARSER_PRINCIPAL = Principal.worker("document-parser")
REMINDER_PRINCIPAL = Principal.worker("reminders")
# The refill-alert check decrypts tracked, non-private regimen items, inside a regimen read.
SUPPLY_PRINCIPAL = Principal.worker("supply-alerts")
_DEFER = timedelta(seconds=3)

logger = logging.getLogger("mm.tasks")


class TaskDispatcher(Protocol):
    async def propagate(
        self, session: AsyncSession, record: MedicalRecord, shared_by_user_id: uuid.UUID
    ) -> None: ...

    async def refresh_record_shares(
        self, session: AsyncSession, record_id: uuid.UUID, actor_id: uuid.UUID
    ) -> None: ...

    async def parse_document(self, session: AsyncSession, document: Document) -> None: ...

    async def run_export(self, session: AsyncSession, job_id: uuid.UUID) -> None: ...

    async def wake_erasure(self) -> None: ...

    async def scan_file(
        self, session: AsyncSession, kind: str, file_id: uuid.UUID, *, scanner: MalwareScanner
    ) -> None: ...


async def wake_erasure_safely(dispatcher: TaskDispatcher) -> None:
    """A committed acceptance survives wake failures; the minute crons recover the work."""
    try:
        await dispatcher.wake_erasure()
    except Exception as exc:  # noqa: BLE001 — never log exception text/PHI
        logger.warning("erasure wake failed (%s); cron will retry", type(exc).__name__)


@dataclass(frozen=True)
class CommittedFollowup:
    kind: str
    family_id: uuid.UUID | None
    resource_id: uuid.UUID
    actor_id: uuid.UUID | None = None
    scan_kind: str | None = None
    subject_id: uuid.UUID | None = None
    worker_ticket: str | None = None


def _stage(
    session: AsyncSession,
    entry: CommittedFollowup,
    dispatcher: TaskDispatcher,
    scanner: MalwareScanner | None = None,
) -> None:
    if not session.in_transaction():
        session.sync_session.begin()
    session.info.setdefault("crypto_followups", []).append(
        (transaction_scopes(session.sync_session), entry, dispatcher, scanner)
    )


@event.listens_for(Session, "after_commit")
def _commit_followups(session: Session) -> None:
    if not session.in_nested_transaction():
        pending = session.info.pop("crypto_followups", [])
        if pending:
            session.info.setdefault("committed_crypto_followups", []).extend(pending)


@event.listens_for(Session, "after_transaction_end")
def _end_followups(session: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is None:
        session.info.pop("crypto_followups", None)


@event.listens_for(Session, "after_soft_rollback")
def _rollback_followups(session: Session, transaction: SessionTransaction) -> None:
    pending = session.info.get("crypto_followups", [])
    pending[:] = [item for item in pending if transaction not in item[0]]


async def run_committed_followups(
    session: AsyncSession,
    session_factory: Callable[[], AsyncSession],
) -> None:
    entries = session.info.pop("committed_crypto_followups", [])
    for _scopes, entry, dispatcher, scanner in entries:
        pool = getattr(dispatcher, "_pool", None)
        if pool is not None:
            try:
                if entry.worker_ticket:
                    from app.security.worker_ticket import stash_job_ticket, stash_scan_ticket

                    if entry.kind == "scan" and entry.scan_kind:
                        await stash_scan_ticket(
                            pool, entry.scan_kind, entry.resource_id, entry.worker_ticket
                        )
                    else:
                        await stash_job_ticket(
                            pool, entry.kind, entry.resource_id, entry.worker_ticket
                        )
                if entry.kind == "parse":
                    await pool.enqueue_job("ai_queue_wake", _defer_by=_DEFER)
                elif entry.kind == "scan":
                    await pool.enqueue_job(
                        "scan_file_job",
                        entry.scan_kind,
                        str(entry.resource_id),
                        _job_id=f"scan:{entry.scan_kind}:{entry.resource_id}",
                        _defer_by=_DEFER,
                    )
                elif entry.kind == "export":
                    await pool.enqueue_job(
                        "build_export_job", str(entry.resource_id), _defer_by=_DEFER
                    )
                elif entry.kind == "share_refresh":
                    await pool.enqueue_job(
                        "refresh_record_shares_job",
                        str(entry.resource_id),
                        str(entry.actor_id),
                        _defer_by=_DEFER,
                    )
                else:
                    await pool.enqueue_job(
                        "propagate_record_job",
                        str(entry.family_id),
                        str(entry.resource_id),
                        str(entry.actor_id),
                        _defer_by=_DEFER,
                    )
                continue
            except Exception:
                logger.warning("committed follow-up enqueue failed; durable work remains retryable")
                if entry.kind in ("scan", "parse"):
                    # The pending row / ai_jobs row is the durable queue; its sweep recovers
                    # it. A parse never falls back into the producer's request.
                    continue
        try:
            if entry.kind == "parse":
                from app.services.ai_queue import process_next_ai_job

                await process_next_ai_job(session_factory, job_id=entry.resource_id, immediate=True)
                continue
            async with session_factory() as followup:
                if entry.kind == "scan":
                    from app.services.file_scan import ScanKind, scan_stored_file

                    assert scanner is not None  # noqa: S101 - scan intent always carries its scanner
                    await scan_stored_file(
                        followup,
                        cast(ScanKind, entry.scan_kind),
                        entry.resource_id,
                        scanner=scanner,
                        dispatcher=dispatcher,
                        commit=True,
                        worker_ticket=entry.worker_ticket,
                    )
                elif entry.kind == "export":
                    from app.services.export_jobs import (
                        ExportBuildBusy,
                        mark_export_busy_failed,
                        run_export_job,
                    )

                    try:
                        await run_export_job(
                            followup, entry.resource_id, worker_ticket=entry.worker_ticket
                        )
                    except ExportBuildBusy:
                        # Inline has no retry loop: the busy job fails with the fixed copy.
                        await mark_export_busy_failed(followup, entry.resource_id)
                elif entry.kind == "share_refresh":
                    from app.security.worker_ticket import worker_vault_ticket

                    assert entry.actor_id is not None  # noqa: S101 - refresh intent carries its actor
                    async with worker_vault_ticket(
                        entry.worker_ticket,
                        purpose="share_refresh",
                        family_id=entry.family_id or uuid.UUID(int=0),
                        resource_id=entry.resource_id,
                        redis=pool,
                        in_process=pool is None,
                    ):
                        refreshed = await run_record_share_refresh(
                            followup, entry.resource_id, entry.actor_id
                        )
                    # The producer publishes `shares` after this commit (no Redis here); the
                    # worker path publishes from its job.
                    session.info.setdefault(REFRESHED_SHARE_FAMILIES, set()).update(refreshed)
                else:
                    from app.security.worker_ticket import worker_vault_ticket

                    record = await followup.get(MedicalRecord, entry.resource_id)
                    if record is not None:
                        assert entry.actor_id is not None  # noqa: S101 - propagation intent always carries its actor
                        async with worker_vault_ticket(
                            entry.worker_ticket,
                            purpose="propagation",
                            family_id=record.family_id,
                            resource_id=record.id,
                            redis=pool,
                            in_process=pool is None,
                        ):
                            created = await propagate_record(
                                followup,
                                record,
                                PROPAGATION_PRINCIPAL,
                                shared_by_user_id=entry.actor_id,
                            )
                        # Published by the producer, as for a share refresh above.
                        changes: set[tuple[uuid.UUID, str]] = {
                            (fid, "notifications")
                            for fid in await family_history_alerted(followup, record.id)
                        }
                        if created:
                            changes.add((record.family_id, "shares"))
                            changes.update((s.recipient_family_id, "shares") for s in created)
                        session.info.setdefault(PROPAGATED_CHANGES, set()).update(changes)
                await followup.commit()
                await run_committed_followups(followup, session_factory)
        except Exception as exc:
            logger.warning("committed follow-up failed (%s)", type(exc).__name__)


REFRESHED_SHARE_FAMILIES = "refreshed_share_families"
PROPAGATED_CHANGES = "propagated_changes"


def take_refreshed_share_families(session: AsyncSession) -> frozenset[uuid.UUID]:
    """Families whose shares an inline follow-up just refreshed (each returned once)."""
    return frozenset(session.info.pop(REFRESHED_SHARE_FAMILIES, set()))


async def publish_propagated_families(redis: Any, session: AsyncSession) -> None:
    """Tell the families an inline propagation just alerted or shared with (each once); the
    worker path publishes from its job."""
    for family_id, resource in sorted(session.info.pop(PROPAGATED_CHANGES, set())):
        await publish_change(redis, family_id, resource)


async def run_record_share_refresh(
    session: AsyncSession, record_id: uuid.UUID, actor_id: uuid.UUID
) -> frozenset[uuid.UUID]:
    """Refresh a committed edit's existing active shares in a fresh transaction (the
    source, actor authority and every share are re-read; nothing captured from the edit).
    Returns the families to publish ``shares`` to after the caller commits."""
    from app.services.sharing import refresh_record_shares

    record = await session.get(MedicalRecord, record_id)
    if record is None:
        return frozenset()
    if not await refresh_record_shares(
        session, record, PROPAGATION_PRINCIPAL, shared_by_user_id=actor_id
    ):
        return frozenset()
    from app.models.share import SharedRecord, ShareStatus

    recipients = set(
        await session.scalars(
            select(SharedRecord.recipient_family_id).where(
                SharedRecord.source_record_id == record_id,
                SharedRecord.status == ShareStatus.active,
            )
        )
    )
    return frozenset({record.family_id, *recipients})


async def commit_and_run_followups(session: AsyncSession) -> None:
    from app import db

    await session.commit()
    entries = list(session.info.get("committed_crypto_followups", []))
    await run_committed_followups(session, db.SessionLocal)
    # Return the worker's committed status in synchronous responses. Refresh only
    # the producer's clean resource objects whose follow-up was just drained.
    resource_ids = {entry.subject_id or entry.resource_id for _, entry, _, _ in entries}
    for state in list(session.sync_session.identity_map.all_states()):
        obj = state.obj()
        if (
            obj is not None
            and state.key is not None
            and state.key[1][0] in resource_ids
            and obj not in session.dirty
        ):
            sealed = isinstance(obj, Document) and obj.filename_ciphertext is not None
            names = (obj.filename, obj.display_name) if sealed else None
            await session.refresh(obj)
            if names is not None:
                # The columns hold a placeholder; keep the names this request sealed or opened.
                set_committed_value(obj, "filename", names[0])
                set_committed_value(obj, "display_name", names[1])


def assert_followups_owned(session: AsyncSession) -> None:
    """Every producer must finish its explicit commit/dispatch seam before returning."""
    if session.info.get("crypto_followups") or session.info.get("committed_crypto_followups"):
        raise RuntimeError("follow-up producer must commit and dispatch before returning")


class InlineDispatcher:
    """Stage work with its producer; execution follows a successful root commit."""

    async def wake_erasure(self) -> None:
        import app.db as _db
        from app.services.erasure.engine import has_due_erasure_work, run_due_erasures
        from app.services.erasure.outbox import run_due_side_effects

        for _ in range(50):
            await run_due_erasures()
            async with _db.SessionLocal() as session:
                if not await has_due_erasure_work(session, include_side_effects=False):
                    break
        await run_due_side_effects()

    async def propagate(
        self,
        session: AsyncSession,
        record: MedicalRecord,
        shared_by_user_id: uuid.UUID,
    ) -> None:
        from app.security.grant_context import peek_vault_bundle_for_family
        from app.security.worker_ticket import ensure_sealing_key, seal_vault_ticket

        ticket: str | None = None
        bundle = peek_vault_bundle_for_family(record.family_id)
        if bundle is not None:
            try:
                await ensure_sealing_key()
                ticket = seal_vault_ticket(
                    bundle, purpose="propagation", resource_id=record.id, allow_private=False
                )
            finally:
                bundle.zeroize()
        _stage(
            session,
            CommittedFollowup(
                "propagation",
                record.family_id,
                record.id,
                shared_by_user_id,
                worker_ticket=ticket,
            ),
            self,
        )

    async def refresh_record_shares(
        self, session: AsyncSession, record_id: uuid.UUID, actor_id: uuid.UUID
    ) -> None:
        from app.security.grant_context import peek_vault_bundle_for_family
        from app.security.worker_ticket import ensure_sealing_key, seal_vault_ticket

        family_id = await session.scalar(
            select(MedicalRecord.family_id).where(MedicalRecord.id == record_id)
        )
        ticket: str | None = None
        if family_id is not None:
            bundle = peek_vault_bundle_for_family(family_id)
            if bundle is not None:
                try:
                    await ensure_sealing_key()
                    ticket = seal_vault_ticket(
                        bundle,
                        purpose="share_refresh",
                        resource_id=record_id,
                        allow_private=False,
                    )
                finally:
                    bundle.zeroize()
        _stage(
            session,
            CommittedFollowup(
                "share_refresh", family_id, record_id, actor_id, worker_ticket=ticket
            ),
            self,
        )

    async def parse_document(self, session: AsyncSession, document: Document) -> None:
        from app.services.document_preparation import enqueue_document_parse

        # Every producer (upload, scan completion, filing) shares reparse's one
        # version-deduplicated row, so concurrent producers never queue duplicate work.
        job, _queued = await enqueue_document_parse(
            session, document, redis=getattr(self, "_pool", None)
        )
        _stage(
            session,
            CommittedFollowup("parse", document.family_id, job.id, subject_id=document.id),
            self,
        )

    async def run_export(self, session: AsyncSession, job_id: uuid.UUID) -> None:
        from app.models.export_job import ExportJob
        from app.security.grant_context import peek_vault_bundle_for_family
        from app.security.worker_ticket import ensure_sealing_key, seal_vault_ticket

        row = (
            await session.execute(
                select(ExportJob.family_id, ExportJob.kind).where(ExportJob.id == job_id)
            )
        ).one_or_none()
        ticket: str | None = None
        fam_id = row[0] if row is not None else None
        export_kind = row[1] if row is not None else None
        if fam_id is not None:
            bundle = peek_vault_bundle_for_family(fam_id)
            if bundle is not None:
                try:
                    await ensure_sealing_key()
                    ticket = seal_vault_ticket(
                        bundle,
                        purpose="export",
                        resource_id=job_id,
                        allow_private=export_kind in ("archive", "import"),
                    )
                finally:
                    bundle.zeroize()
        _stage(session, CommittedFollowup("export", fam_id, job_id, worker_ticket=ticket), self)

    async def scan_file(
        self,
        session: AsyncSession,
        kind: str,
        file_id: uuid.UUID,
        *,
        scanner: MalwareScanner,
    ) -> None:
        from app.models.family import FamilyMember
        from app.security.grant_context import peek_vault_bundle_for_family
        from app.security.worker_ticket import (
            ensure_sealing_key,
            seal_file_dek_ticket,
            seal_vault_ticket,
            stash_scan_ticket_sync,
        )
        from app.services import file_scan

        ticket: str | None = None
        if kind == "document":
            pending_deks = session.info.get("pending_file_deks", {})
            stashed = pending_deks.pop(file_id, None)
            if stashed is not None:
                fam_id, fdek = stashed
                await ensure_sealing_key()
                ticket = seal_file_dek_ticket(
                    family_id=fam_id, file_id=file_id, kind=kind, file_dek=fdek
                )
                stash_scan_ticket_sync(kind, file_id, ticket)
        elif kind == "member_photo":
            fam_id = await session.scalar(
                select(FamilyMember.family_id).where(FamilyMember.id == file_id)
            )
            if fam_id is not None:
                bundle = peek_vault_bundle_for_family(fam_id)
                if bundle is not None:
                    try:
                        await ensure_sealing_key()
                        ticket = seal_vault_ticket(
                            bundle,
                            purpose="malware-scan-photo",
                            resource_id=file_id,
                            allow_private=False,
                        )
                        stash_scan_ticket_sync(kind, file_id, ticket)
                    finally:
                        bundle.zeroize()
        if file_scan.INLINE_SCAN or hasattr(self, "_pool"):
            _stage(
                session,
                CommittedFollowup("scan", None, file_id, scan_kind=kind, worker_ticket=ticket),
                self,
                scanner,
            )


class ArqDispatcher(InlineDispatcher):
    """Stage durable intent; enqueue after the producer commits."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def wake_erasure(self) -> None:
        try:
            await self._pool.enqueue_job("erasure_wake", _defer_by=_DEFER)
        except Exception:
            logger.warning("erasure wake enqueue failed; running inline")
            await super().wake_erasure()


class HeldKeysDispatcher(InlineDispatcher):
    """For an operator command, which holds the family's keys while it runs and then exits.

    The command commits, then calls ``scan_files``, which opens each file with those keys: a
    sealed ticket can be opened only by the worker, or would be lost with the process."""

    #: Seconds to wait before each round over the files the scanner did not answer for.
    ROUNDS = (0, 5, 15)
    #: A scanner that is down stops a round after this many files in a row without an answer.
    SILENT_AFTER = 5

    def __init__(self) -> None:
        #: The files that have no verdict yet.
        self.unscanned: dict[tuple[str, uuid.UUID], MalwareScanner] = {}

    async def scan_file(
        self, session: AsyncSession, kind: str, file_id: uuid.UUID, *, scanner: MalwareScanner
    ) -> None:
        session.info.get("pending_file_deks", {}).pop(file_id, None)
        self.unscanned[kind, file_id] = scanner

    async def scan_files(self, session_factory: Callable[[], AsyncSession]) -> None:
        """Scan the committed files. ``unscanned`` is right at any moment, also when stopped."""
        for wait in self.ROUNDS:
            if not self.unscanned:
                return
            await asyncio.sleep(wait)
            silent = 0
            for file, scanner in list(self.unscanned.items()):
                if await self._scan(session_factory, *file, scanner):
                    del self.unscanned[file]
                    silent = 0
                else:  # goes behind the files that were not tried yet
                    self.unscanned[file] = self.unscanned.pop(file)
                    silent += 1
                if silent == self.SILENT_AFTER:
                    break

    async def _scan(
        self,
        session_factory: Callable[[], AsyncSession],
        kind: str,
        file_id: uuid.UUID,
        scanner: MalwareScanner,
    ) -> bool:
        from app.models.document import ScanStatus
        from app.models.family import FamilyMember
        from app.services.file_scan import ScanKind, scan_stored_file

        try:
            async with session_factory() as session:
                outcome = await scan_stored_file(
                    session, cast(ScanKind, kind), file_id, scanner=scanner, dispatcher=self
                )
                if outcome == "gone":  # deleted, or only changed while it was scanned
                    status = (
                        select(Document.scan_status).where(Document.id == file_id)
                        if kind == "document"
                        else select(FamilyMember.photo_scan_status).where(
                            FamilyMember.id == file_id
                        )
                    )
                    return await session.scalar(status) is not ScanStatus.pending
        except Exception as exc:  # noqa: BLE001 - one file never stops the others
            logger.warning("scan of an imported file failed (%s)", type(exc).__name__)
            return False
        return outcome not in ("unreachable", "locked")


async def dispatch_document_parse(
    dispatcher: TaskDispatcher, session: AsyncSession, document: Document
) -> None:
    """Keep the inline extraction path explicit for the reviewed parser policy."""
    if type(dispatcher) is InlineDispatcher:
        await InlineDispatcher.parse_document(dispatcher, session, document)
    else:
        await dispatcher.parse_document(session, document)
