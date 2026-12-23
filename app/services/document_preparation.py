"""Stored-extraction previews and explicit document preparation.

A review preview (``/extract``, ``/lab-extract``) is a read: it uses the text the parser
already stored and never fetches the original file, runs a parser/OCR/model or queues work.
A document with no stored text answers a typed 409 (:func:`extraction_not_ready`); the user
then prepares it explicitly through ``/reparse``, which queues ONE durable job per document
content version (:func:`enqueue_document_parse`).
"""

from __future__ import annotations

import datetime
import logging
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import case, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_job import AiJob
from app.models.document import Document, ParseStatus
from app.schemas.foreground import EXTRACTION_NOT_READY_CODE, EXTRACTION_NOT_READY_MESSAGE

logger = logging.getLogger("mm.document_preparation")

#: Same small defer as the dispatcher's committed follow-ups (app/tasks.py ``_DEFER``).
_WAKE_DEFER = datetime.timedelta(seconds=3)


def extraction_not_ready() -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT,
        {"code": EXTRACTION_NOT_READY_CODE, "message": EXTRACTION_NOT_READY_MESSAGE},
    )


def stored_extraction_missing(
    stored: bytes | None, parse_status: ParseStatus | None, metadata: bytes | None
) -> bool:
    """NULL text is missing, EXCEPT the parser's own empty result: it stores no ciphertext,
    marks the document ``skipped`` AND always writes extraction metadata
    (``apply_document_parse``) — an available, empty extraction. The A5 policy-denied mark
    and a portable import also write NULL + skipped but never ran the parser (no metadata),
    so they still need preparation. An encrypted ``""`` is available too."""
    return stored is None and (parse_status is not ParseStatus.skipped or metadata is None)


def parse_dedup_key(document: Document, version: int) -> str:
    """``parse_document:<document UUID>:<content version>`` — opaque ids only, no PHI."""
    return f"parse_document:{document.id}:{int(version)}"


async def _resolve_parse_worker_ticket(document: Document, redis: Any | None) -> str | None:
    from app.security.grant_context import peek_vault_bundle_for_family
    from app.security.worker_ticket import (
        WorkerTicketError,
        ensure_sealing_key,
        pop_deferred_parse_ticket,
        seal_vault_ticket,
    )

    bundle = peek_vault_bundle_for_family(document.family_id)
    if bundle is not None:
        try:
            await ensure_sealing_key()
            return seal_vault_ticket(
                bundle,
                purpose="parse_document",
                resource_id=document.id,
                allow_private=False,
            )
        finally:
            bundle.zeroize()
    try:
        return await pop_deferred_parse_ticket(redis, document.id)
    except WorkerTicketError:
        # Redis is away. A finished scan still counts; without its keys the read ends as failed
        # and the person can ask for it again.
        logger.warning("no parse ticket for document %s: redis unavailable", document.id)
        return None


async def enqueue_document_parse(
    session: AsyncSession, document: Document, *, redis: Any | None = None
) -> tuple[AiJob, bool]:
    """Queue (or reuse) the ONE parse job for this document's current content version.

    Returns ``(job, newly_queued)``. ``newly_queued`` is True for a fresh row or a retry in
    place (failed, or done-without-output, → queued under the row lock); a queued or running
    job for the same version is returned untouched, so a duplicate request resets nothing.
    A done job that produced output can never match: its apply bumped the version, so the
    current version gets a new key. Rides the caller's transaction: no commit, no
    parsing. ``redis`` is used only to take the ticket an upload left there: a worker that
    finished the scan must pass it, a request has its own. Callers hold the family lock; the
    unique ``dedup_key`` index is the backstop, so a concurrent producer re-reads the winner
    instead of adding a second row.
    """
    from app.services.ai_queue import STATUS_DONE, STATUS_FAILED, STATUS_QUEUED

    await session.flush()  # a new upload's row exists and carries its default version
    version = (
        await session.scalar(select(Document.content_version).where(Document.id == document.id))
        or 1
    )
    ticket = await _resolve_parse_worker_ticket(document, redis)
    key = parse_dedup_key(document, version)
    job = await _keyed_job(session, key)
    if job is None:
        adopted = await _adopt_legacy_job(session, document, version, key, ticket=ticket)
        if adopted is not None:
            return adopted, False
        return await _insert_keyed_job(session, document, version, key, ticket=ticket)
    if ticket is not None:
        job.payload = {
            **(job.payload or {}),
            "_worker_ticket": ticket,
            "_ticket_family_id": str(document.family_id),
        }
    # A done row at the CURRENT version applied no output (a successful apply always bumps
    # the version — e.g. a policy-denied skip or a vanished snapshot), so it is retried in
    # place like a failed one; otherwise Prepare would be a silent, uncleared no-op.
    if job.status in (STATUS_FAILED, STATUS_DONE):
        job.status = STATUS_QUEUED
        job.attempts = 0
        job.error = None
        job.scheduled_at = _utcnow()
        job.started_at = None
        return job, True
    return job, False


async def wake_document_queue(pool: Any | None) -> None:
    """Best-effort post-commit wake. A lost wake is recovered by ``ai_queue_sweep``; the
    parser never runs in the request instead."""
    if pool is None:
        return
    try:
        await pool.enqueue_job("ai_queue_wake", _defer_by=_WAKE_DEFER)
    except Exception as exc:  # noqa: BLE001 - the committed row is the durable queue
        logger.warning("document preparation wake failed (%s); sweep recovers", type(exc).__name__)


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


async def _keyed_job(session: AsyncSession, key: str) -> AiJob | None:
    return await session.scalar(
        select(AiJob)
        .where(AiJob.dedup_key == key)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def _adopt_legacy_job(
    session: AsyncSession,
    document: Document,
    version: int,
    key: str,
    *,
    ticket: str | None = None,
) -> AiJob | None:
    """First keyed request for a document with pre-D1 active rows: adopt one (running first,
    then the oldest queued) and retire the other queued duplicates in one UPDATE."""
    from app.services.ai_queue import (
        KIND_PARSE_DOCUMENT,
        STATUS_DONE,
        STATUS_QUEUED,
        STATUS_RUNNING,
    )

    legacy = (
        AiJob.kind == KIND_PARSE_DOCUMENT,
        AiJob.family_id == document.family_id,
        AiJob.dedup_key.is_(None),
        AiJob.payload["document_id"].as_string() == str(document.id),
    )
    adopted = await session.scalar(
        select(AiJob)
        .where(*legacy, AiJob.status.in_((STATUS_QUEUED, STATUS_RUNNING)))
        .order_by(case((AiJob.status == STATUS_RUNNING, 0), else_=1), AiJob.created_at, AiJob.id)
        .limit(1)
        .with_for_update()
    )
    if adopted is None:
        return None
    adopted.dedup_key = key
    payload: dict[str, Any] = {"document_id": str(document.id), "content_version": int(version)}
    if ticket is not None:
        payload["_worker_ticket"] = ticket
        payload["_ticket_family_id"] = str(document.family_id)
    adopted.payload = payload
    await session.execute(
        update(AiJob)
        .where(*legacy, AiJob.status == STATUS_QUEUED, AiJob.id != adopted.id)
        # Every matched row is this document's; a retired row keeps no worker ticket.
        .values(
            status=STATUS_DONE,
            error="superseded",
            payload={"document_id": str(document.id)},
        )
        .execution_options(synchronize_session="fetch")
    )
    return adopted


async def _insert_keyed_job(
    session: AsyncSession,
    document: Document,
    version: int,
    key: str,
    *,
    ticket: str | None = None,
) -> tuple[AiJob, bool]:
    from app.services.ai_queue import KIND_PARSE_DOCUMENT, ai_job_priority

    payload: dict[str, Any] = {"document_id": str(document.id), "content_version": int(version)}
    if ticket is not None:
        payload["_worker_ticket"] = ticket
        payload["_ticket_family_id"] = str(document.family_id)
    job = AiJob(
        family_id=document.family_id,
        kind=KIND_PARSE_DOCUMENT,
        payload=payload,
        dedup_key=key,
        priority=await ai_job_priority(session, document.family_id),
    )
    if session.get_bind().dialect.name != "postgresql":
        # The single-connection SQLite harness cannot race, and pysqlite's RELEASE of a
        # savepoint opened outside a transaction would commit the caller's work early.
        session.add(job)
        await session.flush()
        return job, True
    try:
        async with session.begin_nested():
            session.add(job)
    except IntegrityError:
        winner = await _keyed_job(session, key)
        if winner is None:
            raise
        return winner, False
    return job, True
