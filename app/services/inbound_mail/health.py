"""Email in — what an operator may see of delivery: counts, times and fixed reason codes.

Nothing here can name a person, an address or an email. Item counts come from the Tier-0
columns of ``inbound_messages``. Drops leave no row, and a kept email's dropped attachments
are listed only inside its encrypted summary, so both are counted in Redis as they happen:
one hash per hour, reason → count. Counting is best-effort and never blocks delivery.

Attachments of an email marked private are never counted.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
from collections import Counter
from collections.abc import Iterable
from typing import Any, get_args

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.inbound_mail import InboundMessage, InboundVia
from app.schemas.inbound_mail import (
    InboundDropCount,
    InboundDropReason,
    InboundHealthOut,
    InboundReceiptOut,
    InboundScannerOut,
    InboundStatusCount,
)
from app.services.feature_flags import feature_may_be_enabled
from app.services.inbound_mail.gate import email_in_configured, imap_configured, postmark_configured
from app.services.inbound_mail.policy import processor_policy
from app.services.malware import email_in_limits

logger = logging.getLogger("mm.inbound_mail")

_KEY = "inbound:drops:{hour}"
_WEEK_HOURS = 7 * 24
_TTL_SECONDS = (_WEEK_HOURS + 1) * 3600
_REDIS_TIMEOUT_S = 1
_REASONS: tuple[InboundDropReason, ...] = get_args(InboundDropReason)


def _bucket(at: datetime.datetime) -> str:
    return _KEY.format(hour=at.astimezone(datetime.UTC).strftime("%Y%m%d%H"))


async def note_drops(redis: Any, reasons: Iterable[str | None]) -> None:
    """Count drops under the current hour. An unknown reason is ignored, never stored."""
    counts = Counter(reason for reason in reasons if reason in _REASONS)
    if redis is None or not counts:
        return
    key = _bucket(datetime.datetime.now(datetime.UTC))
    try:
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            pipe = redis.pipeline(transaction=True)
            for reason, count in counts.items():
                pipe.hincrby(key, reason, count)
            pipe.expire(key, _TTL_SECONDS)
            await pipe.execute()
    except Exception as exc:  # noqa: BLE001 - a lost count must never lose mail
        logger.warning("could not count inbound drops: %s", type(exc).__name__)


async def _drops(redis: Any, now: datetime.datetime) -> list[InboundDropCount] | None:
    """Counts per reason, most frequent first; None when they could not be read."""
    if redis is None:
        return None
    try:
        async with asyncio.timeout(_REDIS_TIMEOUT_S):
            pipe = redis.pipeline(transaction=False)
            for hours_ago in range(_WEEK_HOURS):
                pipe.hgetall(_bucket(now - datetime.timedelta(hours=hours_ago)))
            hours = await pipe.execute()
    except Exception as exc:  # noqa: BLE001 - unknown, which the page says; never zero
        logger.warning("could not read inbound drops: %s", type(exc).__name__)
        return None
    day: Counter[str] = Counter()
    week: Counter[str] = Counter()
    for hours_ago, fields in enumerate(hours):
        for field, count in fields.items():
            reason = field.decode() if isinstance(field, bytes) else field
            week[reason] += int(count)
            if hours_ago < 24:
                day[reason] += int(count)
    return sorted(
        (
            InboundDropCount(reason=reason, last_24h=day[reason], last_7d=week[reason])
            for reason in _REASONS
            if week[reason]
        ),
        key=lambda row: -row.last_7d,
    )


async def inbound_health(session: AsyncSession, redis: Any) -> InboundHealthOut:
    now = datetime.datetime.now(datetime.UTC)
    settings = get_settings()
    statuses = await session.execute(
        select(
            InboundMessage.status,
            func.count().filter(InboundMessage.received_at >= now - datetime.timedelta(days=1)),
            func.count(),
        )
        .where(InboundMessage.received_at >= now - datetime.timedelta(days=7))
        .group_by(InboundMessage.status)
    )
    counts = [
        InboundStatusCount(status=status, last_24h=day, last_7d=week)
        for status, day, week in statuses.all()
    ]
    newest = await session.execute(
        select(InboundMessage.via, func.max(InboundMessage.received_at)).group_by(
            InboundMessage.via
        )
    )
    last_received = {via: at for via, at in newest.all()}
    switched_on = await feature_may_be_enabled(session, "email_in")
    # Nothing below needs the database: give the connection back before asking the scanner.
    await session.rollback()
    drops = await _drops(redis, now)
    scanner_state, checked_at = await email_in_limits()
    # Only the entry point that the processing statement names may receive mail.
    policy = processor_policy(settings)
    configured = {
        InboundVia.postmark: postmark_configured(settings),
        InboundVia.imap: imap_configured(settings),
        InboundVia.cli: email_in_configured(settings),
    }
    return InboundHealthOut(
        configured=email_in_configured(settings) and policy is not None,
        switched_on=switched_on,
        statuses=counts,
        receipts=[
            InboundReceiptOut(
                via=via,
                configured=configured[via] and policy is not None and policy.via == via.value,
                last_received_at=last_received.get(via),
            )
            for via in InboundVia
        ],
        drops=drops,
        scanner=InboundScannerOut(state=scanner_state, checked_at=checked_at),
    )
