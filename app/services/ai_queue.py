"""Durable, prioritised queue for AI work (document parsing / OCR).

The queue is the ``ai_jobs`` table — the row is committed in the same transaction as
the work it describes (e.g. the uploaded document), so queued AI work survives a
Redis flush/restart. ARQ only *wakes* the worker (``ai_queue_wake``); the 5-minute
``ai_queue_sweep`` cron is the durability backstop that re-drains anything a lost
wake-up left behind and requeues jobs orphaned by a worker crash.

Claiming is ``FOR UPDATE SKIP LOCKED`` ordered by ``(priority, created_at)``, so
several workers drain concurrently without double-claiming, lower priority values
first: priority is stamped at enqueue (0 for a family the entitlement provider puts
first, 100 otherwise). Without such a provider every family enqueues at the same
priority, so the queue is plain FIFO.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import CursorResult, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.extensions import entitlements
from app.models.ai_job import AiJob
from app.realtime import publish_change
from app.services.documents import parse_document
from app.services.inbound_mail.constants import KIND_INBOUND_MAIL
from app.tasks import DOCUMENT_PARSER_PRINCIPAL

logger = logging.getLogger("mm.ai_queue")

KIND_PARSE_DOCUMENT = "parse_document"
KIND_EXPLAIN_RECORD = "explain_record"


@dataclass(frozen=True)
class AiJobClaim:
    job_id: uuid.UUID
    attempt: int


STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"

PRIORITY_PREMIUM = 0
PRIORITY_FREE = 100

#: attempts is bumped at claim; a job that has been claimed this many times and
#: still failed (or whose worker died) stays failed.
MAX_ATTEMPTS = 3
_RETRY_BACKOFF = datetime.timedelta(seconds=60)
#: A running job older than this is presumed orphaned by a worker crash/redeploy.
#: Generous — OCR of a large scan can legitimately take minutes.
STALE_RUNNING_AFTER = datetime.timedelta(minutes=30)


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


async def ai_job_priority(session: AsyncSession, family_id: uuid.UUID) -> int:
    """Families the entitlement provider puts first come first; everyone equal otherwise."""
    first = await entitlements().jobs_first(session, family_id)
    return PRIORITY_PREMIUM if first else PRIORITY_FREE


#: Payload keys that carry a sealed worker ticket (``DK_Standard`` and, for a parse, the
#: ingest seed, under the worker epoch key). They are needed only while the job can still run.
TICKET_PAYLOAD_KEYS = ("_worker_ticket", "_ticket_family_id")

#: Jobs that ended because the family's keys were not available to the worker, by kind.
LOCKED_JOB_COUNTS: dict[str, int] = {}


def scrub_ticket(payload: dict[str, Any] | None) -> dict[str, Any]:
    """``payload`` without its worker ticket — what a job that can no longer run stores."""
    return {k: v for k, v in (payload or {}).items() if k not in TICKET_PAYLOAD_KEYS}


def _locked_code(exc: BaseException) -> str | None:
    """The reason a job cannot run for want of family keys, or None for any other failure.

    A 428 from the crypto boundary (``vault_locked`` and its siblings) or a worker ticket that
    cannot be opened. Retrying cannot help: the stored ticket is the only key the job has.
    """
    from fastapi import HTTPException

    from app.security.worker_ticket import WorkerTicketError, WorkerTicketStoreUnavailable

    if isinstance(exc, WorkerTicketStoreUnavailable):
        # The ticket ledger was unreachable, not the ticket unusable: an ordinary failure,
        # retried with backoff under MAX_ATTEMPTS (the stored ticket is still there).
        return None
    if isinstance(exc, WorkerTicketError):
        return "ticket_unusable"
    if isinstance(exc, HTTPException) and exc.status_code == 428:
        detail = exc.detail
        code = detail.get("code") if isinstance(detail, dict) else None
        return code if isinstance(code, str) else "vault_locked"
    return None


def _ai_job_resource_id(kind: str, payload: dict[str, Any]) -> uuid.UUID | None:
    if kind == KIND_PARSE_DOCUMENT and "document_id" in payload:
        return uuid.UUID(str(payload["document_id"]))
    if kind == KIND_EXPLAIN_RECORD and "explanation_id" in payload:
        return uuid.UUID(str(payload["explanation_id"]))
    if kind == KIND_INBOUND_MAIL and "message_id" in payload:
        return uuid.UUID(str(payload["message_id"]))
    return None


async def enqueue_ai_job(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    kind: str,
    payload: dict[str, Any],
) -> AiJob:
    """Add the durable queue row (flushed, not committed — it rides the caller's
    transaction, so a rolled-back request never leaves an orphan job)."""
    if (
        kind in (KIND_PARSE_DOCUMENT, KIND_EXPLAIN_RECORD, KIND_INBOUND_MAIL)
        and "_worker_ticket" not in payload
    ):
        from app.security.grant_context import peek_vault_bundle_for_family
        from app.security.worker_ticket import ensure_sealing_key, seal_vault_ticket

        bundle = peek_vault_bundle_for_family(family_id)
        if bundle is not None:
            try:
                # Raises when no worker could open the ticket: the caller's request fails and
                # no job is queued, instead of a job that is silently dropped later.
                await ensure_sealing_key()
                ticket = seal_vault_ticket(
                    bundle,
                    purpose=kind,
                    resource_id=_ai_job_resource_id(kind, payload),
                    allow_private=False,
                )
                payload = {
                    **payload,
                    "_worker_ticket": ticket,
                    "_ticket_family_id": str(family_id),
                }
            finally:
                bundle.zeroize()
    job = AiJob(
        family_id=family_id,
        kind=kind,
        payload=payload,
        priority=await ai_job_priority(session, family_id),
    )
    session.add(job)
    await session.flush()
    return job


async def claim_next_ai_job(
    session: AsyncSession, now: datetime.datetime | None = None, *, job_id: uuid.UUID | None = None
) -> AiJob | None:
    """Claim the next due job (priority, then age) and mark it running. SKIP LOCKED
    keeps concurrent drains from double-claiming; caller owns the commit."""
    now = now or _utcnow()
    query = select(AiJob).where(AiJob.status == STATUS_QUEUED, AiJob.scheduled_at <= now)
    if job_id is not None:
        query = query.where(AiJob.id == job_id)
    job = (
        await session.execute(
            query.order_by(AiJob.priority, AiJob.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
    ).scalar_one_or_none()
    if job is None:
        return None
    job.status = STATUS_RUNNING
    job.started_at = now
    job.attempts += 1
    return job


async def run_ai_job(
    session: AsyncSession,
    kind: str,
    payload: dict[str, Any],
    redis: Any | None = None,
    claim: AiJobClaim | None = None,
    *,
    immediate: bool = False,
) -> str | None:
    """Execute one job's work in the given session. Returns a small result string
    (the parse status) for the post-run follow-through; raises on failure.

    ``redis`` is threaded through purely for the burst OCR worker's create/destroy lock
    (an extension, see ``app/extensions.py``) — the parse itself never needs it."""
    from app.security.grant_context import peek_vault_bundle_for_family
    from app.security.worker_ticket import (
        WorkerEpochUnavailable,
        ensure_sealing_key,
        seal_vault_ticket,
        stash_reindex_ticket,
        worker_vault_ticket,
    )

    ticket = payload.get("_worker_ticket")
    ticket_fid_raw = payload.get("_ticket_family_id")
    ticket_fid = uuid.UUID(str(ticket_fid_raw)) if ticket_fid_raw else uuid.UUID(int=0)
    res_id = _ai_job_resource_id(kind, payload)

    # The ticket came out of ``ai_jobs.payload``: its opens are counted and it is burned
    # cluster-wide (Redis), so a second worker replaying the stored row is refused.
    async with worker_vault_ticket(
        ticket if isinstance(ticket, str) else None,
        purpose=kind,
        family_id=ticket_fid,
        resource_id=res_id,
        redis=redis,
    ):
        if kind == KIND_EXPLAIN_RECORD:
            from app.services.record_explanations.worker import run_explanation_job

            return await run_explanation_job(session, uuid.UUID(payload["explanation_id"]), claim)
        if kind == KIND_INBOUND_MAIL:
            from app.services.inbound_mail.process import process_inbound_message

            return await process_inbound_message(
                session, uuid.UUID(payload["message_id"]), redis, claim=claim
            )
        if kind == KIND_PARSE_DOCUMENT:
            status = await parse_document(
                session,
                uuid.UUID(payload["document_id"]),
                DOCUMENT_PARSER_PRINCIPAL,
                redis,
                claim=claim,
                immediate=immediate,
                retry_transient=claim is None or claim.attempt < MAX_ATTEMPTS,
                # Keyed jobs carry their content version; legacy rows have none.
                expected_version=(
                    int(payload["content_version"]) if "content_version" in payload else None
                ),
            )
            if status.value == "parsed" and ticket_fid_raw:
                active = peek_vault_bundle_for_family(ticket_fid)
                if active is not None:
                    try:
                        await ensure_sealing_key()
                        rticket = seal_vault_ticket(active, purpose="reindex", allow_private=False)
                        await stash_reindex_ticket(redis, ticket_fid, rticket)
                    except WorkerEpochUnavailable:
                        # The parse itself is done; only the follow-up reindex has no key.
                        logger.warning(
                            "reindex ticket not sealed: no worker epoch key family=%s", ticket_fid
                        )
                    finally:
                        active.zeroize()
            return status.value
    raise ValueError(f"unknown ai job kind: {kind}")


async def process_next_ai_job(
    session_factory: Callable[[], AsyncSession],
    *,
    redis: Any | None = None,
    now: datetime.datetime | None = None,
    job_id: uuid.UUID | None = None,
    immediate: bool = False,
) -> bool:
    """Claim and run ONE queued job; returns whether one was processed. The claim
    commits before the work runs (crash → the stale-running sweep requeues it); a
    failed run goes back to queued with backoff until MAX_ATTEMPTS, then failed.
    A job's failure never raises — the drain loop must survive any single job."""
    async with session_factory() as session:
        job = await claim_next_ai_job(session, now=now, job_id=job_id)
        if job is None:
            return False
        job_id, family_id = job.id, job.family_id
        kind, payload, attempts = job.kind, dict(job.payload or {}), job.attempts
        await session.commit()

    # Ownership fence for every terminal write: the stale-running sweep can hand a
    # >30-min job to another worker while this one is merely slow, so finish/fail only
    # when the row still carries THIS claim (status running + our attempts snapshot) —
    # a superseded worker must never clobber the new claimant's row, resurrect a DONE
    # row, or bypass the retry cap.
    _fence = update(AiJob).where(
        AiJob.id == job_id, AiJob.status == STATUS_RUNNING, AiJob.attempts == attempts
    )
    try:
        async with session_factory() as session:
            result = (
                await run_ai_job(
                    session,
                    kind,
                    payload,
                    redis,
                    claim=AiJobClaim(job_id, attempts),
                    **({"immediate": True} if immediate and kind == KIND_PARSE_DOCUMENT else {}),
                )
                if kind in (KIND_EXPLAIN_RECORD, KIND_INBOUND_MAIL, KIND_PARSE_DOCUMENT)
                else await run_ai_job(session, kind, payload, redis)
            )
            parse_failed = kind == KIND_PARSE_DOCUMENT and result == "failed"
            won = await session.execute(
                _fence.values(
                    status=STATUS_FAILED if parse_failed else STATUS_DONE,
                    error="parse_failed" if parse_failed else None,
                    # Terminal: the sealed ticket has no further use and must not linger.
                    payload=scrub_ticket(payload),
                )
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001 — record + retry/fail, keep draining
        from app.security.kms import KMSBusy

        busy = exc if isinstance(exc, KMSBusy) else None
        locked = _locked_code(exc)
        if locked is not None:
            # The family's keys are not available to this worker (a locked vault, or a ticket
            # that cannot be opened). An explicit, counted, terminal outcome — never a silent
            # drop, and never retried: the stored ticket is the only key the job has.
            error = locked
            LOCKED_JOB_COUNTS[kind] = LOCKED_JOB_COUNTS.get(kind, 0) + 1
            logger.warning(
                "ai job skipped: family keys unavailable kind=%s id=%s family=%s reason=%s",
                kind,
                job_id,
                family_id,
                locked,
            )
        elif busy is not None:
            # Recognised BEFORE any kind's conversion, so a key-service refusal is
            # never a provider failure, a failed parse or arbitrary exception text. Same
            # claim fence and MAX_ATTEMPTS bound; the wait is at least the server's.
            error = "kms_busy"
            logger.warning("ai job busy kind=%s id=%s try=%s code=kms_busy", kind, job_id, attempts)
        elif kind == KIND_EXPLAIN_RECORD:
            from app.schemas.record_explanations import ExplanationReason
            from app.services.record_explanations.sources import ExplanationUnavailable

            code = exc.code if isinstance(exc, ExplanationUnavailable) else "provider_unavailable"
            error = code if code in {r.value for r in ExplanationReason} else "cancelled"
            logger.warning(
                "ai job failed kind=%s id=%s try=%s code=%s", kind, job_id, attempts, error
            )
        elif kind == KIND_INBOUND_MAIL:
            error = type(exc).__name__
            logger.warning(
                "ai job failed kind=%s id=%s try=%s err=%s", kind, job_id, attempts, error
            )
        else:
            error = str(exc)[:500]
            logger.warning(
                "ai job failed kind=%s id=%s try=%s", kind, job_id, attempts, exc_info=True
            )
        terminal = (
            locked is not None
            or attempts >= MAX_ATTEMPTS
            or (kind == KIND_EXPLAIN_RECORD and error == "model_context_limit")
        )
        if terminal:
            values = {
                "status": STATUS_FAILED,
                "error": error,
                "payload": scrub_ticket(payload),
            }
        else:
            backoff = _RETRY_BACKOFF * attempts
            if busy is not None:
                backoff = max(backoff, datetime.timedelta(seconds=busy.retry_after_seconds))
            values = {
                "status": STATUS_QUEUED,
                "scheduled_at": _utcnow() + backoff,
                "error": error,
            }
        try:
            async with session_factory() as session:
                won_failure = await session.execute(_fence.values(**values))
                if (
                    kind == KIND_EXPLAIN_RECORD
                    and cast(CursorResult[Any], won_failure).rowcount
                    and (attempts >= MAX_ATTEMPTS or locked is not None)
                ):
                    await _fail_explanation(
                        session,
                        family_id,
                        payload,
                        "provider_unavailable" if busy is not None or locked is not None else error,
                    )
                if (
                    kind == KIND_INBOUND_MAIL
                    and cast(CursorResult[Any], won_failure).rowcount
                    and (attempts >= MAX_ATTEMPTS or locked is not None)
                ):
                    await _fail_inbound(session, family_id, payload)
                if (
                    kind == KIND_PARSE_DOCUMENT
                    and terminal
                    and cast(CursorResult[Any], won_failure).rowcount
                ):
                    await _fail_parse(session, family_id, payload)
                await session.commit()
        except Exception as recording_exc:  # noqa: BLE001 — the stale sweep is the backstop
            # and the drain loop must survive any single job (its documented contract).
            if kind == KIND_INBOUND_MAIL:
                logger.warning(
                    "could not record ai job failure id=%s err=%s",
                    job_id,
                    type(recording_exc).__name__,
                )
            else:
                logger.warning(
                    "could not record ai job failure id=%s",
                    job_id,
                    exc_info=kind != KIND_EXPLAIN_RECORD,
                )
        if kind == KIND_EXPLAIN_RECORD:
            await publish_change(redis, family_id, "record-explanations")
        if kind == KIND_INBOUND_MAIL:
            await publish_change(redis, family_id, "inbox")
        if kind == KIND_PARSE_DOCUMENT and terminal:
            await publish_change(redis, family_id, "documents")
        return True
    if cast(CursorResult[Any], won).rowcount:
        await _after_job(redis, family_id, kind, result)
    return True


async def _after_job(
    redis: Any | None, family_id: uuid.UUID, kind: str, result: str | None
) -> None:
    """Post-run follow-through (mirrors the legacy ``parse_document_job``): announce the
    parse-status change to open clients and reindex so the fresh text is searchable now.
    Best-effort — the nightly reindex is the backstop."""
    if kind == KIND_EXPLAIN_RECORD:
        await publish_change(redis, family_id, "record-explanations")
        return
    if redis is None or kind != KIND_PARSE_DOCUMENT:
        return
    await publish_change(redis, family_id, "documents")
    if result == "parsed":
        try:
            # Fixed _job_id + a small defer: concurrent parses of the same family
            # coalesce into one reindex (reindex_family_job is keep_result=0).
            await redis.enqueue_job(
                "reindex_family_job",
                str(family_id),
                _job_id=f"reindex:{family_id}",
                _defer_by=datetime.timedelta(seconds=10),
            )
        except Exception:  # noqa: BLE001 — nightly reindex is the backstop
            logger.debug("reindex enqueue failed", exc_info=True)


async def requeue_stale_ai_jobs(session: AsyncSession, now: datetime.datetime | None = None) -> int:
    """Requeue running jobs whose worker died mid-run (or fail them once out of
    attempts). Called by the sweep cron; caller owns the commit."""
    now = now or _utcnow()
    cutoff = now - STALE_RUNNING_AFTER
    rows = list(
        (
            await session.execute(
                select(AiJob)
                .where(AiJob.status == STATUS_RUNNING, AiJob.started_at < cutoff)
                .order_by(AiJob.id)
                .with_for_update(skip_locked=True)
            )
        ).scalars()
    )
    for job in rows:
        if job.attempts >= MAX_ATTEMPTS:
            job.status = STATUS_FAILED
            job.payload = scrub_ticket(job.payload)
            if job.kind == KIND_INBOUND_MAIL:
                job.error = job.error or "WorkerLost"
            else:
                job.error = job.error or (
                    "provider_unavailable"
                    if job.kind == KIND_EXPLAIN_RECORD
                    else "worker died mid-run"
                )
            if job.kind == KIND_EXPLAIN_RECORD:
                await _fail_explanation(session, job.family_id, job.payload, job.error)
            if job.kind == KIND_INBOUND_MAIL:
                await _fail_inbound(session, job.family_id, job.payload)
            if job.kind == KIND_PARSE_DOCUMENT:
                await _fail_parse(session, job.family_id, job.payload)
        else:
            job.status = STATUS_QUEUED
            job.scheduled_at = now
    return len(rows)


async def scrub_stale_tickets(session: AsyncSession, now: datetime.datetime | None = None) -> int:
    """Remove worker tickets that can no longer be used from ``ai_jobs.payload``.

    The backstop for the terminal writes above (a row finished by another path, e.g. a
    superseded legacy parse) and for a job still queued after its ticket's lifetime: a ticket
    is sealed when the job is enqueued and lives ``VAULT_TICKET_TTL_SECONDS``, so one on a
    finished row, or on a row older than that, opens nothing and only prolongs the exposure of
    the key material sealed in it. Called by the sweep cron; caller owns the commit.
    """
    from app.security.worker_ticket import VAULT_TICKET_TTL_SECONDS

    now = now or _utcnow()
    expired = now - datetime.timedelta(seconds=VAULT_TICKET_TTL_SECONDS)
    rows = list(
        (
            await session.execute(
                select(AiJob)
                .where(
                    AiJob.payload["_worker_ticket"].as_string().is_not(None),
                    (AiJob.status.in_((STATUS_DONE, STATUS_FAILED))) | (AiJob.updated_at < expired),
                )
                .order_by(AiJob.id)
                .limit(500)
                .with_for_update(skip_locked=True)
            )
        ).scalars()
    )
    for job in rows:
        job.payload = scrub_ticket(job.payload)
    return len(rows)


async def _fail_explanation(
    session: AsyncSession, family_id: uuid.UUID, payload: dict[str, Any], reason: str
) -> None:
    """Job→artifact only: sweep already holds the job, so NEVER take a family lock.

    Each new generation is a new artifact/id; active states fence completed or invalidated
    artifacts. No encrypted field/token is changed by the operational terminal transition.
    """
    from app.models.record_explanation import RecordExplanation
    from app.services.record_explanations import metrics

    try:
        explanation_id = uuid.UUID(payload["explanation_id"])
    except (KeyError, TypeError, ValueError):
        return
    changed = await session.execute(
        update(RecordExplanation)
        .where(
            RecordExplanation.id == explanation_id,
            RecordExplanation.family_id == family_id,
            RecordExplanation.state.in_(["queued", "working"]),
        )
        .values(state="failed", safe_reason=reason)
    )

    if cast(CursorResult[Any], changed).rowcount:
        await metrics.transition(session, explanation_id, metrics.Outcome.failed, reason)


async def _fail_parse(session: AsyncSession, family_id: uuid.UUID, payload: dict[str, Any]) -> None:
    """Job→document only: the document stops saying it is being read, and offers a retry."""
    from app.models.document import Document, ParseStatus

    try:
        document_id = uuid.UUID(payload["document_id"])
        version = int(payload["content_version"])
    except (KeyError, TypeError, ValueError):
        return
    await session.execute(
        update(Document)
        .where(
            Document.id == document_id,
            Document.content_version == version,  # a newer read may be queued
            Document.family_id == family_id,
            Document.parse_status == ParseStatus.pending,
        )
        .values(parse_status=ParseStatus.failed)
    )


async def _fail_inbound(
    session: AsyncSession, family_id: uuid.UUID, payload: dict[str, Any]
) -> None:
    """Job→item only: the caller already holds the queue row; no family lock needed."""
    from app.services.inbound_mail.process import mark_failed

    try:
        message_id = uuid.UUID(payload["message_id"])
    except (KeyError, TypeError, ValueError):
        return
    await mark_failed(session, family_id=family_id, message_id=message_id)
