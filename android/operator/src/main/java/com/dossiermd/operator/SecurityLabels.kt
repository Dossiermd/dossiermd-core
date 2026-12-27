package com.dossiermd.operator

import com.dossiermd.ui.theme.Tone

// The words of the Security page. TWINS: admin/src/lib/secopsLabels.ts and the files under
// admin/src/pages/security/ that hold the same names. ConsoleLabelsTest reads both.

internal val SEVERITY_LABEL = mapOf("critical" to "Critical", "high" to "High", "medium" to "Medium", "low" to "Low")
internal val STATE_LABEL =
    mapOf("open" to "Open", "acknowledged" to "Acknowledged", "suppressed" to "Suppressed", "resolved" to "Resolved")
internal val CATEGORY_LABEL = mapOf(
    "ato" to "Account takeover",
    "exfil" to "Data exfiltration",
    "database" to "Database",
    "operator" to "Operator",
    "platform" to "Platform",
)
internal val SENSOR_LABEL = mapOf(
    "live" to "Live",
    "degraded" to "Degraded",
    "stale" to "Stale",
    "blind" to "Blind",
    "unsupported" to "Unsupported",
    "off" to "Off",
)
internal val SENSOR_NAME = mapOf(
    "collector" to "Signal collector",
    "client_identity" to "Client network",
    "http" to "HTTP sensor",
    "audit_tail" to "Audit rediscovery",
    "unwrap_rollup" to "Decrypting requests",
    "session_reuse" to "Refresh replay",
    "db_activity" to "Database clients",
    "db_copy" to "Database COPY",
    "db_roles" to "Database roles",
    "db_stats" to "Decoy and audit counters",
    "audit_deletes" to "Audit deletes",
    "decoy" to "Decoy table",
    "feeds" to "Threat feeds",
    "kms" to "Key service",
    "kms_tripwires" to "Key service tripwires",
    "mail" to "Alert mail",
    "webhook" to "Alert webhook",
    "heartbeat" to "Off-host heartbeat",
)
internal val POSTURE_LABEL = mapOf("ok" to "OK", "warn" to "Warning", "fail" to "Failing", "unknown" to "Unknown")
internal val DISPOSITION_LABEL = mapOf(
    "contained" to "Contained",
    "benign" to "Benign",
    "duplicate" to "Duplicate",
    "expected_change" to "Expected change",
    "false_positive" to "False positive",
    "no_action" to "No action needed",
)
internal val ACTION_LABEL = mapOf(
    "blocked_network" to "Blocked a network",
    "secured_account" to "Secured the account",
    "revoked_token" to "Revoked a token",
    "deactivated_account" to "Deactivated the account",
    "contacted_user" to "Contacted the person",
    "rotated_secret" to "Rotated a secret",
    "escalated" to "Escalated",
)
internal val CHECK_LABEL = mapOf(
    "reviewed_signins" to "Reviewed sign-ins",
    "reviewed_devices" to "Reviewed devices",
    "reviewed_tokens" to "Reviewed tokens",
    "reviewed_audit" to "Reviewed the audit log",
    "contacted_user" to "Contacted the person",
    "checked_backups" to "Checked backups",
    "checked_provider" to "Checked with the provider",
)
internal val BREACH_LABEL =
    mapOf("not_a_breach" to "Not a breach", "suspected" to "Suspected breach", "confirmed" to "Confirmed breach")
internal val NOTIFY_COPY = mapOf(
    "none" to "No notification for this alert",
    "pending" to "Waiting to send",
    "sent" to "Sent",
    "uncertain" to "Unconfirmed: it may not have gone out",
    "undelivered" to "Not delivered",
)
internal val CREDENTIAL_LABEL = mapOf(
    "password_change" to "Password changed",
    "email_change" to "Email changed",
    "passkey_create" to "Passkey added",
    "passkey_delete" to "Passkey removed",
    "twofa_enable" to "Two-factor turned on",
    "twofa_disable" to "Two-factor turned off",
    "twofa_recovery_reissue" to "Two-factor recovery codes reissued",
    "api_token_create" to "API token created",
    "api_token_revoke" to "API token revoked",
    "key_rewrap_recovery" to "Recovery phrase reissued",
    "secops_account_secured" to "Account secured by an operator",
)
internal val LEVEL_LABEL =
    mapOf("network" to "One IPv4 address or IPv6 /64", "coarse" to "An IPv4 /24 or IPv6 /48")
internal val DURATION_LABEL = mapOf("1h" to "1 hour", "24h" to "24 hours", "7d" to "7 days")
internal val LOOKUP_REASONS = mapOf(
    "user_report" to "The person reported a problem",
    "incident" to "An open incident",
    "support_ticket" to "A request for help",
    "legal_request" to "A legal request",
)
internal val MUTE_REASON_LABEL = mapOf(
    "known_test" to "A known test",
    "noisy_rule" to "A noisy rule",
    "planned_maintenance" to "Planned maintenance",
    "false_positive_pattern" to "A false positive pattern",
)
internal val MUTE_SCOPE_LABEL = mapOf(
    "account" to "One account",
    "subject" to "One sign-in subject",
    "network" to "One network",
    "coarse" to "One wider network",
    "token" to "One API token",
    "family" to "One family",
    "operator" to "One operator",
    "instance" to "This instance",
)
internal val FEED_LABEL = mapOf("feodo" to "Feodo Tracker", "drop" to "Spamhaus DROP", "tor" to "Tor exit list")
internal val HISTORY_LABEL = mapOf(
    "secops_block_create" to "Network blocked",
    "secops_block_lift" to "Block lifted",
    "secops_mute_create" to "Mute created",
    "secops_mute_end" to "Mute ended",
    "secops_account_secured" to "Account secured",
    "secops_after_restore" to "Marked after a restore",
    "api_token_revoke" to "API token revoked",
)
internal val ROUTE_LABEL = mapOf(
    "auth" to "Sign-in",
    "public_link" to "Public links",
    "family_read" to "Family reads",
    "family_write" to "Family writes",
    "api_v1" to "Public API",
    "admin" to "Operator console",
    "other" to "Other",
)
internal val PROBE_LABEL = mapOf(
    "dotfile" to "Dotfiles",
    "php" to "PHP",
    "admin_panel" to "Admin panels",
    "traversal" to "Path traversal",
    "backup_file" to "Backup files",
)
internal val EVENT_KINDS = listOf(
    "login.failed",
    "login.success",
    "passkey.failed",
    "twofa.failed",
    "reset.requested",
    "reset.completed",
    "recovery.used",
    "session.network_change",
    "admin_login.failed",
    "token.invalid",
    "pat.invalid",
    "pat.used",
    "pat.denied",
    "pat.limited",
    "access.foreign_family",
    "rate_limit.tripped",
    "link.probe",
    "probe.unmatched",
    "webhook.forged",
    "cipher.auth_failed",
    "vault.key_commitment_mismatch",
    "sensor.collector_degraded",
    "sensor.identity_blind",
    "feed.tor_seen",
    "kms.family_key_request",
    "kms.key_sweep",
    "exec.unexpected",
    "runtime.unexpected",
)

/** What went out to the person. It never claims that an email arrived. */
internal val NOTICE_COPY = mapOf(
    "sent" to "The notice was handed to the mail service. That doesn't prove it arrived.",
    "failed" to "The notice could not be sent. Contact the person another way.",
    "not_configured" to "Mail isn't set up here, so no notice went out. Contact the person another way.",
    "uncertain" to "We can't tell whether the notice went out. Contact the person another way.",
    "pending" to "The notice is still sending, and nothing has confirmed it yet.",
)

/** The console's refusals that carry a code and no sentence. The two about a confirmation name the
 *  passkey in the web console, so they read differently here. */
internal val REFUSAL_COPY = mapOf(
    "alert_not_found" to "That alert no longer exists.",
    "entity_not_reachable" to "Open this from an open alert that names it, or look it up with a reason.",
    "mute_not_found" to "That mute no longer exists.",
    "block_not_found" to "That block no longer exists.",
    "account_not_found" to "No matching account.",
    "token_not_found" to "That token no longer exists.",
    "rule_not_found" to "That rule no longer exists.",
    "own_alert_refused" to "This alert is about you, so another operator has to handle it.",
    "operator_step_up_required" to STEP_UP_AGAIN,
    "secops_disabled" to "Security monitoring is switched off here, so this action is unavailable.",
    "rule_unmutable" to "This rule can't be muted.",
    "entity_unmutable" to "This rule can't be muted for a single entity.",
    "block_active" to "This network is already blocked.",
    "demo_account" to "This is a demo account, so this action doesn't apply.",
    "erasure_pending" to "This account is being erased, so this action can't run.",
    "token_already_revoked" to "That token is already revoked.",
    "token_expired" to "That token has already expired, so there's nothing to revoke.",
    "invalid_transition" to "This alert has changed.",
    "breach_assessment_required" to "Choose a breach assessment before closing this alert.",
    "disposition_required" to "Choose a disposition before closing this alert.",
    "coverage_confirmation_required" to "Type the confirmation phrase to block with incomplete data.",
    "invalid_lookup" to "Enter a valid email address or IP address.",
    "invalid_assignee" to "Only an active admin can work security alerts. Choose another operator.",
    "secops_read_timeout" to "This read took too long. Try a shorter window.",
    "alert_entity_mismatch" to "That alert is about something else, so it can't be the reason for this action.",
    "target_mismatch" to "That confirmation was for something else. Try again.",
    "security_store_unavailable" to
        "Redis isn't answering, and security actions need it. Try again shortly, or act from the server with python -m app.cli secops.",
)

internal const val REISSUED_PHRASE_NOTE =
    "Securing does not end a reissued recovery phrase. " +
        "An owner of the family should change its keys in the app, under Security."

internal fun severityTone(severity: String) = when (severity) {
    "critical" -> Tone.CLAY
    "high" -> Tone.OCHRE
    "medium" -> Tone.TEAL
    else -> Tone.MUTED
}

internal fun sensorTone(state: String) = when (state) {
    "live" -> Tone.SAGE
    "degraded" -> Tone.OCHRE
    "stale", "blind" -> Tone.CLAY
    else -> Tone.MUTED
}

internal fun postureTone(status: String) = when (status) {
    "ok" -> Tone.SAGE
    "warn" -> Tone.OCHRE
    "fail" -> Tone.CLAY
    else -> Tone.MUTED
}

/** TWIN: `windowLabel` in admin/src/lib/secopsLabels.ts. */
internal fun windowLabel(seconds: Int): String {
    fun per(unit: Int) = (seconds * 1.0 / unit).toString().removeSuffix(".0")
    return when {
        seconds >= 3600 -> "${per(3600)} h"
        seconds >= 60 -> "${per(60)} min"
        else -> "$seconds s"
    }
}

/** A word the app doesn't know yet is shown as the console sent it. */
internal fun Map<String, String>.name(key: String) = this[key] ?: key

internal fun plural(count: Int, noun: String) = "$count $noun${if (count == 1) "" else "s"}"
