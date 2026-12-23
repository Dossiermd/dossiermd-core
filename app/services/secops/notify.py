"""Alert delivery: one digest per recipient plus a signed webhook, in a job of its own.

The tick never calls this, so a stalled relay cannot stop detection. No connection is held while
mail or the webhook is in flight. Mail and webhook carry severity, rule title and a console link:
never an account, network or token identifier.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Any
from uuid import UUID

from sqlalchemy import Row, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.config import _is_usable_https_url, get_settings
from app.models.admin_user import ADMIN_ROLE_RANK, AdminRole, AdminUser
from app.models.secops import SecopsAlert
from app.services.email import MailIntent, email_delivery_configured, send_email
from app.services.net_guard import validate_public_url
from app.services.pinned_http import pinned_client
from app.services.secops import state
from app.services.secops.constants import (
    FIRST_RUN_SUPPRESS_S,
    HIGH_BATCH_S,
    MAIL_ALERTS_LISTED,
    RESTORE_PAUSE_S,
    WEBHOOK_RETRIES,
    WEBHOOK_TIMEOUT_S,
)
from app.services.secops.mutes import as_utc
from app.services.secops.rules import RULE_BY_ID
from app.services.secops.sensors import WEBHOOK_SECRET_MIN_BYTES, parse_time

logger = logging.getLogger(__name__)

DIGEST_SUBJECT = "[DossierMD] {count} security alert(s): {critical} critical, {high} high"
_DIGEST_INTRO = "New DossierMD security alerts. An operator may already have closed some of them."
_MAILED = ("critical", "high")
_IDS_PER_WRITE = 1000
_RECIPIENT_ROLES = tuple(
    role for role, rank in ADMIN_ROLE_RANK.items() if rank >= ADMIN_ROLE_RANK[AdminRole.admin]
)
type _PendingRow = Row[UUID, str, str, str, datetime, datetime | None]

# `state` is left out on purpose: a closure must not cancel off-host delivery.
_PENDING = select(
    SecopsAlert.id,
    SecopsAlert.rule_id,
    SecopsAlert.severity,
    SecopsAlert.mode,
    SecopsAlert.first_seen_at,
    SecopsAlert.notified_at,
).where(SecopsAlert.notify_state == "pending")


@dataclass(frozen=True)
class NotifyResult:
    alerts: int = 0
    mails: int = 0


def console_url() -> str:
    return get_settings().admin_console_origin + "/security/alerts"


async def recipients(session: AsyncSession) -> list[str]:
    operators = await session.scalars(
        select(AdminUser.email).where(
            AdminUser.is_active.is_(True), AdminUser.role.in_(_RECIPIENT_ROLES)
        )
    )
    merged = {
        address.strip().casefold(): address.strip()
        for address in (*operators, *get_settings().secops_alert_emails)
    }
    return list(merged.values())


async def post_off_host(
    url: str, *, content: bytes = b"", headers: Mapping[str, str] | None = None
) -> bool:
    """One bounded POST. The URL is a bearer capability, so only an error's type is logged."""
    try:
        # httpx's timeout is per read, so a dripped answer would never trip it.
        async with asyncio.timeout(WEBHOOK_TIMEOUT_S):
            addresses = await asyncio.to_thread(validate_public_url, url)
            async with (
                pinned_client(url, addresses, timeout=WEBHOOK_TIMEOUT_S) as client,
                client.stream("POST", url, content=content, headers=headers) as response,
            ):
                return response.is_success
    except Exception as exc:  # noqa: BLE001 - a failed post is an answer, and the caller records it
        logger.warning("secops off-host post failed: %s", type(exc).__name__)
        return False


def _signed_headers(secret: bytes, body: bytes) -> dict[str, str]:
    timestamp = str(int(time.time()))
    digest = hmac.new(secret, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-DossierMD-Timestamp": timestamp,
        "X-DossierMD-Signature": f"v1={digest}",
    }


async def post_webhook(payload: dict[str, Any]) -> bool:
    settings = get_settings()
    url = settings.secops_webhook_url.get_secret_value()
    secret = settings.secops_webhook_secret.get_secret_value().strip().encode()
    # `validate_for_production` skips a self-hosted install, so this is the only check it gets.
    if not _is_usable_https_url(url) or len(secret) < WEBHOOK_SECRET_MIN_BYTES:
        return False
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    for _ in range(WEBHOOK_RETRIES):
        if await post_off_host(url, content=body, headers=_signed_headers(secret, body)):
            return True
    return False


async def try_webhook(payload: dict[str, Any]) -> bool | None:
    """None when no webhook is configured."""
    if not get_settings().secops_webhook_url.get_secret_value():
        return None
    return await post_webhook(payload)


def _is_silenced(tick: Mapping[str, Any], restore: Mapping[str, Any], now: datetime) -> bool:
    first_tick = parse_time(tick.get("first_tick_at"))
    paused_until = parse_time(restore.get("paused_until"))
    # Bounded both ways, so one far-future stamp cannot silence mail for as long as it stands.
    first_run = first_tick is not None and (
        timedelta(0) <= now - first_tick < timedelta(seconds=FIRST_RUN_SUPPRESS_S)
    )
    paused = paused_until is not None and (
        timedelta(0) < paused_until - now <= timedelta(seconds=RESTORE_PAUSE_S)
    )
    return first_run or paused


def _is_mailable(row: _PendingRow) -> bool:
    return row.mode == "live" and row.severity in _MAILED


def _is_due(rows: Sequence[_PendingRow], now: datetime) -> bool:
    # first_seen_at, because last_seen_at moves on each re-fire and would starve a firing alert.
    batched_for = timedelta(seconds=HIGH_BATCH_S)
    return any(
        row.severity == "critical" or now - as_utc(row.first_seen_at) >= batched_for for row in rows
    )


def _title(rule_id: str) -> str:
    rule = RULE_BY_ID.get(rule_id)
    return rule.title if rule is not None else rule_id


def _payload(rows: Sequence[_PendingRow]) -> dict[str, Any]:
    ordered = sorted(rows, key=lambda row: (_MAILED.index(row.severity), as_utc(row.first_seen_at)))
    listed = ordered[:MAIL_ALERTS_LISTED]
    return {
        "count": len(rows),
        "critical": sum(row.severity == "critical" for row in rows),
        "high": sum(row.severity == "high" for row in rows),
        "alerts": [{"severity": row.severity, "title": _title(row.rule_id)} for row in listed],
        "more": len(rows) - len(listed),
        "console_url": console_url(),
    }


def _digest_text(payload: Mapping[str, Any]) -> str:
    lines = [_DIGEST_INTRO, ""]
    lines += [f"- {item['severity'].title()}: {item['title']}" for item in payload["alerts"]]
    if payload["more"]:
        lines.append(f"... and {payload['more']} more.")
    lines += ["", payload["console_url"]]
    return "\n".join(lines)


def _digest_id(rows: Sequence[_PendingRow]) -> str:
    # The mail event key outlives a digest by up to 24 hours. Alert ids alone would answer a
    # re-notify of the same row, such as a rise to critical, with the first mail's stored state.
    parts = sorted(f"{row.id}:{row.severity}:{row.notified_at}" for row in rows)
    return hashlib.sha256(",".join(parts).encode()).hexdigest()


def _settled_state(outcomes: Sequence[str], webhook_ok: bool | None, relayed: bool) -> str:
    if webhook_ok or (relayed and "sent" in outcomes):
        return "sent"
    # Only these retry a mail that may have landed, and its event key covers that for 24 hours.
    if "suppressed" in outcomes or "failed" in outcomes:
        return "pending"
    # Settled, or a retry past the event key could send the same digest twice. A console's
    # event key also answers "uncertain", though nothing left the host.
    if relayed and "uncertain" in outcomes:
        return "uncertain"
    return "pending" if webhook_ok is False else "undelivered"


async def _settle(
    session: AsyncSession, rows: Sequence[_PendingRow], value: str, now: datetime
) -> None:
    for severity in {row.severity for row in rows}:
        delivered = {"notified_at": now, "notified_severity": severity} if value == "sent" else {}
        ids = [row.id for row in rows if row.severity == severity]
        for chunk in batched(ids, _IDS_PER_WRITE):
            # A row that rose while this went out was mailed at its old severity: it stays pending.
            await session.execute(
                update(SecopsAlert)
                .where(
                    SecopsAlert.id.in_(chunk),
                    SecopsAlert.notify_state == "pending",
                    SecopsAlert.severity == severity,
                )
                .values(notify_state=value, **delivered)
            )


async def _record_posture(
    session: AsyncSession,
    outcomes: Sequence[str],
    webhook_ok: bool | None,
    relayed: bool,
    now: datetime,
) -> None:
    stamp = now.isoformat()
    written = await state.read_notify(session)
    if relayed and outcomes and all(outcome == "sent" for outcome in outcomes):
        written["last_digest_at"] = stamp
    if "failed" in outcomes or "uncertain" in outcomes:
        written["last_digest_failed_at"] = stamp
    if "suppressed" in outcomes:
        written["last_denied_at"] = stamp
    if webhook_ok is not None:
        written["last_webhook_ok_at" if webhook_ok else "last_webhook_failed_at"] = stamp
    await state.write_notify(session, written)


async def run_notify(*, now: datetime | None = None) -> NotifyResult:
    now = now or datetime.now(UTC)
    async with db.SessionLocal() as session:
        pending = (await session.execute(_PENDING)).all()
        if not pending:
            return NotifyResult()
        tick = await state.read_tick(session)
        # Rules commit before a tick stamps itself, so these may be the first tick's backlog.
        if "first_tick_at" not in tick:
            return NotifyResult()
        silenced = _is_silenced(tick, await state.read_restore(session), now)
        mailable = [row for row in pending if not silenced and _is_mailable(row)]
        dropped = [row for row in pending if silenced or not _is_mailable(row)]
        await _settle(session, dropped, "none", now)
        addresses = await recipients(session)
        await session.commit()
    if not _is_due(mailable, now):
        return NotifyResult()

    payload = _payload(mailable)
    subject = DIGEST_SUBJECT.format(
        count=payload["count"], critical=payload["critical"], high=payload["high"]
    )
    text = _digest_text(payload)
    dedupe_id = _digest_id(mailable)
    mail = asyncio.gather(
        *(
            send_email(MailIntent(purpose="secops", to=to, dedupe_id=dedupe_id), subject, text)
            for to in addresses
        )
    )
    # Side by side, so a slow relay does not hold the webhook back, nor the reverse.
    webhook_ok, outcomes = await asyncio.gather(try_webhook(payload), mail)

    # A console "sent" reached no one.
    relayed = email_delivery_configured()
    settled = _settled_state(outcomes, webhook_ok, relayed)
    async with db.SessionLocal() as session:
        if settled != "pending":
            await _settle(session, mailable, settled, now)
        await _record_posture(session, outcomes, webhook_ok, relayed, now)
        await session.commit()
    mails = sum(outcome == "sent" for outcome in outcomes) if relayed else 0
    return NotifyResult(alerts=len(mailable), mails=mails)
