"""The rules that always run, whatever ``DM_SECOPS_ENABLED`` says.

They read the audit log and nothing else, and write no ``secops_*`` row. Operator mutes, closures
and the per-rule alert cap therefore cannot silence them, nor the mail to an account's owner.

Five rules run each minute over bounded time windows. ``login_failed`` and
``password_reset_requested`` are read through ``ix_audit_logs_security_signal``; hold refusals
are not in that index and use a short ``created_at`` window. Group-by results are capped.

An alert writes one ``security_alert`` audit row and, for two rules, mails the account's owner.
The operator then gets one message for each rule that fired: at the secops webhook, in the shape of
the console's own alerts, and at ``secops_alert_emails``, never at every operator. It carries rule
names and counts only; the ``security_alert`` row holds the account's id. Cool-down is one alert
per rule and key per hour; without Redis nothing is suppressed. The hour starts when the alert is
attempted, so a failed delivery is counted and logged, not retried. The owner's failed-sign-in
mail has its own cool-down of a day, because anyone who knows an address can keep those failures
going.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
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
from app.services.email_outbox import queue_email
from app.services.ratelimit import ClientIdentity, network_bucket
from app.services.secops import notify
from app.services.secops.constants import MAIL_ALERTS_LISTED

logger = logging.getLogger(__name__)

LOCK_KEY = "security_detect:lock"
LOCK_SECONDS = 120
# A run starts no new rule or alert after this, so the next minute's run finds the lock free and
# takes what is left: an alert not attempted has not spent its cool-down.
RUN_BUDGET_SECONDS = 45
# The job's own limit, for one step that hangs. Inside the lock, so two runs never overlap.
JOB_TIMEOUT_SECONDS = 110
COOL_DOWN_SECONDS = 3600
OWNER_MAIL_COOL_DOWN_SECONDS = 86400  # failed-sign-in mail to the owner, per account
GROUP_CAP = 100
_clock = time.monotonic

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

_TITLES = {
    "account_failures": "Repeated failed sign-ins on one account",
    "ip_stuffing": "Failed sign-ins on many accounts from one network",
    "service_failures": "Failed sign-ins far above normal",
    "reset_spike": "Password resets far above normal",
    "sensitive_on_new_device": "Security change refused on a new device",
}
_OWNER_MAIL: dict[str, Literal["login_failures", "sensitive_on_new_device"]] = {
    "account_failures": "login_failures",
    "sensitive_on_new_device": "sensitive_on_new_device",
}


@dataclass(frozen=True)
class Finding:
    rule: str
    key: str  # what the cool-down keys on; never leaves this module
    count: int
    user_id: uuid.UUID | None = None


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
    return [Finding("account_failures", actor, total, _user_id(actor)) for actor, total in rows]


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
    found = sorted(((len(keys), bucket) for bucket, keys in subjects.items()), reverse=True)
    return [
        Finding("ip_stuffing", bucket, total)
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
    return [Finding(rule, "global", recent)]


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
        Finding("sensitive_on_new_device", actor, total, _user_id(actor)) for actor, total in rows
    ]


_RULES: dict[str, Callable[[AsyncSession, datetime.datetime], Awaitable[list[Finding]]]] = {
    # First: it looks back the least, so a run that stops at its budget must not leave it out.
    "sensitive_on_new_device": _sensitive_on_new_device,
    "account_failures": _account_failures,
    "ip_stuffing": _ip_stuffing,
    "service_failures": _service_failures,
    "reset_spike": _reset_spike,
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


def _failed(what: str, why: str) -> None:
    METRICS.incr("security_alert_failed")
    logger.warning("security alert not delivered: %s %s", what, why)


async def _mail_operator(address: str, text: str) -> None:
    intent = MailIntent("takeover_alert", address, str(uuid4()))
    outcome = await send_email(intent, subject="DossierMD security alert", text=text)
    if outcome != "sent":
        _failed("mail", outcome)


async def _post(payload: dict[str, Any]) -> None:
    if await notify.try_webhook(payload) is False:
        _failed("webhook", "refused")


def _notify_operator(rule: str, findings: Sequence[Finding]) -> asyncio.Task[bool]:
    """Starts the mail and the webhook at once; the task is the webhook's, which the run awaits.
    Both are spawned the same way, so a stopping worker waits for them."""
    settings = get_settings()
    listed = findings[:MAIL_ALERTS_LISTED]
    more = len(findings) - len(listed)
    lines = [f"rule={rule} count={found.count}" for found in listed]
    if more:
        lines.append(f"... and {more} more.")
    text = "\n".join([f"{_TITLES[rule]}. The audit log has the details.", "", *lines])
    for address in settings.secops_alert_emails:
        spawn_email(_mail_operator(address, text), label="security alert to operator")
    payload = {
        "source": "dossiermd-audit-rules",
        "region": settings.auth_region,
        "count": len(findings),
        "critical": 0,
        "high": len(findings),
        "alerts": [
            {"severity": "high", "title": _TITLES[rule], "rule": rule, "count": found.count}
            for found in listed
        ],
        "more": more,
        "console_url": settings.admin_console_origin + "/audit",
    }
    return spawn_email(_post(payload), label="security alert webhook")


async def _alert(session_factory: Callable[[], Any], redis: Any, finding: Finding) -> bool:
    """Never raises: one finding that cannot be recorded leaves the others to run."""
    try:
        if await _suppressed(redis, finding):
            return False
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
    except Exception as exc:  # noqa: BLE001 - see the docstring
        _failed("alert", type(exc).__name__)
        return False
    # Recorded, so the operator hears of it even when the owner's mail cannot be prepared.
    try:
        if owner is not None and not (
            finding.rule == "account_failures"
            and await _suppressed(
                redis, finding, "security_alert_owner_mail", OWNER_MAIL_COOL_DOWN_SECONDS
            )
        ):
            async with session_factory() as session:
                await queue_email(
                    session, _OWNER_MAIL[finding.rule], user_id=owner.id, to=owner.email
                )
                await session.commit()
    except Exception as exc:  # noqa: BLE001 - see the docstring
        _failed("owner mail", type(exc).__name__)
    return True


async def run_audit_rules(
    session_factory: Callable[[], Any],
    redis: Any = None,
    *,
    now: datetime.datetime | None = None,
) -> int:
    """Run every rule; returns the alerts raised. A failing rule logs and the rest still run.
    Past ``RUN_BUDGET_SECONDS`` it stops and leaves the rest to the next run."""
    now = now if now is not None else datetime.datetime.now(datetime.UTC)
    fired = 0
    posts: list[asyncio.Task[bool]] = []
    async with single_flight(redis, LOCK_KEY, LOCK_SECONDS) as acquired:
        if not acquired:
            return 0
        deadline = _clock() + RUN_BUDGET_SECONDS
        for name, rule in _RULES.items():
            if _clock() >= deadline:
                logger.warning("security rules stopped at the run budget before %s", name)
                break
            try:
                async with session_factory() as session:
                    if session.get_bind().dialect.name == "postgresql":
                        await session.execute(text("SET LOCAL statement_timeout = '5s'"))
                    findings = await rule(session, now)
            except Exception as exc:  # noqa: BLE001 - the cron never raises out of one rule
                logger.warning("security rule failed: %s %s", name, type(exc).__name__)
                continue
            raised: list[Finding] = []
            try:
                for finding in findings:
                    if _clock() < deadline and await _alert(session_factory, redis, finding):
                        raised.append(finding)
            finally:
                # After each rule, and when the job is cut off inside one: the cool-downs are
                # spent, so nothing sends these again. Not awaited here: a dead webhook must not
                # hold back the rules that follow.
                if raised:
                    posts.append(_notify_operator(name, raised))
            fired += len(raised)
        if posts:
            await asyncio.wait(posts)  # unlike gather, a cut-off job leaves them running
    return fired
