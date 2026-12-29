package com.dossiermd.operator

import com.google.gson.JsonObject
import com.google.gson.JsonPrimitive

// The console API's shapes, written by hand under their contract names;
// scripts/check_android_dtos.py compares them with openapi.json.

data class BrowserContextRead(val action: String = "read")
data class BrowserContextBegin(
    val expected_epoch: Long,
    val operation_id: String,
    val action: String = "begin_signin",
)
data class BrowserContextOut(val context_id: String, val epoch: Long)
data class BrowserRefreshRequest(val request_id: String)
data class BrowserLogoutRequest(val context_id: String, val target_epoch: Long, val operation_id: String)
data class BrowserSessionOut(val access_token: String)

data class AdminPhonePairOptionsRequest(val email: String, val password: String, val code: String)
data class AdminPhoneSigninRequest(val credential_id: String)
data class AdminChallengeOut(
    val challenge_id: String,
    val options: JsonObject,
    val password_required: Boolean = false,
)
data class AdminPasskeyCompleteRequest(val challenge_id: String, val credential: JsonObject, val label: String)
data class AdminFactorAnswerRequest(val challenge_id: String, val credential: JsonObject, val password: String?)

data class AdminAccountOut(
    val id: String,
    val email: String,
    val display_name: String,
    val role: String,
    val is_active: Boolean,
    val last_login_at: String?,
)

data class AdminStepUpOptionsRequest(val purpose: String, val target: String)
data class AdminStepUpOut(val receipt: String)
data class AdminPasswordChangeRequest(val current_password: String, val new_password: String)
data class AdminPasskeyOut(
    val id: String,
    val kind: String,
    val label: String,
    val created_at: String,
    val last_used_at: String?,
)

data class AdminStats(
    val users: Long,
    val active_users: Long,
    val admins: Long = 0,
    val feature_flags: Long = 0,
    val members: Long,
    val records: Long,
    val documents: Long,
    val storage_bytes: Long,
    val measurements: Long,
    val lab_panels: Long,
    val connections: Long,
    val shares: Long,
    val audit_events: Long,
)

data class AdminSecurityNoticeOut(val id: String, val kind: String, val created_at: String)

data class AuditEntryOut(
    val id: String,
    val actor_type: String,
    val actor_label: String,
    val action: String,
    val resource: String?,
    val created_at: String,
)
data class AuditRetentionOut(
    val routine_days: Int = 90,
    val days: Int,
    val security_days: Int = 730,
    val exempt_security: Boolean,
)
data class AuditRetentionUpdate(
    val routine_days: Int,
    val days: Int,
    val security_days: Int,
    val exempt_security: Boolean,
)
data class PruneResult(val deleted: Int)

// Security. Words from a fixed set (a severity, a state) stay text; SecurityLabels.kt names them.

data class SecopsHealthOut(
    val enabled: Boolean,
    val tick_at: String?,
    val tick_stale: Boolean,
    val blind_sensors: List<String> = emptyList(),
    val open_critical: Int,
    val open_high: Int,
)

data class SecopsAlertOut(
    val id: String,
    val rule_id: String,
    val title: String,
    val severity: String,
    val state: String,
    val mode: String,
    val entity_type: String,
    val entity_key: String,
    val entity_label: String,
    val assignee_admin_id: String?,
    val occurrences: Int,
    val last_seen_at: String,
)
data class SecopsAlertListOut(val items: List<SecopsAlertOut>, val next_offset: Int?)

data class SecopsEvidenceOut(val observed: Int, val threshold: Int, val window_seconds: Int)
data class SecopsEventOut(
    val bucket: String,
    val kind: String,
    val category: String,
    val route_class: String?,
    val threat_tag: String?,
    val attrs: Map<String, JsonPrimitive> = emptyMap(),
    val count: Int,
    val last_seen_at: String,
)
data class SecopsEventListOut(val items: List<SecopsEventOut>, val next_offset: Int?)
data class SecopsAlertDetailOut(
    val id: String,
    val title: String,
    val description: String,
    val runbook: String,
    val severity: String,
    val category: String,
    val state: String,
    val mode: String,
    val entity_type: String,
    val entity_key: String,
    val entity_label: String,
    val assignee_admin_id: String?,
    val occurrences: Int,
    val first_seen_at: String,
    val last_seen_at: String,
    val notify_state: String,
    val disposition: String?,
    val breach_assessment: String?,
    val breach_aware_at: String?,
    val breach_deadline_at: String?,
    val external_ref: String?,
    val checks_performed: List<String> = emptyList(),
    val actions_taken: List<String> = emptyList(),
    val resolved_at: String?,
    val resolved_by: String?,
    val attack_id: String,
    val attack_url: String,
    val evidence: SecopsEvidenceOut,
    val recent_events: List<SecopsEventOut> = emptyList(),
)
data class SecopsAlertTransitionRequest(
    val action: String,
    val assignee_admin_id: String? = null,
    val disposition: String? = null,
    val breach_assessment: String? = null,
    val checks_performed: List<String> = emptyList(),
    val actions_taken: List<String> = emptyList(),
    val external_ref: String? = null,
)
data class OperatorAssigneeOut(val id: String, val display_name: String)

data class SecopsSeverityCounts(val critical: Int, val high: Int, val medium: Int, val low: Int)
data class SecopsTrendPoint(val bucket: String, val account: Int, val data: Int, val operator: Int, val platform: Int)
data class SecopsSensorOut(val id: String, val label: String, val state: String, val since: String?, val cannot_see: String)
data class SecopsOverviewOut(
    val generated_at: String,
    val attention: List<SecopsAlertOut>,
    val open_by_severity: SecopsSeverityCounts,
    val shadow_fires_24h: Int,
    val trends: List<SecopsTrendPoint>,
    val sensors: List<SecopsSensorOut>,
    val posture_failures: Int,
)
data class SecopsPostureCheckOut(val label: String, val status: String, val detail: String)
data class SecopsPostureOut(val checks: List<SecopsPostureCheckOut>)

data class SecopsActivityOut(
    val logins_ok: Int,
    val logins_failed: Int,
    val new_device_logins: Int,
    val passkey_failed: Int,
    val twofa_failed: Int,
    val resets_requested: Int,
    val resets_completed: Int,
    val network_changes: Int,
    val pat_invalid: Int,
    val foreign_family_refusals: Int,
    val link_probes: Int,
    val bulk_downloads: Int,
    val pat_denied: Int,
    val pat_limited: Int,
    val token_invalid: Int,
    val webhook_forged: Int,
    val tor_exit_seen: Int,
    val rate_limited_by_route: Map<String, Int> = emptyMap(),
    val probes_by_class: Map<String, Int> = emptyMap(),
)

data class SecopsMuteOut(
    val id: String,
    val entity_type: String?,
    val entity_key: String?,
    val reason: String,
    val expires_at: String,
    val enforced: Boolean,
)
data class SecopsMuteRequest(
    val target: String,
    val rule_id: String,
    val entity_type: String?,
    val entity_key: String?,
    val days: Int,
    val reason: String,
)
data class SecopsRuleOut(
    val id: String,
    val title: String,
    val severity: String,
    val category: String,
    val mode: String,
    val shape: String,
    val threshold: Int,
    val window_seconds: Int,
    val attack_id: String,
    val fires_30d: Int,
    val last_failure_at: String?,
    val unmutable: Boolean,
    val mutes: List<SecopsMuteOut> = emptyList(),
)
data class SecopsRuleListOut(val attack_version: String, val items: List<SecopsRuleOut>)
data class SecopsFeedOut(val id: String, val enabled: Boolean, val fetched_at: String?, val count: Int, val licence: String)
data class SecopsSensorListOut(val items: List<SecopsSensorOut>, val feeds: List<SecopsFeedOut> = emptyList())

data class SecopsBlockOut(
    val id: String,
    val level: String,
    val label: String,
    val created_at: String,
    val expires_at: String,
    val lifted_at: String?,
    val enforced: Boolean,
)
data class SecopsResponseEventOut(val at: String, val action: String, val reason: String?, val resource: String?)
data class SecopsBlockListOut(val items: List<SecopsBlockOut>, val history: List<SecopsResponseEventOut> = emptyList())
data class SecopsBlockPreviewOut(
    val label: String,
    val accounts_seen_lower_bound: Int?,
    val coverage_days: Int,
    val coverage_complete: Boolean,
    val confirmation_phrase: String?,
)
data class SecopsBlockRequest(
    val target: String,
    val alert_id: String?,
    val level: String,
    val network_key: String,
    val duration: String,
    val confirmation: String?,
)

data class SecopsPasskeyOut(val created_at: String, val last_used_at: String?)
data class SecopsTokenOut(
    val id: String,
    val last_four: String,
    val read_only: Boolean,
    val scope_count: Int,
    val created_at: String,
    val last_used_at: String?,
    val expires_at: String?,
    val revoked_at: String?,
)
data class SecopsDeviceOut(val platform: String?, val first_seen_at: String, val last_seen_at: String, val revoked_at: String?)
data class SecopsSigninOut(
    val at: String,
    val network_label: String?,
    val network_key: String?,
    val first_seen: Boolean,
    val new_device: Boolean,
)
data class SecopsCredentialChangeOut(val at: String, val action: String)
data class SecopsAccountPanelOut(
    val user_id: String,
    val email: String?,
    val is_active: Boolean,
    val totp_enabled: Boolean,
    val passkeys: List<SecopsPasskeyOut> = emptyList(),
    val tokens: List<SecopsTokenOut> = emptyList(),
    val devices: List<SecopsDeviceOut> = emptyList(),
    val signins: List<SecopsSigninOut> = emptyList(),
    val credential_changes: List<SecopsCredentialChangeOut> = emptyList(),
)
data class SecopsNetworkPanelOut(
    val level: String,
    val network_key: String,
    val label: String,
    val accounts_seen_lower_bound: Int?,
    val successes: Int,
    val failures: Int,
    val failure_ratio: Double?,
    val first_seen_at: String?,
    val blocks: List<SecopsBlockOut> = emptyList(),
)
data class SecopsEntityOut(
    val entity_type: String,
    val entity_key: String,
    val label: String,
    val token_id: String?,
    val account: SecopsAccountPanelOut?,
    val network: SecopsNetworkPanelOut?,
    val open_alerts: List<SecopsAlertOut> = emptyList(),
)
data class SecopsEntityLookupRequest(val target: String, val kind: String, val value: String, val reason: String)

data class SecopsSecureAccountRequest(val target: String, val alert_id: String?, val user_id: String)
data class SecopsEmergencyChangeOut(val family_id: String, val grant_id: String, val state: String, val changed_at: String)
data class SecopsPlantedEndedOut(
    val document_links: Int,
    val report_links: Int,
    val intake_links: Int,
    val connection_codes: Int,
    val claim_grants: Int,
    val emergency_grants: Int,
    val emergency_requests: Int,
    val invitations: Int,
    val schedules_paused: Int,
    val failed: Boolean,
    val emergency_changes: List<SecopsEmergencyChangeOut>?,
)
data class SecopsSecureAccountOut(
    val sessions_revoked: Boolean,
    val tokens_revoked: Int,
    val passkeys_removed: Int,
    val password_invalidated: Boolean,
    val planted: SecopsPlantedEndedOut,
    val notice: String,
)
data class SecopsRevokeTokenRequest(val target: String, val alert_id: String?, val token_id: String)
data class SecopsRevokeTokenOut(val revoked_at: String, val notice: String)

data class AdminUserOut(
    val id: String,
    val email: String,
    val display_name: String,
    val is_active: Boolean,
    val is_superuser: Boolean,
    val email_verified: Boolean = true,
    val erasure_pending: Boolean,
    val created_at: String,
)
data class AdminUserUpdate(val is_active: Boolean)
data class AdminEraseRequest(val reason: String)
data class AdminEraseOut(val request_id: String, val ownerless_families: List<String> = emptyList())

data class AdminOwnerlessFamilyOut(val family_id: String, val members: List<AdminOwnerCandidateOut>)
data class AdminOwnerCandidateOut(
    val membership_id: String,
    val display_name: String,
    val email: String,
    val role: String,
    val blocker: String?,
)
data class AdminOwnerAssignedOut(val family_id: String, val user_id: String)

data class AdminErasureOut(
    val id: String,
    val request_id: String,
    val scope: String,
    val kind: String? = null,
    val status: String,
    val attempts: Int,
    val accepted_at: String,
    val last_error: String?,
)

data class FlagTargets(
    val users: List<String> = emptyList(),
    val families: List<String> = emptyList(),
    val countries: List<String> = emptyList(),
)
data class FeatureFlagRules(val allow: FlagTargets = FlagTargets(), val deny: FlagTargets = FlagTargets())
data class FeatureFlagOut(
    val id: String,
    val key: String,
    val description: String,
    val default_enabled: Boolean,
    val rules: FeatureFlagRules,
)
data class FeatureFlagCreate(
    val key: String,
    val description: String,
    val default_enabled: Boolean,
    val rules: FeatureFlagRules,
)
data class FeatureFlagUpdate(
    val description: String? = null,
    val default_enabled: Boolean? = null,
    val rules: FeatureFlagRules? = null,
)
data class IntegrationAdminOut(
    val key: String,
    val label: String,
    val category: String,
    val description: String,
    val platforms: List<String>,
    val provider: String? = null,
    val available: Boolean,
    val configured: Boolean,
    val switched_off: Boolean,
    val beta: Boolean,
    val default_enabled: Boolean,
    val rules: FeatureFlagRules,
)
data class IntegrationAdminUpdate(val default_enabled: Boolean? = null, val rules: FeatureFlagRules? = null)

data class AdminAccountCreate(val email: String, val password: String, val display_name: String, val role: String)
/** Only what is not null is sent, and changed. */
data class AdminAccountUpdate(
    val display_name: String? = null,
    val role: String? = null,
    val is_active: Boolean? = null,
    val password: String? = null,
)

data class PoolStat(val in_use: Int = 0, val capacity: Int = 0)
data class HttpMetrics(
    val requests_total: Double = 0.0,
    val err_5xx: Double = 0.0,
    val avg_ms: Double = 0.0,
    val p95_ms: Double = 0.0,
    val p99_ms: Double = 0.0,
    val top_routes: List<RouteTiming> = emptyList(),
)
data class RouteTiming(val route: String, val count: Double, val avg_ms: Double, val p95_ms: Double, val max_ms: Double)
data class AssistantMetrics(val chat_total: Double = 0.0, val fallback_total: Double = 0.0, val fallback_rate: Double = 0.0)
data class JobMetrics(
    val total: Double = 0.0,
    val failed: Double = 0.0,
    val by_name: Map<String, Double> = emptyMap(),
    val failed_by_name: Map<String, Double> = emptyMap(),
    val durations_ms: Map<String, Double> = emptyMap(),
)
data class RedisHealth(
    val reachable: Boolean = false,
    val queue_depth: Double = 0.0,
    val used_memory_bytes: Double = 0.0,
    val used_memory_peak_bytes: Double = 0.0,
    val connected_clients: Double = 0.0,
)
/** Each figure is null when the server could not read it. */
data class DatabaseHealth(
    val connections: Double? = null,
    val idle_in_transaction: Double? = null,
    val waiting_locks: Double? = null,
    val longest_xact_s: Double? = null,
    val cache_hit_ratio: Double? = null,
    val db_size_bytes: Double? = null,
    val xid_age: Double? = null,
    val mxid_age: Double? = null,
    val connections_by_state: Map<String, Double> = emptyMap(),
    val top_tables: List<TableSize> = emptyList(),
)
data class TableSize(val name: String, val rows: Double, val bytes: Double)
data class RecentError(
    val last_at: String,
    val count: Int = 1,
    val version: String,
    val method: String,
    val route: String,
    val status: Int,
    val request_id: String,
    val error: String? = null,
    val frames: List<String> = emptyList(),
    val extension: Boolean = false,
)
/** [recent_errors] is null when the server could not read them. */
data class LiveObservability(
    val uptime_s: Double,
    val http: HttpMetrics,
    val assistant: AssistantMetrics,
    val jobs: JobMetrics,
    val redis: RedisHealth,
    val api_pool: PoolStat,
    val worker_pool: PoolStat? = null,
    val worker_age_s: Double? = null,
    val db: DatabaseHealth,
    val recent_errors: List<RecentError>? = null,
)
data class HistoryPoint(
    val captured_at: String,
    val role: String,
    val requests_total: Double = 0.0,
    val errors_total: Double = 0.0,
    val req_p95_ms: Double = 0.0,
    val pool_in_use: Double = 0.0,
    val pool_capacity: Double = 0.0,
    val connections: Double = 0.0,
    val queue_depth: Double = 0.0,
)
data class GrowthOut(val days: Int, val series: Map<String, List<DayCount>>)
data class DayCount(val date: String, val count: Double)
data class AdminApiUsageOut(val active_tokens: Int, val points: List<AdminApiUsagePoint>)
data class AdminApiUsagePoint(val day: String, val requests: Int, val errors: Int)

data class InboundHealthOut(
    val configured: Boolean,
    val switched_on: Boolean,
    val statuses: List<InboundStatusCount>,
    val receipts: List<InboundReceiptOut>,
    /** Null when the counts could not be read, which is not "none". */
    val drops: List<InboundDropCount>?,
    val scanner: InboundScannerOut,
)
data class InboundStatusCount(val status: String, val last_24h: Int, val last_7d: Int)
data class InboundReceiptOut(val via: String, val configured: Boolean, val last_received_at: String?)
data class InboundDropCount(val reason: String, val last_24h: Int, val last_7d: Int)
data class InboundScannerOut(val state: String, val checked_at: String?)

/** Of a food, medical-code or supplement source: the three answer alike, but a supplement source has no release. */
data class FoodSourceStatusOut(
    val source: String,
    val status: String,
    val total_items: Int = 0,
    val running_progress: Int = 0,
    val last_import_at: String? = null,
    val last_error: String? = null,
    val imported_release: String? = null,
    val latest_release: String? = null,
    val latest_release_url: String? = null,
    val release_checked_at: String? = null,
    val release_check_error: String? = null,
    val update_available: Boolean = false,
)
/** Starts an import of any of them. Without [ref] the server loads the source's default. */
data class FoodImportRequest(val ref: String?)

data class AISettingsOut(
    val provider: String,
    val base_url: String,
    val model: String,
    val configured: Boolean,
    val reachable: Boolean,
    val embed_model: String? = null,
)
data class AISettingsUpdate(val provider: String, val base_url: String, val model: String)
data class AITestResult(val ok: Boolean, val answer: String = "", val error: String = "", val latency_ms: Int = 0)
