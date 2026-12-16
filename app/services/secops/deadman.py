"""Tick age, the dead-man alert when the tick stops, and the off-host heartbeat."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import _is_usable_https_url, get_settings
from app.services.email import MailIntent, email_delivery_configured, send_email
from app.services.secops import state
from app.services.secops.constants import TICK_STALE_S
from app.services.secops.notify import console_url, post_off_host, post_webhook, recipients
from app.services.secops.sensors import is_fresh, parse_time

logger = logging.getLogger(__name__)

DEADMAN_SUBJECT = "DossierMD security monitoring has stopped"
DEADMAN_TEXT = (
    "The DossierMD security tick has not run for over five minutes, so detection is not running. "
    "Check the worker.\n\n{console_url}"
)
# A relay stall costs 15 s per socket operation, and the webhook's answer must still be recorded.
_MAIL_WAIT_S = 20.0
# Wall clock, because the caller injects `now`: a monotonic stamp could not be compared with it.
PROCESS_STARTED = datetime.now(UTC)


@dataclass(frozen=True)
class TickStatus:
    tick_at: datetime | None
    age_seconds: int | None
    stale: bool


async def tick_status(
    session: AsyncSession, now: datetime, *, process_started: datetime | None = None
) -> TickStatus:
    tick_at = parse_time((await state.read_tick(session)).get("last_tick_at"))
    if tick_at is not None:
        age = int((now - tick_at).total_seconds())
        return TickStatus(tick_at, age, not is_fresh(tick_at, now, TICK_STALE_S))
    if process_started is None:
        return TickStatus(None, None, True)
    return TickStatus(None, None, (now - process_started).total_seconds() > TICK_STALE_S)


def _webhook_payload() -> dict[str, Any]:
    # The digest's shape, so a receiver parses one message.
    return {
        "count": 1,
        "critical": 1,
        "high": 0,
        "alerts": [{"severity": "critical", "title": DEADMAN_SUBJECT}],
        "more": 0,
        "console_url": console_url(),
    }


async def check_tick_age(session: AsyncSession, *, redis: Any, now: datetime | None = None) -> bool:
    """Alerts once per outage, and True when that alert left the host.

    Replicas share the mail through its dedupe id, not through `redis`.
    """
    if not get_settings().secops_enabled:
        return False
    now = now or datetime.now(UTC)
    status = await tick_status(session, now, process_started=PROCESS_STARTED)
    alerted = "alerted_for_tick" in await state.read_deadman(session)
    # This process has had no chance to see a tick yet, whatever an older stamp says: switching
    # the monitor back on leaves the last tick from before the switch-off. Only the page waits;
    # the banner and posture still read that stamp as stale.
    graced = (now - PROCESS_STARTED).total_seconds() <= TICK_STALE_S
    if not status.stale or graced:
        # A real tick ends it. A restart's grace is no proof, and a skewed worker moves the stamp
        # every minute while staying stale, so only a fresh reading may re-arm the alert.
        if alerted and is_fresh(status.tick_at, now, TICK_STALE_S):
            await state.write_deadman(session, {})
            await session.commit()
        return False
    if alerted:
        return False
    # "never" and not a start time, so replicas that started apart still share one mail.
    outage = status.tick_at.isoformat() if status.tick_at is not None else "never"
    addresses = await recipients(session)
    # The relay can stall, so no pooled connection waits on it.
    await session.commit()

    text = DEADMAN_TEXT.format(console_url=console_url())
    dedupe_id = f"secops-deadman:{outage}"
    mail = asyncio.gather(
        *(
            send_email(
                MailIntent(purpose="secops", to=to, dedupe_id=dedupe_id), DEADMAN_SUBJECT, text
            )
            for to in addresses
        )
    )
    # Mail is admitted through Redis, and a Redis outage is also what stops the tick.
    webhook_ok = await post_webhook(_webhook_payload())
    done, _ = await asyncio.wait({mail}, timeout=_MAIL_WAIT_S)
    if not done:
        mail.cancel()
    outcomes = mail.result() if done else []

    # A console "sent" reached no one.
    relayed = email_delivery_configured()
    delivered = webhook_ok or (relayed and "sent" in outcomes)
    if not delivered and not (relayed and "uncertain" in outcomes):
        logger.error("secops dead-man alert reached no one")
        return False
    try:
        await state.write_deadman(
            session, {"alerted_for_tick": outage, "alerted_at": now.isoformat()}
        )
        await session.commit()
    except IntegrityError:
        # Replicas race to insert the first row, and the winner recorded this same outage.
        await session.rollback()
    return delivered


async def ping_heartbeat() -> bool:
    url = get_settings().secops_heartbeat_url.get_secret_value()
    return _is_usable_https_url(url) and await post_off_host(url)
