"""Security emails that outlive a restart: queued with the change, sent by the worker.

``queue_email`` runs inside the transaction of the change it reports, so the email exists
exactly when the change does. ``send_due_emails`` takes one row at a time under a short lease,
sends with no transaction open, and deletes the row once the answer is final. A worker cron runs
it four times a minute; the API runs it for a held password reset, and so does a login's erasure.
An email that may have left is never sent again.

Nothing secret waits in the table. A "this wasn't me" link is stored as the id of its row: the
token is made after the mail event is won, so the link in an email that may have left is never
replaced by a later attempt.
"""

from __future__ import annotations

import contextlib
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, delete, or_, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession

import app.db as _db
from app.models.email_outbox import QueuedEmail
from app.models.user import User
from app.services.account_rescue import (
    RESCUE_TTL_HOURS,
    RescuePurpose,
    issue_rescue_link,
    renew_rescue_token,
    rescue_url,
)
from app.services.email import MailIntent, MailReservation, MailResult, reserve_email, send_email
from app.services.email_budgets import EVENT_TTL_SECONDS, SEND_LEASE_SECONDS
from app.services.security_mail import EXPORT_ORDERED, FIXED, RESCUE

logger = logging.getLogger("dossiermd.email_outbox")

# From its first try a row lives shorter than its mail event, so no attempt can outlive the record
# of the one before it. A row not tried yet waits as long as a "this wasn't me" link works.
EMAIL_LIFE = timedelta(seconds=EVENT_TTL_SECONDS) - timedelta(hours=1)
UNTRIED_LIFE = timedelta(hours=RESCUE_TTL_HOURS)
# Longer than one send may take: another worker takes the row only once this one is gone.
CLAIM = timedelta(seconds=SEND_LEASE_SECONDS + 60)
MAX_PAUSE = 3600
RUN_BUDGET_S = 45  # a run starts no send after this; the next one takes what is left
# Over the mail budget these wait for the next allowance. Any other kind is dropped, so a burst of
# small alerts can't use up the allowance of the hours to come and hold back one of these.
_MUST_ARRIVE = frozenset(
    {
        "email_changed",
        "password_reset_by_phrase",
        "password_reset_by_recovery",
        "password_reset_released",
        "reset_hold",
    }
)
_LINK = "link"


async def queue_email(
    session: AsyncSession,
    kind: str,
    *,
    user_id: uuid.UUID,
    to: str,
    dedupe_id: str | None = None,
    params: dict[str, Any] | None = None,
) -> None:
    """Queue one email with the caller's change; the caller commits."""
    if kind not in FIXED and kind not in RESCUE:
        raise ValueError(f"unknown email kind {kind!r}")
    row_id, now = uuid.uuid4(), datetime.now(UTC)
    session.add(
        QueuedEmail(
            id=row_id,
            user_id=user_id,
            kind=kind,
            recipient=to,
            dedupe_id=dedupe_id or str(row_id),
            params=params or {},
            created_at=now,
            next_attempt_at=now,
        )
    )
    await session.flush()


async def queue_rescue_email(
    session: AsyncSession,
    kind: str,
    user: User,
    purpose: RescuePurpose,
    *,
    to: str | None = None,
    restore_email: str | None = None,
    **facts: Any,
) -> None:
    """Queue an email with a "this wasn't me" link, and the link's row. The caller commits."""
    link = await issue_rescue_link(session, user, purpose, restore_email=restore_email)
    await queue_email(
        session,
        kind,
        user_id=user.id,
        to=to or user.email,
        params={**facts, _LINK: str(link.id)},
    )


async def _drop_expired(now: datetime) -> None:
    async with _db.SessionLocal() as session:
        result = await session.execute(
            delete(QueuedEmail).where(
                or_(
                    QueuedEmail.first_tried_at <= now - EMAIL_LIFE,
                    and_(
                        QueuedEmail.first_tried_at.is_(None),
                        QueuedEmail.created_at <= now - UNTRIED_LIFE,
                    ),
                )
            )
        )
        await session.commit()
    if result.rowcount:  # type: ignore[attr-defined]
        logger.warning("queued mail expired unsent count=%d", result.rowcount)  # type: ignore[attr-defined]


async def _claim(now: datetime, user_id: uuid.UUID | None) -> QueuedEmail | None:
    """The next due row (of one login), leased, counted as tried and detached."""
    async with _db.SessionLocal() as session:
        row = await session.scalar(
            select(QueuedEmail)
            .where(
                QueuedEmail.next_attempt_at <= now,
                QueuedEmail.user_id == user_id if user_id is not None else true(),
            )
            .order_by(QueuedEmail.next_attempt_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if row is not None:
            row.next_attempt_at = now + CLAIM
            row.attempts += 1
            row.first_tried_at = row.first_tried_at or now
        await session.commit()
        return row


async def _send(row: QueuedEmail, reservation: MailReservation) -> MailResult:
    if row.kind in FIXED:
        subject, text = FIXED[row.kind]
        return await send_email(reservation.intent, subject, text, reservation=reservation)
    facts = dict(row.params)
    link_id, render = uuid.UUID(facts.pop(_LINK)), RESCUE[row.kind]
    token: str | None = None

    @contextlib.asynccontextmanager
    async def live_link() -> AsyncIterator[bool]:
        nonlocal token
        async with _db.SessionLocal() as session:
            token = await renew_rescue_token(session, link_id)
            await session.commit()
        yield token is not None

    subject, _ = render("", **facts)
    return await send_email(
        reservation.intent,
        subject,
        "",
        reservation=reservation,
        egress_guard=live_link,
        text_factory=lambda: render(rescue_url(token or ""), **facts)[1],
    )


async def _attempt(row: QueuedEmail) -> tuple[bool, int]:
    """Send once: whether the answer is final, and the seconds the mail budget asks to wait."""
    purpose = "export_notice" if row.kind == EXPORT_ORDERED else "security"
    intent = MailIntent(purpose, row.recipient, row.dedupe_id, row.user_id, None)
    try:
        reservation = await reserve_email(intent)
    except HTTPException as exc:
        if exc.status_code == 429 and row.kind not in _MUST_ARRIVE:
            logger.warning("queued mail over budget kind=%s", row.kind)
            return True, 0
        return False, int((exc.headers or {}).get("Retry-After", "60"))
    result = await _send(row, reservation)
    if result.retry_after:
        return False, result.retry_after
    return result != "failed" or reservation.refused, 0


async def send_due_emails(*, limit: int = 50, user_id: uuid.UUID | None = None) -> int:
    """Take each due row (of one login) once; return how many got their final answer."""
    await _drop_expired(datetime.now(UTC))
    done, started = 0, time.monotonic()
    for _ in range(limit):
        if time.monotonic() - started > RUN_BUDGET_S:
            break
        row = await _claim(datetime.now(UTC), user_id)
        if row is None:
            break
        try:
            final, wait = await _attempt(row)
        except Exception as exc:  # noqa: BLE001 - one bad row never stops the others
            logger.warning("queued mail kind=%s error=%s", row.kind, type(exc).__name__)
            final, wait = False, 0
        async with _db.SessionLocal() as session:
            if final:
                await session.execute(delete(QueuedEmail).where(QueuedEmail.id == row.id))
                done += 1
            else:
                # A wait for the mail budget or for Redis is not a try.
                attempts = row.attempts - 1 if wait else row.attempts
                pause = wait or min(MAX_PAUSE, 60 * 2 ** (attempts - 1))
                await session.execute(
                    update(QueuedEmail)
                    .where(QueuedEmail.id == row.id)
                    .values(
                        attempts=attempts,
                        first_tried_at=row.first_tried_at if attempts else None,
                        next_attempt_at=datetime.now(UTC) + timedelta(seconds=pause),
                    )
                )
            await session.commit()
    return done
