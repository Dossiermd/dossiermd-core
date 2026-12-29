"""Security emails that outlive a restart: queued with the change, sent by the worker.

``queue_email`` runs inside the transaction of the change it reports, so the email exists
exactly when the change does. ``send_due_emails`` (a worker cron, four times a minute) takes one
row at a time under a short lease, sends with no transaction open, and deletes the row once the
answer is final. An email that may have left is never sent again.

Nothing secret waits in the table. A "this wasn't me" link is stored as the id of its row: the
token is made after the mail event is won, so the link in an email that may have left is never
replaced by a later attempt.
"""

from __future__ import annotations

import contextlib
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

import app.db as _db
from app.models.email_outbox import QueuedEmail
from app.models.user import User
from app.services.account_rescue import (
    RescuePurpose,
    issue_rescue_link,
    renew_rescue_token,
    rescue_url,
)
from app.services.email import MailIntent, MailReservation, MailResult, reserve_email, send_email
from app.services.email_budgets import EVENT_TTL_SECONDS, SEND_LEASE_SECONDS
from app.services.erasure.guard import pending_login_erasure
from app.services.security_mail import EXPORT_ORDERED, FIXED, RESCUE

logger = logging.getLogger("dossiermd.email_outbox")

# Shorter than the mail event lives, so no attempt can outlive the record of the one before it.
EMAIL_LIFE = timedelta(seconds=EVENT_TTL_SECONDS) - timedelta(hours=1)
# Longer than one send may take: another worker takes the row only once this one is gone.
CLAIM = timedelta(seconds=SEND_LEASE_SECONDS + 60)
MAX_PAUSE = 3600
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
            delete(QueuedEmail).where(QueuedEmail.created_at <= now - EMAIL_LIFE)
        )
        await session.commit()
    if result.rowcount:  # type: ignore[attr-defined]
        logger.warning("queued mail expired unsent count=%d", result.rowcount)  # type: ignore[attr-defined]


async def _claim(now: datetime) -> QueuedEmail | None:
    """The next due row, leased and detached."""
    async with _db.SessionLocal() as session:
        row = await session.scalar(
            select(QueuedEmail)
            .where(QueuedEmail.next_attempt_at <= now)
            .order_by(QueuedEmail.next_attempt_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if row is not None:
            row.next_attempt_at = now + CLAIM
        await session.commit()
        return row


async def _wanted(row: QueuedEmail) -> bool:
    async with _db.SessionLocal() as session:
        return (
            await session.scalar(
                select(User.id).where(
                    User.id == row.user_id,
                    User.is_active.is_(True),
                    ~pending_login_erasure(User.id),
                )
            )
        ) is not None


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
    if not await _wanted(row):
        return True, 0
    purpose = "export_notice" if row.kind == EXPORT_ORDERED else "security"
    intent = MailIntent(purpose, row.recipient, row.dedupe_id, row.user_id, None)
    try:
        reservation = await reserve_email(intent)
    except HTTPException as exc:
        return False, int((exc.headers or {}).get("Retry-After", "60"))
    result = await _send(row, reservation)
    if result.retry_after:
        return False, result.retry_after
    return result != "failed" or reservation.refused, 0


async def send_due_emails(*, limit: int = 50) -> int:
    """Take each due row once; return how many got their final answer."""
    await _drop_expired(datetime.now(UTC))
    done = 0
    for _ in range(limit):
        row = await _claim(datetime.now(UTC))
        if row is None:
            break
        try:
            final, wait = await _attempt(row)
        except Exception as exc:  # noqa: BLE001 - one bad row never stops the others
            logger.warning("queued mail kind=%s error=%s", row.kind, type(exc).__name__)
            final, wait = False, 0
        # A wait for the mail budget or for Redis is not a failed attempt.
        attempts = row.attempts + (0 if wait else 1)
        async with _db.SessionLocal() as session:
            if final:
                await session.execute(delete(QueuedEmail).where(QueuedEmail.id == row.id))
                done += 1
            else:
                pause = wait or min(MAX_PAUSE, 60 * 2 ** (attempts - 1))
                await session.execute(
                    update(QueuedEmail)
                    .where(QueuedEmail.id == row.id)
                    .values(
                        attempts=attempts,
                        next_attempt_at=datetime.now(UTC) + timedelta(seconds=pause),
                    )
                )
            await session.commit()
    return done
