"""Claim and complete erasure requests, retrying failures without exposing personal data."""

from __future__ import annotations

import asyncio
import datetime
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, case, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

import app.db as _db
from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction
from app.models.erasure import ErasureRequest, ErasureSideEffect
from app.models.user import User
from app.services.erasure import sweep
from app.services.erasure.outbox import STUCK_AFTER_ATTEMPTS, backoff, due_side_effects
from app.services.family_live import publish_each, share_recipients, tree_families

logger = logging.getLogger("dossiermd.erasure.engine")
HEARTBEAT_STALE = datetime.timedelta(minutes=10)
# Well inside HEARTBEAT_STALE, for a single table that takes longer than that to delete.
HEARTBEAT_EVERY = datetime.timedelta(minutes=1)
# Beats without a checkpoint before the sweep counts as hung and is left to another worker.
_MAX_IDLE_BEATS = 60
# A checkpoint waits for a beat under way, holding the family lock: give a stalled one up.
_BEAT_TIMEOUT_S = 10.0
_CLAIM = "erasure_claim"
# A sweep shows the person's place again without their name, or deletes the links to the person or
# the family, and the "Linked" badge on the other side with them.
_SWEPT = ("members", "links", "tree")


class ClaimLostError(Exception):
    """Another worker reclaimed this request: whatever this one has not committed is void."""


@dataclass
class _Claim:
    """One worker's hold on a request, named by the heartbeats it wrote: a reclaim always
    writes another. All of them count, since a commit that raised may still have landed."""

    request_id: uuid.UUID
    beats: set[datetime.datetime]
    idle_beats: int = 0
    # A checkpoint and the background heartbeat must not each miss the other's beat.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def held(self) -> ColumnElement[bool]:
        return and_(
            ErasureRequest.id == self.request_id,
            ErasureRequest.status == "running",
            ErasureRequest.heartbeat_at.in_(self.beats),
        )

    def beat(self, req: ErasureRequest) -> None:
        req.heartbeat_at = datetime.datetime.now(datetime.UTC)
        self.beats.add(req.heartbeat_at)


async def _hold_claim(session: AsyncSession) -> None:
    """Lock the request, or raise when it is no longer this worker's: one that stalled past
    HEARTBEAT_STALE must not write over its successor's run."""
    claim: _Claim = session.info[_CLAIM]
    if await session.scalar(select(ErasureRequest.id).where(claim.held()).with_for_update()):
        return
    raise ClaimLostError


async def _keep_beating(claim: _Claim) -> None:
    while True:
        await asyncio.sleep(HEARTBEAT_EVERY.total_seconds())
        async with claim.lock:
            if claim.idle_beats >= _MAX_IDLE_BEATS:
                continue
            claim.idle_beats += 1
            try:
                async with asyncio.timeout(_BEAT_TIMEOUT_S), _db.SessionLocal() as session:
                    # FOR NO KEY UPDATE passes the sweep's own foreign-key locks on the request;
                    # a stronger lock means the sweep is writing it, so this beat is not needed.
                    req = await session.scalar(
                        select(ErasureRequest)
                        .where(claim.held())
                        .with_for_update(key_share=True, skip_locked=True)
                    )
                    if req is not None:
                        claim.beat(req)
                        await session.commit()
            except Exception:  # noqa: BLE001 — the next beat, or a checkpoint, tries again
                logger.warning("erasure %s heartbeat failed", claim.request_id)


@asynccontextmanager
async def _beating(claim: _Claim) -> AsyncIterator[None]:
    task = asyncio.create_task(_keep_beating(claim))
    try:
        yield
    finally:
        async with claim.lock:  # never in the middle of a beat
            task.cancel()


def _due(now: datetime.datetime) -> ColumnElement[bool]:
    return or_(
        and_(
            ErasureRequest.status.in_(("accepted", "retrying")),
            ErasureRequest.next_attempt_at <= now,
        ),
        and_(
            ErasureRequest.status == "running", ErasureRequest.heartbeat_at < now - HEARTBEAT_STALE
        ),
    )


def _open_non_reapply(req: ErasureRequest | type[ErasureRequest]) -> ColumnElement[bool]:
    other = aliased(ErasureRequest)
    return (
        select(other.id)
        .where(
            other.status != "completed",
            other.requested_via != "reapply",
            other.scope == req.scope,
            or_(
                and_(other.scope == "family", other.target_family_id == req.target_family_id),
                and_(other.scope == "person", other.target_member_id == req.target_member_id),
                and_(other.scope == "login", other.target_user_id == req.target_user_id),
            ),
        )
        .correlate(ErasureRequest)
        .exists()
    )


async def has_due_erasure_work(session: AsyncSession, *, include_side_effects: bool = True) -> bool:
    """Use the workers' due predicates, including stale claims and failure backoff."""
    now = datetime.datetime.now(datetime.UTC)
    requests_due = select(ErasureRequest.id).where(_due(now)).exists()
    if not include_side_effects:
        return bool(await session.scalar(select(requests_due)))
    return bool(
        await session.scalar(
            select(
                or_(
                    requests_due,
                    select(ErasureSideEffect.id).where(due_side_effects(now)).exists(),
                )
            )
        )
    )


async def execute_request(session: AsyncSession, req: ErasureRequest) -> bool:
    """Return False while waiting on other requests; waiting does not count as failure."""
    if req.scope == "login":
        # Hold the parent's lock through its waiting commit; child wakes serialize after it.
        await session.execute(
            select(ErasureRequest.id).where(ErasureRequest.id == req.id).with_for_update()
        )
    if req.requested_via == "reapply":
        if (await session.execute(select(_open_non_reapply(req)))).scalar_one():
            return False

    async def checkpoint(counts: dict[str, int]) -> None:
        claim: _Claim = session.info[_CLAIM]
        async with claim.lock:
            await _hold_claim(session)
            claim.idle_beats = 0
            req.counts = dict(counts)
            claim.beat(req)
            await session.commit()

    if req.scope == "family":
        assert req.target_family_id is not None  # noqa: S101 — internal request invariant
        req.counts = await sweep.sweep_family(
            session,
            req.target_family_id,
            request_id=req.id,
            initial_counts=req.counts,
            checkpoint=checkpoint,
        )
        return True
    if req.scope == "person":
        from app.services.erasure.person import execute_person

        req.counts = await execute_person(session, req, checkpoint=checkpoint)
        return True
    if req.scope == "login":
        from app.services.erasure.login import execute_login

        return await execute_login(session, req, checkpoint=checkpoint)
    raise ValueError("unknown erasure scope")


async def run_due_erasures(
    *, now: datetime.datetime | None = None, limit: int = 20, redis: Any = None
) -> int:
    def clock() -> datetime.datetime:
        return now if now is not None else datetime.datetime.now(datetime.UTC)

    scan_at = clock()
    async with _db.SessionLocal() as session:
        ids = list(
            (
                await session.execute(
                    select(ErasureRequest.id)
                    .where(_due(scan_at))
                    .order_by(ErasureRequest.next_attempt_at, ErasureRequest.accepted_at)
                    .limit(limit)
                )
            ).scalars()
        )
    completed = 0
    for request_id in ids:
        async with _db.SessionLocal() as session:
            claim_at = clock()
            req = (
                await session.execute(
                    select(ErasureRequest)
                    .where(ErasureRequest.id == request_id, _due(claim_at))
                    .with_for_update(skip_locked=True)
                )
            ).scalar_one_or_none()
            if req is None:
                continue
            req.status, req.heartbeat_at = "running", claim_at
            await session.commit()
        async with _db.SessionLocal() as session:
            claim = session.info[_CLAIM] = _Claim(request_id, {claim_at})
            req = await session.get(ErasureRequest, request_id)
            assert req is not None  # noqa: S101 — erasure records are never deleted
            swept_before = sum((req.counts or {}).values())
            # Capture only in memory: the row will be gone after the successful commit.
            notice_email = None
            trees: list[uuid.UUID] = []
            recipients: set[uuid.UUID] = set()
            try:
                if req.scope == "login":
                    notice_email = await session.scalar(
                        select(User.email).where(User.id == req.target_user_id)
                    )
                if req.target_family_id is not None:
                    # Before the sweep deletes the links that lead to them.
                    trees = await tree_families(session, req.target_family_id)
                    recipients = await share_recipients(session, req.target_family_id)
                async with _beating(claim):
                    finished = await execute_request(session, req)
                await _hold_claim(session)
                if finished:
                    req.status, req.completed_at, req.last_error = "completed", clock(), None
                    # A closing login may link a reused child after this worker loaded it.
                    parent_id = (
                        select(ErasureRequest.parent_id)
                        .where(ErasureRequest.id == req.id)
                        .scalar_subquery()
                    )
                    await session.execute(
                        update(ErasureRequest)
                        .where(
                            ErasureRequest.id == parent_id,
                            ErasureRequest.status.not_in(("completed", "stuck")),
                        )
                        .values(next_attempt_at=clock())
                        .execution_options(synchronize_session=False)
                    )
                    await record_audit(
                        session,
                        actor_type=ActorType.worker,
                        actor_id="reapply" if req.requested_via == "reapply" else "erasure",
                        action=AuditAction.erasure_complete,
                        family_id=req.target_family_id,
                        resource=f"erasure:{req.id}",
                        reason=f"scope={req.scope}",
                    )
                    await session.commit()
            except ClaimLostError:
                await session.rollback()
                logger.warning("erasure %s was reclaimed by another worker", request_id)
                continue
            except Exception as exc:  # noqa: BLE001 — fixed error code, durable retry
                await session.rollback()
                try:
                    await _hold_claim(session)
                except ClaimLostError:
                    logger.warning("erasure %s was reclaimed by another worker", request_id)
                    continue
                req = await session.get(ErasureRequest, request_id)
                assert req is not None  # noqa: S101 — erasure records are never deleted
                # Only failures in a row that delete nothing lead to "stuck": a long sweep waits
                # for a busy family's lock at every table, and each wait can time out.
                progressed = sum((req.counts or {}).values()) > swept_before
                req.attempts = 1 if progressed else req.attempts + 1
                req.last_error = f"{type(exc).__name__}: erasure step failed"[:200]
                req.status = "stuck" if req.attempts >= STUCK_AFTER_ATTEMPTS else "retrying"
                req.next_attempt_at = clock() + backoff(req.attempts)
                req.heartbeat_at = None
                logger.warning("erasure %s failed (attempt %d)", req.id, req.attempts)
                await session.commit()
                continue
            finally:
                # Every way out, a lost claim and a shutdown included: this attempt may have
                # deleted the links already, and the next one can't follow them.
                await publish_each(redis, trees, *_SWEPT)
                # A hereditary condition that stays with the person's place can be read again.
                await publish_each(redis, recipients, "shares")
            if not finished:
                req.status, req.heartbeat_at = "accepted", None
                retry_at = clock() + datetime.timedelta(minutes=1)
                if req.scope == "login":
                    child = aliased(ErasureRequest)
                    waiting: ColumnElement[bool] = (
                        select(child.id)
                        .where(child.parent_id == req.id, child.status != "completed")
                        .exists()
                    )
                    if req.requested_via == "reapply":
                        waiting = or_(waiting, _open_non_reapply(req))
                    # Recheck atomically too: SQLite does not enforce the parent row lock.
                    await session.execute(
                        update(ErasureRequest)
                        .where(ErasureRequest.id == req.id)
                        .values(next_attempt_at=case((waiting, retry_at), else_=clock()))
                    )
                else:
                    req.next_attempt_at = retry_at
                await session.commit()
                continue
            if notice_email is not None:
                from app.services.erasure.login import send_completion_notice

                await send_completion_notice(notice_email, request_id)
            completed += 1
    return completed
