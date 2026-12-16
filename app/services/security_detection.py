"""Turning audit rows into alerts.

Five rules run each minute over bounded time windows. ``login_failed`` and
``password_reset_requested`` are read through ``ix_audit_logs_security_signal``; hold refusals
are not in that index and use a short ``created_at`` window. Group-by results are capped.

An alert writes one ``security_alert`` audit row, then goes to the operator (webhook, mailbox)
and, for two rules, to the account's owner. It carries the rule, a count and an opaque key: a
user id, an address masked to /24 (IPv4) or /48 (IPv6), or ``global``. Never an email address,
a name or a full IP. Cool-down is one alert per rule and key per hour; without Redis nothing is
suppressed. The hour starts when the alert is attempted, so a failed delivery is counted and
logged, not retried. The owner's failed-sign-in mail has its own cool-down of a day, because
anyone who knows an address can keep those failures going.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import ipaddress
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import Select, func, literal_column, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.audit.log import record_audit
from app.config import get_settings
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.user import User
from app.observability.metrics import METRICS
from app.services.audit_sink import single_flight
from app.services.email import MailIntent, send_email, spawn_email
from app.services.net_guard import validate_public_url
from app.services.pinned_http import pinned_client
from app.services.ratelimit import ClientIdentity, network_bucket
from app.services.security_alerts import spawn_credential_alert

logger = logging.getLogger("dossiermd.security_detection")

LOCK_KEY = "security_detect:lock"
LOCK_SECONDS = 120
COOL_DOWN_SECONDS = 3600
OWNER_MAIL_COOL_DOWN_SECONDS = 86400  # failed-sign-in mail to the owner, per account
GROUP_CAP = 100
WEBHOOK_TIMEOUT_SECONDS = 5.0

ACCOUNT_FAILURES = 10
ACCOUNT_WINDOW = datetime.timedelta(minutes=15)
STUFFING_SUBJECTS = 20
# Rows ip_stuffing reads per window, newest first. 20,000 in ten minutes is far past any threshold
# here and service_failures fires too; past the cap the oldest rows in the window go uncounted.
STUFFING_ROW_CAP = 20_000
SPIKE_WINDOW = datetime.timedelta(minutes=10)
SPIKE_FLOOR = 50
SPIKE_MULTIPLE = 5
BASELINE = datetime.timedelta(hours=24)
BASELINE_BUCKETS = 144  # ten-minute buckets in the baseline
# Two minutes, not one: a late cron tick must not miss a refusal. The cool-down absorbs overlap.
HOLD_WINDOW = datetime.timedelta(minutes=2)

_OWNER_MAIL: dict[str, Literal["login_failures", "sensitive_on_new_device"]] = {
    "account_failures": "login_failures",
    "sensitive_on_new_device": "sensitive_on_new_device",
}


@dataclass(frozen=True)
class Finding:
    rule: str
    key: str  # what the cool-down keys on; never leaves this module
    label: str  # what an alert may show
    count: int
    user_id: uuid.UUID | None = None


def masked_ip(ip: str) -> str:
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return "unknown"
    prefix = 24 if address.version == 4 else 48
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))


def _is_action(action: AuditAction) -> ColumnElement[bool]:
    # A literal, so the planner proves the partial index's predicate on every plan.
    return AuditLog.action == literal_column(f"'{action.value}'")


def signal_count_statement(action: AuditAction, *, since: datetime.datetime) -> Select[Any]:
    return (
        select(func.count())
        .select_from(AuditLog)
        .where(_is_action(action), AuditLog.created_at >= since)
    )


def _user_id(actor_id: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(actor_id)
    except ValueError:
        return None


async def _account_failures(session: AsyncSession, now: datetime.datetime) -> list[Finding]:
    count = func.count()
    rows = await session.execute(
        select(AuditLog.actor_id, count)
        .where(
            _is_action(AuditAction.login_failed),
            AuditLog.created_at >= now - ACCOUNT_WINDOW,
            AuditLog.actor_type == ActorType.user,
        )
        .group_by(AuditLog.actor_id)
        .having(count >= ACCOUNT_FAILURES)
        .order_by(count.desc())
        .limit(GROUP_CAP)
    )
    return [
        Finding("account_failures", actor, actor, total, _user_id(actor)) for actor, total in rows
    ]


async def _ip_stuffing(session: AsyncSession, now: datetime.datetime) -> list[Finding]:
    """Grouped by the rate limiter's network (IPv4 /32, IPv6 /64), so rotating addresses inside
    one /64 is one source here too. Rows only carry ``ip`` for a verified client identity."""
    rows = await session.execute(
        select(AuditLog.ip, AuditLog.subject_key)
        .where(
            _is_action(AuditAction.login_failed),
            AuditLog.created_at >= now - SPIKE_WINDOW,
            AuditLog.ip.is_not(None),
            AuditLog.subject_key.is_not(None),
        )
        .order_by(AuditLog.created_at.desc())
        .limit(STUFFING_ROW_CAP)
    )
    buckets: dict[str, str | None] = {}
    subjects: dict[str, set[str]] = {}
    labels: dict[str, str] = {}
    for ip, subject in rows:
        if ip is None or subject is None:  # excluded in SQL; narrows the column types
            continue
        if ip not in buckets:
            # The stored ip came from a verified identity; network_bucket reads only the address.
            buckets[ip] = network_bucket(ClientIdentity(ip, "direct", True))
        bucket = buckets[ip]
        if bucket is None:
            continue
        subjects.setdefault(bucket, set()).add(subject)
        labels.setdefault(bucket, masked_ip(ip))
    found = sorted(((len(keys), bucket) for bucket, keys in subjects.items()), reverse=True)
    return [
        Finding("ip_stuffing", bucket, labels[bucket], total)
        for total, bucket in found[:GROUP_CAP]
        if total >= STUFFING_SUBJECTS
    ]


async def _spike(
    session: AsyncSession, rule: str, action: AuditAction, now: datetime.datetime
) -> list[Finding]:
    """At least max(50, 5 × the average per ten minutes over the 24 hours before this window)."""
    window_start = now - SPIKE_WINDOW
    recent = await session.scalar(signal_count_statement(action, since=window_start)) or 0
    if recent < SPIKE_FLOOR:
        return []
    prior = (
        await session.scalar(
            signal_count_statement(action, since=window_start - BASELINE).where(
                AuditLog.created_at < window_start
            )
        )
        or 0
    )
    if recent * BASELINE_BUCKETS < SPIKE_MULTIPLE * prior:
        return []
    return [Finding(rule, "global", "global", recent)]


async def _service_failures(session: AsyncSession, now: datetime.datetime) -> list[Finding]:
    return await _spike(session, "service_failures", AuditAction.login_failed, now)


async def _reset_spike(session: AsyncSession, now: datetime.datetime) -> list[Finding]:
    return await _spike(session, "reset_spike", AuditAction.password_reset_requested, now)


async def _sensitive_on_new_device(session: AsyncSession, now: datetime.datetime) -> list[Finding]:
    count = func.count()
    rows = await session.execute(
        select(AuditLog.actor_id, count)
        .where(
            AuditLog.created_at >= now - HOLD_WINDOW,
            AuditLog.action == AuditAction.security_hold_refused,
        )
        .group_by(AuditLog.actor_id)
        .order_by(count.desc())
        .limit(GROUP_CAP)
    )
    return [
        Finding("sensitive_on_new_device", actor, actor, total, _user_id(actor))
        for actor, total in rows
    ]


_RULES: dict[str, Callable[[AsyncSession, datetime.datetime], Awaitable[list[Finding]]]] = {
    "account_failures": _account_failures,
    "ip_stuffing": _ip_stuffing,
    "service_failures": _service_failures,
    "reset_spike": _reset_spike,
    "sensitive_on_new_device": _sensitive_on_new_device,
}


async def _suppressed(
    redis: Any, finding: Finding, prefix: str = "security_alert", seconds: int = COOL_DOWN_SECONDS
) -> bool:
    if redis is None:
        return False
    digest = hashlib.sha256(finding.key.encode("utf-8")).hexdigest()[:32]
    try:
        return not await redis.set(f"{prefix}:{finding.rule}:{digest}", "1", nx=True, ex=seconds)
    except Exception as exc:  # noqa: BLE001 - no cool-down store means no alert is suppressed
        logger.warning("security alert cool-down unavailable: %s", type(exc).__name__)
        return False


async def _post_webhook(url: str, message: str) -> None:
    addresses = await asyncio.to_thread(validate_public_url, url)
    async with pinned_client(url, addresses, timeout=WEBHOOK_TIMEOUT_SECONDS) as client:
        response = await client.post(url, json={"text": message})
    response.raise_for_status()


def _failed(channel: str, exc: Exception) -> None:
    METRICS.incr("security_alert_failed")
    logger.warning("security alert not delivered: %s %s", channel, type(exc).__name__)


async def _notify_operator(finding: Finding) -> None:
    settings = get_settings()
    message = (
        f"DossierMD security alert: rule={finding.rule} count={finding.count} key={finding.label}"
    )
    webhook = settings.security_alert_webhook_url
    if webhook is not None and webhook.get_secret_value():
        try:
            await _post_webhook(webhook.get_secret_value(), message)
        except Exception as exc:  # noqa: BLE001 - one failed channel never stops the job
            _failed("webhook", exc)
    if settings.security_alert_email:
        spawn_email(
            send_email(
                MailIntent("security", settings.security_alert_email, str(uuid4())),
                subject="DossierMD security alert",
                text=message,
            ),
            label="security alert to operator",
        )


async def _alert(session_factory: Callable[[], Any], redis: Any, finding: Finding) -> int:
    """Never raises: one finding that cannot be recorded leaves the others to run."""
    try:
        if await _suppressed(redis, finding):
            return 0
        owner = None
        async with session_factory() as session:
            await record_audit(
                session,
                actor_type=ActorType.worker,
                actor_id="security-detect",
                action=AuditAction.security_alert,
                resource=str(finding.user_id) if finding.user_id is not None else None,
                reason=f"rule={finding.rule}",
            )
            if finding.rule in _OWNER_MAIL and finding.user_id is not None:
                user = await session.get(User, finding.user_id)
                if user is not None and user.is_active and not user.is_demo:
                    owner = user
            await session.commit()
        await _notify_operator(finding)
        if owner is not None and not (
            finding.rule == "account_failures"
            and await _suppressed(
                redis, finding, "security_alert_owner_mail", OWNER_MAIL_COOL_DOWN_SECONDS
            )
        ):
            spawn_credential_alert(owner, _OWNER_MAIL[finding.rule])
    except Exception as exc:  # noqa: BLE001 - see the docstring
        _failed("alert", exc)
        return 0
    return 1


async def run_security_detection(
    session_factory: Callable[[], Any],
    redis: Any = None,
    *,
    now: datetime.datetime | None = None,
) -> int:
    """Run every rule; returns the alerts raised. A failing rule logs and the rest still run."""
    now = now if now is not None else datetime.datetime.now(datetime.UTC)
    fired = 0
    async with single_flight(redis, LOCK_KEY, LOCK_SECONDS) as acquired:
        if not acquired:
            return 0
        for name, rule in _RULES.items():
            try:
                async with session_factory() as session:
                    if session.get_bind().dialect.name == "postgresql":
                        await session.execute(text("SET LOCAL statement_timeout = '5s'"))
                    findings = await rule(session, now)
            except Exception as exc:  # noqa: BLE001 - the cron never raises out of one rule
                logger.warning("security rule failed: %s %s", name, type(exc).__name__)
                continue
            for finding in findings:
                fired += await _alert(session_factory, redis, finding)
    return fired
