"""Helpers for writing audit entries."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import and_, case, event, func, inspect, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction
from sqlalchemy.sql.elements import ColumnElement

from app.audit.context import audit_request_context
from app.config import get_settings
from app.extensions import extension_audit_reasons
from app.models.audit import ActorType, AuditAction, AuditLog

AUDIT_RESOURCE_MAX = 200
AUDIT_REASON_MAX = 500
AUDIT_REDACTED = "[redacted]"
AUDIT_FORMAT_VERSION = 1
AUDIT_FIXED_REASON = "Action recorded."
AUDIT_LEGACY_REASON = "Legacy audit detail removed."
MAX_AUDIT_EVIDENCE_IDS = 19
_RESOURCE_PREFIXES = ("device:", "user:", "erasure:", "erasure-side-effect:")
# Closed, system-authored paths whose security meaning must survive repair.
_FIXED_REASON_TEMPLATES: dict[AuditAction, tuple[str, ...]] = {
    AuditAction.rag_query: ("external_ai_disclosure",),
    AuditAction.bulk_egress_download: (
        "Bulk archive download admitted.",
        "Bulk backup download admitted.",
        "Bulk json download admitted.",
        "Bulk fhir download admitted.",
        "Bulk measurement_csv download admitted.",
    ),
    AuditAction.membership_role_change: (
        "owner",
        "auto-promoted on owner closure",
        "auto-promoted on owner erasure replay",
        "auto-promoted on owner leave",
        "auto-promoted on owner person erasure",
        "owner assigned by operator",
    ),
    AuditAction.connection_respond: ("accepted", "rejected"),
    # One auto-share setting's old -> new value (app/api/history.py). Bounded:
    # three switches and max_degree 1-10 (the schema's range).
    AuditAction.sharing_policy_update: (
        *(
            f"{name}: {old} -> {new}"
            for name in ("enabled", "only_hereditary", "receive_history_alerts")
            for old, new in (("on", "off"), ("off", "on"))
        ),
        *(f"max_degree: {a} -> {b}" for a in range(1, 11) for b in range(1, 11) if a != b),
    ),
    AuditAction.password_reset_hold_cancelled: (
        "owner_cancelled",
        "rescue_link",
        "password_changed",
        "email_changed",
        "account_recovered",
        "binding_changed",
    ),
    AuditAction.security_alert: (
        "rule=account_failures",
        "rule=ip_stuffing",
        "rule=service_failures",
        "rule=reset_spike",
        "rule=sensitive_on_new_device",
    ),
    AuditAction.link_confirm: ("confirmed",),
    # The rescue removed a factor, so the next reset waits (reset hold).
    AuditAction.account_rescued: ("factor_removed",),
    AuditAction.trusted_sender_confirmed: ("verified_login_email", "own", "accepted"),
    AuditAction.key_unwrap: ("backfill measurement rollups",),
    # Deliberate CLI provisioning paths (app/services/admin_bootstrap.py).
    AuditAction.admin_account_create: ("first_operator_bootstrap", "offline_operator_recovery"),
    # The audited offline CLI paths (app/operator_cli.py).
    AuditAction.admin_account_update: (
        "offline_operator_recovery",
        # A recovery that was told to change the stored role.
        "offline_operator_recovery_role_change",
        "offline_factor_reset",
        # Another super_admin's step-up-confirmed reset (app/api/admin.py).
        "online_factor_reset",
        # The operator's own step-up-confirmed changes (app/services/admin_account.py).
        "own_password_change",
        "own_passkey_add",
        "own_passkey_remove",
        "own_phone_add",
        # Invalidate-operator-auth --after-db-restore (app/operator_cli.py).
        "restored_operator_auth_invalidated",
    ),
    AuditAction.secops_alert_transition: (
        "acknowledged",
        "assigned",
        "resolved",
        "reopened",
        "suppressed",
        "auto_resolved",
        "promoted",
        "annotated",
    ),
    AuditAction.secops_entity_view: (
        "alert",
        "lookup_user_report",
        "lookup_incident",
        "lookup_support_ticket",
        "lookup_legal_request",
    ),
    AuditAction.secops_email_reveal: ("alert",),
    AuditAction.secops_mute_create: ("rule", "entity"),
    AuditAction.secops_mute_end: ("lifted", "expired", "creator_removed"),
    AuditAction.secops_block_create: (
        "network_1h",
        "network_24h",
        "network_7d",
        "coarse_1h",
        "coarse_24h",
        "coarse_7d",
    ),
    AuditAction.secops_block_lift: ("lifted",),
    AuditAction.secops_account_secured: ("console", "cli"),
    AuditAction.secops_test_alert: ("cli",),
    AuditAction.secops_after_restore: ("marked",),
    AuditAction.backup_restore: ("Restored backup",),
    # Patient AI-assistant connector: the kind, never a client's name.
    AuditAction.mcp_grant_create: ("connector", "oauth"),
    AuditAction.mcp_token_create: ("connector",),
    AuditAction.mcp_refresh_reuse: ("refresh_reuse",),
    # One reason per patient MCP tool or prompt and outcome, never an argument.
    AuditAction.mcp_tool: tuple(
        f"{name} {outcome}"
        for name in (
            "list_people",
            "list_data",
            "get_measurement_summary",
            "get_measurement_series",
            "get_labs",
            "get_records",
            "get_medications",
            "get_events",
            "get_sleep",
            "get_exercise",
            "list_documents",
            "search",
            "fetch",
            "log_measurement",
            "log_dose",
            "add_event",
            # The prompts read as the tools do, so they are audited the same way.
            "weekly_review",
            "doctor_visit_prep",
            "medication_check",
        )
        for outcome in ("ok", "refused", "error")
    ),
}
# An extension's own actions carry their reasons with them (``Extension.audit_reasons``).
_FIXED_REASON_TEMPLATES.update(
    {AuditAction(value): reasons for value, reasons in extension_audit_reasons().items()}
)
# Stored for the detector (secops rediscovery skips these rows); every reader sees the fixed reason.
_STORED_ONLY_REASONS: dict[AuditAction, tuple[str, ...]] = {
    AuditAction.rag_query: ("external_ai_disclosure",),
}
_COUNT_REASON_TEMPLATES: dict[AuditAction, str] = {
    AuditAction.api_token_revoke: "revoked all {count} API tokens",
    AuditAction.mcp_grant_revoke: "revoked all {count} assistant connections",
    AuditAction.measurement_create: "bulk create {count} measurements",
    AuditAction.extension_purge: "removed {count} extension tables",
}


def audit_subject_key(email: str) -> str:
    """The same opaque key for the same normalised address; never reversible to it."""
    secret = get_settings().jwt_secret.get_secret_value().encode("utf-8")
    message = b"dossiermd:audit:subject:v1\0" + email.encode("utf-8")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()[:32]


def bounded_audit_input(text: str | None, *, max_chars: int) -> str | None:
    if text is None:
        return None
    if not isinstance(text, str) or len(text) > max_chars:
        return AUDIT_REDACTED
    return str(text)


def _redact(text: str | None, *, max_chars: int = AUDIT_REASON_MAX) -> str | None:
    text = bounded_audit_input(text, max_chars=max_chars)
    if text is None or text == AUDIT_REDACTED:
        return text
    out: list[str] = []
    start = 0
    size = len(text)
    while start < size:
        if not (text[start].isalnum() or text[start] in "._%+-@"):
            out.append(text[start])
            start += 1
            continue
        end = start
        has_at = False
        while end < size and (text[end].isalnum() or text[end] in "._%+-@"):
            has_at = has_at or text[end] == "@"
            end += 1
        out.append("[email]" if has_at else text[start:end])
        start = end
    result = "".join(out)
    return result if len(result) <= max_chars else AUDIT_REDACTED


@dataclass(frozen=True)
class AuditDetails:
    related_ids: tuple[uuid.UUID, ...] = ()
    count: int | None = None
    phase: Literal["request", "batch", "complete", "failed"] | None = None
    cutoffs: tuple[datetime.datetime | None, datetime.datetime | None, datetime.datetime | None] = (
        None,
        None,
        None,
    )

    def __post_init__(self) -> None:
        if (
            type(self.related_ids) is not tuple
            or len(self.related_ids) > MAX_AUDIT_EVIDENCE_IDS
            or any(not isinstance(value, uuid.UUID) for value in self.related_ids)
            or (
                self.count is not None
                and (type(self.count) is not int or not 0 <= self.count < 2**63)
            )
            or self.phase not in (None, "request", "batch", "complete", "failed")
            or type(self.cutoffs) is not tuple
            or len(self.cutoffs) != 3
            or any(
                value is not None
                and (
                    not isinstance(value, datetime.datetime)
                    or value.tzinfo is None
                    or value.utcoffset() != datetime.timedelta(0)
                )
                for value in self.cutoffs
            )
        ):
            raise ValueError("Invalid audit details.")
        # asyncpg's database UUIDs are subclasses; keep evidence driver-independent.
        object.__setattr__(
            self, "related_ids", tuple(uuid.UUID(int=value.int) for value in self.related_ids)
        )


@dataclass(frozen=True)
class AuditFields:
    resource: str | None
    reason: str
    evidence_ids: tuple[str, ...]
    format_version: int


class AuditEvidenceOverflowError(ValueError):
    """A complete evidence set exceeds the writer's bound."""


def _uuid_token(token: str) -> str | None:
    if len(token) != 36:
        return None
    try:
        value = str(uuid.UUID(token))
    except ValueError:
        return None
    return value if value == token.lower() else None


def _evidence_tokens(text: str | None) -> set[str]:
    # Consume each hexadecimal/hyphen run once, including invalid extended IDs.
    result: set[str] = set()
    if text is None:
        return result
    start = 0
    while start < len(text):
        if text[start] not in "0123456789abcdefABCDEF-":
            start += 1
            continue
        end = start + 1
        while end < len(text) and text[end] in "0123456789abcdefABCDEF-":
            end += 1
        if end - start == 36:
            value = _uuid_token(text[start:end])
            if value is not None:
                result.add(value)
        start = end
    return result


def _resource_uuid(resource: str | None) -> str | None:
    if resource is None:
        return None
    for prefix in _RESOURCE_PREFIXES:
        if resource.startswith(prefix):
            resource = resource[len(prefix) :]
            break
    return _uuid_token(resource)


def audit_resource_sql() -> ColumnElement[str | None]:
    """SQL counterpart of _resource_uuid, for safe filtering before pagination."""
    resource = func.lower(
        case(
            *(
                (
                    func.substr(AuditLog.resource, 1, len(prefix)) == prefix,
                    func.substr(AuditLog.resource, len(prefix) + 1),
                )
                for prefix in _RESOURCE_PREFIXES
            ),
            else_=AuditLog.resource,
        )
    )
    return case(
        (
            and_(
                func.length(resource) == 36,
                resource.regexp_match(
                    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
                ),
            ),
            resource,
        ),
        else_=None,
    )


def audit_search_sql(query: str) -> ColumnElement[bool]:
    # Only the two fixed policy messages are searchable reasons. Detailed
    # templates stay display-only; never filter on their raw text.
    fixed_reason = case(
        (AuditLog.reason.in_((AUDIT_FIXED_REASON, AUDIT_LEGACY_REASON)), AuditLog.reason),
        *(
            (and_(AuditLog.action == action, AuditLog.reason.in_(reasons)), AUDIT_FIXED_REASON)
            for action, reasons in _STORED_ONLY_REASONS.items()
        ),
        (
            AuditLog.action.not_in(
                (
                    AuditAction.key_unwrap,
                    AuditAction.audit_prune_request,
                    AuditAction.audit_prune_result,
                    *_FIXED_REASON_TEMPLATES,
                    *_COUNT_REASON_TEMPLATES,
                )
            ),
            case(
                (AuditLog.format_version == AUDIT_FORMAT_VERSION, AUDIT_FIXED_REASON),
                else_=AUDIT_LEGACY_REASON,
            ),
        ),
        else_=None,
    )
    like = f"%{query}%"
    return or_(
        AuditLog.action.ilike(like),
        audit_resource_sql().ilike(like),
        fixed_reason.ilike(like),
    )


def _unwrap_reason(count: int) -> str:
    return f"{count} key unwrap{'s' if count != 1 else ''}"


def _unwrap_count(reason: str | None) -> int | None:
    if reason is None:
        return None
    digits, _, _ = reason.partition(" ")
    if not 1 <= len(digits) <= 19 or any(c not in "0123456789" for c in digits):
        return None
    count = int(digits)
    return count if count < 2**63 and reason == _unwrap_reason(count) else None


def _read_count_reason(template: str, reason: str | None) -> str | None:
    if reason is None:
        return None
    prefix, suffix = template.split("{count}")
    if not reason.startswith(prefix) or not reason.endswith(suffix):
        return None
    digits = reason[len(prefix) : len(reason) - len(suffix)]
    if not 1 <= len(digits) <= 19 or any(c not in "0123456789" for c in digits):
        return None
    count = int(digits)
    rebuilt = template.format(count=count)
    return rebuilt if count < 2**63 and rebuilt == reason else None


_PRUNE_PREFIXES: dict[Literal["request", "batch", "complete", "failed"], str] = {
    "request": "Prune requested.",
    "batch": "Prune batch completed.",
    "complete": "Prune completed.",
    "failed": "Prune stopped.",
}


def _prune_reason(details: AuditDetails) -> str:
    if details.phase not in _PRUNE_PREFIXES or details.count is None:
        raise ValueError("invalid_audit_prune_details")
    routine, standard, security = (
        cutoff.isoformat() if cutoff is not None else "none" for cutoff in details.cutoffs
    )
    reason = (
        f"{_PRUNE_PREFIXES[details.phase]} deleted={details.count} "
        f"routine_cutoff={routine} standard_cutoff={standard} security_cutoff={security}"
    )

    if len(reason) > AUDIT_REASON_MAX:
        raise ValueError("invalid_audit_prune_details")
    return reason


def _read_prune_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    prefix, separator, values = reason.partition(" deleted=")
    phase = next((key for key, value in _PRUNE_PREFIXES.items() if value == prefix), None)
    if not separator or phase is None:
        return None
    parts = ("deleted=" + values).split(" ")
    names = ("deleted", "routine_cutoff", "standard_cutoff", "security_cutoff")
    if len(parts) != 4 or any(
        not part.startswith(name + "=") for part, name in zip(parts, names, strict=True)
    ):
        return None
    count = parts[0][len("deleted=") :]
    if not 1 <= len(count) <= 19 or any(c not in "0123456789" for c in count):
        return None
    try:
        cutoffs = tuple(
            None if value == "none" else datetime.datetime.fromisoformat(value)
            for value in (part.split("=", 1)[1] for part in parts[1:])
        )
        details = AuditDetails(
            count=int(count), phase=phase, cutoffs=(cutoffs[0], cutoffs[1], cutoffs[2])
        )
        rebuilt = _prune_reason(details)
    except ValueError:
        return None
    return rebuilt if rebuilt == reason else None


def _prune_reason_parts(reason: str | None) -> tuple[str, int] | None:
    safe = _read_prune_reason(reason)
    if safe is None:
        return None
    prefix, _, values = safe.partition(" deleted=")
    phase = next(key for key, value in _PRUNE_PREFIXES.items() if value == prefix)
    return phase, int(values.partition(" ")[0])


def read_prune_phase(reason: str | None) -> str | None:
    parts = _prune_reason_parts(reason)
    return None if parts is None else parts[0]


def read_prune_batch_count(reason: str | None) -> int | None:
    parts = _prune_reason_parts(reason)
    return parts[1] if parts is not None and parts[0] == "batch" else None


def sanitize_audit_fields(
    action: AuditAction,
    resource: str | None,
    reason: str | None,
    *,
    legacy: bool = False,
    details: AuditDetails | None = None,
) -> AuditFields:
    """Project operational fields without reading any clinical source or trusting text."""
    resource = bounded_audit_input(resource, max_chars=AUDIT_RESOURCE_MAX)
    reason = bounded_audit_input(reason, max_chars=AUDIT_REASON_MAX)
    primary = _resource_uuid(resource)
    evidence = _evidence_tokens(resource) | _evidence_tokens(reason)
    if details is not None:
        evidence.update(str(value) for value in details.related_ids)
    if primary is not None:
        evidence.add(primary)
    if len(evidence) > MAX_AUDIT_EVIDENCE_IDS:
        raise AuditEvidenceOverflowError("Too many audit evidence IDs.")
    return AuditFields(
        primary,
        _audit_reason(action, reason, legacy=legacy, details=details),
        tuple(sorted(evidence)),
        AUDIT_FORMAT_VERSION,
    )


def _audit_reason(
    action: AuditAction, reason: str | None, *, legacy: bool, details: AuditDetails | None = None
) -> str:
    safe_reason = AUDIT_LEGACY_REASON if legacy else AUDIT_FIXED_REASON
    if reason in (AUDIT_FIXED_REASON, AUDIT_LEGACY_REASON):
        safe_reason = reason
    for template in _FIXED_REASON_TEMPLATES.get(action, ()):
        if reason == template:
            return template
    if action in _COUNT_REASON_TEMPLATES:
        template = _COUNT_REASON_TEMPLATES[action]
        if details is not None and details.count is not None:
            return template.format(count=details.count)
        return _read_count_reason(template, reason) or safe_reason
    if action is AuditAction.key_unwrap:
        count = (
            details.count
            if details is not None and details.count is not None
            else _unwrap_count(reason)
        )
        if count is not None:
            safe_reason = _unwrap_reason(count)
    elif action in (AuditAction.audit_prune_request, AuditAction.audit_prune_result):
        if details is not None and details.phase is not None and details.count is not None:
            safe_reason = _prune_reason(details)
        else:
            safe_reason = _read_prune_reason(reason) or safe_reason
    return safe_reason


def audit_entry_fields(row: AuditLog) -> AuditFields:
    # Evidence is not displayed. Never collect it or apply the writer's evidence cap
    # on a read: malformed/over-cap legacy evidence must not make the feed unavailable.
    resource = bounded_audit_input(row.resource, max_chars=AUDIT_RESOURCE_MAX)
    reason = bounded_audit_input(row.reason, max_chars=AUDIT_REASON_MAX)
    shown = _audit_reason(row.action, reason, legacy=row.format_version != AUDIT_FORMAT_VERSION)
    if shown in _STORED_ONLY_REASONS.get(row.action, ()):
        shown = AUDIT_FIXED_REASON
    return AuditFields(
        _resource_uuid(resource),
        shown,
        (),
        AUDIT_FORMAT_VERSION,
    )


# Key under which the per-request key_unwrap aggregation buffer lives on ``session.info``.
# The buffer is *opt-in*: it exists only after ``activate_key_unwrap_aggregation`` is
# called for a live request (see ``app.db.request_session``). A fresh request gets a
# fresh session and therefore a fresh ``session.info``, so the
# buffer is naturally request-scoped and can't leak across requests — no teardown needed.
# Worker jobs / CLI never activate it, so their boundary opens keep writing one audit row
# each (per-op attribution, which workers rely on).
_KEY_UNWRAP_BUFFER = "mm_key_unwrap_agg"
# Those rows, until they are committed (``save_rolled_back_key_unwraps``).
_KEY_UNWRAP_ROWS = "mm_key_unwrap_rows"


def activate_key_unwrap_aggregation(session: AsyncSession) -> None:
    """Turn on per-request ``key_unwrap`` aggregation for this request's session.

    A single request often opens the crypto boundary many times (a person page fans out
    across records/measurements/labs/…). Without this, each open writes its own
    ``key_unwrap`` row and the audit log is dominated by that read-path noise. With the
    buffer active, ``record_audit`` folds all of a request's unwraps of the same
    ``(family, actor)`` into ONE row per transaction, whose reason carries the count ("N key
    unwraps").
    The count is preserved — the trail is aggregated, never dropped."""
    session.info.setdefault(_KEY_UNWRAP_BUFFER, {})


def _rolled_back(row: AuditLog) -> bool:
    """The row was added and its transaction or savepoint was undone; a committed row is not."""
    return bool(inspect(row).transient)


# Not ``after_soft_rollback``: a savepoint that a failed flush undid ends without that event.
@event.listens_for(Session, "after_transaction_end")
def _recount_after_savepoint(session: Session, ended: SessionTransaction) -> None:
    """A savepoint rollback sets a surviving row back to its older count: write the full one."""
    if not ended.nested:
        return
    for row, count, evidence, root in session.info.get(_KEY_UNWRAP_BUFFER, {}).values():
        if root is session.get_transaction() and not _rolled_back(row):
            row.reason = _unwrap_reason(count)
            row.evidence_ids = sorted(evidence)


async def record_audit(
    session: AsyncSession,
    *,
    actor_type: ActorType,
    actor_id: str,
    action: AuditAction,
    family_id: uuid.UUID | None = None,
    resource: str | None = None,
    reason: str | None = None,
    details: AuditDetails | None = None,
    subject_key: str | None = None,
    actor_family_id: uuid.UUID | None = None,
) -> AuditLog:
    """Append an audit row. The caller's transaction commits it.

    ``actor_family_id`` is the family a person of a connected family acts for; it is kept only
    when it differs from ``family_id``.

    The request's address and client come from ``app.audit.context``, and ``sink_pending`` marks
    the row for the off-database copy. ``subject_key`` is kept only on ``login_failed``.

    When a request has activated ``key_unwrap`` aggregation, repeated ``key_unwrap`` rows
    for the same ``(family, actor)`` are folded into a single row (count in the reason)
    instead of one row per boundary open. A committed row never changes: the off-database copy
    may already hold it, so the next open starts a new row. A row lost to a rollback passes its
    count on to the next one (``save_lost_key_unwraps`` at the latest)."""
    fields = sanitize_audit_fields(action, resource, reason, details=details)
    evidence = audit_request_context()
    sink_pending = get_settings().audit_sink_enabled
    buf = session.info.get(_KEY_UNWRAP_BUFFER)
    if buf is not None and action is AuditAction.key_unwrap:
        # Aggregate onto one pending row per (family, actor) for this request. The row is
        # added to (and committed by) the request session; subsequent opens bump the
        # count in place. A commit ends the row's transaction, and the next open starts a
        # fresh row and count. A rollback removes the row but not its buffer entry; the next
        # open starts a fresh row that carries the lost count on.
        key = (family_id, actor_type, actor_id)
        increment = details.count if details is not None and details.count is not None else 1
        entry = buf.get(key)
        if (
            entry is None
            or entry[0] not in session
            or entry[3] is not session.sync_session.get_transaction()
        ):
            if entry is not None and _rolled_back(entry[0]):
                increment += entry[1]
            row: AuditLog = AuditLog(
                actor_type=actor_type,
                actor_id=actor_id,
                action=action,
                family_id=family_id,
                resource=fields.resource,
                reason=_unwrap_reason(increment),
                evidence_ids=list(fields.evidence_ids),
                format_version=fields.format_version,
                ip=evidence.ip,
                client=evidence.client,
                sink_pending=sink_pending,
            )
            session.add(row)
            buf[key] = [
                row,
                increment,
                set(fields.evidence_ids),
                session.sync_session.get_transaction(),
            ]
        else:
            # The count and the evidence IDs come from the buffer, never from the row: a replayed
            # create expires every loaded row, and reading one here would lazy-load it.
            merged = entry[2] | set(fields.evidence_ids)
            if len(merged) > MAX_AUDIT_EVIDENCE_IDS:
                raise ValueError("Too many audit evidence IDs.")
            count = entry[1] + increment
            AuditDetails(count=count)
            entry[1:3] = [count, merged]
            entry[0].reason = _unwrap_reason(count)
            entry[0].evidence_ids = sorted(merged)
        row = buf[key][0]
        return row

    row = AuditLog(
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        family_id=family_id,
        actor_family_id=actor_family_id if actor_family_id != family_id else None,
        resource=fields.resource,
        reason=fields.reason,
        evidence_ids=list(fields.evidence_ids),
        format_version=fields.format_version,
        ip=evidence.ip,
        client=evidence.client,
        subject_key=subject_key if action is AuditAction.login_failed else None,
        sink_pending=sink_pending,
    )
    session.add(row)
    if action is AuditAction.key_unwrap:
        # When the key was opened, which the database default would lose if the row is saved again.
        row.created_at = datetime.datetime.now(datetime.UTC)
        session.info.setdefault(_KEY_UNWRAP_ROWS, []).append(row)
    return row


@event.listens_for(Session, "after_commit")
def _forget_committed_key_unwraps(session: Session) -> None:
    rows = session.info.get(_KEY_UNWRAP_ROWS)
    if rows and not session.in_nested_transaction():  # a released savepoint isn't committed yet
        rows[:] = [row for row in rows if _rolled_back(row)]


def save_rolled_back_key_unwraps(session: Session) -> None:
    """Commit the ``key_unwrap`` rows of a job or CLI session that no commit kept: the keys were
    opened, whatever became of the work. Ends the open transaction, so only a closing session
    calls it (``app.db.RestoreGuardedSession``)."""
    if not session.info.get(_KEY_UNWRAP_ROWS):
        return
    # As closing does: the caller may still read what this session loaded, so don't expire it.
    session.expunge_all()
    session.rollback()
    lost = [row for row in session.info.pop(_KEY_UNWRAP_ROWS) if _rolled_back(row)]
    if lost:
        session.add_all(lost)
        session.commit()


async def save_lost_key_unwraps(session: AsyncSession) -> None:
    """Write again, and commit, the ``key_unwrap`` counts whose row a rollback removed: the keys
    were opened, whatever became of the request. Call it with no transaction open. It does
    nothing, and starts no transaction, when no count was lost."""
    buf = session.info.get(_KEY_UNWRAP_BUFFER, {})
    lost = [key for key, entry in buf.items() if _rolled_back(entry[0])]
    for family_id, actor_type, actor_id in lost:
        await record_audit(
            session,
            actor_type=actor_type,
            actor_id=actor_id,
            action=AuditAction.key_unwrap,
            family_id=family_id,
            details=AuditDetails(count=0),  # record_audit carries the lost count on
        )
    if lost:
        await session.commit()


async def rollback_keeping_key_unwraps(session: AsyncSession) -> None:
    """Roll the request back, but keep its log of the family keys it opened, at once.

    For a request that ends its transaction early, to hold no connection during a long wait.
    Any other rollback needs no call: the end of the request saves the lost counts
    (``app.db.request_session``)."""
    await session.rollback()
    await save_lost_key_unwraps(session)
