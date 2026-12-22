"""ARQ background worker.

Runs queued jobs (e.g. reindex a family after records change) and scheduled
cron jobs (e.g. nightly full reindex). Every job that touches medical content
goes through the crypto boundary and is therefore audited.

Run with:  arq app.worker.main.WorkerSettings
"""

from __future__ import annotations

import asyncio
import datetime
import functools
import itertools
import logging
import socket
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Literal, cast

from arq import cron
from arq.connections import RedisSettings
from arq.typing import WorkerCoroutine
from arq.worker import Retry
from arq.worker import func as arq_func
from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import SessionLocal, engine
from app.extensions import extension_worker_jobs, log_loaded_extensions
from app.job_serialization import deserialize_job, serialize_job
from app.models.document import Document
from app.models.family import FamilyMember
from app.models.instance_setting import InstanceSetting
from app.models.integration import Integration
from app.models.medical_code import CodeSourceStatus
from app.models.metric_snapshot import MetricSnapshot
from app.models.record import MedicalRecord
from app.models.schedule import CalendarEvent, Notification
from app.models.user import User
from app.observability.metrics import METRICS
from app.observability.private_logging import install_private_logging
from app.rag.indexer import families_with_index_work, reindex_family
from app.realtime import publish_change
from app.security import exec_guard
from app.security.kms import KMSBusy
from app.security.locks import FamilyKeyChangeRunning, acquire_family_crypto_lock
from app.security.principal import Principal
from app.services import audit_repair, oauth_health
from app.services.api_key import rollup_usage_for_day
from app.services.audit_retention import (
    AuditPruneError,
    AuditRetentionPolicyError,
    prune_audit_log,
)
from app.services.catalog_releases import check_catalog_releases, release_of
from app.services.code_import import import_code_dump, resolve_lines, set_code_status
from app.services.documents import parse_document
from app.services.email import MailIntent, send_email
from app.services.email_verification import trusted_email
from app.services.export_jobs import (
    EXPORT_BUILD_TRIES,
    ExportBuildBusy,
    end_stale_exports,
    mark_export_busy_failed,
    prune_expired_exports,
    run_export_job,
)
from app.services.food_import import (
    default_refs,
    import_food_dump,
    parse_off,
    parse_usda,
    resolve_records,
    set_source_status,
)
from app.services.import_errors import import_error_message
from app.services.integration_registry import INTEGRATIONS, is_switched_off, sync_interval
from app.services.integrations import (
    provider_enabled,
    sync_integration,
)
from app.services.key_change import TRIES as KEY_CHANGE_TRIES
from app.services.key_change import KeyChangeBusy, run_key_change_job, sweep_key_changes
from app.services.measurement import backfill_rollups, families_needing_rollups
from app.services.measurement_compaction import compact_family, families_with_compaction_work
from app.services.oauth_health import STATUS_DISCONTINUED, fitbit_connect_retired, sync_resources
from app.services.observability import capture_snapshot
from app.services.propagation import propagate_record
from app.services.report_schedule import send_due_report_schedules
from app.services.retention import run_retention_sweep
from app.services.schedule import (
    expire_stale_reminder_notifications,
    families_with_newly_due_reminders,
    generate_teen_handover_nudges,
    iter_reminder_family_batches,
    process_reminder_batch,
)
from app.services.secops import flusher, kms_alarm
from app.services.secops.jobs import secops_feeds, secops_notify, secops_prune, secops_tick
from app.services.supplement_import import (
    import_dsld_dump,
    resolve_dsld_records,
    set_supplement_source_status,
)
from app.tasks import (
    DOCUMENT_PARSER_PRINCIPAL,
    PROPAGATION_PRINCIPAL,
    REMINDER_PRINCIPAL,
    SUPPLY_PRINCIPAL,
)
from parser_runner.contract import ParserFailure

# Before any job or dependency start-up; on_startup repeats it after ARQ's dictConfig.
install_private_logging()


#: Background jobs that could not run because the family's keys were not available to the
#: worker (a locked ``tno_v3`` family, or a ticket that could not be opened), by job kind.
#: Process-lifetime counters; each event is also logged.
LOCKED_JOB_COUNTS: dict[str, int] = {}


def locked_reason(exc: BaseException) -> str:
    """The typed code of a 428 (``vault_locked`` …), else a fixed word — never message text."""
    detail = getattr(exc, "detail", None)
    if isinstance(detail, dict) and isinstance(detail.get("code"), str):
        return str(detail["code"])
    return "vault_locked" if hasattr(exc, "status_code") else "ticket_unusable"


def note_locked_job(kind: str, family_id: uuid.UUID | None, reason: str) -> None:
    """Record a job skipped for want of keys: counted, and logged with ids only (no PHI)."""
    LOCKED_JOB_COUNTS[kind] = LOCKED_JOB_COUNTS.get(kind, 0) + 1
    logging.getLogger("mm.worker").warning(
        "job skipped: family keys unavailable kind=%s family=%s reason=%s", kind, family_id, reason
    )


async def reindex_family_job(ctx: dict[str, Any], family_id: str, full: bool = False) -> int:
    from fastapi import HTTPException

    from app.security.worker_ticket import (
        WorkerTicketError,
        pop_reindex_ticket,
        worker_vault_ticket,
    )

    fid = uuid.UUID(family_id)
    redis = ctx.get("redis")
    try:
        ticket = await pop_reindex_ticket(redis, fid)
        async with SessionLocal() as session:
            async with worker_vault_ticket(ticket, purpose="reindex", family_id=fid, redis=redis):
                count = await reindex_family(session, fid, full=full)
                await session.commit()
                return count
    except WorkerTicketError:
        note_locked_job("reindex", fid, "ticket_unusable")
        return 0
    except HTTPException as exc:
        if exc.status_code == 428:
            note_locked_job("reindex", fid, locked_reason(exc))
            return 0
        raise
    except KMSBusy as busy:
        # The phase rolled back; retry the same job after the server's wait within
        # arq's existing try bound, then the nightly reindex is the backstop.
        job_try = int(ctx.get("job_try", 1))
        if job_try >= _REINDEX_MAX_TRIES:
            raise
        raise Retry(defer=max(busy.retry_after_seconds, 30 * job_try)) from None


_REINDEX_MAX_TRIES = 5  # arq's default max_tries for this job


# Connection-ish failures worth an automatic retry (DB/Redis blips); anything else is a
# real bug and should fail loudly. asyncpg errors surface as SQLAlchemy Operational/
# InterfaceError; ConnectionError is an OSError subclass.
_TRANSIENT_ERRORS = (OSError, TimeoutError, InterfaceError, OperationalError)
_PROPAGATE_MAX_TRIES = 5


async def refresh_record_shares_job(ctx: dict[str, Any], record_id: str, actor_id: str) -> int:
    """Re-encrypt an edited record's existing active shares (enqueued after the edit
    commits). Re-reads source, authority and shares; publishes ``shares`` only after commit."""
    from fastapi import HTTPException

    from app.security.worker_ticket import (
        WorkerTicketError,
        clear_job_ticket,
        fetch_job_ticket,
        worker_vault_ticket,
    )
    from app.tasks import run_record_share_refresh

    redis = ctx.get("redis")
    rec_uuid = uuid.UUID(record_id)
    ticket = await fetch_job_ticket(redis, "share_refresh", rec_uuid)
    fam_id: uuid.UUID | None = None
    try:
        async with SessionLocal() as session:
            fam_id = await session.scalar(
                select(MedicalRecord.family_id).where(MedicalRecord.id == rec_uuid)
            )
            async with worker_vault_ticket(
                ticket,
                purpose="share_refresh",
                family_id=fam_id or uuid.UUID(int=0),
                resource_id=rec_uuid,
                redis=redis,
            ):
                families = await run_record_share_refresh(session, rec_uuid, uuid.UUID(actor_id))
                await session.commit()
    except (WorkerTicketError, HTTPException) as exc:
        # A locked family (or an unusable ticket) is an outcome, not a crash: the shares keep
        # their previous content until the next edit from an unlocked session.
        if isinstance(exc, HTTPException) and exc.status_code != 428:
            raise
        note_locked_job("share_refresh", fam_id, locked_reason(exc))
        await clear_job_ticket(redis, "share_refresh", rec_uuid)
        return 0
    await clear_job_ticket(redis, "share_refresh", rec_uuid)
    for family_id in sorted(families, key=str):
        await publish_change(redis, family_id, "shares")
    return len(families)


async def propagate_record_job(
    ctx: dict[str, Any], family_id: str, record_id: str, shared_by_user_id: str
) -> int:
    """Auto-share a freshly logged hereditary record with connected relatives.

    Enqueued by the API after the record is committed. Loads the record fresh and
    runs the same propagation engine the inline path uses. Idempotent — re-running
    won't double-share (the engine skips records already shared with a unit), which
    is what makes the transient-error retry below safe."""
    from fastapi import HTTPException

    from app.security.worker_ticket import (
        WorkerTicketError,
        clear_job_ticket,
        fetch_job_ticket,
        worker_vault_ticket,
    )

    redis = ctx.get("redis")
    rec_uuid = uuid.UUID(record_id)
    ticket = await fetch_job_ticket(redis, "propagation", rec_uuid)
    try:
        async with SessionLocal() as session:
            record = await session.get(MedicalRecord, rec_uuid)
            if record is None:
                # The enqueue is deferred a few seconds so the creating transaction commits
                # first, but a slow commit (lock contention) can leave the row invisible when
                # we run. Retry a few times before giving up, so the auto-share + first-degree
                # nudge aren't silently dropped; a row that's genuinely gone (created then
                # quickly deleted) simply stops after MAX_TRIES.
                job_try = int(ctx.get("job_try") or 1)
                if job_try < _PROPAGATE_MAX_TRIES:
                    raise Retry(defer=job_try * 5)
                return 0
            async with worker_vault_ticket(
                ticket,
                purpose="propagation",
                family_id=record.family_id,
                resource_id=record.id,
                redis=redis,
            ):
                created = await propagate_record(
                    session,
                    record,
                    PROPAGATION_PRINCIPAL,
                    shared_by_user_id=uuid.UUID(shared_by_user_id),
                )
            # Families holding a first-degree nudge for this record (new or from an earlier
            # try — re-publishing is harmless), read before commit so the targets come from
            # DB rows, never from the job's arguments.
            alerted = set(
                (
                    await session.execute(
                        select(Notification.family_id).where(
                            Notification.source_record_id == record.id,
                            Notification.kind == "family_history",
                        )
                    )
                ).scalars()
            )
            await session.commit()
        await clear_job_ticket(redis, "propagation", rec_uuid)
        # Publish only after commit, or an open Family history / bell could refetch the old state.
        redis = ctx.get("redis")
        if created:
            await publish_change(redis, record.family_id, "shares")
            for shared in created:
                await publish_change(redis, shared.recipient_family_id, "shares")
        for fid in alerted:
            await publish_change(redis, fid, "notifications")
        return len(created)
    except (WorkerTicketError, HTTPException) as exc:
        # A locked family (or an unusable ticket): nothing was shared. Recorded, not retried —
        # the same ticket cannot open on a later try.
        if isinstance(exc, HTTPException) and exc.status_code != 428:
            raise
        note_locked_job("propagation", uuid.UUID(family_id), locked_reason(exc))
        await clear_job_ticket(redis, "propagation", rec_uuid)
        return 0
    except KMSBusy as busy:
        # The session context rolled the fan-out back; retry the SAME job within the
        # same five tries, never sooner than the key service asked.
        job_try = int(ctx.get("job_try") or 1)
        if job_try >= _PROPAGATE_MAX_TRIES:
            raise
        raise Retry(defer=max(busy.retry_after_seconds, job_try * 30)) from None
    except _TRANSIENT_ERRORS as exc:
        # A DB blip must not silently drop the fan-out (results expire after an hour).
        job_try = int(ctx.get("job_try") or 1)
        if job_try >= _PROPAGATE_MAX_TRIES:
            raise
        raise Retry(defer=job_try * 30) from exc


async def nightly_reindex(ctx: dict[str, Any]) -> int:
    """Cron job: reindex every family with indexable content. Scoped + audited per-family,
    and isolated per-family so one family's failure (a decrypt blip, the AI sidecar down)
    can't abort the sweep for everyone after it — the shape the other heavy crons use."""
    total = 0
    async with SessionLocal() as session:
        family_ids = await families_with_index_work(session)
    for fid in family_ids:
        try:
            async with SessionLocal() as session:
                total += await reindex_family(session, fid)
                await session.commit()
        except KMSBusy:  # closed code only; tomorrow's sweep (or a job) retries it
            logging.getLogger("mm.worker").warning(
                "nightly reindex deferred for family %s: kms_busy", fid
            )
        except Exception as exc:  # noqa: BLE001 — isolate one family from the rest of the sweep
            if getattr(exc, "status_code", None) == 428:
                note_locked_job("nightly_reindex", fid, locked_reason(exc))
                continue
            logging.getLogger("mm.worker").warning(
                "nightly reindex failed for family %s", fid, exc_info=True
            )
    return total


async def prune_audit_log_job(ctx: dict[str, Any]) -> int:
    """Cron: floor-clamped bounded pruning with fixed worker attribution."""
    try:
        async with SessionLocal() as session:
            return await prune_audit_log(session, principal=Principal.worker("audit-retention"))
    except (AuditPruneError, AuditRetentionPolicyError):
        raise
    except Exception:
        # Session creation/close can also fail outside the service transaction.
        raise AuditPruneError("audit_prune_retryable") from None


async def repair_audit_log_job(ctx: dict[str, Any]) -> int:
    """At most 5,000 rows; a later cron rediscovers restored or unfinished history."""
    total = 0
    try:
        for _ in range(10):
            async with SessionLocal() as session:
                result = await audit_repair.repair_audit_batch(session, batch_size=500)
            total += result.processed
            if result.busy or result.complete:
                break
    except Exception:
        logging.getLogger("mm.worker").warning("audit_repair_failed processed=%s", total)
    return total


async def enqueue_audit_repair(ctx: dict[str, Any]) -> None:
    redis = ctx.get("redis")
    if redis is not None:
        await redis.enqueue_job(
            "repair_audit_log_job", _job_id=f"repair:{audit_repair.AUDIT_REPAIR_KEY}"
        )


async def retention_sweep(ctx: dict[str, Any]) -> dict[str, int]:
    """Cron: enforce retention for personal data outside family erasure."""
    from app.services.extension_guard import startup_guard as extension_startup_guard

    # An extension's tables have retention rules only while it is loaded.
    await extension_startup_guard(production=get_settings().is_production)
    return await run_retention_sweep()


async def api_usage_rollup_job(ctx: dict[str, Any]) -> int:
    """Cron (daily): flush YESTERDAY's live Redis per-token usage counters into the
    durable ``api_usage_daily`` table — the Developer-page
    charts and the operator's instance-wide API panel read this table, not Redis
    directly. No-op without Redis. Runs for yesterday (not today) so the day's
    counters are complete before they're rolled up."""
    redis = ctx.get("redis")
    yesterday = datetime.datetime.now(tz=datetime.UTC).date() - datetime.timedelta(days=1)
    async with SessionLocal() as session:
        written = await rollup_usage_for_day(session, redis, yesterday)
        await session.commit()
    return written


async def parse_document_job(ctx: dict[str, Any], document_id: str) -> str:
    """Parse a stored document into structured metrics (placeholder for now)."""
    from app.services.ai_queue import MAX_ATTEMPTS

    async with SessionLocal() as session:
        document = await session.get(Document, uuid.UUID(document_id))
        family_id = document.family_id if document else None
        job_try = int(ctx.get("job_try") or 1)
        try:
            status = await parse_document(
                session,
                uuid.UUID(document_id),
                DOCUMENT_PARSER_PRINCIPAL,
                retry_transient=job_try < MAX_ATTEMPTS,
            )
        except ParserFailure:
            raise Retry(defer=30 * job_try) from None
        await session.commit()
    # Announce the parse-status change so open clients update live.
    if family_id is not None:
        await publish_change(ctx.get("redis"), family_id, "documents")
        # Reindex so the freshly-parsed document's text is searchable / retrievable now,
        # rather than waiting for the nightly reindex. Best-effort; deferred via the queue.
        redis = ctx.get("redis")
        if status.value == "parsed" and redis is not None:
            try:
                # Fixed _job_id + a small defer: concurrent parses of the same family
                # coalesce into one reindex (reindex_family_job is keep_result=0, so a
                # finished run never blocks the next enqueue).
                await redis.enqueue_job(
                    "reindex_family_job",
                    str(family_id),
                    _job_id=f"reindex:{family_id}",
                    _defer_by=datetime.timedelta(seconds=10),
                )
            except Exception:  # noqa: BLE001 — nightly reindex is the backstop
                logging.getLogger("mm.worker").debug("reindex enqueue failed", exc_info=True)
    return status.value


#: Per-wake drain cap — a backstop against a runaway queue monopolising one job slot;
#: a capped wake re-enqueues itself, so nothing is left behind.
_AI_DRAIN_LIMIT = 200


async def ai_queue_wake(ctx: dict[str, Any]) -> int:
    """Drain the durable AI-job queue (``app/services/ai_queue.py``): claim + run queued
    jobs in (priority, age) order until empty. Enqueued (unkeyed) once per inserted job,
    so several wakes drain concurrently via SKIP LOCKED — an extra wake that finds the
    queue already empty costs one SELECT. Returns jobs processed."""
    from app.db import SessionLocal  # late-bind (pg-lane test harness rebinds this)
    from app.services.ai_queue import process_next_ai_job

    redis = ctx.get("redis")
    processed = 0
    while processed < _AI_DRAIN_LIMIT:
        if not await process_next_ai_job(SessionLocal, redis=redis):
            break
        processed += 1
    if processed >= _AI_DRAIN_LIMIT and redis is not None:
        try:
            await redis.enqueue_job("ai_queue_wake")
        except Exception:  # noqa: BLE001 — the 5-min sweep is the backstop
            logging.getLogger("mm.worker").debug("ai wake re-enqueue failed", exc_info=True)
    return processed


async def scan_file_job(ctx: dict[str, Any], kind: str, file_id: str) -> str:
    """Malware-scan one stored file (``app/services/file_scan.py``). Enqueued with a FIXED
    ``_job_id`` ("scan:<kind>:<id>") so a retried upload or the sweep never queues a second
    scan. clamd unreachable → the row stays pending and the job retries with backoff; once
    the tries run out, ``scan_sweep`` re-enqueues it (the pending row is the durable queue)."""
    from app.db import SessionLocal  # late-bind (the test harness rebinds this)
    from app.services import file_scan
    from app.services.malware import get_scanner
    from app.tasks import ArqDispatcher

    if kind not in ("document", "member_photo"):
        raise ValueError("unknown scan kind")
    redis = ctx.get("redis")
    backoff = min(30 * ctx["job_try"], 300)
    try:
        async with SessionLocal() as session:
            out = await file_scan.scan_stored_file(
                session,
                cast("file_scan.ScanKind", kind),
                uuid.UUID(file_id),
                scanner=get_scanner(),
                dispatcher=ArqDispatcher(redis),
                redis=redis,
            )
    except KMSBusy as busy:
        # The read rolled back (the session closed) and the row stays pending — never
        # a verdict. Retry the same job after the server's wait; the sweep is the backstop.
        raise Retry(defer=max(busy.retry_after_seconds, backoff)) from None
    if out == "unreachable":
        raise Retry(defer=backoff)
    if out == "locked":
        # Not retried: the same ticket cannot open on a later try. The row stays pending;
        # a signed-in read re-arms a scan ticket and ``scan_sweep`` re-enqueues it.
        LOCKED_JOB_COUNTS["scan"] = LOCKED_JOB_COUNTS.get("scan", 0) + 1
    return out


async def scan_sweep(ctx: dict[str, Any]) -> int:
    """Cron (every 2 min, odd minutes): re-enqueue scans for rows pending past
    ``DM_SCAN_SWEEP_STALE_SECONDS`` — a lost ARQ job, or one that ran out of tries."""
    from app.db import SessionLocal  # late-bind (the test harness rebinds this)
    from app.services import file_scan

    settings = get_settings()
    async with SessionLocal() as session:
        return await file_scan.enqueue_due_scans(
            session,
            ctx["redis"],
            older_than=datetime.timedelta(seconds=settings.scan_sweep_stale_seconds),
        )


async def ai_queue_sweep(ctx: dict[str, Any]) -> int:
    """Cron (every 5 min): the AI-queue durability backstop — requeue jobs orphaned by a
    worker crash, then drain anything a lost wake-up (Redis flush/restart between the
    upload commit and the deferred wake) left queued. No-op when the queue is empty."""
    from app.db import SessionLocal  # late-bind (pg-lane test harness rebinds this)
    from app.services.ai_queue import requeue_stale_ai_jobs, scrub_stale_tickets
    from app.services.inbound_mail.retention import clear_stale_staging

    async with SessionLocal() as session:
        requeued = await requeue_stale_ai_jobs(session)
        await session.commit()
    # Sealed key material and staged mail that can no longer be used must not linger: the
    # terminal writes clear them; this is the backstop for rows that ended another way.
    async with SessionLocal() as session:
        scrubbed = await scrub_stale_tickets(session)
        cleared = await clear_stale_staging(session)
        await session.commit()
    if scrubbed or cleared:
        logging.getLogger("mm.worker").info(
            "ai queue sweep: scrubbed %d stale worker tickets, cleared %d stale mail envelopes",
            scrubbed,
            cleared,
        )
    await ai_queue_wake(ctx)
    return requeued


def _now() -> datetime.datetime:
    """The reminder tick's clock: one seam so a test can run the real cron at an injected
    instant (as ``app.api.schedule._now`` does for the bell)."""
    return datetime.datetime.now(tz=datetime.UTC)


async def _reminder_family_tick(
    ctx: dict[str, Any],
    fid: uuid.UUID,
    today: datetime.date,
    now: datetime.datetime,
    retry: bool,
) -> int | None:
    """One roll batch then one generation batch (+ stale expiry) for one family, each its own
    transaction under the family crypto lock (taken BEFORE event-row locks, serialising with
    calendar PATCH). Returns the notifications created, or None to retry the family after the
    rest of the batch (an uncontended first pass, then one bounded 3 s wait)."""
    created_total = 0
    for phase in ("roll", "generate"):
        async with SessionLocal() as session:
            try:
                if not await acquire_family_crypto_lock(session, fid):
                    if not retry and phase == "roll":
                        return None
                    await session.execute(text("SET LOCAL lock_timeout = '3s'"))
                    await acquire_family_crypto_lock(session, fid, blocking=True)
            except DBAPIError as exc:
                await session.rollback()
                if getattr(exc.orig, "sqlstate", None) != "55P03":
                    raise
                METRICS.incr("reminder_lock_timeouts")
                logging.getLogger("mm.worker").warning(
                    "Reminder tick family lock timed out; retrying next tick family=%s", fid
                )
                return created_total
            result = await process_reminder_batch(
                session, fid, today, REMINDER_PRINCIPAL, now=now, phase=phase
            )
            if phase == "generate":
                # Structural expiry: bounded-batch delete of reminder rows the read path
                # already filters out (past-due self-log days, long-acknowledged reminders).
                await expire_stale_reminder_notifications(session, fid, today, now=now)
            await session.commit()
        # Publish only after the commit that made the change durable.
        if result.advanced:
            await publish_change(ctx.get("redis"), fid, "events")
        if result.generated_ids:
            created_total += len(result.generated_ids)
            await publish_change(ctx.get("redis"), fid, "notifications")
    return created_total


async def tick_reminders(ctx: dict[str, Any]) -> int:
    """Cron (every few minutes): roll overdue self-logging reminders forward, generate
    reminder notifications for events entering their window, and expire stale (already
    invisible) reminder notifications, pushing changes to open clients. This is the SOLE
    owner of that write-locking work — `GET /notifications` is a pure read — so a
    high-frequency request can never take these locks. Idempotent per occurrence; SKIP
    LOCKED keeps event-row contention non-blocking. Busy families queue for a bounded
    advisory-lock wait after uncontended families are processed. Data-driven: one
    instance-wide pre-filter finds the families that actually have work, so idle families
    cost the tick nothing. Timed reminders (a schedule with a timezone) live by their zone's
    clock: the tick runs at one ``now``, and afterwards tells open clients about every
    reminder that fell due since the previous tick, so a hidden 08:00 dose appears at 08:00."""
    now = _now()
    today = now.date()
    total = 0
    # Families come in keyset batches (never one whole set), and each family gets
    # ONE roll batch and ONE generation batch per tick — at most 500 metadata rows each, in
    # its own committed transaction with its scan cursor — then yields to the next family.
    async with SessionLocal() as discovery:
        async for batch in iter_reminder_family_batches(discovery, today=today, now=now):
            # End the read-only discovery transaction (returning its connection to the pool)
            # before working the batch: it must not sit idle-in-transaction for the tick.
            await discovery.rollback()
            pending = list(batch)
            deferred: set[uuid.UUID] = set()
            # Appended families get one queued attempt after the batch has progressed.
            for fid in pending:
                try:
                    outcome = await _reminder_family_tick(ctx, fid, today, now, fid in deferred)
                except (KMSBusy, FamilyKeyChangeRunning) as exc:
                    # This family's phase rolled back (its session closed); the next
                    # tick retries it from its committed cursor. Keep serving the others.
                    logging.getLogger("mm.worker").warning(
                        "Reminder tick deferred family=%s: %s",
                        fid,
                        "kms_busy" if isinstance(exc, KMSBusy) else "key_change",
                    )
                    continue
                if outcome is None:
                    deferred.add(fid)
                    pending.append(fid)
                    continue
                total += outcome
    # The cron fires every 5 minutes; a 6-minute look-back overlaps consecutive ticks, which
    # absorbs a slightly late tick (a repeated publish only makes a client refetch). A tick
    # later than that skips the publish; the client's next poll still shows the reminder.
    async with SessionLocal() as session:
        due = await families_with_newly_due_reminders(
            session, since=now - datetime.timedelta(minutes=6), now=now
        )
    for fid in due:
        await publish_change(ctx.get("redis"), fid, "notifications")
    return total


async def send_report_schedules(ctx: dict[str, Any]) -> int:
    """Cron (daily): email due scheduled physician reports. Each due schedule mints a
    fresh password-protected report LINK and emails it (the report itself never rides
    the email) — app/services/report_schedule.py."""
    async with SessionLocal() as session:
        sent = await send_due_report_schedules(session)
        await session.commit()
    return sent


async def outward_sweep(ctx: dict[str, Any]) -> dict[str, int]:
    """Cron (every 15 minutes): expire leases and device-sealed copies, retire copies whose
    link was revoked, and delete tombstoned bytes from storage (ADR-0061). Retried on the
    next pass when a storage delete fails."""
    from app.db import SessionLocal  # late-bind (the test harness rebinds this)
    from app.services.outward import sweep_outward

    async with SessionLocal() as session:
        return await sweep_outward(session)


async def daily_teen_handover(ctx: dict[str, Any]) -> int:
    """Cron (daily): the one-time "give this teen their own login" nudges. Moved out of
    the 5-minute reminder tick — it scans managed members, which only needs a daily pass.
    Pre-filtered to families that have any managed, living member."""
    today = datetime.datetime.now(tz=datetime.UTC).date()
    total = 0
    async with SessionLocal() as session:
        family_ids = list(
            (
                await session.execute(
                    select(FamilyMember.family_id)
                    .where(FamilyMember.user_id.is_(None), FamilyMember.is_deceased.is_(False))
                    .distinct()
                )
            ).scalars()
        )
    for fid in family_ids:
        async with SessionLocal() as session:
            created = await generate_teen_handover_nudges(session, fid, today, REMINDER_PRINCIPAL)
            await session.commit()
        if created:
            total += len(created)
            await publish_change(ctx.get("redis"), fid, "notifications")
    return total


async def adherence_drop_scan(ctx: dict[str, Any]) -> int:
    """Cron (daily): a gentle caregiver nudge when someone's recent adherence to a scheduled
    supplement/medication has fallen off. Pre-filtered to families with any active supplement;
    deduped so it nudges monthly at most (see ``caregiver.find_adherence_drops``)."""
    from app.db import SessionLocal  # late-bind (pg-lane test harness rebinds this)
    from app.models.supplement import Supplement
    from app.services.caregiver import find_adherence_drops

    today = datetime.datetime.now(tz=datetime.UTC).date()
    total = 0
    async with SessionLocal() as session:
        family_ids = list(
            (
                await session.execute(
                    select(Supplement.family_id).where(Supplement.active.is_(True)).distinct()
                )
            ).scalars()
        )
    for fid in family_ids:
        try:
            async with SessionLocal() as session:
                created = await find_adherence_drops(session, fid, today, REMINDER_PRINCIPAL)
                await session.commit()
        except Exception:  # noqa: BLE001 — one family's failure must not abort the sweep
            logging.getLogger("mm.worker").exception("adherence_drop_scan failed family=%s", fid)
            continue
        if created:
            total += len(created)
            await publish_change(ctx.get("redis"), fid, "notifications")
    return total


async def supply_alert_scan(ctx: dict[str, Any]) -> int:
    """Cron (daily, 05:40): refill alerts — ``supply_low`` / ``supply_out`` for tracked regimen
    items running low or out (``supply.find_supply_alerts``). Pre-filtered to families with an
    active tracked item; each family runs in its own session, and a family whose scan fails
    (KMS busy, anything else) is skipped until tomorrow without stopping the others. Logs carry
    the family id and the exception's type only, never its text."""
    from app.db import SessionLocal  # late-bind (pg-lane test harness rebinds this)
    from app.models.supplement import Supplement
    from app.services import supply

    now = _now()
    total = 0
    async with SessionLocal() as session:
        family_ids = list(
            (
                await session.execute(
                    select(Supplement.family_id)
                    .where(Supplement.active.is_(True), Supplement.tracks_supply.is_(True))
                    .distinct()
                )
            ).scalars()
        )
    for fid in family_ids:
        try:
            async with SessionLocal() as session:
                created = await supply.find_supply_alerts(session, fid, now, SUPPLY_PRINCIPAL)
                await session.commit()
        except KMSBusy:  # closed code only; tomorrow's scan retries the family
            logging.getLogger("mm.worker").warning(
                "supply_alert_scan deferred family=%s: kms_busy", fid
            )
            continue
        except Exception as exc:  # noqa: BLE001 — one family's failure must not abort the sweep
            logging.getLogger("mm.worker").warning(
                "supply_alert_scan failed family=%s: %s", fid, type(exc).__name__
            )
            continue
        if created:
            total += len(created)
            await publish_change(ctx.get("redis"), fid, "notifications")
    return total


async def _digest_owner(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    caregiver: bool,
    user_id: uuid.UUID | None = None,
) -> User | None:
    """Capture once, then recheck that exact opted-in owner before each effect."""
    from app.models.family import Family, Membership, Role
    from app.security.locks import acquire_family_crypto_lock
    from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    opt_in = Family.caregiver_digest_enabled if caregiver else Family.digest_email_enabled
    owner = await session.scalar(
        select(User)
        .join(Membership, Membership.user_id == User.id)
        .join(Family, Family.id == Membership.family_id)
        .where(
            Membership.family_id == family_id,
            Membership.role == Role.owner,
            Membership.pending_role.is_(None),
            User.is_active.is_(True),
            opt_in.is_(True),
            *([User.id == user_id] if user_id is not None else []),
        )
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if (
        owner is None
        or not (
            await evaluate_target_policy(
                session,
                PolicyActor(owner.id),
                family_id,
                "caregiver" if caregiver else None,
                PolicyAction("execute"),
            )
        ).allowed
    ):
        return None
    return owner


def _digest_dispatch_callbacks(
    *,
    kind: Literal["weekly", "caregiver"],
    intent: MailIntent,
    today: datetime.date,
) -> tuple[Callable[[], AbstractAsyncContextManager[bool]], Callable[[], str]]:
    """Admission precedes this fresh transaction; its locks survive the actual send."""
    from sqlalchemy.orm import defer

    from app.models.family import Family
    from app.models.supplement import Supplement, SupplementIntake
    from app.services.caregiver import (
        WIDEST_ADHERENCE_WINDOW,
        adherence_intakes,
        adherence_schedules,
        attention_events,
        attention_supplements,
        members_needing_attention,
    )
    from app.services.digest import (
        digest_counts,
        digest_email_text,
        overdue_events,
        upcoming_events,
    )
    from app.services.email import web_base_url
    from app.services.private_egress import (
        SourceRef,
        lock_source_egress_families,
        notification_dependencies_many,
        processing_sources_eligible,
        source_predicate,
    )

    current_body: str | None = None

    async def discover(session: AsyncSession, family_id: uuid.UUID) -> tuple[SourceRef, ...]:
        models = (CalendarEvent, Notification) if kind == "weekly" else (CalendarEvent, Supplement)
        refs: list[SourceRef] = []
        for model in models:
            query = select(model.id, model.member_id)
            if kind == "weekly":
                query = query.where(
                    source_predicate(model.__tablename__, family_id=family_id),
                    Notification.read_at.is_(None)
                    if model is Notification
                    else or_(overdue_events(today), upcoming_events(today)),
                )
            else:
                query = query.where(
                    attention_events(family_id, today)
                    if model is CalendarEvent
                    else attention_supplements(family_id)
                )
            rows = await session.execute(query)
            refs.extend(SourceRef(model.__tablename__, row.id, row.member_id) for row in rows)
        return tuple(sorted(refs, key=lambda ref: (ref.kind, ref.source_id.hex)))

    @asynccontextmanager
    async def guard() -> AsyncIterator[bool]:
        nonlocal current_body
        from app.db import SessionLocal

        current_body = None
        family_id = cast(uuid.UUID | None, intent.family_id)
        user_id = cast(uuid.UUID | None, intent.user_id)
        if family_id is None or user_id is None:
            yield False
            return
        async with SessionLocal() as session:
            # A source can change while the full family set is being frozen. Rediscover,
            # never extend a lock set after taking source rows or reuse a stale cohort.
            for _ in range(3):
                initial = await discover(session, family_id)
                frozen = await lock_source_egress_families(
                    session, family_id=family_id, sources=initial
                )
                refs = await discover(session, family_id)
                dependencies = await notification_dependencies_many(session, family_id, refs)
                external = {owner for parents in dependencies.values() for owner, _ in parents}
                if not external <= set(frozen):
                    await session.rollback()
                    continue
                owner = await _digest_owner(
                    session, family_id, caregiver=kind == "caregiver", user_id=user_id
                )
                if owner is None or trusted_email(owner) != intent.to:
                    yield False
                    return
                if not await processing_sources_eligible(
                    session,
                    family_id=family_id,
                    sources=refs,
                    member_ids=frozenset(
                        ref.member_id for ref in refs if ref.member_id is not None
                    ),
                ):
                    await session.rollback()
                    continue
                if await discover(session, family_id) != refs:
                    await session.rollback()
                    continue
                if kind == "caregiver":
                    supplement_ids = [ref.source_id for ref in refs if ref.kind == "supplements"]
                    supps = list(
                        await session.scalars(
                            select(Supplement)
                            .options(defer(Supplement.payload_ciphertext))
                            .where(
                                Supplement.family_id == family_id, Supplement.id.in_(supplement_ids)
                            )
                        )
                    )
                    # Freeze the clock too: locking and counting must use the same local days,
                    # including a dispatch that crosses midnight in a regimen's timezone.
                    count_at = datetime.datetime.now(datetime.UTC)
                    _, day_of = adherence_schedules(supps, today, count_at)
                    await session.execute(
                        select(SupplementIntake.id)
                        .where(
                            SupplementIntake.family_id == family_id,
                            adherence_intakes(day_of, WIDEST_ADHERENCE_WINDOW),
                        )
                        .order_by(SupplementIntake.id)
                        .with_for_update(read=True)
                    )
                family_name = await session.scalar(
                    select(Family.name).where(Family.id == family_id)
                )
                if kind == "weekly":
                    counts = await digest_counts(session, family_id, today)
                    if counts.total:
                        current_body = digest_email_text(
                            counts, family_name or "", f"{web_base_url()}/digest"
                        )
                else:
                    n = await members_needing_attention(session, family_id, today, now=count_at)
                    if n:
                        people = "person needs" if n == 1 else "people need"
                        current_body = (
                            f"{n} {people} a check-in in {family_name} this week.\n\n"
                            f"Open your caregiver overview:\n{web_base_url()}/caregiver\n\n"
                            "(You can turn these emails off in Settings.)"
                        )
                yield current_body is not None
                return
            yield False

    def current_text() -> str:
        if current_body is None:
            raise RuntimeError("digest body requested without current authority")
        return current_body

    return guard, current_text


async def weekly_digest(ctx: dict[str, Any]) -> int:
    """Cron (weekly, Sundays): the OUTBOUND half of `/digest`.

    The in-app digest can only be read by someone who already opened the app, so it can't
    bring anyone back — this is the nudge that can. Counts only, no PHI (see
    `app/services/digest.py` for why the rich signal sweep stays client-side). Registered
    daily but no-ops on non-Sundays so the schedule reads unambiguously, exactly like
    `caregiver_digest`. Sunday evening rather than Monday morning so it doesn't land in the
    same inbox minute as the caregiver digest.
    """
    from app.db import SessionLocal  # late-bind (pg-lane test harness rebinds this)
    from app.models.family import Family
    from app.services.digest import digest_counts

    today = datetime.datetime.now(tz=datetime.UTC).date()
    if today.weekday() != 6:  # Sunday only
        return 0
    async with SessionLocal() as session:
        fam_rows = list(
            (
                await session.execute(
                    select(Family.id, Family.name).where(
                        Family.digest_email_enabled.is_(True),
                        Family.erasure_requested_at.is_(None),
                    )
                )
            ).all()
        )
    total = 0
    for fid, _fname in fam_rows:
        try:
            async with SessionLocal() as session:
                owner = await _digest_owner(session, fid, caregiver=False)
                if owner is None or not trusted_email(owner):
                    continue
                owner_id = owner.id
                counts = await digest_counts(session, fid, today)
                owner_email = trusted_email(owner)
        except Exception:  # noqa: BLE001 — one family's failure must not abort the sweep
            logging.getLogger("mm.worker").exception("weekly_digest scan failed family=%s", fid)
            continue
        # Nothing waiting → no email. A weekly "you have 0 things" is how people unsubscribe.
        if counts.total == 0 or owner is None or not owner_email:
            continue
        try:
            intent = MailIntent("ordinary", owner_email, f"digest:{fid}:{today}", owner_id, fid)
            guard, current_text = _digest_dispatch_callbacks(
                kind="weekly", intent=intent, today=today
            )
            outcome = await send_email(
                intent,
                subject="What changed this week",
                text="",
                egress_guard=guard,
                text_factory=current_text,
            )
            total += int(outcome == "sent")
        except Exception:  # noqa: BLE001 — best-effort email; keep sweeping
            logging.getLogger("mm.worker").exception("weekly_digest email failed family=%s", fid)
    return total


async def caregiver_digest(ctx: dict[str, Any]) -> int:
    """Cron (weekly, Mondays): a no-PHI nudge to each opted-in unit's owner if anyone needs a
    check-in (counts only + a link to the caregiver overview). Registered daily but no-ops on
    non-Mondays so the schedule is unambiguous."""
    from app.db import SessionLocal  # late-bind (pg-lane test harness rebinds this)
    from app.models.family import Family
    from app.services.caregiver import members_needing_attention

    today = datetime.datetime.now(tz=datetime.UTC).date()
    if today.weekday() != 0:  # Monday only
        return 0
    async with SessionLocal() as session:
        fam_rows = list(
            (
                await session.execute(
                    select(Family.id, Family.name).where(
                        Family.caregiver_digest_enabled.is_(True),
                        Family.erasure_requested_at.is_(None),
                    )
                )
            ).all()
        )
    total = 0
    for fid, _fname in fam_rows:
        try:
            async with SessionLocal() as session:
                owner = await _digest_owner(session, fid, caregiver=True)
                if owner is None or not trusted_email(owner):
                    continue
                owner_id = owner.id
                n = await members_needing_attention(session, fid, today)
                owner_email = trusted_email(owner)
        except Exception:  # noqa: BLE001 — one family's failure must not abort the sweep
            logging.getLogger("mm.worker").exception("caregiver_digest scan failed family=%s", fid)
            continue
        if n == 0 or owner is None or not owner_email:
            continue
        try:
            intent = MailIntent("ordinary", owner_email, f"digest:{fid}:{today}", owner_id, fid)
            guard, current_text = _digest_dispatch_callbacks(
                kind="caregiver", intent=intent, today=today
            )
            outcome = await send_email(
                intent,
                subject="Your weekly care summary",
                text="",
                egress_guard=guard,
                text_factory=current_text,
            )
            total += int(outcome == "sent")
        except Exception:  # noqa: BLE001 — best-effort email; keep sweeping
            logging.getLogger("mm.worker").exception("caregiver_digest email failed family=%s", fid)
    return total


#: Persisted observability snapshots are chart fodder for the admin console; keep ~90
#: days (at ~1 row/min/process they'd otherwise grow >1M rows/yr with no prune).
_METRIC_SNAPSHOT_RETENTION_DAYS = 90
_PRUNE_BATCH = 10_000


async def prune_metric_snapshots_job(ctx: dict[str, Any]) -> int:
    """Cron (daily): delete metric_snapshots older than the retention window in bounded
    batches, committing between batches so no single giant DELETE blocks the table."""
    cutoff = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(
        days=_METRIC_SNAPSHOT_RETENTION_DAYS
    )
    deleted = 0
    while True:
        async with SessionLocal() as session:
            ids = list(
                (
                    await session.execute(
                        select(MetricSnapshot.id)
                        .where(MetricSnapshot.captured_at < cutoff)
                        .limit(_PRUNE_BATCH)
                    )
                ).scalars()
            )
            if ids:
                await session.execute(delete(MetricSnapshot).where(MetricSnapshot.id.in_(ids)))
                await session.commit()
        deleted += len(ids)
        if len(ids) < _PRUNE_BATCH:
            break
    return deleted


# How early a row counts as due: absorb quarter-hour cron jitter between successive sweeps.
_SWEEP_SLACK = datetime.timedelta(minutes=5)
_SYNC_STAMP_CHUNK_SIZE = 500


async def sync_one_integration(ctx: dict[str, Any], integration_id: str) -> int:
    """Sync ONE server-pull integration. Enqueued per integration by the
    ``integrations_sync`` cron (``_job_id="intsync:<id>"`` coalesces overlapping sweeps;
    keep_result=0 so a finished run never blocks the next sweep's enqueue). Skips rows
    that were disabled, discontinued or deleted between enqueue and run."""
    principal = Principal.worker("integrations")
    async with SessionLocal() as session:
        integration = await session.get(Integration, uuid.UUID(integration_id))
        if (
            integration is None
            or integration.status in ("disabled", STATUS_DISCONTINUED)
            or is_switched_off(integration.provider)
        ):
            return 0
        created = await sync_integration(session, integration, principal)
        family_id = integration.family_id
        resources = sync_resources(integration, created)
        await session.commit()
    for resource in resources:
        await publish_change(ctx.get("redis"), family_id, resource)
    return created


async def integrations_sync(ctx: dict[str, Any]) -> int:
    """Cron: fan out one ``sync_one_integration`` job per active *server-pull* integration
    (LibreView CGM + the OAuth connectors: Withings/Oura/Fitbit/Dexcom), so multiple
    workers parallelize the sweep and one slow provider can't stall the rest.
    ``sync_integration`` dispatches by provider; ``provider_enabled`` skips providers the
    operator hasn't configured. A row is dispatched only once its provider's interval has
    passed since its ``last_attempt_at`` (``sync_interval``: Polar 2 h, else 15 min), which is
    stamped at dispatch. Degrades to running the sync in-process if the queue is
    unavailable. Returns how many integrations were dispatched."""
    now = datetime.datetime.now(datetime.UTC)
    providers = [
        d.key
        for d in INTEGRATIONS
        if (d.provider is not None or d.key == "libreview")
        and not is_switched_off(d.key)
        and (
            provider_enabled(d.key)
            # Retirement still wipes legacy Fitbit tokens without configured keys.
            or (d.key == "fitbit" and fitbit_connect_retired())
        )
    ]
    if not providers:
        return 0
    due = or_(
        *(
            and_(
                Integration.provider == provider,
                or_(
                    Integration.last_attempt_at.is_(None),
                    Integration.last_attempt_at <= now - sync_interval(provider) + _SWEEP_SLACK,
                ),
            )
            for provider in providers
        )
    )
    redis = ctx.get("redis")
    dispatched = 0
    while True:
        async with SessionLocal() as session:
            rows = (
                await session.execute(
                    select(Integration.id, Integration.provider)
                    .where(
                        Integration.status.not_in(("disabled", STATUS_DISCONTINUED)),
                        due,
                    )
                    .order_by(Integration.id)
                    .limit(_SYNC_STAMP_CHUNK_SIZE)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            if not rows:
                break
            await session.execute(
                update(Integration)
                .where(Integration.id.in_([iid for iid, _ in rows]))
                .values(last_attempt_at=now)
            )
            await session.commit()
        # Commit before dispatch: no sync job can hold up its own attempt stamp. A crash
        # here may leave this one chunk stamped but unrun until its next interval.
        for iid, provider in rows:
            dispatched += 1
            if redis is not None:
                try:
                    await redis.enqueue_job(
                        "sync_one_integration", str(iid), _job_id=f"intsync:{iid}"
                    )
                    continue
                except Exception as exc:  # noqa: BLE001 — degrade to in-process sync below
                    logging.getLogger("mm.worker").warning(
                        "integration sync enqueue failed (%s); syncing inline", type(exc).__name__
                    )
            try:
                await sync_one_integration(ctx, str(iid))
            except Exception as exc:  # noqa: BLE001 — isolate each inline sync; no PHI
                logging.getLogger("mm.worker").warning(
                    "integration sync failed (%s): %s", provider, type(exc).__name__
                )
    return dispatched


async def retire_switched_off_integrations(ctx: dict[str, Any]) -> int:
    """Daily: discard tokens for connectors switched off in code, including restored rows."""
    providers = [d.key for d in INTEGRATIONS if is_switched_off(d.key)]
    if not providers:
        return 0
    # AES-GCM framing is 1 version + 12 nonce + 16 tag bytes; JSON {} adds 2.
    # Legacy framing is one byte shorter. Already-wiped bundles need no cipher open,
    # including after DEK rotation. This Tier-0 prefilter keeps retirement idempotent.
    holds_bundle = func.length(Integration.credentials_ciphertext) > 31
    async with SessionLocal() as session:
        ids = list(
            await session.execute(
                select(Integration.id, Integration.family_id).where(
                    Integration.provider.in_(providers),
                    holds_bundle,
                )
            )
        )
    retired = 0
    for iid, family_id in ids:
        async with SessionLocal() as session:
            try:
                if await _retire_switched_off_integration(session, iid, family_id, providers):
                    await session.commit()
                    retired += 1
            except FamilyKeyChangeRunning:
                continue  # the next run retires it
    return retired


async def _retire_switched_off_integration(
    session: AsyncSession,
    integration_id: uuid.UUID,
    family_id: uuid.UUID,
    providers: Sequence[str],
) -> bool:
    """Apply one discovered retirement in its caller's family-first transaction."""
    from app.security.locks import acquire_family_crypto_lock

    await acquire_family_crypto_lock(session, family_id, blocking=True)
    row = await session.scalar(
        select(Integration)
        .where(
            Integration.id == integration_id,
            Integration.family_id == family_id,
            Integration.provider.in_(providers),
            func.length(Integration.credentials_ciphertext) > 31,
        )
        .execution_options(populate_existing=True)
        .with_for_update(skip_locked=True)
    )
    if row is None:
        return False
    await oauth_health.store_bundle(session, row, {}, Principal.worker("integrations"))
    row.status = STATUS_DISCONTINUED
    row.last_error = oauth_health.SWITCHED_OFF_MESSAGES.get(row.provider)
    return True


async def bulk_food_import_job(
    ctx: dict[str, Any],
    source: str,
    ref: str,
    max_items: int | None = None,
    require_nutrition: bool = True,
) -> int:
    """Admin-triggered bulk import of a food database (OFF/USDA) from a URL or server
    path. Streams server-side and records live progress + the result/errors on the
    `food_source_status` row so the admin panel can watch it. ``ref`` empty → the
    configured default(s): the OFF dump URL, or the USDA release zips."""
    parser = parse_off if source == "off" else parse_usda
    refs = [ref] if ref else default_refs(source)
    async with SessionLocal() as session:
        await set_source_status(
            session, source, status="running", running_progress=0, last_error=None
        )
        await session.commit()
    try:
        # Admin-triggered fetch: URL only (no arbitrary server-file read) + SSRF-guarded.
        records = itertools.chain.from_iterable(
            resolve_records(source, r, allow_local=False) for r in refs
        )
        async with SessionLocal() as session:
            result = await import_food_dump(
                session,
                source=source,
                records=records,
                parser=parser,
                max_items=max_items,
                require_nutrition=require_nutrition,
                track_status=True,
            )
        async with SessionLocal() as session:
            now = datetime.datetime.now(tz=datetime.UTC)
            await set_source_status(
                session,
                source,
                status="ok",
                running_progress=0,
                last_import_at=now,
                imported_release=release_of(source, refs, today=now.date()),
                last_import_seen=result["seen"],
                last_import_imported=result["imported"],
                last_import_skipped=result["skipped"],
                last_error=None,
            )
            await session.commit()
        return result["imported"]
    except Exception as exc:  # noqa: BLE001 — surface in the admin panel
        async with SessionLocal() as session:
            await set_source_status(
                session, source, status="error", last_error=import_error_message(exc)
            )
            await session.commit()
        raise


async def bulk_code_import_job(
    ctx: dict[str, Any],
    system: str,
    ref: str,
    max_items: int | None = None,
) -> int:
    """Admin-triggered bulk import of a medical code system (ICD-10-CM / SNOMED RF2)
    from a URL or server path. Streams server-side and records live progress + the
    result/errors on the `code_source_status` row for the admin panel. ``ref`` empty
    falls back to the configured ICD-10 URL (ICD-10 only)."""
    if not ref:
        ref = get_settings().icd10_codes_url if system == "icd10" else ""
    async with SessionLocal() as session:
        await set_code_status(
            session, system, status="running", running_progress=0, last_error=None
        )
        await session.commit()
    try:
        if not ref:
            raise ValueError("no source given for this code system")
        # Admin-triggered fetch: URL only (no arbitrary server-file read) + SSRF-guarded.
        lines = resolve_lines(ref, system, allow_local=False)
        async with SessionLocal() as session:
            result = await import_code_dump(
                session, system=system, lines=lines, max_items=max_items, track_status=True
            )
        async with SessionLocal() as session:
            now = datetime.datetime.now(tz=datetime.UTC)
            await set_code_status(
                session,
                system,
                status="ok",
                running_progress=0,
                last_import_at=now,
                imported_release=release_of(system, [ref], today=now.date()),
                last_import_seen=result["seen"],
                last_import_imported=result["imported"],
                last_import_skipped=result["skipped"],
                last_error=None,
            )
            await session.commit()
        return result["imported"]
    except Exception as exc:  # noqa: BLE001 — surface in the admin panel
        async with SessionLocal() as session:
            await set_code_status(
                session, system, status="error", last_error=import_error_message(exc)
            )
            await session.commit()
        raise


async def enqueue_icd10_first_import(ctx: dict[str, Any]) -> None:
    """Queue the one-click ICD-10-CM import on a server that has never imported it, so the
    condition picker searches the full code set without an operator first finding the
    console's Data sources card (a fresh prod database, a new self-hosted install). Once
    only: every import path writes the `icd10` status row first, so any row means it was
    tried — an offline server keeps its one error rather than retrying. A blank
    `DM_ICD10_CODES_URL` turns it off. New releases are still never imported automatically."""
    redis = ctx.get("redis")
    if redis is None or not get_settings().icd10_codes_url:
        return
    async with SessionLocal() as session:
        if await session.get(CodeSourceStatus, "icd10") is not None:
            return
    # A fixed job id, so two workers starting together queue it once.
    await redis.enqueue_job("bulk_code_import_job", "icd10", "", _job_id="icd10-first-import")


async def bulk_supplement_import_job(
    ctx: dict[str, Any],
    ref: str,
    max_items: int | None = None,
) -> int:
    """Admin-triggered bulk import of the NIH DSLD supplement database from an operator-
    provided URL or server path. Streams server-side and records live progress + the
    result/errors on the `supplement_source_status` row. DSLD has no default URL (licence
    is operator-provided), so ``ref`` is required."""
    async with SessionLocal() as session:
        await set_supplement_source_status(
            session, "dsld", status="running", running_progress=0, last_error=None
        )
        await session.commit()
    try:
        if not ref:
            raise ValueError("a DSLD dump URL or path is required")
        # Admin-triggered fetch: URL only (no arbitrary server-file read) + SSRF-guarded.
        records = resolve_dsld_records(ref, allow_local=False)
        async with SessionLocal() as session:
            result = await import_dsld_dump(
                session, records=records, max_items=max_items, track_status=True
            )
        async with SessionLocal() as session:
            await set_supplement_source_status(
                session,
                "dsld",
                status="ok",
                running_progress=0,
                last_import_at=datetime.datetime.now(tz=datetime.UTC),
                last_import_seen=result["seen"],
                last_import_imported=result["imported"],
                last_import_skipped=result["skipped"],
                last_error=None,
            )
            await session.commit()
        return result["imported"]
    except Exception as exc:  # noqa: BLE001 — surface in the admin panel
        async with SessionLocal() as session:
            await set_supplement_source_status(
                session, "dsld", status="error", last_error=import_error_message(exc)
            )
            await session.commit()
        raise


# Bounds on one Open Food Facts delta: the upstream host (or a mirror) is untrusted input
# and must not be able to exhaust the worker's memory or hold it for ever.
_OFF_INDEX_MAX_BYTES = 1 << 20
_OFF_DELTA_MAX_BYTES = 256 << 20  # compressed
_OFF_DELTA_MAX_INFLATED = 4 << 30


async def _bounded_body(client: Any, url: str, limit: int) -> bytes:
    """GET ``url``, refusing a non-2xx answer or a body over ``limit`` bytes."""
    async with client.stream("GET", url) as resp:
        resp.raise_for_status()
        body = bytearray()
        async for chunk in resp.aiter_bytes():
            body.extend(chunk)
            if len(body) > limit:
                raise ValueError("Open Food Facts delta: the download exceeds the size limit")
    return bytes(body)


def _gz_jsonl(data: bytes):
    """Yield JSON objects from a gzipped JSONL blob (an OFF delta file), inflating in bounded
    steps: a line over ``MAX_LINE_BYTES`` or more than ``_OFF_DELTA_MAX_INFLATED`` bytes in
    all aborts the import."""
    import json

    from app.services.import_fetch import gunzip, split_lines

    inflated = 0

    def counted():
        nonlocal inflated
        for chunk in gunzip([data]):
            inflated += len(chunk)
            if inflated > _OFF_DELTA_MAX_INFLATED:
                raise ValueError("Open Food Facts delta: the data exceeds the size limit")
            yield chunk

    for raw in split_lines(counted()):
        line = raw.strip()
        if not line:
            continue
        try:
            yield json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue


async def off_delta_sync(ctx: dict[str, Any]) -> int:
    """Auto-ingest Open Food Facts' daily delta exports into the local catalog (so the
    bulk import stays current without per-lookup external calls). Off unless
    ``DM_OFF_SYNC_ENABLED``. The first run just records the latest delta marker (the
    bulk import already covers history); later runs apply files newer than the marker.
    Records progress/result/errors on the `off_delta` admin status row."""
    settings = get_settings()
    if not settings.off_sync_enabled:
        return 0
    import os.path

    from app.services.net_guard import validate_public_url
    from app.services.pinned_http import pinned_client

    redis = ctx.get("redis")
    base = settings.off_delta_index_url.rsplit("/", 1)[0] + "/"
    total = 0
    try:
        # SSRF guard: the index URL is operator config, but validate it (and each per-file
        # URL) resolves to a public host and disable redirects, so it can't be aimed at
        # internal services / metadata even if misconfigured.
        # The client connects only to the address checked here, and every file sits on the
        # index's own host (bare filenames under the same base), so one pinned client serves all.
        addresses = validate_public_url(settings.off_delta_index_url)
        async with pinned_client(settings.off_delta_index_url, addresses, timeout=60.0) as client:
            index = (
                await _bounded_body(client, settings.off_delta_index_url, _OFF_INDEX_MAX_BYTES)
            ).decode("utf-8", "replace")
            # Each line must be a bare filename (no path/authority), so base+fname can't pivot.
            files = sorted(
                os.path.basename(f.strip())
                for f in index.splitlines()
                if f.strip().endswith(".json.gz") and "/" not in f.strip()
            )
            marker = await redis.get("off:last_delta") if redis is not None else None
            marker = marker.decode() if isinstance(marker, bytes) else marker
            if not marker:
                # Initialise without backfilling the whole history.
                if files and redis is not None:
                    await redis.set("off:last_delta", files[-1])
                return 0
            new_files = [f for f in files if f > marker]
            for fname in new_files:
                validate_public_url(base + fname)
                data = await _bounded_body(client, base + fname, _OFF_DELTA_MAX_BYTES)
                async with SessionLocal() as session:
                    result = await import_food_dump(
                        session, source="off", records=_gz_jsonl(data), parser=parse_off
                    )
                total += result["imported"]
                if redis is not None:
                    await redis.set("off:last_delta", fname)
        async with SessionLocal() as session:
            await set_source_status(
                session,
                "off",
                status="ok",
                last_delta_at=datetime.datetime.now(tz=datetime.UTC),
                last_delta_imported=total,
                last_error=None,
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001 — surface the failure in the admin panel
        async with SessionLocal() as session:
            await set_source_status(session, "off", status="error", last_error=str(exc)[:500])
            await session.commit()
        raise
    return total


async def catalog_release_check(ctx: dict[str, Any]) -> None:
    """Daily: has ICD-10-CM, USDA or Open Food Facts published a release newer than the one
    this server imported? Records it for the admin Data sources page and emails operators
    once per new release. Never imports a new release — that stays an operator's click. Also
    queues the never-imported ICD-10 first import, in case worker startup raced the migrations."""

    await check_catalog_releases(SessionLocal)
    await enqueue_icd10_first_import(ctx)


async def weather_sync(ctx: dict[str, Any]) -> int:
    """Fetch daily weather for each opted-in user's COARSE location cell into the shared,
    non-PHI weather store (feeds the trigger-finder's barometric-pressure feature). Off unless
    ``DM_WEATHER_SYNC_ENABLED``. Only a rounded ~0.5° cell is ever sent to the provider — never
    a precise home coordinate — and Open-Meteo needs no API key. SSRF-guarded, redirects off."""
    settings = get_settings()
    if not settings.weather_sync_enabled:
        return 0
    from app.models.user import User
    from app.services.net_guard import validate_public_url
    from app.services.pinned_http import pinned_client
    from app.services.weather import observations_from_open_meteo, parse_cell, upsert_observations

    async with SessionLocal() as session:
        cells = [
            c
            for c in (
                await session.execute(
                    select(User.location_cell).where(User.location_cell.is_not(None)).distinct()
                )
            ).scalars()
            if c
        ]
    if not cells:
        return 0
    total = 0
    # One host for every cell: checked once, and the client connects only to that address.
    addresses = validate_public_url(settings.weather_api_url)
    async with pinned_client(settings.weather_api_url, addresses, timeout=60.0) as client:
        for cell in cells:
            coord = parse_cell(cell)
            if coord is None:
                continue
            lat, lon = coord
            url = (
                f"{settings.weather_api_url}?latitude={lat}&longitude={lon}"
                "&hourly=surface_pressure,relative_humidity_2m,temperature_2m"
                "&past_days=7&forecast_days=1&timezone=UTC"
            )
            resp = await client.get(url)
            resp.raise_for_status()
            rows = observations_from_open_meteo(cell, resp.json())
            async with SessionLocal() as session:
                total += await upsert_observations(session, rows)
                await session.commit()
    return total


def instrument(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Wrap a worker job to record count/duration/failure into the process metrics, keyed
    by job name — so the console can show worker throughput + which jobs are slow/failing.
    Preserves ``__name__`` so ARQ registers/enqueues it under the original name."""
    name = fn.__name__

    @functools.wraps(fn)
    async def wrapper(ctx: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        METRICS.incr("jobs_total")
        METRICS.incr(f"job|{name}")
        t0 = time.perf_counter()
        try:
            return await fn(ctx, *args, **kwargs)
        except Exception:
            METRICS.incr("jobs_failed")
            METRICS.incr(f"job_failed|{name}")
            raise
        finally:
            METRICS.observe(f"job_ms|{name}", (time.perf_counter() - t0) * 1000)

    return wrapper


async def compact_measurements(ctx: dict[str, Any]) -> int:
    """Cron (nightly): pack device/health_app readings older than the watermark into
    per-day encrypted chunks. Registered
    unconditionally, gated in-body on DM_MEASUREMENT_COMPACTION (the off_delta_sync
    pattern). Pre-filtered to families with candidate rows (never unwraps an idle
    family's DEK); a fresh session + per-family try/except so one family's failure
    can't abort the night's sweep (deliberately NOT the nightly_reindex shape).
    Returns rows packed (shadow mode: rows that WOULD pack)."""
    mode = get_settings().measurement_compaction
    if mode not in ("shadow", "on"):
        return 0
    now = datetime.datetime.now(tz=datetime.UTC)
    async with SessionLocal() as session:
        family_ids = await families_with_compaction_work(session, now)
    total = 0
    for fid in family_ids:
        try:
            async with SessionLocal() as session:
                stats = await compact_family(session, fid, mode=mode, now=now)
            total += stats.rows_packed
            if mode == "on" and stats.chunks_written:
                # Reading ids changed (rows -> synthetic chunk ids); open charts refetch
                # through the normal audited path. Post-commit, like every publisher.
                await publish_change(ctx.get("redis"), fid, "measurements")
        except Exception:  # noqa: BLE001 — one family must never abort the sweep
            logging.getLogger("mm.worker").exception("compaction failed family=%s", fid)
    return total


async def rollup_backfill(ctx: dict[str, Any]) -> int:
    """Cron (nightly): rebuild the measurement rollup cache for families that are missing
    one or are below the current payload version.

    A family whose readings arrived outside the normal write path — backup restore,
    archive import, bulk demo seed — has real data with no aggregates. That is not a
    cosmetic gap: a chart cannot tell "no rollup" from "no data", so until this runs the
    API honestly reports the cache incomplete and the clients stay on raw readings.

    Registered unconditionally, gated in-body on DM_ROLLUP_BACKFILL (the
    compact_measurements / off_delta_sync pattern). Tier-0 pre-filter, so an idle
    family's DEK is never unwrapped; fresh session + per-family try/except so one
    family's failure can't abort the sweep. Returns day-buckets rebuilt.
    """
    settings = get_settings()
    if settings.rollup_backfill != "on":
        return 0
    async with SessionLocal() as session:
        family_ids = await families_needing_rollups(
            session, limit=settings.rollup_backfill_max_families
        )
    total = 0
    for fid in family_ids:
        try:
            async with SessionLocal() as session:
                total += await backfill_rollups(
                    session,
                    fid,
                    Principal.worker("rollup-backfill"),
                    pace_ms=settings.rollup_backfill_pace_ms,
                )
                await session.commit()
            await publish_change(ctx.get("redis"), fid, "measurements")
        except Exception:  # noqa: BLE001 — one family must never abort the sweep
            logging.getLogger("mm.worker").warning("rollup backfill failed family=%s", fid)
    return total


async def enqueue_measurement_canonical_backfill(ctx: dict[str, Any]) -> None:
    """Repeatable startup/hourly trigger; database discovery is the durable backstop."""
    redis = ctx.get("redis")
    if redis is not None:
        await redis.enqueue_job(
            "measurement_canonical_backfill", _job_id="repair:measurement_canonical_v1"
        )


async def measurement_canonical_backfill(ctx: dict[str, Any]) -> int:
    from app.services.measurement_canonical_repair import (
        REPAIR_PRINCIPAL,
        backfill_measurement_canonical,
        canonical_repair_candidates,
        canonical_repair_counts,
    )

    after = None
    total = 0
    while True:
        async with SessionLocal() as discovery:
            family_ids = await canonical_repair_candidates(discovery, after=after, limit=50)
        if not family_ids:
            return total
        for fid in family_ids:
            try:
                async with SessionLocal() as discovery:
                    before = (await canonical_repair_counts(discovery, fid))["processed"]
                async with SessionLocal() as session:
                    result = await backfill_measurement_canonical(session, fid, REPAIR_PRINCIPAL)
                # Erasure/restore can replace the checkpoint after discovery.
                changed = max(0, int(result["processed"]) - before)
                total += changed
                if changed or result["phase"] == "complete":
                    await publish_change(ctx.get("redis"), fid, "measurements")
            except Exception:  # noqa: BLE001 — isolate families, never log SQL/PHI/tracebacks
                logging.getLogger("mm.worker").warning(
                    "measurement canonical backfill failed family=%s registry_version=1", fid
                )
        after = family_ids[-1]


async def enqueue_condition_catalog_repair(ctx: dict[str, Any]) -> None:
    """A wake-up is disposable; checkpoints and fresh discovery own progress."""
    redis = ctx.get("redis")
    if redis is not None:
        await redis.enqueue_job(
            "condition_catalog_repair", _job_id="repair:condition_catalog_tree_nut_v1"
        )


async def condition_catalog_repair(ctx: dict[str, Any]) -> int:
    from app.services.condition_catalog_repair import (
        REPAIR_PRINCIPAL,
        TREE_NUT_RULE_VERSION,
        catalog_repair_candidates,
        catalog_repair_inventory,
        repair_condition_catalog_batch,
    )
    from app.services.instance_settings import set_setting

    after = None
    total = failed = busy = 0
    while True:
        async with SessionLocal() as discovery:
            family_ids = await catalog_repair_candidates(discovery, after=after)
        if not family_ids:
            break
        for fid in family_ids:
            try:
                while True:
                    async with SessionLocal() as session:
                        result = await repair_condition_catalog_batch(
                            session, fid, REPAIR_PRINCIPAL
                        )
                    total += result.changed
                    if result.changed:
                        for resource in ("records", "hubs"):
                            try:
                                await publish_change(ctx.get("redis"), fid, resource)
                            except Exception:  # noqa: BLE001 — committed data is authoritative
                                logging.getLogger("mm.worker").warning(
                                    "condition catalog refresh unavailable"
                                )
                    busy += result.busy
                    if result.phase in ("complete", "paused") or result.busy or result.missing:
                        break
            except Exception:  # noqa: BLE001 — isolate families; never log SQL or clinical text
                failed += 1
                logging.getLogger("mm.worker").warning(
                    "condition catalog repair failed family=%s version=1", fid
                )
        after = family_ids[-1]
    # No family lock is held while writing this historical traversal summary.
    async with SessionLocal() as session:
        inventory = await catalog_repair_inventory(session)
        await set_setting(
            session,
            TREE_NUT_RULE_VERSION,
            {
                "version": 1,
                "state": "complete"
                if inventory["counts_complete"] and not failed and not busy
                else "pending",
                **inventory,
                "failed": failed,
                "busy": busy,
            },
        )
        await session.commit()
    return total


PRIVATE_REMINDER_TITLE_REPAIR_KEY = "private_reminder_titles_v1"


async def enqueue_sleep_semantics_backfill(ctx: dict[str, Any]) -> None:
    redis = ctx.get("redis")
    if redis is not None:
        await redis.enqueue_job("sleep_semantics_backfill", _job_id="repair:sleep_semantics_v1")


async def sleep_semantics_backfill(ctx: dict[str, Any]) -> int:
    from app.models.clinical_data_repair import ClinicalDataRepairState
    from app.services.sleep_semantics_repair import (
        REPAIR_KEY,
        REPAIR_PRINCIPAL,
        backfill_sleep_semantics,
        sleep_repair_families,
    )

    after, total = None, 0
    while True:
        async with SessionLocal() as discovery:
            families = await sleep_repair_families(discovery, after=after)
        if not families:
            return total
        after = families[-1]
        for fid in families:
            try:
                async with SessionLocal() as session:
                    before = (
                        await session.scalar(
                            select(ClinicalDataRepairState.processed_count).where(
                                ClinicalDataRepairState.family_id == fid,
                                ClinicalDataRepairState.repair_key == REPAIR_KEY,
                            )
                        )
                        or 0
                    )
                    await session.rollback()
                    result = await backfill_sleep_semantics(session, fid, REPAIR_PRINCIPAL)
                    changed = int(result["processed"]) - before
                if changed > 0:
                    total += changed
                    await publish_change(ctx.get("redis"), fid, "sleep")
            except Exception as exc:  # noqa: BLE001 — isolate families, never log clinical data
                logging.getLogger("mm.worker").warning(
                    "sleep semantics repair failed family=%s (%s)", fid, type(exc).__name__
                )


async def enqueue_private_reminder_title_backfill(ctx: dict[str, Any]) -> None:
    """Startup/hourly trigger: completed repairs need only a marker read."""
    async with SessionLocal() as session:
        if await session.get(InstanceSetting, PRIVATE_REMINDER_TITLE_REPAIR_KEY) is not None:
            return
    redis = ctx.get("redis")
    if redis is not None:
        await redis.enqueue_job(
            "private_reminder_title_backfill", _job_id=f"repair:{PRIVATE_REMINDER_TITLE_REPAIR_KEY}"
        )


async def private_reminder_title_backfill(ctx: dict[str, Any]) -> int:
    """One-time versioned repair. Failed families retry until an entire sweep succeeds.
    Discovery is Tier-0 and keyset-paged; the service commits 200 events at a time."""
    from app.models.supplement import Supplement
    from app.services.supplement import backfill_private_reminder_titles

    async with SessionLocal() as session:
        if await session.get(InstanceSetting, PRIVATE_REMINDER_TITLE_REPAIR_KEY) is not None:
            return 0
    after: uuid.UUID | None = None
    total = failed = 0
    while True:
        async with SessionLocal() as session:
            stmt = (
                select(CalendarEvent.family_id)
                .join(Supplement, CalendarEvent.supplement_id == Supplement.id)
                .where(
                    Supplement.exclude_from_processing.is_(True),
                    Supplement.family_id == CalendarEvent.family_id,
                )
                .distinct()
                .order_by(CalendarEvent.family_id)
                .limit(100)
            )
            if after is not None:
                stmt = stmt.where(CalendarEvent.family_id > after)
            family_ids = list((await session.execute(stmt)).scalars())
        if not family_ids:
            break
        for fid in family_ids:
            try:
                async with SessionLocal() as session:
                    changed = await backfill_private_reminder_titles(
                        session, fid, Principal.worker("private-reminder-title-backfill")
                    )
                total += changed
                if changed:
                    await publish_change(ctx.get("redis"), fid, "events")
                    await publish_change(ctx.get("redis"), fid, "notifications")
            except Exception as exc:  # noqa: BLE001 — retry next sweep; never log PHI/tracebacks
                failed += 1
                logging.getLogger("mm.worker").warning(
                    "private reminder title backfill failed (%s)", type(exc).__name__
                )
        after = family_ids[-1]
    if not failed:
        async with SessionLocal() as session:
            session.add(
                InstanceSetting(key=PRIVATE_REMINDER_TITLE_REPAIR_KEY, value={"completed": True})
            )
            await session.commit()
        logging.getLogger("mm.worker").info(
            "private reminder title backfill finished: retitled=%d failed_families=0", total
        )
    else:
        logging.getLogger("mm.worker").warning(
            "private reminder title backfill incomplete: retitled=%d failed_families=%d",
            total,
            failed,
        )
    return total


async def capture_worker_metrics(ctx: dict[str, Any]) -> int:
    """Cron (every minute): persist this worker process's metrics + pool usage so the admin
    console can chart the worker (a separate process the API can't introspect live)."""
    async with SessionLocal() as session:
        # The worker owns the queue, so its snapshot carries the ARQ backlog gauge.
        await capture_snapshot(session, engine, get_settings().db_role, redis=ctx.get("redis"))
        await session.commit()
    return 0


async def build_export_job(ctx: dict[str, Any], job_id: str) -> int:
    """Build a portable archive / encrypted backup, or run an archive import, OFF the request —
    so a big family's export/import can't block the API, pin a pooled connection, or time out.
    Publishes a realtime ``exports`` event on completion so the client refreshes + can download."""
    from app.security.worker_ticket import clear_job_ticket, fetch_job_ticket

    redis = ctx.get("redis")
    job_uuid = uuid.UUID(job_id)
    ticket = await fetch_job_ticket(redis, "export", job_uuid)
    try:
        async with SessionLocal() as session:
            await run_export_job(
                session,
                job_uuid,
                redis=redis,
                worker_ticket=ticket,
                resume=ctx.get("job_try", 1) > 1,
            )
    except ExportBuildBusy:
        # ZIP admission refused the build; the job is pending with fixed copy.
        if ctx.get("job_try", 1) < EXPORT_BUILD_TRIES:
            raise Retry(defer=60) from None
        async with SessionLocal() as session:
            await mark_export_busy_failed(session, job_uuid)
        await clear_job_ticket(redis, "export", job_uuid)
        return 0
    await clear_job_ticket(redis, "export", job_uuid)
    return 1


async def change_family_keys(ctx: dict[str, Any], family_id: str, attempt_id: str) -> int:
    """Carry out an owner's key change (app/services/key_change.py)."""
    last_try = ctx.get("job_try", 1) >= KEY_CHANGE_TRIES
    try:
        await run_key_change_job(
            uuid.UUID(family_id), uuid.UUID(attempt_id), redis=ctx.get("redis"), last_try=last_try
        )
    except KeyChangeBusy:
        raise Retry(defer=60) from None
    # Stored exports of the family expired with its old keys: delete them now, not tonight.
    await prune_export_jobs_job(ctx)
    return 1


async def sweep_key_changes_job(ctx: dict[str, Any]) -> int:
    """End key changes whose worker stopped, so no family stays locked out of its data."""
    return await sweep_key_changes()


async def prune_export_jobs_job(ctx: dict[str, Any]) -> int:
    """Cron (daily): delete the transient at-rest copies of finished exports past their TTL and
    mark those jobs expired (see app/models/export_job.py for the storage/privacy tradeoff)."""
    async with SessionLocal() as session:
        return await prune_expired_exports(session, now=datetime.datetime.now(tz=datetime.UTC))


async def end_stale_exports_job(ctx: dict[str, Any]) -> int:
    """Cron (every 5 min): fail export and import jobs whose process stopped before they ended."""
    async with SessionLocal() as session:
        return await end_stale_exports(
            session, now=datetime.datetime.now(tz=datetime.UTC), redis=ctx.get("redis")
        )


async def prune_idempotency_keys_job(ctx: dict[str, Any]) -> int:
    """Cron (daily): drop idempotency receipts past their window — 7 days for ordinary
    ones, `QUEUE_RETENTION_DAYS` (a year) for the offline-queue kinds, whose queue has no
    expiry so a receipt that goes first IS the duplicate it prevents. A year is a bound, not
    free retention: every quick-log writes a receipt, online ones included, so "keep them
    forever" grew a permanent row per quick-log."""
    from app.services.idempotency import prune_idempotency_keys

    async with SessionLocal() as session:
        return await prune_idempotency_keys(session)


async def prune_email_challenges_job(ctx: dict[str, Any]) -> int:
    """Cron (daily): drop consumed and long-dead email challenges (signup payloads hold an
    Argon2 hash; nothing should linger)."""
    from app.services.email_verification import prune_email_challenges

    async with SessionLocal() as session:
        n = await prune_email_challenges(session)
        await session.commit()
    return n


async def prune_account_rescue_links_job(ctx: dict[str, Any]) -> int:
    """Cron (daily): drop rescue links seven days past expiry."""
    from app.db import SessionLocal  # late-bind: the test harness rebinds this
    from app.services.account_rescue import prune_rescue_links

    async with SessionLocal() as session:
        n = await prune_rescue_links(session)
        await session.commit()
    return n


async def release_password_reset_holds(ctx: dict[str, Any]) -> int:
    """Every minute: apply each held reset that is due, or cancel it when a binding changed.
    One commit per hold. Then send the recovery-service hold ends
    still owed (``recovery_hold_cancels``)."""
    from app.db import SessionLocal  # late-bind: the test harness rebinds this
    from app.services.password_reset_hold import release_due_holds
    from app.services.recovery_hold_cancels import send_hold_ends

    async with SessionLocal() as session:
        released = await release_due_holds(session, redis=ctx.get("redis"))
    # Then the recovery-service hold ends the api owes (a failed send retries next minute).
    async with SessionLocal() as session:
        try:
            await send_hold_ends(session)
        except Exception:  # noqa: BLE001 - never fails the releases above
            await session.rollback()
            logging.getLogger("mm.worker").warning("recovery hold ends could not be sent")
    return released


async def audit_sink_flush(ctx: dict[str, Any]) -> int:
    """Every minute: copy the oldest pending audit rows off the database.
    A no-op until a sink bucket is configured."""
    from app.db import SessionLocal  # late-bind: the test harness rebinds this
    from app.services.audit_sink import flush_audit_sink

    return await flush_audit_sink(SessionLocal, ctx.get("redis"))


# Generous for this one job: a first capture copies every stored file.
REGIONAL_BACKUP_SECONDS = 8 * 60 * 60


async def regional_backup(ctx: dict[str, Any]) -> int:
    """Nightly 02:00 UTC: one encrypted regional backup set, then expiry.
    Off (one log line) until the bucket, credentials and custody public key are configured;
    single-flight through its PostgreSQL session lock."""
    from app.backup.regional import run_regional_backup

    summary = await run_regional_backup()
    return 0 if summary is None else int(summary["blobs"])


async def security_detect(ctx: dict[str, Any]) -> int:
    """Every minute: run the account-takeover rules over the audit log.
    One rule failing logs and leaves the others running."""
    from app.db import SessionLocal  # late-bind: the test harness rebinds this
    from app.services.security_detection import run_security_detection

    return await run_security_detection(SessionLocal, ctx.get("redis"))


async def prune_operator_security_state_job(ctx: dict[str, Any]) -> int:
    """Cron (hourly, :17): drop operator challenges, capabilities and step-up receipts that
    expired more than 24 h ago, one bounded batch. Never credentials, notices or
    audit; counts only."""
    from datetime import UTC, datetime

    from app.db import SessionLocal  # late-bind (the test harness rebinds this)
    from app.services.admin_factors import prune_operator_security_state

    async with SessionLocal() as session:
        return await prune_operator_security_state(session, now=datetime.now(UTC))


async def prune_import_runs_job(ctx: dict[str, Any]) -> int:
    """Cron (daily): delete abandoned `pending` file-import staging rows past their 24h TTL.

    There is deliberately no discard endpoint — a wrong format guess just
    re-uploads a <=25 MB file and the superseded staging row is abandoned. This job is what
    makes abandonment mean something. Completed/failed runs are the user's import history
    and are never touched.
    """
    from app.db import SessionLocal  # late-bind (the test harness rebinds this)
    from app.services.measurement_import import prune_pending_import_runs

    async with SessionLocal() as session:
        return await prune_pending_import_runs(session, now=datetime.datetime.now(tz=datetime.UTC))


async def prune_inbound_messages_job(ctx: dict[str, Any]) -> int:
    """Daily 04:25: expire unfiled mail and prune old dedup tombstones."""
    from app.db import SessionLocal  # late-bind: the test harness rebinds this
    from app.services.inbound_mail.actions import purge_inbound_blobs
    from app.services.inbound_mail.retention import prune_inbound_messages

    async with SessionLocal() as session:
        n = await prune_inbound_messages(session, now=datetime.datetime.now(tz=datetime.UTC))
        await session.commit()
        await purge_inbound_blobs(session)
        return n


async def prune_orphan_meal_photos_job(ctx: dict[str, Any]) -> int:
    """Cron (daily): reclaim meal photos uploaded but never confirmed.

    The estimate card stores the plate BEFORE the user confirms any rows, and "Cancel"
    deletes it — but a closed tab, a dead battery or a lost connection does not. Without
    this sweep those photos live forever, holding storage quota for data the user never
    saved (``_storage_used`` meters every ``MealPhoto`` row).
    """
    from app.services.meal_photo import prune_orphan_meal_photos

    async with SessionLocal() as session:
        n = await prune_orphan_meal_photos(session)
        await session.commit()
        return n


# The Compose health check (compose.selfhost.yml) reads this key, named after the container so
# that each worker answers for itself. A task of its own writes it, not arq's poll loop, which
# waits for a free job slot and would read as down while busy.
WORKER_HEARTBEAT_KEY = "dossiermd:worker:heartbeat:{host}"
WORKER_HEARTBEAT_SECONDS = 20
WORKER_HEARTBEAT_TTL_SECONDS = 90


def _heartbeat_key() -> str:
    return WORKER_HEARTBEAT_KEY.format(host=socket.gethostname())


async def _worker_heartbeat(redis: Any) -> None:
    key = _heartbeat_key()
    while True:
        try:
            await redis.set(key, b"1", ex=WORKER_HEARTBEAT_TTL_SECONDS)
        except Exception as exc:  # noqa: BLE001 - a missed beat is what the check reports
            logging.getLogger("mm.worker").warning("heartbeat failed (%s)", type(exc).__name__)
        await asyncio.sleep(WORKER_HEARTBEAT_SECONDS)


async def on_startup(ctx: dict[str, Any]) -> None:
    """Fail fast on the same insecure-production checks the API's `lifespan` runs
    (`app/main.py`), before this process claims a single job. Without this, a worker with
    the same env drift that would refuse an API boot (missing `DM_WEB_BASE_URL`, a dev JWT
    secret, `DM_SQL_ECHO=true`, ...) started fine and failed per-job instead — weekly
    digest, caregiver digest, report-schedule sends and extension emails all
    build their links through `web_base_url()`. The worker shares the API's `.env`
    (`docker-compose.yml`), so `environment` is always the same on
    both, and this is a no-op outside production/staging exactly like the API's check."""
    from app.process_guard import assert_parent_protected

    # ARQ's CLI runs dictConfig after importing these settings; cover its handlers too.
    install_private_logging()
    assert_parent_protected()
    get_settings().validate_for_production()
    log_loaded_extensions()
    # Log any process launch the worker never makes by design.
    exec_guard.install("worker")
    if get_settings().egress_allowlist_mode != "off":
        from app.security import egress_guard

        egress_guard.install(get_settings().egress_allowlist_mode)
    try:
        from app.security.worker_ticket import WORKER_EPOCH_STORE

        await WORKER_EPOCH_STORE.sync_from_khs_for_worker()
    except Exception:  # noqa: BLE001
        logging.getLogger("mm.worker").debug("worker epoch khs sync skipped", exc_info=True)
    from app.security.worker_ticket import worker_process_ticket_problem

    ticket_problem = worker_process_ticket_problem()
    if ticket_problem is not None:
        # Say it once, loudly, at start-up — not as a job that quietly never runs.
        logging.getLogger("mm.worker").error(ticket_problem)
    if ctx.get("authority_repair_only"):
        return
    from app.db import SessionLocal as repair_session_factory
    from app.services.authority_repair import assert_authority_repairs_complete

    # The singleton worker is the hosted recovery owner: resume every
    # unfinished restore generation under the exclusive scope BEFORE any ordinary job,
    # even when no mirror entry is missing. Busy or incomplete refuses startup, so
    # ordinary scheduling never runs against a fenced database.
    from app.services.erasure.restore import (
        RestoreReplayPendingError,
        assert_restore_ready,
        incomplete_restore_count,
        recovery_scope,
        resume_restore_replays,
    )

    try:
        async with repair_session_factory() as session:
            await assert_restore_ready(session)
    except RestoreReplayPendingError:
        async with recovery_scope():
            await resume_restore_replays()
            if await incomplete_restore_count():
                raise RuntimeError(
                    "restore replay is incomplete; run reapply-erasures before serving"
                ) from None

    async with repair_session_factory() as session:
        await assert_authority_repairs_complete(session)
    from app.services.extension_guard import startup_guard as extension_startup_guard

    await extension_startup_guard(production=get_settings().is_production)
    # Erasure-ledger verification, driven to settlement here in fresh-budget
    # passes. Missing or incomplete history commits the ledger fence and resumes it under
    # the exclusive scope (the sentinel generation replays and completes last); still
    # incomplete refuses startup. An unavailable store, a failed conditional-write probe or
    # budget exhaustion refuses WITHOUT a fence (nothing durable for a transient outage).
    from app.services.erasure.ledger import startup_ledger_verdict
    from app.services.erasure.restore import mark_ledger_verification_pending

    verdict = await startup_ledger_verdict(repair_session_factory, settle=True)
    if verdict == "refuse":
        raise RuntimeError("erasure history could not be verified; retry when the store answers")
    if verdict == "fence":
        await mark_ledger_verification_pending()
        async with recovery_scope():
            await resume_restore_replays()
            if await incomplete_restore_count():
                raise RuntimeError(
                    "erasure history is not verified complete; recovery continues on restart"
                ) from None
    try:
        await enqueue_measurement_canonical_backfill(ctx)
    except Exception:  # noqa: BLE001 — hourly discovery retries without logging exception text
        logging.getLogger("mm.worker").warning("startup measurement canonical backfill failed")
    try:
        await enqueue_condition_catalog_repair(ctx)
    except Exception:  # noqa: BLE001 — hourly discovery retries
        logging.getLogger("mm.worker").warning("startup condition catalog repair failed")
    try:
        await enqueue_private_reminder_title_backfill(ctx)
    except Exception as exc:  # noqa: BLE001 — discovery failure retries through the hourly cron
        logging.getLogger("mm.worker").warning(
            "startup private reminder title backfill failed (%s)", type(exc).__name__
        )
    try:
        await enqueue_audit_repair(ctx)
    except Exception:
        logging.getLogger("mm.worker").warning("audit_repair_enqueue_failed")
    try:
        await enqueue_sleep_semantics_backfill(ctx)
    except Exception as exc:  # noqa: BLE001 — the hourly trigger retries
        logging.getLogger("mm.worker").warning(
            "startup sleep semantics enqueue failed (%s)", type(exc).__name__
        )
    try:
        await enqueue_icd10_first_import(ctx)
    except Exception as exc:  # noqa: BLE001 — the daily catalog check tries again
        logging.getLogger("mm.worker").warning(
            "startup ICD-10 first import check failed (%s)", type(exc).__name__
        )
    ctx["secops_loop"] = flusher.start_loop("worker", lambda: ctx.get("redis"))
    ctx["kms_alarm"] = kms_alarm.start("worker")


async def on_worker_startup(ctx: dict[str, Any]) -> None:
    """`on_startup`, then the heartbeat: a worker still starting up, or one that refused to
    start, never reads as healthy."""
    # A restarted container keeps its name: drop the last run's beat until this one starts.
    await ctx["redis"].delete(_heartbeat_key())
    await on_startup(ctx)
    ctx["heartbeat"] = asyncio.create_task(_worker_heartbeat(ctx["redis"]))


async def on_shutdown(ctx: dict[str, Any]) -> None:
    if heartbeat := ctx.get("heartbeat"):
        heartbeat.cancel()
    await kms_alarm.stop(ctx.get("kms_alarm"))
    await flusher.stop_loop(ctx.get("secops_loop"))
    await flusher.final_flush()
    try:
        from app.services.blob_mutation import drain_scheduled_settlements

        # Background deletes of replaced/abandoned blob refs scheduled after commits.
        await drain_scheduled_settlements()
    except Exception as exc:  # noqa: BLE001 - class-only log; shutdown carries on
        logging.getLogger("mm.worker").warning(
            "blob settlement drain failed (%s)", type(exc).__name__
        )
    if heartbeat:
        try:
            await ctx["redis"].delete(_heartbeat_key())
        except Exception as exc:  # noqa: BLE001 - the key lapses on its own
            logging.getLogger("mm.worker").warning(
                "heartbeat delete failed (%s)", type(exc).__name__
            )


async def ledger_fence_resume(ctx: dict[str, Any]) -> int:
    """Every minute: complete a pending restore/ledger-verification generation so
    a fence committed by an API start clears without a worker restart. Cheap when nothing
    is pending (one gate check); otherwise ``resume_restore_replays`` under the exclusive
    recovery scope, bounded by its fresh-budget rounds. Returns generations completed."""
    import app.db as _db  # late-bind: the test harness rebinds this
    from app.services.erasure.restore import (
        RestoreGateBusyError,
        RestoreReplayPendingError,
        SQLiteRecoveryRefusedError,
        assert_restore_ready,
        resume_restore_replays,
    )

    try:
        async with _db.SessionLocal() as session:
            await assert_restore_ready(session)
        return 0
    except RestoreReplayPendingError:
        pass
    except RestoreGateBusyError:
        return 0
    try:
        return await resume_restore_replays()
    except (RestoreGateBusyError, SQLiteRecoveryRefusedError) as exc:
        logging.getLogger("mm.worker").warning(
            "ledger fence resume skipped (%s)", type(exc).__name__
        )
        return 0


async def erasure_wake(ctx: dict[str, Any]) -> int:
    from app.services.erasure.engine import run_due_erasures
    from app.services.erasure.outbox import run_due_side_effects

    done = await run_due_erasures()
    await run_due_side_effects()
    return done


async def erasure_sweep(ctx: dict[str, Any]) -> int:
    from app.services.erasure.engine import run_due_erasures

    return await run_due_erasures()


async def deliver_security_notices_job(ctx: dict[str, Any]) -> int:
    """Every minute: project committed account security notices to the bell.

    A notice whose request-path delivery failed (no target yet, family erasure, a crash
    before commit) is retried here until delivered or its login is deleted.
    """
    from app.db import SessionLocal  # late-bind: the test harness rebinds this
    from app.services.auth_security_notices import deliver_security_notices

    return await deliver_security_notices(SessionLocal, redis=ctx.get("redis"))


async def prune_sse_tickets_job(ctx: dict[str, Any]) -> int:
    """Every minute: delete event-stream tickets whose expiry is at least five minutes old,
    one committed batch at a time while batches come back full, up to
    ``PRUNE_MAX_BATCHES``. A larger backlog carries to the next minute; admission never
    depends on this running."""
    from app.db import SessionLocal  # late-bind: the test harness rebinds this
    from app.services import sse_tickets

    now = datetime.datetime.now(tz=datetime.UTC)
    total = 0
    for _ in range(sse_tickets.PRUNE_MAX_BATCHES):
        async with SessionLocal() as session:
            count = await sse_tickets.prune_sse_tickets(
                session, now=now, limit=sse_tickets.PRUNE_BATCH
            )
            await session.commit()
        total += count
        if count < sse_tickets.PRUNE_BATCH:
            break
    return total


async def erasure_effects_sweep(ctx: dict[str, Any]) -> int:
    from app.services.erasure.outbox import run_due_side_effects

    return await run_due_side_effects()


async def inbound_imap_poll(ctx: dict[str, Any]) -> int:
    """Every minute: pull self-host Email in when the IMAP entry point is configured."""
    from app.db import SessionLocal  # late-bind: the test harness rebinds this
    from app.services.inbound_mail.adapters.imap import poll_imap_once
    from app.services.inbound_mail.gate import imap_configured

    if not imap_configured():
        return 0
    return await poll_imap_once(SessionLocal, ctx.get("redis"))


_EXTENSION_JOBS = extension_worker_jobs(instrument)


class WorkerSettings:
    job_serializer = serialize_job
    job_deserializer = deserialize_job
    on_startup = on_worker_startup
    on_shutdown = on_shutdown
    functions = [
        instrument(erasure_wake),
        # Enqueued with a FIXED _job_id ("reindex:<family>") so concurrent parses
        # coalesce; keep_result=0 so a finished run never blocks the next enqueue.
        arq_func(instrument(reindex_family_job), keep_result=0),
        instrument(propagate_record_job),
        instrument(refresh_record_shares_job),
        # Legacy direct-parse job — kept so parses enqueued by a pre-ai_jobs deploy
        # still run; new parses ride the durable queue below.
        instrument(parse_document_job),
        # Durable AI-queue wake-up (one enqueued per inserted ai_jobs row; the row,
        # not this job, is the source of truth — see app/services/ai_queue.py).
        arq_func(instrument(ai_queue_wake), keep_result=0),
        # Malware scan of one stored file (fixed _job_id "scan:<kind>:<id>"); generous tries
        # because an outage retries with backoff, and the sweep takes over after the last.
        arq_func(instrument(scan_file_job), keep_result=0, max_tries=50),
        instrument(off_delta_sync),
        instrument(bulk_food_import_job),
        instrument(bulk_code_import_job),
        instrument(bulk_supplement_import_job),
        # Per-integration sync fan-out (fixed _job_id "intsync:<id>" — same pattern).
        arq_func(instrument(sync_one_integration), keep_result=0),
        # Enqueue-able so the admin "prune now" runs it on the worker, not in the request.
        arq_func(instrument(prune_audit_log_job), keep_result=0),
        # instrument's generic Awaitable signature loses ARQ's WorkerCoroutine protocol.
        arq_func(instrument(repair_audit_log_job), keep_result=0),  # type: ignore[arg-type]
        # Enqueue-able so an operator can clear abandoned import staging on demand rather
        # than waiting for the 04:35 cron.
        arq_func(instrument(prune_import_runs_job), keep_result=0),
        # Enqueue-able so operators can expire unfiled mail on demand.
        arq_func(instrument(prune_inbound_messages_job), keep_result=0),
        # Enqueue-able so an operator can pace historical packing on demand (CLI/admin
        # "compact now") instead of waiting for the 03:30 cron. Self-gates on
        # DM_MEASUREMENT_COMPACTION; fixed _job_id so double-triggers coalesce.
        arq_func(instrument(compact_measurements), keep_result=0),
        # Same shape: an operator (or a restore/import) can ask for a rebuild now
        # instead of waiting for the 03:45 cron. Self-gates on DM_ROLLUP_BACKFILL.
        arq_func(instrument(rollup_backfill), keep_result=0),
        arq_func(instrument(sleep_semantics_backfill), keep_result=0),
        arq_func(instrument(private_reminder_title_backfill), keep_result=0),
        arq_func(instrument(measurement_canonical_backfill), keep_result=0),
        arq_func(cast(WorkerCoroutine, instrument(condition_catalog_repair)), keep_result=0),
        # Async archive/backup/import — one job per request, no coalescing (each is distinct).
        arq_func(instrument(build_export_job), keep_result=0, max_tries=EXPORT_BUILD_TRIES),
        arq_func(instrument(change_family_keys), keep_result=0, max_tries=KEY_CHANGE_TRIES),
        # Jobs of the extensions named in DM_EXTENSIONS (app/extensions.py).
        *_EXTENSION_JOBS.functions,
    ]
    # Bulk food imports stream multi-GB dumps and can run for a long time; don't let
    # arq's default 5-min job timeout kill them.
    job_timeout = 60 * 60 * 12
    cron_jobs = [
        # instrument's generic Awaitable signature loses ARQ's WorkerCoroutine protocol.
        cron(instrument(erasure_sweep), minute=set(range(60))),  # type: ignore[arg-type]
        cron(instrument(erasure_effects_sweep), minute=set(range(60))),  # type: ignore[arg-type]
        cron(instrument(ledger_fence_resume), minute=set(range(60))),  # type: ignore[arg-type]
        cron(
            instrument(deliver_security_notices_job),  # type: ignore[arg-type]
            minute=set(range(60)),
        ),
        cron(
            instrument(release_password_reset_holds),  # type: ignore[arg-type]
            minute=set(range(60)),
        ),
        # One-use event-stream tickets: rows go 5–6 minutes after expiry.
        cron(instrument(audit_sink_flush), minute=set(range(60))),  # type: ignore[arg-type]
        cron(instrument(security_detect), minute=set(range(60))),  # type: ignore[arg-type]
        cron(instrument(prune_sse_tickets_job), minute=set(range(60))),  # type: ignore[arg-type]
        cron(
            instrument(regional_backup),  # type: ignore[arg-type]
            hour=2,
            minute=0,
            timeout=REGIONAL_BACKUP_SECONDS,
            max_tries=1,
        ),
        cron(instrument(nightly_reindex), hour=3, minute=0),
        # Measurement chunk compaction (no-op unless DM_MEASUREMENT_COMPACTION is
        # shadow/on). 03:30: clear of the 03:00 reindex and the 04:15-05:10 cluster.
        cron(instrument(compact_measurements), hour=3, minute=30),
        # Rollup cache rebuild (no-op unless DM_ROLLUP_BACKFILL=on). 03:45: after
        # compaction at 03:30, so a night's chunking is already reflected.
        cron(instrument(rollup_backfill), hour=3, minute=45),
        cron(instrument(enqueue_private_reminder_title_backfill), minute=12),
        cron(instrument(enqueue_measurement_canonical_backfill), minute=17),
        cron(cast(WorkerCoroutine, instrument(enqueue_condition_catalog_repair)), minute=19),
        cron(instrument(enqueue_sleep_semantics_backfill), minute=23),
        # AI-queue durability backstop: requeue crash-orphaned jobs + drain lost wake-ups.
        # Offset from the :00/:05 tick_reminders cluster.
        cron(instrument(ai_queue_sweep), minute=set(range(2, 60, 5))),
        # Malware-scan durability backstop: re-enqueue stale pending rows. Odd minutes, offset
        # from the even minutes.
        cron(instrument(scan_sweep), minute=set(range(1, 60, 2))),
        # Reminder roll-forward + due-notification generation, every 5 minutes. Frequent so
        # reminders appear promptly when a user opens the app (the GET no longer generates
        # them); cheap because each family commits in its own short transaction.
        cron(instrument(tick_reminders), minute=set(range(0, 60, 5))),
        # Auto-ingest server-pull integrations every 15 min (Libre 2 reads ~ every
        # minute; the graph holds ~12h). New providers ride the same cron.
        cron(instrument(integrations_sync), minute={0, 15, 30, 45}),
        cron(instrument(retire_switched_off_integrations), hour=3, minute=15),  # type: ignore[arg-type]
        # Self-host Email in: no-op unless configured; owns its poll lease and backoff.
        cron(instrument(inbound_imap_poll), minute=set(range(60))),
        # Open Food Facts daily delta auto-update (no-op unless DM_OFF_SYNC_ENABLED).
        cron(instrument(off_delta_sync), hour=4, minute=30),
        cron(instrument(catalog_release_check), hour=4, minute=10),
        # Weather ingestion for the trigger-finder (no-op unless DM_WEATHER_SYNC_ENABLED).
        cron(instrument(weather_sync), hour=5, minute=0),
        # Prune the audit log to the configured retention window (no-op unless set).
        cron(instrument(prune_audit_log_job), hour=4, minute=45),
        cron(instrument(enqueue_audit_repair), minute=set(range(0, 60, 5))),  # type: ignore[arg-type]
        cron(instrument(retention_sweep), hour=4, minute=50),  # type: ignore[arg-type]
        # Prune observability snapshots past their retention window, daily.
        cron(instrument(prune_metric_snapshots_job), hour=4, minute=15),
        cron(instrument(prune_export_jobs_job), hour=4, minute=50),
        cron(instrument(end_stale_exports_job), minute=set(range(3, 60, 5))),
        # Offline-replay idempotency keys expire after 7 days.
        cron(instrument(prune_idempotency_keys_job), hour=4, minute=40),
        # Spent and stale email-verification challenges; 04:25 belongs to Email in's prune.
        cron(instrument(prune_email_challenges_job), hour=4, minute=20),
        cron(instrument(prune_account_rescue_links_job), hour=4, minute=22),
        # Expired operator ceremony state, hourly at :17 (bounded batches).
        cron(instrument(prune_operator_security_state_job), minute=17),
        # Abandoned file-import staging expires after 24h. 04:35 is a free slot
        # in the 04:15-04:50 prune cluster.
        cron(instrument(prune_import_runs_job), hour=4, minute=35),
        # Unfiled mail expires after 30 days; tombstones after 30 more.
        cron(instrument(prune_inbound_messages_job), hour=4, minute=25),
        # Meal photos whose estimate card was abandoned before confirming (24h grace).
        cron(instrument(prune_orphan_meal_photos_job), hour=4, minute=55),
        # Teen record-handover nudges: a member scan, so daily (not the 5-min tick).
        cron(instrument(daily_teen_handover), hour=5, minute=10),
        # Caregiver adherence-drop nudges: a supplement-intake scan, daily at 05:20.
        cron(instrument(adherence_drop_scan), hour=5, minute=20),
        # Refill alerts (supply low/out): a tracked-regimen scan, daily at 05:40.
        cron(instrument(supply_alert_scan), hour=5, minute=40),
        # Weekly caregiver-digest email (no-op except Mondays; opt-in per unit). 07:05.
        cron(instrument(caregiver_digest), hour=7, minute=5),
        # Weekly "what changed" digest email (no-op except Sundays; opt-in per unit). 18:00
        # Sunday, so it lands before the week starts and never shares a slot with the above.
        cron(instrument(weekly_digest), hour=18, minute=0),
        # Scheduled report emails — daily at 06:30, clear of the 03:00-05:10 cluster.
        cron(instrument(send_report_schedules), hour=6, minute=30),
        # Device-sealed copies (ADR-0061): lease/copy expiry and tombstoned bytes.
        cron(instrument(outward_sweep), minute={8, 23, 38, 53}),  # type: ignore[arg-type]
        # Flush yesterday's public-API usage counters into the durable rollup table
        # 04:55: clear of the 03:00-05:10 cluster.
        cron(instrument(api_usage_rollup_job), hour=4, minute=55),
        # Persist worker metrics for the observability console, every minute.
        cron(capture_worker_metrics, minute=set(range(0, 60, 1))),
        cron(instrument(sweep_key_changes_job), minute=set(range(60)), max_tries=1),
        # Security operations (no-ops unless DM_SECOPS_ENABLED).
        cron(instrument(secops_tick), minute=set(range(60)), timeout=55, max_tries=1),
        cron(instrument(secops_notify), minute=set(range(60)), timeout=55, max_tries=1),
        cron(instrument(secops_prune), hour=4, minute=5),
        cron(instrument(secops_feeds), hour={0, 6, 12, 18}, minute=33),
        *_EXTENSION_JOBS.cron_jobs,
    ]
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)


async def repair_authority_pending(ctx: dict[str, Any]) -> int:
    from app.services.authority_repair import _repair_authority_batch

    result, scanned = await _repair_authority_batch(phase="actors")
    if result["state"] == "complete" and not result["busy"]:
        result, bridges = await _repair_authority_batch(phase="bridges")
        scanned += bridges
        if result["state"] == "complete" and not result["busy"]:
            _, assistant = await _repair_authority_batch(phase="assistant")
            scanned += assistant
    return scanned


async def on_authority_repair_startup(ctx: dict[str, Any]) -> None:
    ctx["authority_repair_only"] = True
    await on_startup(ctx)


class AuthorityRepairWorkerSettings:
    job_serializer = WorkerSettings.job_serializer
    job_deserializer = WorkerSettings.job_deserializer
    redis_settings = WorkerSettings.redis_settings
    on_startup = on_authority_repair_startup
    functions = [instrument(repair_authority_pending)]
    cron_jobs = [cron(instrument(repair_authority_pending), second=0, run_at_startup=True)]
