"""Append-only audit log.

Every privileged action — especially every time the crypto boundary unwraps a
family key — writes a row here. This is what turns "the server *can* read the
data" into "the server's reads are scoped, attributable, and reviewable."
"""

from __future__ import annotations

import enum
import uuid
from typing import Any

from sqlalchemy import JSON, Boolean, Enum, Index, SmallInteger, String, false, text
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import extension_audit_actions
from app.models.base import Base, Timestamps, UUIDPrimaryKey


class ActorType(str, enum.Enum):
    user = "user"  # an authenticated person (patient login)
    admin = "admin"  # a site operator (admin_users realm — the admin console)
    worker = "worker"  # a background service principal (RAG, cron)
    system = "system"  # bootstrap / migrations


class AuditAction(str, enum.Enum):
    audit_prune_request = "audit_prune_request"
    audit_prune_result = "audit_prune_result"
    recent_auth = "recent_auth"
    bulk_egress_download = "bulk_egress_download"
    key_unwrap = "key_unwrap"
    key_rewrap_recovery = "key_rewrap_recovery"  # DEK reconstructed from a recovery phrase
    record_explanation_create = "record_explanation_create"
    record_explanation_delete = "record_explanation_delete"
    record_create = "record_create"
    record_read = "record_read"
    record_update = "record_update"
    record_delete = "record_delete"
    login = "login"
    login_unknown_device = "login_unknown_device"
    twofa_verify_failed = "twofa_verify_failed"
    # Factor replacement: each commits with its account-notice intent.
    twofa_enable = "twofa_enable"
    twofa_disable = "twofa_disable"
    twofa_recovery_reissue = "twofa_recovery_reissue"
    # Account-takeover hardening: every one of these is `security` class.
    login_failed = "login_failed"
    password_reset_requested = "password_reset_requested"  # noqa: S105 - audit action label
    password_reset_held = "password_reset_held"  # noqa: S105 - audit action label
    password_reset_hold_released = "password_reset_hold_released"  # noqa: S105 - audit label
    password_reset_hold_cancelled = "password_reset_hold_cancelled"  # noqa: S105 - audit label
    recovery_keys_released = "recovery_keys_released"
    account_rescued = "account_rescued"
    security_hold_refused = "security_hold_refused"
    security_alert = "security_alert"
    passkey_create = "passkey_create"
    passkey_delete = "passkey_delete"
    logout = "logout"  # explicit sign-out of the calling device (POST /auth/logout)
    device_revoke = "device_revoke"  # a signed-in device revoked from Settings → Security
    session_reuse = "session_reuse"
    # The device that changed the password fetched the session its lost answer held.
    session_change_recovered = "session_change_recovered"
    password_change = "password_change"  # noqa: S105 - audit action label, not a secret
    strict_mode_change = "strict_mode_change"
    email_change = "email_change"  # patient changed their account email address
    email_change_cancel = "email_change_cancel"  # patient dropped a change awaiting its code
    email_verify = "email_verify"  # patient proved their current address by code/link
    rag_index = "rag_index"
    rag_query = "rag_query"  # assistant retrieval / chat over a family's records
    instance_setting_set = "instance_setting_set"  # operator changed instance config
    data_export = "data_export"
    data_import = "data_import"
    backup_create = "backup_create"
    backup_restore = "backup_restore"
    connection_request = "connection_request"
    connection_respond = "connection_respond"
    connection_revoke = "connection_revoke"
    link_propose = "link_propose"
    link_confirm = "link_confirm"
    link_remove = "link_remove"
    share_create = "share_create"
    share_read = "share_read"
    share_revoke = "share_revoke"
    # An existing active share's disclosed copy re-encrypted after a record edit.
    share_refresh = "share_refresh"
    # The auto-share policy changed: one row per changed setting, old -> new.
    sharing_policy_update = "sharing_policy_update"
    account_close = "account_close"
    account_acceptance = "account_acceptance"  # new login's age, terms and health consent
    # Whole-family erasure (crypto-shred) — the one row that survives, recording that
    # it happened.
    family_erase = "family_erase"
    family_leave = "family_leave"
    erasure_accept = "erasure_accept"
    erasure_complete = "erasure_complete"
    document_create = "document_create"
    document_read = "document_read"
    document_update = "document_update"
    document_delete = "document_delete"
    document_parse = "document_parse"
    document_malware_blocked = "document_malware_blocked"
    member_photo_malware_blocked = "member_photo_malware_blocked"
    event_create = "event_create"
    event_read = "event_read"
    event_update = "event_update"
    event_delete = "event_delete"
    reminder_create = "reminder_create"
    measurement_create = "measurement_create"
    measurement_read = "measurement_read"
    measurement_update = "measurement_update"
    measurement_delete = "measurement_delete"
    # Nightly chunk compaction: one row per family per run with Tier-0 counts
    # (rows packed, chunks written, bytes).
    measurement_compact = "measurement_compact"
    # A chart-rollup rebuild that failed or paused.
    measurement_canonical_repair = "measurement_canonical_repair"
    # File import, two phases. `create` is the dry run (a pending ImportRun is persisted but
    # NO measurement is written); `commit` is the write. Kept distinct so "someone previewed
    # a file" and "someone imported 4,120 readings" are separable in the log.
    import_run_create = "import_run_create"
    import_run_commit = "import_run_commit"
    metric_range_set = "metric_range_set"
    metric_range_delete = "metric_range_delete"
    assistant_thread_delete = "assistant_thread_delete"
    dose_create = "dose_create"
    dose_read = "dose_read"
    dose_delete = "dose_delete"
    episode_create = "episode_create"
    episode_read = "episode_read"
    episode_update = "episode_update"
    episode_delete = "episode_delete"
    care_provider_create = "care_provider_create"
    care_provider_read = "care_provider_read"
    care_provider_update = "care_provider_update"
    care_provider_delete = "care_provider_delete"
    insurance_create = "insurance_create"
    insurance_read = "insurance_read"
    insurance_update = "insurance_update"
    insurance_delete = "insurance_delete"
    insurance_claim_create = "insurance_claim_create"
    insurance_claim_read = "insurance_claim_read"
    insurance_claim_update = "insurance_claim_update"
    insurance_claim_delete = "insurance_claim_delete"
    medical_expense_create = "medical_expense_create"
    medical_expense_read = "medical_expense_read"
    medical_expense_update = "medical_expense_update"
    medical_expense_delete = "medical_expense_delete"
    newborn_log_create = "newborn_log_create"
    newborn_log_read = "newborn_log_read"
    newborn_log_update = "newborn_log_update"
    newborn_log_delete = "newborn_log_delete"
    genetic_variant_create = "genetic_variant_create"
    genetic_variant_read = "genetic_variant_read"
    genetic_variant_update = "genetic_variant_update"
    genetic_variant_delete = "genetic_variant_delete"
    treatment_create = "treatment_create"
    treatment_read = "treatment_read"
    treatment_update = "treatment_update"
    treatment_delete = "treatment_delete"
    break_glass_grant = "break_glass_grant"
    break_glass_grant_revoke = "break_glass_grant_revoke"
    break_glass_request = "break_glass_request"
    break_glass_veto = "break_glass_veto"
    break_glass_release = "break_glass_release"
    annotation_create = "annotation_create"
    annotation_read = "annotation_read"
    annotation_delete = "annotation_delete"
    sleep_create = "sleep_create"
    sleep_read = "sleep_read"
    sleep_update = "sleep_update"
    sleep_delete = "sleep_delete"
    # No longer written; kept so older rows still load.
    sleep_semantics_repair = "sleep_semantics_repair"
    cycle_create = "cycle_create"
    cycle_read = "cycle_read"
    cycle_delete = "cycle_delete"
    cycle_preference_set = "cycle_preference_set"
    checkin_create = "checkin_create"
    checkin_read = "checkin_read"
    checkin_delete = "checkin_delete"
    trigger_analysis = "trigger_analysis"
    # DIY hubs. Data reads are covered by the boundary's key_unwrap row.
    hub_create = "hub_create"
    hub_update = "hub_update"
    hub_delete = "hub_delete"
    hub_hide = "hub_hide"
    hub_share_preview = "hub_share_preview"
    stand_test_create = "stand_test_create"
    stand_test_read = "stand_test_read"
    stand_test_delete = "stand_test_delete"
    pregnancy_create = "pregnancy_create"
    pregnancy_read = "pregnancy_read"
    pregnancy_update = "pregnancy_update"
    pregnancy_delete = "pregnancy_delete"
    pregnancy_log_create = "pregnancy_log_create"
    pregnancy_log_delete = "pregnancy_log_delete"
    immunization_create = "immunization_create"
    immunization_read = "immunization_read"
    immunization_delete = "immunization_delete"
    food_create = "food_create"
    food_read = "food_read"
    food_delete = "food_delete"
    meal_photo_set = "meal_photo_set"
    meal_photo_read = "meal_photo_read"
    meal_photo_delete = "meal_photo_delete"
    # A meal photo was sent to an EXTERNAL inference provider. Carries the redacted provider
    # HOST only — never the image, the filename or the description text (invariant 7).
    meal_photo_estimate_external = "meal_photo_estimate_external"
    ai_photo_consent_grant = "ai_photo_consent_grant"
    ai_photo_consent_withdraw = "ai_photo_consent_withdraw"
    nutrition_goal_update = "nutrition_goal_update"
    workout_create = "workout_create"
    workout_read = "workout_read"
    workout_update = "workout_update"
    workout_delete = "workout_delete"
    workout_goal_update = "workout_goal_update"
    supplement_create = "supplement_create"
    supplement_read = "supplement_read"
    supplement_update = "supplement_update"
    supplement_delete = "supplement_delete"
    supplement_log = "supplement_log"
    member_photo_set = "member_photo_set"
    member_photo_read = "member_photo_read"
    member_photo_delete = "member_photo_delete"
    lab_panel_create = "lab_panel_create"
    lab_panel_update = "lab_panel_update"
    lab_read = "lab_read"
    lab_panel_delete = "lab_panel_delete"
    assessment_create = "assessment_create"
    assessment_read = "assessment_read"
    assessment_update = "assessment_update"
    assessment_delete = "assessment_delete"
    member_create = "member_create"
    member_update = "member_update"
    member_delete = "member_delete"
    claim_grant_create = "claim_grant_create"
    claim_grant_revoke = "claim_grant_revoke"
    member_claim_self = "member_claim_self"  # a login pointed itself at an existing person
    relationship_create = "relationship_create"
    relationship_delete = "relationship_delete"
    unit_create = "unit_create"
    unit_update = "unit_update"
    membership_role_change = "membership_role_change"
    membership_revoke = "membership_revoke"
    member_moveout = "member_moveout"
    invitation_create = "invitation_create"
    invitation_cancel = "invitation_cancel"
    invitation_resend = "invitation_resend"
    family_history_alert = "family_history_alert"
    share_link_create = "share_link_create"
    share_link_access = "share_link_access"
    share_link_revoke = "share_link_revoke"
    report_link_create = "report_link_create"
    report_link_access = "report_link_access"
    report_link_revoke = "report_link_revoke"
    # Device-sealed outward copies (ADR-0061). Never a key, salt or verifier in the row.
    outward_prepare = "outward_prepare"
    outward_activate = "outward_activate"
    outward_blob_delete = "outward_blob_delete"
    report_schedule_not_prepared = "report_schedule_not_prepared"
    emergency_snapshot_refresh = "emergency_snapshot_refresh"
    emergency_rekey = "emergency_rekey"
    journal_read = "journal_read"
    journal_update = "journal_update"
    journal_delete = "journal_delete"
    social_history_read = "social_history_read"
    social_history_update = "social_history_update"
    weight_goal_update = "weight_goal_update"
    weight_goal_delete = "weight_goal_delete"
    report_view = "report_view"  # authenticated in-app report assembly (print/preview)
    report_template_create = "report_template_create"
    report_template_update = "report_template_update"
    report_template_delete = "report_template_delete"
    report_schedule_create = "report_schedule_create"
    report_schedule_update = "report_schedule_update"
    report_schedule_delete = "report_schedule_delete"
    report_schedule_send = "report_schedule_send"  # cron minted + emailed a report link
    # Health-history intake (an inbound WRITE path; the link surface is unauthenticated).
    intake_link_create = "intake_link_create"
    intake_link_access = "intake_link_access"  # a capability link was opened (form fetched)
    intake_link_submit = "intake_link_submit"  # unauthenticated submission via a link
    intake_link_revoke = "intake_link_revoke"
    intake_submission_apply = "intake_submission_apply"
    intake_submission_reject = "intake_submission_reject"
    admin_user_activate = "admin_user_activate"
    admin_user_deactivate = "admin_user_deactivate"
    admin_erasure = "admin_erasure"
    admin_erasure_retry = "admin_erasure_retry"
    extension_purge = "extension_purge"  # an unloaded extension's tables dropped (CLI)
    admin_grant_superuser = "admin_grant_superuser"
    admin_revoke_superuser = "admin_revoke_superuser"
    admin_food_sync = "admin_food_sync"
    admin_food_import = "admin_food_import"
    admin_code_import = "admin_code_import"
    admin_supplement_import = "admin_supplement_import"
    admin_measurement_compaction = "admin_measurement_compaction"
    # Admin console (admin_users realm)
    admin_login = "admin_login"  # noqa: S105 - audit action label, not a secret
    admin_user_list = "admin_user_list"  # an operator listed or searched patient logins
    admin_account_create = "admin_account_create"
    admin_account_update = "admin_account_update"
    admin_account_delete = "admin_account_delete"
    # Operator factors: CLI enrollment capability issued; UV passkey enrolled.
    admin_enrollment_issue = "admin_enrollment_issue"
    admin_factor_enroll = "admin_factor_enroll"
    # The first-owner setup link (`python -m app.cli bootstrap-owner`): issued, then used.
    owner_setup_issue = "owner_setup_issue"
    owner_setup_use = "owner_setup_use"
    family_claim_issue = "family_claim_issue"
    family_claim_use = "family_claim_use"
    # A super_admin changed the audit retention policy (fresh step-up).
    audit_retention_change = "audit_retention_change"
    feature_flag_create = "feature_flag_create"
    feature_flag_update = "feature_flag_update"
    feature_flag_delete = "feature_flag_delete"
    integration_set = "integration_set"  # enable/disable + targeting for a health integration
    # Public developer API: PAT lifecycle is `security` class;
    # api_request (one per data-plane call, attributed to the token) is high-volume
    # and `routine`, like key_unwrap.
    api_token_create = "api_token_create"  # noqa: S105 - audit action label, not a secret
    api_token_revoke = "api_token_revoke"  # noqa: S105 - audit action label, not a secret
    # Email in (app/services/inbound_mail). Address + trusted-sender changes are `security`
    # class: they decide who can put mail into a login's Inbox.
    inbound_received = "inbound_received"
    inbound_filed = "inbound_filed"
    inbound_discarded = "inbound_discarded"
    inbound_accepted = "inbound_accepted"
    inbound_address_enabled = "inbound_address_enabled"
    inbound_address_rotated = "inbound_address_rotated"
    inbound_address_disabled = "inbound_address_disabled"
    trusted_sender_added = "trusted_sender_added"
    trusted_sender_confirmed = "trusted_sender_confirmed"
    trusted_sender_removed = "trusted_sender_removed"
    api_request = "api_request"
    secops_alert_transition = "secops_alert_transition"
    secops_entity_view = "secops_entity_view"
    secops_email_reveal = "secops_email_reveal"
    secops_mute_create = "secops_mute_create"
    secops_mute_end = "secops_mute_end"
    secops_block_create = "secops_block_create"
    secops_block_lift = "secops_block_lift"
    secops_account_secured = "secops_account_secured"
    secops_test_alert = "secops_test_alert"
    secops_after_restore = "secops_after_restore"
    # Patient AI-assistant connector.
    mcp_token_create = "mcp_token_create"  # noqa: S105 - audit action label, not a secret
    mcp_token_revoke = "mcp_token_revoke"  # noqa: S105 - audit action label, not a secret
    mcp_grant_create = "mcp_grant_create"
    mcp_grant_revoke = "mcp_grant_revoke"
    mcp_refresh_reuse = "mcp_refresh_reuse"
    # One row per patient MCP tool or prompt call: its name and outcome.
    mcp_tool = "mcp_tool"
    # The audit actions of the loaded extensions (``Extension.audit_actions``).
    _ignore_ = ["_members", "_value", "_security"]
    _members = vars()
    for _value, _security in extension_audit_actions(
        {name for name in _members if not name.startswith("_")}
    ):
        _members[_value] = _value


# --- Retention class (Tier-0) ------------------------------------------------------
#
# Every row is stamped with a coarse *retention class* so the retention prune can bound
# the dominant read-path volume aggressively without ever touching the forensically
# important trail (see ``app/services/audit_retention.py``):
#
#   - ``routine``  : the high-volume read-path rows — every ``*_read`` action and the
#                    (per-request aggregated) ``key_unwrap`` row. Pruned on a short window.
#   - ``security`` : auth, recovery, capability-link access, sharing, connection/link,
#                    break-glass, membership, admin/operator, feature-flag changes. Never
#                    pruned as routine; exempt when ``exempt_security`` is on.
#   - ``standard`` : everything else (creates/updates/deletes, exports/backups internals).
#
# The class is derived from the action at write time (via the column default below), so
# rows built directly (not through ``record_audit``) are classified correctly too.
RETENTION_SECURITY = "security"
RETENTION_STANDARD = "standard"
RETENTION_ROUTINE = "routine"

#: Actions whose forensic value keeps them out of the aggressive routine window.
#: ``key_unwrap`` is deliberately NOT here — it is the dominant volume and is classed
#: ``routine`` (and aggregated to one row per request by ``record_audit``).
_SECURITY_ACTIONS: frozenset[AuditAction] = frozenset(
    AuditAction(value) for value, security in extension_audit_actions(set()) if security
) | frozenset(
    {
        AuditAction.audit_retention_change,
        AuditAction.claim_grant_create,
        AuditAction.claim_grant_revoke,
        AuditAction.audit_prune_request,
        AuditAction.audit_prune_result,
        AuditAction.login,
        AuditAction.login_unknown_device,
        AuditAction.recent_auth,
        AuditAction.bulk_egress_download,
        AuditAction.twofa_verify_failed,
        AuditAction.twofa_enable,
        AuditAction.twofa_disable,
        AuditAction.twofa_recovery_reissue,
        AuditAction.login_failed,
        AuditAction.password_reset_requested,
        AuditAction.password_reset_held,
        AuditAction.password_reset_hold_released,
        AuditAction.password_reset_hold_cancelled,
        AuditAction.recovery_keys_released,
        AuditAction.account_rescued,
        AuditAction.security_hold_refused,
        AuditAction.security_alert,
        AuditAction.passkey_create,
        AuditAction.passkey_delete,
        AuditAction.logout,
        AuditAction.device_revoke,
        AuditAction.session_reuse,
        AuditAction.session_change_recovered,
        AuditAction.password_change,
        AuditAction.strict_mode_change,
        AuditAction.email_change,
        AuditAction.email_change_cancel,
        AuditAction.email_verify,
        AuditAction.account_close,
        # GDPR Art. 7(1) evidence that consent was given — kept as long as the account rows.
        AuditAction.account_acceptance,
        AuditAction.family_erase,
        AuditAction.family_leave,
        AuditAction.erasure_accept,
        AuditAction.erasure_complete,
        AuditAction.key_rewrap_recovery,
        AuditAction.backup_create,
        AuditAction.backup_restore,
        AuditAction.data_export,
        AuditAction.data_import,
        AuditAction.instance_setting_set,
        AuditAction.share_create,
        AuditAction.share_revoke,
        AuditAction.sharing_policy_update,
        AuditAction.share_link_create,
        AuditAction.share_link_access,
        AuditAction.share_link_revoke,
        AuditAction.report_link_create,
        AuditAction.report_link_access,
        AuditAction.report_link_revoke,
        AuditAction.outward_prepare,
        AuditAction.outward_activate,
        AuditAction.outward_blob_delete,
        AuditAction.report_schedule_not_prepared,
        AuditAction.emergency_snapshot_refresh,
        AuditAction.emergency_rekey,
        # Report schedules control RECURRING egress (each run mints + emails a link) —
        # their whole lifecycle stays out of the routine-prune window.
        AuditAction.report_schedule_create,
        AuditAction.report_schedule_update,
        AuditAction.report_schedule_delete,
        AuditAction.report_schedule_send,
        # Intake capability links live on the unauthenticated surface — keep their
        # create/access/submit trail out of the aggressive routine-prune window.
        AuditAction.intake_link_create,
        AuditAction.intake_link_access,
        AuditAction.intake_link_submit,
        AuditAction.intake_link_revoke,
        AuditAction.connection_request,
        AuditAction.connection_respond,
        AuditAction.connection_revoke,
        AuditAction.link_propose,
        AuditAction.link_confirm,
        AuditAction.link_remove,
        AuditAction.membership_role_change,
        AuditAction.membership_revoke,
        AuditAction.invitation_create,
        AuditAction.invitation_cancel,
        AuditAction.invitation_resend,
        AuditAction.break_glass_grant,
        AuditAction.break_glass_grant_revoke,
        AuditAction.break_glass_request,
        AuditAction.break_glass_veto,
        AuditAction.break_glass_release,
        AuditAction.admin_login,
        AuditAction.admin_user_activate,
        AuditAction.admin_user_deactivate,
        AuditAction.admin_erasure,
        AuditAction.admin_erasure_retry,
        AuditAction.extension_purge,
        AuditAction.admin_grant_superuser,
        AuditAction.admin_revoke_superuser,
        AuditAction.admin_account_create,
        AuditAction.admin_account_update,
        AuditAction.admin_account_delete,
        AuditAction.admin_enrollment_issue,
        AuditAction.admin_factor_enroll,
        AuditAction.owner_setup_issue,
        AuditAction.owner_setup_use,
        AuditAction.family_claim_issue,
        AuditAction.family_claim_use,
        AuditAction.admin_food_sync,
        AuditAction.admin_food_import,
        AuditAction.admin_code_import,
        AuditAction.admin_supplement_import,
        AuditAction.feature_flag_create,
        AuditAction.feature_flag_update,
        AuditAction.feature_flag_delete,
        AuditAction.integration_set,
        AuditAction.api_token_create,
        AuditAction.api_token_revoke,
        AuditAction.inbound_address_enabled,
        AuditAction.inbound_address_rotated,
        AuditAction.inbound_address_disabled,
        AuditAction.trusted_sender_added,
        AuditAction.trusted_sender_confirmed,
        AuditAction.trusted_sender_removed,
        AuditAction.secops_alert_transition,
        AuditAction.secops_entity_view,
        AuditAction.secops_email_reveal,
        AuditAction.secops_mute_create,
        AuditAction.secops_mute_end,
        AuditAction.secops_block_create,
        AuditAction.secops_block_lift,
        AuditAction.secops_account_secured,
        AuditAction.secops_test_alert,
        AuditAction.secops_after_restore,
        AuditAction.mcp_token_create,
        AuditAction.mcp_token_revoke,
        AuditAction.mcp_grant_create,
        AuditAction.mcp_grant_revoke,
        AuditAction.mcp_refresh_reuse,
        AuditAction.mcp_tool,
    }
)


#: The detection scan's partial index.
SECURITY_SIGNAL_ACTIONS: tuple[AuditAction, ...] = (
    AuditAction.login_failed,
    AuditAction.password_reset_requested,
)

#: The closed list a person sees of their own account activity.
SECURITY_ACTIVITY_ACTIONS: tuple[AuditAction, ...] = (
    AuditAction.login,
    AuditAction.login_unknown_device,
    AuditAction.login_failed,
    AuditAction.twofa_verify_failed,
    AuditAction.twofa_enable,
    AuditAction.twofa_disable,
    AuditAction.twofa_recovery_reissue,
    AuditAction.passkey_create,
    AuditAction.passkey_delete,
    AuditAction.logout,
    AuditAction.device_revoke,
    AuditAction.session_reuse,
    AuditAction.password_change,
    AuditAction.email_change,
    AuditAction.password_reset_held,
    AuditAction.password_reset_hold_released,
    AuditAction.password_reset_hold_cancelled,
    AuditAction.account_rescued,
    AuditAction.api_token_create,
    AuditAction.api_token_revoke,
    # What the account handed outward, so the owner can find it.
    # Changing this list changes ix_audit_logs_actor_security's predicate (a migration).
    AuditAction.invitation_create,
    AuditAction.invitation_resend,
    AuditAction.share_link_create,
    AuditAction.report_link_create,
    AuditAction.intake_link_create,
    AuditAction.report_schedule_create,
    AuditAction.share_create,
    AuditAction.connection_request,
    AuditAction.connection_respond,
    AuditAction.claim_grant_create,
    AuditAction.break_glass_grant,
)


def _action_predicate(actions: tuple[AuditAction, ...]) -> Any:
    listed = ", ".join(f"'{action.value}'" for action in actions)
    # Semgrep: the literal list is AuditAction enum values, so it matches the partial index.
    # nosemgrep: avoid-sqlalchemy-text
    return text(f"action IN ({listed})")


#: As text, so a query's literal list proves the partial index's predicate on every plan.
SECURITY_ACTIVITY_PREDICATE = _action_predicate(SECURITY_ACTIVITY_ACTIONS)


def retention_class_for(action: AuditAction) -> str:
    """Coarse retention class for an audit action (see ``RETENTION_*``)."""
    if action in _SECURITY_ACTIONS:
        return RETENTION_SECURITY
    if action in (AuditAction.key_unwrap, AuditAction.api_request) or action.value.endswith(
        "_read"
    ):
        return RETENTION_ROUTINE
    return RETENTION_STANDARD


def _retention_class_default(context: Any) -> str:
    """Column default: derive ``retention_class`` from the row's ``action`` at insert."""
    action = context.get_current_parameters().get("action")
    if action is None:
        return RETENTION_STANDARD
    if not isinstance(action, AuditAction):
        try:
            action = AuditAction(action)
        except ValueError:
            return RETENTION_STANDARD
    return retention_class_for(action)


class AuditLog(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "audit_logs"

    actor_type: Mapped[ActorType] = mapped_column(Enum(ActorType))
    actor_id: Mapped[str] = mapped_column(String(200))  # user id or worker name
    # Stored as a string, NOT a native PG enum: the action vocabulary grows often,
    # and `create_all` can't ALTER an existing enum type — a string column means a
    # new AuditAction just works on existing databases. (Validated in Python.)
    action: Mapped[AuditAction] = mapped_column(
        Enum(AuditAction, native_enum=False, create_constraint=False, length=40), index=True
    )
    family_id: Mapped[uuid.UUID | None] = mapped_column(index=True, default=None)
    # The family the person acted for, when it is not the entry's own. No foreign key: the entry
    # must still read as an outsider's after that family is erased.
    actor_family_id: Mapped[uuid.UUID | None] = mapped_column(default=None)
    resource: Mapped[str | None] = mapped_column(String(200), default=None)
    # Server-owned bounded template, never a clinical justification.
    reason: Mapped[str | None] = mapped_column(String(500), default=None)
    # Coarse retention class (Tier-0) — see ``retention_class_for``. Derived from the
    # action at write time; drives the split retention windows (routine vs standard/security).
    retention_class: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=_retention_class_default,
        server_default=RETENTION_STANDARD,
    )

    evidence_ids: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list, server_default="[]"
    )
    format_version: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=0, server_default="0"
    )
    # Request evidence. Never on a family or operator read projection,
    # and never a raw user-agent or an email address.
    ip: Mapped[str | None] = mapped_column(String(64), default=None)
    client: Mapped[str | None] = mapped_column(String(120), default=None)
    subject_key: Mapped[str | None] = mapped_column(String(32), default=None)
    # True until the off-database copy holds this row.
    sink_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    __table_args__ = (
        # The per-family audit page: WHERE family_id ORDER BY created_at DESC LIMIT —
        # Postgres backward-scans this composite; the single-column family_id index
        # can't provide the ordering.
        Index("ix_audit_logs_family_created", "family_id", "created_at"),
        # The retention prune (created_at < cutoff) and the admin global feed
        # (ORDER BY created_at DESC).
        Index("ix_audit_logs_created_at", "created_at"),
        # Secops rediscovery walks recent rows of a few actions.
        Index("ix_audit_logs_action_created", "action", "created_at"),
        # The retention prune filters by (retention_class, created_at); the family_id
        # lead column also serves a class-scoped per-family audit view.
        Index(
            "ix_audit_logs_family_retention_created",
            "family_id",
            "retention_class",
            "created_at",
        ),
        # The baseline migration builds these three concurrently and repeats their predicates.
        Index(
            "ix_audit_logs_security_signal",
            "action",
            "created_at",
            postgresql_where=_action_predicate(SECURITY_SIGNAL_ACTIONS),
            sqlite_where=_action_predicate(SECURITY_SIGNAL_ACTIONS),
        ),
        Index(
            "ix_audit_logs_actor_security",
            "actor_id",
            "created_at",
            postgresql_where=SECURITY_ACTIVITY_PREDICATE,
            sqlite_where=SECURITY_ACTIVITY_PREDICATE,
        ),
        Index(
            "ix_audit_logs_sink_pending",
            "created_at",
            postgresql_where=text("sink_pending"),
            sqlite_where=text("sink_pending"),
        ),
    )
