"""Retention decisions for personal data outside non-null family scopes.

Family erasure stays in services/erasure/sweep.py. This daily job enforces only
time-based deletion/scrubbing; login-owned, deliberately kept and already-pruned
tables are registered so the metadata drift test can require an explicit decision.
"""

from __future__ import annotations

import dataclasses
import datetime
import logging
from collections.abc import Callable
from typing import Any, Literal, cast

from sqlalchemy import Table, case, delete, func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.extensions import extension_retention_rules
from app.models import Base
from app.models.auth_session import AuthSession

logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Rule:
    action: Literal["delete", "scrub", "with_login", "kept", "existing"]
    window_days: int | None = None
    clock: str | None = None
    where: Callable[[Table], Any] | None = None
    scrub: tuple[str, ...] = ()
    reason: str = ""
    # The clock as an expression, when it is not one column; ``clock`` then only describes it.
    clock_expr: Callable[[Table], Any] | None = None


def _live_mcp_grant(clients: Table) -> Any:
    grants = Base.metadata.tables["mcp_grants"]
    return (
        select(grants.c.id)
        .where(grants.c.client_id == clients.c.id, grants.c.revoked_at.is_(None))
        .exists()
    )


def _ended_mcp_grant(grants: Table) -> Any:
    """Revoked, or left with no token row at all: its sign-in was never finished, or its last
    token ended and was deleted 30 days later."""
    tokens = Base.metadata.tables["mcp_tokens"]
    return or_(
        grants.c.revoked_at.is_not(None),
        ~select(tokens.c.id).where(tokens.c.grant_id == grants.c.id).exists(),
    )


RETENTION_RULES: dict[str, Rule] = {
    "assistant_threads": Rule(
        "existing",
        reason=(
            "Conversational cache follows explicit thread/family deletion and "
            "erase_person_threads; no age-based expiry."
        ),
    ),
    "assistant_thread_subjects": Rule(
        "existing",
        reason=(
            "Dependency evidence cascades with thread/family and is removed by "
            "erase_person_threads; never prune independently."
        ),
    ),
    "assistant_thread_sources": Rule(
        "existing",
        reason=(
            "Dependency evidence cascades with thread/family and is removed by "
            "erase_person_threads; never prune independently."
        ),
    ),
    "connector_deletions": Rule(
        "kept",
        reason=(
            "Follows person/family erasure; expiry would let the next sync bring a deleted "
            "night or workout back."
        ),
    ),
    "integrations": Rule(
        "kept",
        reason=(
            "Connector follows person/family erasure; login deletion clears actor attribution; "
            "no age-based expiry."
        ),
    ),
    "instance_settings": Rule(
        "kept",
        reason=(
            "Installation settings and authority-repair checkpoints persist until instance "
            "removal; "
            "never patient authority."
        ),
    ),
    "claim_grants": Rule(
        "delete",
        30,
        "expires_at",
        reason=(
            "Claim permissions expire after 24 hours; operational rows are removed 30 days "
            "after expiry, or earlier by person/family/login erasure."
        ),
    ),
    "users": Rule(
        "with_login", reason="Account metadata, including date/clock styles; deleted with login."
    ),
    "webauthn_credentials": Rule("with_login", reason="Cascades on login deletion."),
    "memberships": Rule("with_login", reason="Cascades on login deletion."),
    "api_usage_daily": Rule("with_login", reason="Cascades on login/token deletion."),
    "personal_access_tokens": Rule("with_login", reason="Cascades on login deletion."),
    "trusted_senders": Rule("with_login", reason="Email-in senders; cascades on login deletion."),
    "auth_sessions": Rule(
        "with_login",
        reason="Sign-in sessions cascade with their login or operator account; "
        "the session prune bounds expired ones.",
    ),
    "totp_used_steps": Rule(
        "with_login",
        reason="Spent authenticator steps cascade with the login; the session prune bounds them.",
    ),
    "auth_security_notices": Rule(
        "delete",
        730,
        "delivered_at",
        where=lambda t: t.c.delivered_at.is_not(None),
        reason="Account security-notice intents: delivered ones expire after the 730-day "
        "security window; undelivered ones stay retryable until login deletion cascades them.",
    ),
    "password_reset_authorities": Rule(
        "delete",
        0,
        "expires_at",
        reason="Single-use reset links: a row, consumed or not, is deleted once its original "
        "30-minute expiry has passed; login deletion cascades the rest.",
    ),
    "account_rescue_links": Rule(
        "delete",
        7,
        "expires_at",
        reason="Each mailed rescue link goes seven days after its 72-hour expiry, consumed or "
        "not; login deletion cascades the rest.",
    ),
    "password_reset_holds": Rule(
        "existing",
        reason="The minute release_password_reset_holds cron deletes each hold at its release "
        "time; login deletion cascades the rest.",
    ),
    "person_creation_daily": Rule(
        "existing",
        reason="Daily new-person counters: retention_sweep prunes a UTC day once two "
        "complete UTC days have passed (never the current day, never on person or login "
        "deletion: no FK, opaque ids only); never family export data.",
    ),
    "sse_tickets": Rule(
        "existing",
        reason="One-use event-stream tickets: the minute prune_sse_tickets_job deletes each "
        "row, consumed or not, five minutes after its 60-second expiry; login, session and "
        "device deletion cascade the rest; never family export data.",
    ),
    "refresh_credentials": Rule(
        "existing",
        reason="Account authentication state; session pruning bounds credentials/envelopes and "
        "session deletion cascades them; never family export data.",
    ),
    "browser_auth_contexts": Rule(
        "existing",
        reason="Account authentication state; session pruning expires contexts after dependent "
        "sessions end; never family export data.",
    ),
    "legacy_refresh_exchanges": Rule(
        "existing",
        reason="Account authentication state; session pruning retains spent-token tombstones "
        "through source expiry; never family export data.",
    ),
    "user_devices": Rule(
        "delete",
        30,
        "revoked_at",
        where=lambda t: (
            t.c.revoked_at.is_not(None)
            & ~select(AuthSession.id).where(AuthSession.device_id == t.c.id).exists()
        ),
        reason="Revoked devices expire after 30 days once session pruning has removed all "
        "dependent chains; device CASCADE must not shorten session retention.",
    ),
    "invitations": Rule(
        "delete",
        30,
        "coalesce(terminal updated_at, expires_at)",
        where=lambda t: or_(t.c.status.in_(("accepted", "revoked")), t.c.status == "pending"),
        reason="No accepted_at/revoked_at: terminals use updated_at; pending uses expires_at.",
    ),
    "erasure_requests": Rule("kept", reason="The erasure record — ids and timestamps only."),
    "restore_replays": Rule(
        "kept", reason="Installation restore/replay fence; ids and state only."
    ),
    "erasure_ledger_entries": Rule(
        "kept",
        reason="Installation-local copy of the external erasure ledger index; ids only.",
    ),
    "erasure_ledger_checkpoints": Rule(
        "kept", reason="Installation-local ledger index verification state; no personal data."
    ),
    "erasure_side_effects": Rule(
        "delete",
        30,
        "completed_at",
        where=lambda t: t.c.completed_at.is_not(None),
        reason="Completed outbox receipts expire after 30 days; pending work must survive.",
    ),
    "blob_deletes": Rule(
        "existing",
        reason="blob_delete_sweep: a row goes once its file is deleted, and never before.",
    ),
    "audit_logs": Rule("existing", reason="prune_audit_log_job (app/services/audit_retention.py)"),
    "intake_submit_receipts": Rule(
        "existing",
        reason="prune_idempotency_keys_job: seven-day capability receipts; link deletion cascades.",
    ),
    "idempotency_keys": Rule("existing", reason="prune_idempotency_keys_job"),
    "export_jobs": Rule("existing", reason="prune_export_jobs_job"),
    "import_runs": Rule(
        "delete",
        0,
        "expires_at",
        where=lambda t: t.c.status == "pending",
        reason="A file-import preview nobody saved goes once its 24-hour expiry has passed; "
        "completed and failed runs are the person's import history and stay with the family.",
    ),
    "metric_snapshots": Rule(
        "delete", 90, "captured_at", reason="Operator console charts; no personal data."
    ),
    "email_challenges": Rule(
        "delete",
        1,
        "coalesce(consumed_at, expires_at)",
        clock_expr=lambda t: func.coalesce(t.c.consumed_at, t.c.expires_at),
        reason="Email codes go a day after they were used, which clears their payload at once, "
        "or a day after they expired.",
    ),
    "admin_users": Rule("kept", reason="Operator staff data, handled outside the app."),
    # Operator realm: cascades with the operator account; never patient data.
    "admin_webauthn_credentials": Rule(
        "kept",
        reason="Operator factor public keys; removed by authorized reset or with the operator.",
    ),
    "admin_security_notices": Rule(
        "kept", reason="Operator in-console security notices; deleted with the operator account."
    ),
    "admin_session_assurance": Rule(
        "existing", reason="Cascades with its operator session; session pruning bounds sessions."
    ),
    **{
        name: Rule(
            "existing",
            reason="Transient operator proofs; prune_operator_security_state removes rows "
            "expired over 24 hours; cascades with the operator.",
        )
        for name in (
            "admin_enrollment_capabilities",
            "admin_webauthn_challenges",
            "admin_step_up_receipts",
        )
    },
    "secops_events": Rule(
        "existing", reason="secops_prune job: time-budgeted, 90 or 14 days by signal kind."
    ),
    "secops_alerts": Rule(
        "existing",
        reason="secops_prune job: 730 days; entity identifiers are cleared 90 days after "
        "closure, and login erasure tombstones an account key at once.",
    ),
    "secops_mutes": Rule("existing", reason="secops_prune job: 730 days."),
    "secops_blocks": Rule("existing", reason="secops_prune job: 730 days."),
    "secops_unwrap_hourly": Rule("existing", reason="secops_prune job: 30 days."),
    # The patient AI-assistant connector.
    "mcp_clients": Rule(
        "delete",
        180,
        "coalesce(last_used_at, created_at)",
        where=lambda t: ~_live_mcp_grant(t),
        reason="Client registrations hold no personal data; pruned when unused 180 days and no "
        "live grant names them.",
    ),
    "mcp_grants": Rule(
        "delete",
        30,
        "coalesce(revoked_at, created_at)",
        where=_ended_mcp_grant,
        clock_expr=lambda t: func.coalesce(t.c.revoked_at, t.c.created_at),
        reason="AI assistant connector grants: a revoked grant goes 30 days after revocation and "
        "its tokens cascade; a grant left with no token goes once it is 30 days old; a live "
        "grant goes with its login or family.",
    ),
    "mcp_tokens": Rule(
        "delete",
        30,
        "coalesce(revoked_at, expires_at)",
        reason="AI assistant connector tokens (access, refresh, connector): deleted 30 days after "
        "they were revoked, rotated or expired; the rest cascade with their grant.",
    ),
    "unit_connections": Rule(
        "kept",
        reason="Family bridge: erase_bridge_rows on either family; requester attribution SET NULL.",
    ),
    "member_links": Rule(
        "kept",
        reason="Family/person bridge: erase_bridge_rows; proposer/confirmer attribution SET NULL.",
    ),
    "shared_records": Rule(
        "kept",
        reason="Family bridge: erase_bridge_rows on either family; sharer attribution SET NULL.",
    ),
}

# Rules for the tables of the extensions named in DM_EXTENSIONS (app/extensions.py).
RETENTION_RULES.update(extension_retention_rules(RETENTION_RULES))

RETENTION_BATCH_SIZE = 5_000


def _clock(table: Table, rule: Rule) -> Any:
    if rule.clock_expr is not None:
        return rule.clock_expr(table)
    if table.name == "invitations":
        # updated_at is always non-null, so only use it for accepted/revoked rows.
        # Pending invites age from expiry, never from creation or an unrelated update.
        return func.coalesce(
            case((table.c.status.in_(("accepted", "revoked")), table.c.updated_at)),
            table.c.expires_at,
        )
    if table.name == "mcp_tokens":
        return func.coalesce(table.c.revoked_at, table.c.expires_at)
    if table.name == "mcp_clients":
        return func.coalesce(table.c.last_used_at, table.c.created_at)
    return table.c[cast(str, rule.clock)]


async def _sweep_table(session: AsyncSession, name: str, rule: Rule, ref: datetime.datetime) -> int:
    table = Base.metadata.tables[name]
    eligible = _clock(table, rule) < ref - datetime.timedelta(days=cast(int, rule.window_days))
    if rule.where is not None:
        eligible &= rule.where(table)
    if rule.action == "scrub":
        # Once scrubbed, exclude the row from the next batch and repeat sweeps.
        eligible &= or_(*(table.c[column].is_not(None) for column in rule.scrub))
    total = 0
    while True:
        ids = list(
            (
                await session.execute(
                    select(table.c.id).where(eligible).limit(RETENTION_BATCH_SIZE)
                )
            ).scalars()
        )
        if not ids:
            return total
        statement = (
            delete(table)
            if rule.action == "delete"
            else update(table).values({column: None for column in rule.scrub})
        )
        # Recheck eligibility in case a terminal row was reopened meanwhile.
        result = cast(
            CursorResult[Any],
            await session.execute(statement.where(table.c.id.in_(ids), eligible)),
        )
        total += result.rowcount
        await session.commit()
        if len(ids) < RETENTION_BATCH_SIZE:
            return total


async def run_retention_sweep(*, now: datetime.datetime | None = None) -> dict[str, int]:
    """Delete/scrub eligible rows in 5,000-row transactions; return counts per swept table.
    A table that fails is left for the next night and never stops the others; the sweep then
    raises, so the job counts as failed."""
    ref = now or datetime.datetime.now(tz=datetime.UTC)
    counts: dict[str, int] = {}
    failed: list[str] = []
    async with db.SessionLocal() as session:
        for name, rule in RETENTION_RULES.items():
            if rule.action not in ("delete", "scrub"):
                continue
            try:
                counts[name] = await _sweep_table(session, name, rule, ref)
            except SQLAlchemyError as exc:
                await session.rollback()
                # The class name only: a driver error's text can carry the row's values.
                logger.warning("retention sweep failed table=%s: %s", name, type(exc).__name__)
                failed.append(name)
        counts["person_creation_daily"] = await prune_person_creation_daily(session, now=ref)
    if failed:
        raise RuntimeError(f"retention sweep failed for {', '.join(failed)}")
    return counts


async def prune_person_creation_daily(session: Any, *, now: datetime.datetime) -> int:
    """Delete daily new-person counters older than two complete UTC days, in bounded
    batches. A counter is abuse metadata: it never outlives its day by more than that, and
    deleting a person never touches it."""
    from app.models.quota import PersonCreationDaily

    cutoff = now.astimezone(datetime.UTC).date() - datetime.timedelta(days=2)
    table = PersonCreationDaily.__table__
    total = 0
    while True:
        keys = (
            await session.execute(
                select(table.c.actor_user_id, table.c.utc_day)
                .where(table.c.utc_day < cutoff)
                .limit(RETENTION_BATCH_SIZE)
            )
        ).all()
        if not keys:
            return total
        for actor_user_id, utc_day in keys:
            await session.execute(
                delete(table).where(
                    table.c.actor_user_id == actor_user_id, table.c.utc_day == utc_day
                )
            )
        total += len(keys)
        await session.commit()
        if len(keys) < RETENTION_BATCH_SIZE:
            return total
