"""Durable ends for recovery-service holds the api has let go of.

Whenever the api discards its own reference to a 72-hour recovery-service hold (a cancelled
reset hold, a discarded released-escrow grant, a finished reset), the recovery service must
hear about it: otherwise it keeps mailing the owner that their keys will be released, keeps
their address and wrapped bundles, and a released hold left open refuses every new escrow
start until its own sweep. The end is recorded on the login row in the SAME transaction that
discards the reference (``queue_hold_end``, account locked) and sent after the commit, with no
transaction or lock held (``send_hold_ends``): at once by the caller, and every minute by the
``release_password_reset_holds`` cron until the recovery service acknowledges it.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User

logger = logging.getLogger("dossiermd.recovery_hold_cancels")

HoldEnd = Literal["cancel", "complete"]
_KEEP = 32  # entries kept per login; each names a distinct hold
_BATCH = 100
_FINAL_REFUSALS = (400, 410, 422)  # the service's own answer about this hold id
_BATCH_BUDGET_S = 20.0  # the minute cron shares its slot with the reset releases
# The erasure outbox's policy: a failed send waits 1 minute, doubling to 60; after 12
# attempts the entry stays stored (for an operator) but the cron no longer sends it.
_BACKOFF_MIN_S = 60
_BACKOFF_MAX_S = 3600
_MAX_ATTEMPTS = 12


def queue_hold_end(
    user: User, hold_id: UUID | str | None, *, reason: str, op: HoldEnd = "cancel"
) -> None:
    """The account is locked: record that recovery-service hold ``hold_id`` must end. A
    ``complete`` (the reset it released for is done: delete the row) supersedes a cancel."""
    if hold_id is None:
        return
    try:
        hid = str(UUID(str(hold_id)))
    except ValueError:
        return
    pending = [e for e in (user.pending_hsm_cancels or []) if isinstance(e, dict)]
    for i, entry in enumerate(pending):
        if entry.get("hold_id") == hid:
            if op == "complete" and entry.get("op") != "complete":
                # A NEW dict: mutating the loaded one in place leaves the JSON column
                # equal to its committed value, and no UPDATE is written.
                pending[i] = {**entry, "op": "complete"}
                user.pending_hsm_cancels = pending
            return
    pending.append({"hold_id": hid, "op": op, "reason": reason[:40]})
    for dropped in pending[:-_KEEP]:
        logger.warning("recovery_hsm.hold_end_dropped hold_id=%s", dropped.get("hold_id"))
    user.pending_hsm_cancels = pending[-_KEEP:]


def _due(entry: dict[str, Any], now: datetime) -> bool:
    """The batch sends an entry only below the attempt cap and once its backoff has passed."""
    if int(entry.get("attempts") or 0) >= _MAX_ATTEMPTS:
        return False
    next_at = entry.get("next_at")
    try:
        return next_at is None or datetime.fromisoformat(str(next_at)) <= now
    except ValueError:
        return True


def _after_failure(entry: dict[str, Any], now: datetime) -> dict[str, Any]:
    attempts = int(entry.get("attempts") or 0) + 1
    wait = min(_BACKOFF_MIN_S * 2 ** (attempts - 1), _BACKOFF_MAX_S)
    if attempts == _MAX_ATTEMPTS:
        logger.warning("recovery_hsm.hold_end_stuck hold_id=%s", entry.get("hold_id"))
    return {**entry, "attempts": attempts, "next_at": (now + timedelta(seconds=wait)).isoformat()}


async def _send(entry: dict[str, Any]) -> bool:
    """True once the recovery service has the end (or can never take it)."""
    from app.services.recovery_hsm_client import get_recovery_hsm_client

    hold_id = str(entry.get("hold_id"))
    try:
        if entry.get("op") == "complete":
            await get_recovery_hsm_client().complete_hold(hold_id)
        else:
            await get_recovery_hsm_client().cancel_hold(
                hold_id, reason=str(entry.get("reason") or "superseded")
            )
        return True
    except ValueError:
        return True  # not a hold id: nothing to send, ever
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code in _FINAL_REFUSALS:
            # Refused for good; retrying cannot change the answer. A 401/403/404 is NOT
            # this: it means a wrong token or address, and the hold is still open.
            logger.warning("recovery_hsm.hold_end_refused hold_id=%s status=%d", hold_id, code)
            return True
        logger.warning("recovery_hsm.hold_end_failed hold_id=%s status=%d", hold_id, code)
        return False
    except Exception:  # noqa: BLE001 - retried by the minute cron
        logger.warning("recovery_hsm.hold_end_failed hold_id=%s", hold_id)
        return False


async def send_hold_ends(session: AsyncSession, *, user_id: UUID | None = None) -> int:
    """Send queued hold ends (one login's, or a batch). Ends the session's transaction first:
    every recovery-service call runs with no transaction or lock held, and each login's
    acknowledged entries are then removed under its row lock in a short transaction of
    their own. Returns how many ends were acknowledged. Never raises: the caller's own work
    is already committed, and whatever is left is retried by the minute cron."""
    await session.rollback()
    try:
        return await _send_hold_ends(session, user_id)
    except Exception as exc:  # noqa: BLE001 - the ends stay queued
        await session.rollback()
        logger.warning("recovery_hsm.hold_ends_not_sent error=%s", type(exc).__name__)
        return 0


async def _send_hold_ends(session: AsyncSession, user_id: UUID | None) -> int:
    from app.services.recovery_hsm_client import get_recovery_hsm_client

    if not get_recovery_hsm_client().active():
        return 0
    query = select(User.id, User.pending_hsm_cancels).where(User.pending_hsm_cancels.is_not(None))
    if user_id is not None:
        query = query.where(User.id == user_id)
    # A random batch: logins whose ends keep failing must not starve the ones after them.
    rows = (await session.execute(query.order_by(func.random()).limit(_BATCH))).all()
    await session.rollback()
    acknowledged = 0
    deadline = time.monotonic() + _BATCH_BUDGET_S
    for uid, entries in rows:
        now = datetime.now(UTC)
        done: list[dict[str, Any]] = []
        failed: dict[str, dict[str, Any]] = {}  # hold_id -> the entry as it was sent
        for entry in entries or []:
            if user_id is None and time.monotonic() > deadline:
                break  # an unreachable service costs seconds per send; the rest wait a minute
            if not isinstance(entry, dict) or (user_id is None and not _due(entry, now)):
                continue  # a direct call (right after a request) always tries
            if await _send(entry):
                done.append(entry)
            else:
                failed[str(entry.get("hold_id"))] = entry
        if not done and not failed:
            continue
        user = await session.scalar(
            select(User)
            .where(User.id == uid)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if user is not None:
            # Only what was sent: an entry queued (or turned into a complete) meanwhile stays,
            # and a failure is recorded only on the entry it was for. NEW dicts and list: an
            # in-place change to the loaded JSON value is never written.
            left = []
            for e in user.pending_hsm_cancels or []:
                if e in done:
                    continue
                sent = failed.get(str(e.get("hold_id"))) if isinstance(e, dict) else None
                left.append(_after_failure(e, now) if sent == e else e)
            user.pending_hsm_cancels = left or None
            acknowledged += len(done)
        await session.commit()
    return acknowledged


async def queue_and_send_hold_end(
    session: AsyncSession, user_id: UUID, hold_id: UUID | str, *, reason: str
) -> None:
    """For a hold the api never recorded (its own transaction rolled back): queue its end in
    a short transaction of its own, under the login row lock, then send it."""
    await session.rollback()
    user = await session.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None:
        await session.rollback()
        return
    queue_hold_end(user, hold_id, reason=reason)
    await session.commit()
    await send_hold_ends(session, user_id=user_id)
