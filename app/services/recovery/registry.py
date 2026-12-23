"""The invalidation registry for a whole-database restore (``regional-restore``).

A raw database snapshot carries every grant that existed when it was taken. Before a restored
deployment serves, ``invalidate_restored_authority`` kills them all, through an EXPLICIT policy
per table: authority-bearing columns are DISCOVERED from mapper metadata
(token/secret/password/credential/challenge/wrap/hash names), as are scheduled dispatch tables
and outbox/job kinds, and every discovery must be covered by a handler or a written
non-authority exclusion. A new ``claim_token_hash`` column, scheduled table or outbox kind fails
``tests/test_recovery_registry.py`` (and the restore) until it is classified.

Health data, family recovery-phrase wraps and password/factor verifiers survive: this is not a
blanket ciphertext wipe. No vendor is called and no mail is sent here; the effects are database
writes in the caller's transaction (no commit). Ported without its quarantine.
"""

from __future__ import annotations

import dataclasses
import datetime
import importlib
import re
import uuid
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from sqlalchemy import Table, and_, delete, null, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.extensions import extension_recovery_policies

AUTHORITY_COLUMN = re.compile(
    r"token|secret|password|credential|challenge|wrapped|api_key|code_hmac|cek_|_hash$|_hmac$"
    # A bare redeemable ``code``, any ``*state`` and any ``*attempts`` column (an outbox or job
    # whose scheduling column is not named like SCHEDULE_COLUMN).
    r"|^code$|(^|_)state$|attempts$"
)
SCHEDULE_COLUMN = re.compile(
    r"^(next_attempt_at|scheduled_at|next_run_at|due_at|run_at|veto_deadline|release_at)$"
)
_NOT_AUTHORITY_NAMES = frozenset({"token_version"})  # a counter, bumped by the handlers

# Test seam: extra unmapped tables discovery must also classify.
_extra_tables_for_tests: list[Table] = []

RECOVERY_REASON = "regional_recovery"
RECOVERY_CANCELLED = "recovery_cancelled"


class RegistryDriftError(RuntimeError):
    """Discovered authority that has no handler or written exclusion. ``items`` are
    ``table.column`` / ``table:schedule`` / ``table:kind=<k>`` / ``stale:...`` names."""

    def __init__(self, items: list[str]) -> None:
        super().__init__("recovery_registry_drift")
        self.items = items


@dataclasses.dataclass
class InvalidationContext:
    session: AsyncSession
    now: datetime.datetime


Handler = Callable[[InvalidationContext], Awaitable[int]]


@dataclasses.dataclass(frozen=True)
class Policy:
    action: str  # "invalidate" | "preserve"
    columns: frozenset[str]
    reason: str
    handler: Handler | None = None


def _t(name: str) -> Table:
    from app.models import Base

    return Base.metadata.tables[name]


async def _rowcount(ctx: InvalidationContext, statement: Any) -> int:
    result = await ctx.session.execute(statement.execution_options(synchronize_session=False))
    return int(getattr(result, "rowcount", 0) or 0)


def _delete_all(name: str) -> Handler:
    async def handler(ctx: InvalidationContext) -> int:
        return await _rowcount(ctx, delete(_t(name)))

    return handler


def _revoke_at(name: str, *, unconsumed: bool = False) -> Handler:
    async def handler(ctx: InvalidationContext) -> int:
        table = _t(name)
        where: Any = table.c.revoked_at.is_(None)
        if unconsumed:
            where = and_(where, table.c.consumed_at.is_(None))
        return await _rowcount(ctx, update(table).where(where).values(revoked_at=ctx.now))

    return handler


def _set_values(name: str, where: Callable[[Table], Any], **values: Any) -> Handler:
    async def handler(ctx: InvalidationContext) -> int:
        table = _t(name)
        return await _rowcount(ctx, update(table).where(where(table)).values(**values))

    return handler


async def _bump_user_versions(ctx: InvalidationContext) -> int:
    table = _t("users")
    # A staged zero-knowledge reset (or the one-time grant a released escrow left) is pending
    # authority to replace the credential. Its ``password_reset_holds`` row is deleted by that
    # table's handler, so the stage is dropped with it: a restored stage must never apply.
    return await _rowcount(
        ctx,
        update(table).values(token_version=table.c.token_version + 1, staged_credential=null()),
    )


async def _bump_admin_versions(ctx: InvalidationContext) -> int:
    table = _t("admin_users")
    return await _rowcount(ctx, update(table).values(token_version=table.c.token_version + 1))


async def _revoke_sessions(ctx: InvalidationContext) -> int:
    table = _t("auth_sessions")
    return await _rowcount(
        ctx,
        update(table)
        .where(table.c.revoked_at.is_(None))
        .values(revoked_at=ctx.now, revocation_reason=RECOVERY_REASON),
    )


async def _sign_out_contexts(ctx: InvalidationContext) -> int:
    table = _t("browser_auth_contexts")
    return await _rowcount(ctx, update(table).values(state="signed_out", epoch=table.c.epoch + 1))


async def _revoke_devices(ctx: InvalidationContext) -> int:
    table = _t("user_devices")
    count = await _rowcount(
        ctx,
        update(table)
        .where(table.c.revoked_at.is_(None))
        .values(revoked_at=ctx.now, legacy_refresh_allowed=False),
    )
    # Even an already-revoked device loses legacy eligibility and its epoch moves on.
    await _rowcount(
        ctx, update(table).values(legacy_refresh_allowed=False, auth_epoch=table.c.auth_epoch + 1)
    )
    return count


async def _disconnect_integrations(ctx: InvalidationContext) -> int:
    """The archive restore's disconnected form (``app/backup/archive.py``): disabled, no actor,
    no attempt state and a fresh encrypted ``{}`` bundle under the family DEK (or ``pub_vault``
    batch on ``tno_v3``), opened through the audited boundary. Reconnecting supplies a new
    vendor grant."""
    from app.models.integration import Integration
    from app.security.boundary import open_family_cipher, open_public_family_cipher
    from app.security.principal import Principal
    from app.security.tno_metadata import is_tno_v3_family

    rows = list(
        await ctx.session.scalars(
            select(Integration).order_by(Integration.family_id, Integration.id)
        )
    )
    by_family: dict[uuid.UUID, list[Integration]] = {}
    for row in rows:
        by_family.setdefault(row.family_id, []).append(row)
    for family_id, members in by_family.items():
        if await is_tno_v3_family(ctx.session, family_id):
            async with open_public_family_cipher(ctx.session, family_id) as pub_cipher:
                for row in members:
                    row.status = "disabled"
                    row.connected_by_user_id = None
                    row.last_error = None
                    row.last_attempt_at = None
                    row.registration_confirmed_at = None
                    row.credentials_ciphertext = pub_cipher.encrypt_str(
                        "{}", context=row.aad_context("credentials_ciphertext")
                    )
                await ctx.session.flush()
        else:
            async with open_family_cipher(
                ctx.session,
                family_id,
                Principal.worker("cli"),  # the operator CLI that runs regional-restore
                reason="regional restore disconnect",
            ) as cipher:
                for row in members:
                    row.status = "disabled"
                    row.connected_by_user_id = None
                    row.last_error = None
                    row.last_attempt_at = None
                    row.registration_confirmed_at = None
                    row.credentials_ciphertext = cipher.encrypt_str(
                        "{}", context=row.aad_context("credentials_ciphertext")
                    )
                await ctx.session.flush()
    return len(rows)


async def _revoke_shares(ctx: InvalidationContext) -> int:
    table = _t("shared_records")
    return await _rowcount(
        ctx,
        update(table)
        .where(table.c.status != "revoked")
        .values(status="revoked", cek_wrapped_recipient=None),
    )


async def _cancel_exports(ctx: InvalidationContext) -> int:
    """Pending/running jobs fail and every job expires now, each KEEPING its artifact ref: the
    daily ``prune_expired_exports`` deletes what the ref names, so a surviving store keeps no
    orphaned export ZIP or import source. ``regional_restore.restored_file_refs`` never copies
    those bytes back into a new store. A cancelled job's ``error`` is the fixed code
    ``RECOVERY_CANCELLED``, one of the values every client maps to copy."""
    table = _t("export_jobs")
    past = ctx.now - datetime.timedelta(seconds=1)
    cancelled = await _rowcount(
        ctx,
        update(table)
        .where(table.c.status.in_(("pending", "running")))
        .values(status="failed", error=RECOVERY_CANCELLED, expires_at=past),
    )
    expired = await _rowcount(
        ctx,
        update(table)
        .where(
            table.c.status == "ready",
            or_(table.c.expires_at.is_(None), table.c.expires_at > past),
        )
        .values(expires_at=past),
    )
    return cancelled + expired


async def _cancel_side_effect_notices(ctx: InvalidationContext) -> int:
    table = _t("erasure_side_effects")
    return await _rowcount(
        ctx,
        update(table)
        .where(table.c.kind == "notice", table.c.completed_at.is_(None))
        .values(completed_at=ctx.now, last_error=RECOVERY_CANCELLED),
    )


async def _delete_undelivered_auth_notices(ctx: InvalidationContext) -> int:
    table = _t("auth_security_notices")
    return await _rowcount(ctx, delete(table).where(table.c.delivered_at.is_(None)))


async def _delete_unsent_admin_notices(ctx: InvalidationContext) -> int:
    table = _t("admin_security_notices")
    return await _rowcount(ctx, delete(table).where(table.c.mail_attempted_at.is_(None)))


def _status_in(*values: str) -> Callable[[Table], Any]:
    return lambda table: table.c.status.in_(values)


_P = Policy

TABLE_POLICIES: dict[str, Policy] = {
    # --- login and session authority: revoke, never preserve --------------------------
    "users": _P(
        "invalidate",
        frozenset(
            {
                "password_hash",
                "totp_secret",
                "totp_pending_secret",
                "wrapped_user_keys",
                "wrapped_vk_journal",
                "has_secret_key",
                "staged_credential",
            }
        ),
        "token_version bumped and any staged reset credential or recovery grant dropped; "
        "password/TOTP verifiers and MUK-wrapped client keys are preserved",
        _bump_user_versions,
    ),
    "admin_users": _P(
        "invalidate",
        frozenset({"password_hash"}),
        "token_version bumped; operator password verifier preserved",
        _bump_admin_versions,
    ),
    "auth_sessions": _P(
        "invalidate",
        frozenset({"admin_install_hash", "change_id_hash"}),
        "every chain revoked",
        _revoke_sessions,
    ),
    "refresh_credentials": _P(
        "invalidate",
        frozenset({"secret_hash", "request_id_hash"}),
        "restored refresh secrets deleted",
        _delete_all("refresh_credentials"),
    ),
    "legacy_refresh_exchanges": _P(
        "invalidate",
        frozenset({"secret_hash", "admin_install_hash"}),
        "legacy exchange disabled",
        _delete_all("legacy_refresh_exchanges"),
    ),
    "browser_auth_contexts": _P(
        "invalidate",
        frozenset({"secret_hash", "last_operation_id_hash", "state"}),
        "browser contexts signed out, epoch advanced",
        _sign_out_contexts,
    ),
    "user_devices": _P(
        "invalidate", frozenset(), "devices revoked, legacy refresh off", _revoke_devices
    ),
    "sse_tickets": _P(
        "invalidate",
        frozenset({"secret_hash"}),
        "stream tickets deleted",
        _delete_all("sse_tickets"),
    ),
    "personal_access_tokens": _P(
        "invalidate",
        frozenset({"token_hash", "wrapped_dk_standard"}),
        "PATs revoked",
        _revoke_at("personal_access_tokens"),
    ),
    # The AI-assistant connector follows the PAT rule, as a password reset does: the
    # grant (the consent a client re-authorizes against) and every access/refresh token.
    "mcp_grants": _P(
        "invalidate", frozenset(), "AI-assistant grants revoked", _revoke_at("mcp_grants")
    ),
    "mcp_tokens": _P(
        "invalidate",
        frozenset({"token_hash", "wrapped_dk_standard"}),
        "AI-assistant access and refresh tokens revoked",
        _revoke_at("mcp_tokens"),
    ),
    "idempotency_keys": _P(
        "invalidate", frozenset(), "stored replays deleted", _delete_all("idempotency_keys")
    ),
    "account_rescue_links": _P(
        "invalidate",
        frozenset({"token_hash"}),
        "pre-auth rescue links deleted",
        _delete_all("account_rescue_links"),
    ),
    "email_challenges": _P(
        "invalidate",
        frozenset(
            {"code_hmac", "link_hash", "previous_code_hmac", "previous_link_hash", "attempts"}
        ),
        "pre-auth email challenges deleted",
        _delete_all("email_challenges"),
    ),
    "password_reset_authorities": _P(
        "invalidate",
        frozenset({"token_hash", "password_fingerprint"}),
        "reset authorities deleted",
        _delete_all("password_reset_authorities"),
    ),
    "password_reset_holds": _P(
        "invalidate",
        frozenset({"password_hash", "password_fingerprint"}),
        "pending password changes dropped (a restored hold would apply an old change)",
        _delete_all("password_reset_holds"),
    ),
    "admin_session_assurance": _P(
        "invalidate",
        frozenset({"credential_id"}),
        "operator assurance deleted",
        _delete_all("admin_session_assurance"),
    ),
    "admin_step_up_receipts": _P(
        "invalidate",
        frozenset({"secret_hash"}),
        "operator step-up receipts deleted",
        _delete_all("admin_step_up_receipts"),
    ),
    "admin_webauthn_challenges": _P(
        "invalidate",
        frozenset({"challenge", "password_fingerprint", "failed_attempts"}),
        "operator challenges deleted",
        _delete_all("admin_webauthn_challenges"),
    ),
    "admin_enrollment_capabilities": _P(
        "invalidate",
        frozenset({"secret_hash"}),
        "operator enrollment capabilities revoked (B2 bootstrap marker untouched)",
        _revoke_at("admin_enrollment_capabilities"),
    ),
    "auth_security_notices": _P(
        "invalidate",
        frozenset(),
        "undelivered restored notices deleted (no restored mail)",
        _delete_undelivered_auth_notices,
    ),
    "admin_security_notices": _P(
        "invalidate",
        frozenset(),
        "unsent restored operator notices deleted (no restored mail)",
        _delete_unsent_admin_notices,
    ),
    # --- public / invite / claim capabilities -----------------------------------------
    "document_share_links": _P(
        "invalidate",
        frozenset({"token", "password_hash"}),
        "share links revoked",
        _revoke_at("document_share_links"),
    ),
    "profile_share_links": _P(
        "invalidate",
        frozenset({"token", "password_hash"}),
        "report/hub/break-glass links revoked",
        _revoke_at("profile_share_links"),
    ),
    "intake_links": _P(
        "invalidate",
        frozenset({"token_hash", "password_hash"}),
        "intake links revoked",
        _revoke_at("intake_links"),
    ),
    "connection_codes": _P(
        "invalidate",
        frozenset({"token_hash"}),
        "connection codes revoked",
        _revoke_at("connection_codes"),
    ),
    "claim_grants": _P(
        "invalidate",
        frozenset({"token_hash"}),
        "claim grants revoked",
        _revoke_at("claim_grants", unconsumed=True),
    ),
    "invitations": _P(
        "invalidate",
        frozenset({"token", "previous_token", "wrapped_graduation_bundle"}),
        "pending invitations revoked",
        _set_values(
            "invitations",
            _status_in("pending"),
            status="revoked",
            wrapped_graduation_bundle=None,
        ),
    ),
    "trusted_senders": _P(
        "invalidate",
        frozenset({"confirm_token_hash"}),
        "inbox sender confirmation links cleared",
        _set_values(
            "trusted_senders",
            lambda t: t.c.confirm_token_hash.is_not(None),
            confirm_token_hash=None,
            confirm_expires_at=None,
        ),
    ),
    # --- bridges: both owner and recipient directions ---------------------------------
    "shared_records": _P(
        "invalidate",
        frozenset({"cek_wrapped_owner", "cek_wrapped_recipient"}),
        "shares revoked (recipient wrap removed; the owner wrap only reads the owner's own copy)",
        _revoke_shares,
    ),
    "unit_connections": _P(
        "invalidate",
        frozenset(),
        "connections revoked",
        _set_values("unit_connections", _status_in("pending", "accepted"), status="revoked"),
    ),
    "member_links": _P(
        "invalidate",
        frozenset(),
        "person links removed",
        _set_values("member_links", _status_in("pending", "confirmed"), status="removed"),
    ),
    "break_glass_grants": _P(
        "invalidate",
        frozenset(
            {
                "wrapped_share_a",
                "wrapped_share_b",
                "wrapped_vault_bundle",
                "wrapped_emergency_key",
                "sealed_approval",
            }
        ),
        "emergency grants switched off and their device-sealed keys cleared",
        _set_values(
            "break_glass_grants",
            # A switched-off grant can hold keys too (and be switched back on).
            lambda t: or_(
                t.c.active.is_(True),
                t.c.wrapped_share_a.is_not(None),
                t.c.wrapped_share_b.is_not(None),
                t.c.wrapped_vault_bundle.is_not(None),
                t.c.wrapped_emergency_key.is_not(None),
                t.c.sealed_approval.is_not(None),
            ),
            active=False,
            wrapped_share_a=None,
            wrapped_share_b=None,
            wrapped_vault_bundle=None,
            wrapped_emergency_key=None,
            sealed_approval=None,
        ),
    ),
    # Device-sealed copies (ADR-0061): a restored copy is never served again; the outward
    # sweep deletes the tombstoned bytes, and an unsent prepared run is cleared.
    "outward_blobs": _P(
        "invalidate",
        frozenset({"state"}),
        "sealed copies tombstoned for the outward sweep",
        _set_values(
            "outward_blobs",
            lambda t: t.c.state != "deleted",
            state="deleted",
            ciphertext=None,
            lease_expires_at=None,
        ),
    ),
    "report_schedule_runs": _P(
        "invalidate",
        frozenset({"state"}),
        "unsent prepared schedule runs cleared",
        _set_values(
            "report_schedule_runs",
            lambda t: t.c.state.in_(("reserved", "prepared")),
            state="cleared",
            blob_id=None,
        ),
    ),
    "break_glass_requests": _P(
        "invalidate",
        frozenset(),
        "pending emergency requests cancelled",
        _set_values("break_glass_requests", _status_in("pending"), status="cancelled"),
    ),
    "integrations": _P(
        "invalidate",
        frozenset({"credentials_ciphertext"}),
        "connectors disconnected: disabled, fresh empty credential bundle",
        _disconnect_integrations,
    ),
    "integration_dedup_ledger": _P(
        "invalidate",
        frozenset({"sample_key_hmac", "value_hmac"}),
        "connector dedup cache cleared alongside disconnected connectors",
        _delete_all("integration_dedup_ledger"),
    ),
    # --- jobs, schedules and outboxes -------------------------------------------------
    "report_schedules": _P(
        "invalidate",
        frozenset({"password_hash", "wrapped_schedule_key"}),
        "report schedules paused (they mail capability links); a sealed schedule's key "
        "is cleared so the owner's device must reseal it",
        _set_values(
            "report_schedules",
            # A paused schedule keeps its key for when it resumes: clear that too.
            lambda t: or_(t.c.active.is_(True), t.c.wrapped_schedule_key.is_not(None)),
            active=False,
            wrapped_schedule_key=None,
        ),
    ),
    "export_jobs": _P(
        "invalidate",
        frozenset({"request_credential_epoch", "request_credential_fingerprint"}),
        "pending jobs cancelled, every artifact expired for the prune cron to delete",
        _cancel_exports,
    ),
    "family_key_changes": _P(
        "invalidate",
        frozenset({"requested_token_version"}),
        "an unfinished key change fails: its keys were never in the backup, and the restored "
        "family still uses the old ones",
        _set_values(
            "family_key_changes",
            lambda t: t.c.status.in_(("pending", "running")),
            status="failed",
            error="failed",
            payload=None,
        ),
    ),
    "ai_jobs": _P(
        "preserve",
        frozenset({"attempts"}),
        "queued parses resume on restored rows (ai_queue_sweep requeues orphans); no grant",
    ),
    "record_explanations": _P(
        "invalidate",
        frozenset({"generation_token", "state", "inference_attempts"}),
        "queued explanations failed (generation_token is a job fence)",
        _set_values(
            "record_explanations", lambda t: t.c.state.in_(("queued", "working")), state="failed"
        ),
    ),
    "inbound_messages": _P(
        "preserve",
        frozenset({"dedup_hash"}),
        "received mail resumes processing under its restored consent; dedup_hash is not a grant",
    ),
    "erasure_side_effects": _P(
        "invalidate",
        frozenset({"attempts"}),
        "restored notice mail cancelled; erasure obligations kept for replay",
        _cancel_side_effect_notices,
    ),
    "blob_deletes": _P(
        "preserve",
        frozenset({"attempts"}),
        "no restored row names a queued file, so its deletion still holds; no grant",
    ),
    # --- written non-authority exclusions ------------------------------------------------
    "family_keys": _P(
        "preserve",
        frozenset({"wrapped_dek", "recovery_wrapped_dek", "recovery_hsm_wrapped"}),
        "the master wrap must unwrap under the current key (verified); the phrase and 72h "
        "escrow wraps are family recovery authority",
    ),
    "family_member_keys": _P(
        "preserve",
        frozenset({"wrapped_vk"}),
        "family vault key wrapped to each member's client-custody X-Wing keypair",
    ),
    "documents": _P(
        "preserve",
        frozenset({"wrapped_file_dek"}),
        "per-document content DEK wrapped under the family key (health data, not a grant)",
    ),
    "webauthn_credentials": _P(
        "preserve", frozenset({"credential_id"}), "passkey public verifier (factor proof)"
    ),
    "admin_webauthn_credentials": _P(
        "preserve", frozenset({"credential_id"}), "operator passkey public verifier"
    ),
    "inbound_addresses": _P(
        "preserve",
        frozenset({"token_hash", "token_wrapped"}),
        "receive-only address the family already handed out; it grants no read",
    ),
    "calendar_events": _P(
        "preserve", frozenset({"external_uid_hash"}), "recorded health data (import dedup key)"
    ),
    "erasure_ledger_entries": _P(
        "preserve", frozenset({"page_hash"}), "ledger cache; verification reset by replay"
    ),
    "erasure_ledger_checkpoints": _P(
        "preserve",
        frozenset({"anchor_hash", "synced_hash"}),
        "ledger checkpoint; invalidated by prepare_database_replay",
    ),
    "erasure_requests": _P("preserve", frozenset({"attempts"}), "erasure obligations, replayed"),
    "medical_codes": _P("preserve", frozenset({"code"}), "global clinical code catalog"),
    "restore_replays": _P(
        "preserve", frozenset({"state"}), "A6 fence; prepare_database_replay resets every marker"
    ),
    "secops_alerts": _P(
        "invalidate",
        frozenset({"state", "notify_state"}),
        "restored pending operator alert mail cancelled (alert history kept)",
        _set_values("secops_alerts", lambda t: t.c.notify_state == "pending", notify_state="none"),
    ),
    "secops_events": _P(
        "preserve",
        frozenset({"token_hash", "subject_hash", "network_hash", "coarse_hash", "target_hash"}),
        "security telemetry digests",
    ),
    "secops_blocks": _P("preserve", frozenset({"network_hash"}), "network blocks stay"),
    "notifications": _P(
        "preserve", frozenset(), "in-app rows for signed-in members; nothing is sent from them"
    ),
}

# Policies for the tables of the extensions named in DM_EXTENSIONS (app/extensions.py).
TABLE_POLICIES.update(extension_recovery_policies(TABLE_POLICIES))

# Kind enumerations read at call time, so a new kind is discovered immediately.
KIND_SOURCES: dict[str, tuple[str, str]] = {
    "erasure_side_effects": ("app.models.erasure", "SIDE_EFFECT_KINDS"),
    "ai_jobs": ("app.models.ai_job", "AI_JOB_KINDS"),
    "export_jobs": ("app.models.export_job", "EXPORT_KINDS"),
    "auth_security_notices": ("app.models.auth_security_notice", "SECURITY_NOTICE_KINDS"),
}
KIND_POLICIES: dict[tuple[str, str], str] = {
    ("erasure_side_effects", "blob_delete"): "preserve: erasure obligation, replayed",
    ("erasure_side_effects", "ledger_mirror"): "preserve: current-ledger mirror",
    ("erasure_side_effects", "notice"): "cancel: restored mail",
    ("erasure_side_effects", "hsm_purge"): "preserve: erasure obligation, replayed",
    ("ai_jobs", "parse_document"): "preserve: resumes on the restored document",
    ("ai_jobs", "explain_record"): "preserve: its explanation row is failed above, so it no-ops",
    ("export_jobs", "archive"): "cancel",
    ("export_jobs", "backup"): "cancel",
    ("export_jobs", "import"): "cancel",
    ("auth_security_notices", "session_reuse"): "cancel: restored mail",
    ("auth_security_notices", "twofa_enable"): "cancel: restored mail",
    ("auth_security_notices", "twofa_disable"): "cancel: restored mail",
    ("auth_security_notices", "twofa_recovery_reissue"): "cancel: restored mail",
}


def _tables() -> Iterable[Table]:
    from app.models import Base

    seen: set[str] = set()
    for table in [*Base.metadata.tables.values(), *_extra_tables_for_tests]:
        if table.name not in seen:
            seen.add(table.name)
            yield table


def unclassified() -> list[str]:
    """Every discovered authority without a policy, plus stale policy entries."""
    out: list[str] = []
    names: dict[str, set[str]] = {}
    for table in _tables():
        names[table.name] = set(table.c.keys())
        policy = TABLE_POLICIES.get(table.name)
        for column in table.c:
            if column.name in _NOT_AUTHORITY_NAMES or not AUTHORITY_COLUMN.search(column.name):
                continue
            if policy is None or column.name not in policy.columns:
                out.append(f"{table.name}.{column.name}")
        if policy is None and any(SCHEDULE_COLUMN.match(c.name) for c in table.c):
            out.append(f"{table.name}:schedule")
    for table_name, (module, attribute) in KIND_SOURCES.items():
        # nosemgrep: non-literal-import -- module names come from the KIND_SOURCES constant
        for kind in getattr(importlib.import_module(module), attribute):
            if (table_name, kind) not in KIND_POLICIES:
                out.append(f"{table_name}:kind={kind}")
    for table_name, policy in TABLE_POLICIES.items():
        if table_name not in names:
            out.append(f"stale:{table_name}")
            continue
        for column_name in policy.columns - names[table_name]:
            out.append(f"stale:{table_name}.{column_name}")
        if policy.action == "invalidate" and policy.handler is None:
            out.append(f"stale:{table_name}:handler")
    return sorted(out)


def admit_registry() -> None:
    items = unclassified()
    if items:
        raise RegistryDriftError(items)


async def invalidate_restored_authority(session: AsyncSession) -> dict[str, int]:
    """Kill every restored grant in the caller's transaction (no commit).

    Refuses on registry drift before any write. Returns per-table counts (no ids)."""
    admit_registry()
    ctx = InvalidationContext(session=session, now=datetime.datetime.now(datetime.UTC))
    counts: dict[str, int] = {}
    for name, policy in TABLE_POLICIES.items():
        if policy.action == "invalidate" and policy.handler is not None:
            counts[name] = await policy.handler(ctx)
    return counts
