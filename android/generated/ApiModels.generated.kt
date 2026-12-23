// AUTO-GENERATED from openapi.json by scripts/gen_android_models.py — DO NOT EDIT.
// Reference only (not in the source set): diff against data/ApiModels.kt to catch
// drift after a backend change, then reconcile the hand-written DTOs.

data class AISettingsOut(
    val base_url: String,
    val configured: Boolean,
    val embed_model: String? = null,
    val model: String,
    val provider: String,
    val reachable: Boolean,
)

data class AISettingsUpdate(
    val base_url: String? = null,
    val model: String? = null,
    val provider: String,
)

data class AITestRequest(
    val base_url: String? = null,
    val model: String? = null,
    val provider: String? = null,
)

data class AITestResult(
    val answer: String? = null,
    val code: String? = null,
    val error: String? = null,
    val latency_ms: Int? = null,
    val ok: Boolean,
)

data class AccountAcceptanceRequest(
    val age_confirmed: Boolean,
    val health_consent_version: String,
    val health_data_consent: Boolean,
    val privacy_version: String,
    val terms_accepted: Boolean,
    val terms_version: String,
    val timezone: String? = null,
)

data class AccountPolicyChangedDetail(
    val code: String,
    val message: String,
)

data class AccountPolicyOut(
    val age_statement: String,
    val health_consent_statement: String,
    val health_consent_version: String,
    val minimum_age: Int,
    val privacy_url: String? = null,
    val privacy_version: String,
    val signup_closed_message: String? = null,
    val terms_statement: String,
    val terms_url: String? = null,
    val terms_version: String,
)

data class AccountRescueOut(
    val outcome: String,
    val shares_ended: RescueSharesEndedOut? = null,
)

data class AccountRescueRequest(
    val token: String,
)

data class AdherenceAvailabilityOut(
    val available_on: String? = null,
    val minimum_days: Int? = null,
    val status: String,
)

data class AdherenceTileConfig(
    val height: String? = null,
    val id: String,
    val item_kind: String? = null,
    val kind: String,
    val supplement_ids: List<String>? = null,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class AdminAccountCreate(
    val display_name: String,
    val email: String,
    val password: String,
    val role: AdminRole? = null,
)

data class AdminAccountOut(
    val created_at: String,
    val display_name: String,
    val email: String,
    val id: String,
    val is_active: Boolean,
    val last_login_at: String? = null,
    val role: AdminRole,
)

data class AdminAccountUpdate(
    val display_name: String? = null,
    val is_active: Boolean? = null,
    val password: String? = null,
    val role: AdminRole? = null,
)

data class AdminApiUsageOut(
    val active_tokens: Int,
    val points: List<AdminApiUsagePoint>,
)

data class AdminApiUsagePoint(
    val day: String,
    val errors: Int,
    val requests: Int,
)

data class AdminChallengeOut(
    val challenge_id: String,
    val expires_at: String,
    val options: Map<String, Any?>,
)

data class AdminEnrollmentOptionsRequest(
    val email: String,
    val enrollment_capability: String,
    val password: String,
)

data class AdminEnrollmentRequiredOut(
    val message: String? = null,
    val next: String? = null,
)

data class AdminEraseOut(
    val ownerless_families: List<String>? = null,
    val request_id: String,
)

data class AdminEraseRequest(
    val reason: String,
)

data class AdminErasureOut(
    val accepted_at: String,
    val attempts: Int,
    val id: String,
    val kind: String? = null,
    val last_error: String? = null,
    val request_id: String,
    val scope: String,
    val status: String,
)

data class AdminFactorCompleteRequest(
    val challenge_id: String,
    val credential: Map<String, Any?>,
)

data class AdminFactorRequiredOut(
    val challenge_id: String,
    val expires_at: String,
    val next: String? = null,
    val options: Map<String, Any?>,
)

data class AdminLoginRequest(
    val email: String,
    val password: String,
)

data class AdminOwnerAssignedOut(
    val family_id: String,
    val user_id: String,
)

data class AdminOwnerCandidateOut(
    val blocker: String? = null,
    val display_name: String,
    val email: String,
    val membership_id: String,
    val role: Role,
    val user_id: String,
)

data class AdminOwnerlessFamilyOut(
    val family_id: String,
    val members: List<AdminOwnerCandidateOut>,
)

data class AdminPasskeyCompleteRequest(
    val challenge_id: String,
    val credential: Map<String, Any?>,
    val label: String,
)

data class AdminPasskeyOut(
    val created_at: String,
    val id: String,
    val label: String,
    val last_used_at: String? = null,
)

data class AdminPasswordChangeRequest(
    val current_password: String,
    val new_password: String,
)

typealias AdminRole = String // enum: super_admin | admin | support

data class AdminSecurityNoticeOut(
    val created_at: String,
    val id: String,
    val kind: String,
)

data class AdminStats(
    val active_users: Int,
    val admins: Int? = null,
    val audit_events: Int,
    val connections: Int,
    val documents: Int,
    val events: Int,
    val feature_flags: Int? = null,
    val lab_panels: Int,
    val measurements: Int,
    val members: Int,
    val records: Int,
    val shares: Int,
    val storage_bytes: Int,
    val superusers: Int,
    val users: Int,
)

data class AdminStepUpOptionsRequest(
    val purpose: String,
    val target: String,
)

data class AdminStepUpOut(
    val expires_at: String,
    val purpose: String,
    val receipt: String,
    val target: String,
)

data class AdminUserOut(
    val created_at: String,
    val display_name: String,
    val email: String,
    val email_verified: Boolean? = null,
    val erasure_pending: Boolean,
    val id: String,
    val is_active: Boolean,
    val is_superuser: Boolean,
)

data class AdminUserUpdate(
    val is_active: Boolean? = null,
)

data class AffineUnitOut(
    val offset: Double,
    val scale: Double,
)

data class AgpSlot(
    val from_minute: Int,
    val n: Int,
    val p25: Double? = null,
    val p5: Double? = null,
    val p50: Double? = null,
    val p75: Double? = null,
    val p95: Double? = null,
    val slot: Int,
    val to_minute: Int,
)

data class ApiScopeOut(
    val description: String,
    val key: String,
)

data class ApiTokenCreate(
    val attempt_grant: String? = null,
    val current_password: String,
    val expires_in: String? = null,
    val family_id: String? = null,
    val name: String,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val preauth_nonce: String? = null,
    val read_only: Boolean? = null,
    val scopes: List<String>? = null,
    val totp_code: String? = null,
    val write_only: Boolean? = null,
)

data class ApiTokenOut(
    val created_at: String,
    val expires_at: String? = null,
    val family_id: String,
    val id: String,
    val last_four: String,
    val last_used_at: String? = null,
    val name: String,
    val read_only: Boolean,
    val revoked_at: String? = null,
    val scopes: List<String>,
    val token: String? = null,
)

data class ApiUsageOut(
    val key_id: String,
    val points: List<ApiUsagePoint>,
)

data class ApiUsagePoint(
    val day: String,
    val errors: Int,
    val requests: Int,
)

data class AppointmentsTileConfig(
    val days_ahead: Int? = null,
    val height: String? = null,
    val id: String,
    val kind: String,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class ArchiveImportResult(
    val counts: Map<String, Any?>,
    val created_member_ids: List<String>? = null,
    val suggested_self_member_id: String? = null,
)

data class AssessmentCreate(
    val answers: Map<String, Any?>,
    val member_id: String,
    val notes: String? = null,
    val questionnaire_key: String,
    val taken_on: String,
)

data class AssessmentFlagOut(
    val advice: String,
    val crisis: Boolean? = null,
    val label: String,
    val question_id: String,
    val severity: String,
)

data class AssessmentOut(
    val answers: Map<String, Any?>,
    val band_severity: String? = null,
    val created_at: String,
    val flags: List<AssessmentFlagOut>? = null,
    val id: String,
    val interpretation: String? = null,
    val max_score: Int,
    val member_id: String,
    val notes: String? = null,
    val questionnaire_key: String,
    val score: Int,
    val severity: String? = null,
    val taken_on: String,
)

data class AssessmentTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val questionnaire_key: String,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class AssessmentUpdate(
    val notes: String? = null,
    val taken_on: String? = null,
)

data class AssistantMetrics(
    val avg_ms: Double? = null,
    val chat_total: Double? = null,
    val fallback_rate: Double? = null,
    val fallback_total: Double? = null,
    val p95_ms: Double? = null,
)

data class AssistantRequest(
    val history: List<ChatMessage>? = null,
    val member_id: String? = null,
    val question: String,
    val thread_id: String? = null,
)

data class AssistantResponse(
    val answer: String,
    val citations: List<Citation>,
    val thread_id: String,
    val used_context: Boolean,
)

data class AssistantStatus(
    val chat_provider: String,
    val configured: Boolean,
    val embed_model: String? = null,
    val reachable: Boolean,
)

data class AttemptGrantOut(
    val attempt_grant: String,
    val expires_in: Int? = null,
)

data class AuditEntryOut(
    val action: String,
    val actor_label: String,
    val actor_type: String,
    val created_at: String,
    val id: String,
    val reason: String? = null,
    val resource: String? = null,
)

data class AuditErrorOut(
    val detail: String,
)

data class AuditRetentionOut(
    val days: Int,
    val exempt_security: Boolean,
    val routine_days: Int? = null,
    val security_days: Int? = null,
)

data class AuditRetentionUpdate(
    val days: Int,
    val exempt_security: Boolean? = null,
    val routine_days: Int? = null,
    val security_days: Int? = null,
)

data class AuditValidationErrorOut(
    val detail: List<ValidationIssue>,
)

data class Band(
    val high: Double? = null,
    val high2: Double? = null,
    val low: Double? = null,
    val low2: Double? = null,
    val target: Double? = null,
)

data class BandStat(
    val count: Int,
    val hi: Double? = null,
    val hi_inclusive: Boolean? = null,
    val key: String? = null,
    val lo: Double? = null,
    val lo_inclusive: Boolean? = null,
    val seconds: Double,
    val unit: String? = null,
)

typealias BiologicalSex = String // enum: female | male | intersex | unknown

data class Body_import_archive_families__family_id__archive_import_post(
    val file: String,
)

data class Body_import_measurements_families__family_id__measurements_import_post(
    val file: String,
    val fmt: String? = null,
    val member_id: String,
    val source_id: String? = null,
)

data class Body_import_workout_route_families__family_id__workout_sessions_import_post(
    val file: String,
    val member_id: String,
)

data class Body_preview_measurement_import_families__family_id__measurements_import_preview_post(
    val file: String,
    val format: String? = null,
    val member_id: String,
)

data class Body_request_import_families__family_id__exports_import_post(
    val file: String,
)

data class Body_transcribe_voice_transcribe_post(
    val file: String,
    val hints: String? = null,
)

data class Body_upload_collection_families__family_id__collections_post(
    val collection_date: String? = null,
    val document_type: DocumentType? = null,
    val exclude_from_processing: Boolean? = null,
    val files: List<String>,
    val member_id: String,
    val name: String,
)

data class Body_upload_document_families__family_id__documents_post(
    val display_name: String? = null,
    val document_date: String? = null,
    val document_type: DocumentType? = null,
    val exclude_from_processing: Boolean? = null,
    val file: String,
    val member_id: String,
    val password: String? = null,
)

data class Body_upload_meal_photo_families__family_id__meal_photos_post(
    val file: String,
    val logged_on: String,
    val meal: String? = null,
    val member_id: String,
)

data class Body_upload_member_photo_families__family_id__members__member_id__photo_put(
    val file: String,
)

data class BpBelowStage1Out(
    val denominator: Int,
    val numerator: Int,
    val percentage: Double? = null,
)

data class BreakGlassGrantCreate(
    val connection_id: String,
    val delay_hours: Int? = null,
    val emergency_keys: EmergencyKeys? = null,
    val include_private: Boolean? = null,
    val link_expires_days: Int? = null,
    val member_id: String,
    val sections: List<String>? = null,
)

data class BreakGlassGrantOut(
    val active: Boolean,
    val can_set_keys: Boolean? = null,
    val connection_id: String,
    val created_at: String,
    val delay_hours: Int,
    val id: String,
    val include_private: Boolean,
    val key_epoch: Int? = null,
    val link_expires_days: Int,
    val live_release: BreakGlassLiveReleaseOut? = null,
    val member_id: String,
    val member_name: String? = null,
    val other_family_name: String? = null,
    val rekey_required: Boolean? = null,
    val sealed_approval: String? = null,
    val sections: List<String>,
    val snapshot_as_of: String? = null,
)

data class BreakGlassGrantUpdate(
    val active: Boolean? = null,
    val delay_hours: Int? = null,
    val emergency_keys: EmergencyKeys? = null,
    val include_private: Boolean? = null,
    val link_expires_days: Int? = null,
    val sections: List<String>? = null,
)

data class BreakGlassLiveReleaseOut(
    val include_private: Boolean,
    val sections: List<String>,
)

data class BreakGlassRequestCreate(
    val member_id: String,
    val reason: String? = null,
)

data class BreakGlassRequestOut(
    val created_at: String,
    val emergency: EmergencyReleaseOut? = null,
    val grant_id: String,
    val id: String,
    val include_private: Boolean? = null,
    val member_id: String,
    val member_name: String? = null,
    val reason: String? = null,
    val released_at: String? = null,
    val requester_family_name: String? = null,
    val sections: List<String>? = null,
    val status: String,
    val url: String? = null,
    val veto_deadline: String,
)

data class BrowserContextBegin(
    val action: String,
    val expected_epoch: Long,
    val operation_id: String,
)

data class BrowserContextOut(
    val context_id: String,
    val epoch: Long,
)

data class BrowserContextRead(
    val action: String,
)

data class BrowserInvitationAcceptedOut(
    val access_token: String,
    val idle_expires_at: String,
    val kind: String? = null,
    val refresh_generation: Long,
    val session_expires_at: String,
    val session_id: String,
    val token_type: String? = null,
    val transport: String? = null,
)

data class BrowserInvitationGraduatedOut(
    val access_token: String,
    val idle_expires_at: String,
    val kind: String? = null,
    val recovery_code: String,
    val recovery_message: String,
    val refresh_generation: Long,
    val session_expires_at: String,
    val session_id: String,
    val token_type: String? = null,
    val transport: String? = null,
)

data class BrowserLegacyExchangeRequest(
    val legacy_refresh_token: String,
    val request_id: String,
)

data class BrowserLogoutRequest(
    val context_id: String,
    val operation_id: String,
    val target_epoch: Long,
)

data class BrowserRefreshRequest(
    val change_id: String? = null,
    val request_id: String,
)

data class BrowserRegisterResponse(
    val access_token: String,
    val idle_expires_at: String,
    val recovery_code: String,
    val recovery_message: String,
    val refresh_generation: Long,
    val session_expires_at: String,
    val session_id: String,
    val token_type: String? = null,
    val transport: String? = null,
)

data class BrowserSessionOut(
    val access_token: String,
    val idle_expires_at: String,
    val refresh_generation: Long,
    val session_expires_at: String,
    val session_id: String,
    val token_type: String? = null,
    val transport: String? = null,
)

data class BrowserSignupLinkOut(
    val access_token: String,
    val email: String,
    val idle_expires_at: String,
    val purpose: String? = null,
    val recovery_code: String,
    val recovery_message: String,
    val refresh_generation: Long,
    val session_expires_at: String,
    val session_id: String,
    val token_type: String? = null,
    val transport: String? = null,
)

data class CacheStatusOut(
    val id: String,
    val status: String,
)

data class CapabilityDocumentContentRequest(
    val download: Boolean? = null,
)

data class CapabilityInvitationAcceptRequest(
    val challenge_id: String? = null,
    val code: String? = null,
)

data class CapabilityOpenOut(
    val expires_at: String,
    val handle: String,
)

data class CapabilityOpenRequest(
    val purpose: String,
    val token: String,
)

data class CapabilityOut(
    val available: Boolean,
    val basic_available: Boolean? = null,
    val max_block_ids: Int? = null,
    val max_characters: Int? = null,
    val max_related_sources: Int? = null,
    val reason: String? = null,
    val source_kinds: List<app__schemas__record_explanations__SourceKind>? = null,
)

data class CapabilityResetConfirmRequest(
    val new_password: String,
)

data class CapabilityResetTransportDetail(
    val code: String,
)

data class CapabilityResetTransportOut(
    val detail: CapabilityResetTransportDetail,
)

data class CapabilitySealedDocumentRequest(
    val index: Int? = null,
)

data class CapabilitySigninExchangeRequest(
    val preauth_nonce: String,
    val stage: String,
)

data class CapabilityUnavailableDetail(
    val code: String,
)

data class CapabilityUnavailableOut(
    val detail: CapabilityUnavailableDetail,
)

data class CapabilityVerifyEmailRequest(
    val password: String? = null,
)

data class CarbDay(
    val carbs_g: Double,
    val day: String,
)

data class CarbsTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class CareProviderCreate(
    val address: String? = null,
    val contact_relationship: String? = null,
    val email: String? = null,
    val member_id: String? = null,
    val name: String,
    val notes: String? = null,
    val phone: String? = null,
    val record_ids: List<String>? = null,
    val roles: List<String>? = null,
    val specialty: String? = null,
)

data class CareProviderOut(
    val address: String? = null,
    val contact_relationship: String? = null,
    val created_at: String,
    val email: String? = null,
    val id: String,
    val member_id: String? = null,
    val name: String,
    val notes: String? = null,
    val phone: String? = null,
    val record_ids: List<String>? = null,
    val roles: List<String>? = null,
    val specialty: String? = null,
)

data class CareProviderUpdate(
    val address: String? = null,
    val contact_relationship: String? = null,
    val email: String? = null,
    val member_id: String? = null,
    val name: String? = null,
    val notes: String? = null,
    val phone: String? = null,
    val record_ids: List<String>? = null,
    val roles: List<String>? = null,
    val specialty: String? = null,
)

data class CareProviderValidationErrorOut(
    val detail: Any? = null,
)

data class CaregiverMemberRow(
    val abnormal_labs_recent: Int? = null,
    val appointments_tracked: Int? = null,
    val critical_labs_recent: Int? = null,
    val is_self: Boolean? = null,
    val labs_recent: Int? = null,
    val member_id: String,
    val member_name: String,
    val overdue_reminders: Int? = null,
    val supplement_adherence: Double? = null,
    val supplement_adherence_window_days: Int? = null,
    val supplements_assessed: Int? = null,
    val supplements_behind: Int? = null,
    val supplements_tracked: Int? = null,
    val supplements_unassessed: Int? = null,
    val upcoming_events: Int? = null,
)

data class CaregiverOverviewOut(
    val adherence_window_days: Int? = null,
    val generated_on: String,
    val members: List<CaregiverMemberRow>? = null,
)

data class CatalogRepairConflictDetail(
    val code: String? = null,
)

data class CatalogRepairConflictOut(
    val detail: CatalogRepairConflictDetail,
)

data class CatalogRepairNotFoundOut(
    val detail: String? = null,
)

data class CatalogRepairStatusOut(
    val ambiguous: Int? = null,
    val busy: Boolean? = null,
    val changed: Int? = null,
    val counts_complete: Boolean? = null,
    val phase: String? = null,
    val private_skipped: Int? = null,
    val repair_key: String? = null,
    val scanned: Int? = null,
    val unavailable: Boolean? = null,
    val unresolved: Int? = null,
    val version: Int? = null,
)

data class CatalogueBusyDetail(
    val code: String,
    val message: String,
)

data class CatalogueBusyOut(
    val detail: CatalogueBusyDetail,
)

data class ChangeEmailRequest(
    val attempt_grant: String? = null,
    val current_password: String,
    val new_email: String,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val opaque_rebind: OpaqueRebindRequest? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val preauth_nonce: String? = null,
    val totp_code: String? = null,
)

data class ChangeEmailStartOut(
    val pending_email: String,
    val status: String? = null,
)

data class ChangePasswordRequest(
    val attempt_grant: String? = null,
    val change_id: String? = null,
    val current_password: String,
    val new_password: String,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val preauth_nonce: String? = null,
    val totp_code: String? = null,
)

data class ChartMarker(
    val at: String,
    val kind: String,
    val label: String? = null,
)

data class ChartTileConfig(
    val annotations: Boolean? = null,
    val height: String? = null,
    val id: String,
    val kind: String,
    val ref: SeriesRef,
    val regimen: Boolean? = null,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class ChatMessage(
    val content: String,
    val role: String,
)

data class Citation(
    val kind: String,
    val source: String,
    val source_id: String,
)

data class ClaimGrantCreate(
    val attempt_grant: String? = null,
    val claimant_user_id: String,
    val current_password: String? = null,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val preauth_nonce: String? = null,
    val totp_code: String? = null,
)

data class ClaimGrantOut(
    val expires_at: String,
    val id: String,
    val token: String,
)

data class ClaimSelfRequest(
    val grant_token: String? = null,
)

data class ClientMinimumVersions(
    val android: String? = null,
    val ios: String? = null,
    val web: String? = null,
)

data class ClientPolicyOut(
    val minimum_versions: ClientMinimumVersions,
)

data class ClinicalHistoryTooLargeDetail(
    val code: String,
    val message: String,
)

data class ClinicalHistoryTooLargeOut(
    val detail: ClinicalHistoryTooLargeDetail,
)

data class CloseAccountConflictOut(
    val detail: Any? = null,
)

data class CloseAccountErrorOut(
    val detail: String,
)

data class CloseAccountMembershipChanged(
    val code: String,
    val message: String,
)

data class CloseAccountRequest(
    val attempt_grant: String? = null,
    val confirm: Boolean,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val password: String? = null,
    val preauth_nonce: String? = null,
    val shared_data: String? = null,
    val shared_families: List<SharedFamilyChoice>? = null,
    val totp_code: String? = null,
)

data class CloseAccountResponse(
    val closed: Boolean,
    val families_erased: Int? = null,
    val request_id: String,
    val shared_data: String,
    val shares_revoked: Int,
)

data class CloseAccountValidationErrorOut(
    val detail: Any? = null,
)

data class ClosePreviewFamily(
    val documents: Int,
    val family_id: String,
    val members: Int,
    val name: String,
    val records: Int,
)

data class ClosePreviewOut(
    val erase: List<ClosePreviewFamily>,
    val shared: List<ClosePreviewShared>,
)

data class ClosePreviewShared(
    val candidates: List<OwnerCandidate>,
    val family_id: String,
    val is_last_owner: Boolean,
    val name: String,
)

data class CloudPrecedenceOut(
    val code: String,
    val message: String,
)

data class CloudPrecedenceResponse(
    val detail: CloudPrecedenceOut,
)

data class CodeImportRequest(
    val max_items: Int? = null,
    val ref: String? = null,
)

data class CodeSourceStatusOut(
    val imported_release: String? = null,
    val last_error: String? = null,
    val last_import_at: String? = null,
    val last_import_imported: Int? = null,
    val last_import_seen: Int? = null,
    val last_import_skipped: Int? = null,
    val latest_release: String? = null,
    val latest_release_url: String? = null,
    val release_check_error: String? = null,
    val release_checked_at: String? = null,
    val running_progress: Int? = null,
    val schedule: String? = null,
    val source: String,
    val status: String,
    val total_items: Int? = null,
    val update_available: Boolean? = null,
)

data class CollectionDetailOut(
    val collection_date: String? = null,
    val created_at: String,
    val document_count: Int,
    val document_type: DocumentType,
    val documents: List<DocumentOut>? = null,
    val id: String,
    val linked_record_ids: List<String>? = null,
    val member_id: String,
    val name: String,
    val size_bytes: Int? = null,
)

data class CollectionOut(
    val collection_date: String? = null,
    val created_at: String,
    val document_count: Int,
    val document_type: DocumentType,
    val id: String,
    val linked_record_ids: List<String>? = null,
    val member_id: String,
    val name: String,
    val size_bytes: Int? = null,
)

data class CompareData(
    val omitted: List<OmittedSeries>? = null,
    val rows: List<CompareRow>,
    val stat: String,
    val window_a: ResolvedWindow,
    val window_b: ResolvedWindow,
)

data class CompareRow(
    val a: Double? = null,
    val a_n: Int? = null,
    val b: Double? = null,
    val b_n: Int? = null,
    val delta: Double? = null,
    val label: String,
    val ref: SeriesRef,
    val unit: String? = null,
    val withheld: Boolean? = null,
)

data class CompareTileConfig(
    val a: HubWindow? = null,
    val b: HubWindow? = null,
    val days: Int? = null,
    val edge: String? = null,
    val height: String? = null,
    val id: String,
    val kind: String,
    val mode: String? = null,
    val refs: List<SeriesRef>,
    val stat: String? = null,
    val supplement_id: String? = null,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class ComparisonItem(
    val label: String,
    val left_evidence_ids: List<String>,
    val reason: ComparisonReason? = null,
    val right_evidence_ids: List<String>,
    val status: String,
)

typealias ComparisonReason = String // enum: chronology_unknown | chronology_equal | chronology_reversed | incompatible_sources | identity_not_established | ambiguous_match | incompatible_units | partial_coverage | unsupported_numeric_precision | not_recorded_in_selection | text_only

data class ConditionCatalogOut(
    val concepts: List<ConditionConceptOut>,
)

data class ConditionConceptOut(
    val category: String,
    val icd10: String,
    val label: String,
    val loinc: String,
    val snomed: String,
)

data class ConditionExistsDetail(
    val code: String? = null,
    val message: String,
    val record_id: String,
)

data class ConditionExistsOut(
    val detail: ConditionExistsDetail,
)

data class ConfirmEmailRequest(
    val code: String,
)

data class ConfirmSenderOut(
    val confirmed: Boolean,
)

data class ConnectedTreeEdge(
    val from_logical_id: String,
    val relation_type: RelationType,
    val to_logical_id: String,
)

data class ConnectedTreeNode(
    val birth_year: Int? = null,
    val degree: Int? = null,
    val display_name: String,
    val generation: Int? = null,
    val is_deceased: Boolean,
    val logical_id: String,
    val relation: String? = null,
    val representations: List<TreeRepresentation>,
    val sex: BiologicalSex? = null,
)

data class ConnectedTreeResponse(
    val edges: List<ConnectedTreeEdge>,
    val nodes: List<ConnectedTreeNode>,
    val root_logical_id: String,
    val truncated: Boolean? = null,
    val units: List<ConnectedUnitRef>,
)

data class ConnectedUnitRef(
    val family_id: String,
    val name: String,
)

data class ConnectionCodeError(
    val detail: ConnectionCodeErrorDetail,
)

data class ConnectionCodeErrorDetail(
    val code: String,
    val message: String,
)

data class ConnectionCodeIssued(
    val code: String,
    val expires_at: String,
)

data class ConnectionCodeStatus(
    val exists: Boolean,
    val expires_at: String? = null,
    val revoked_at: String? = null,
)

data class ConnectionCreate(
    val connection_code: String? = null,
    val relationship_label: String? = null,
    val target_family_id: String? = null,
)

data class ConnectionOut(
    val created_at: String,
    val direction: String,
    val id: String,
    val other_family_id: String,
    val other_family_name: String,
    val relationship_label: String? = null,
    val status: ConnectionStatus,
)

typealias ConnectionStatus = String // enum: pending | accepted | rejected | revoked

data class ConsensusDistributionOut(
    val bands: List<BandStat>,
    val covered_seconds: Double,
    val denominator: Double,
    val denominator_unit: String,
    val label: String? = null,
    val percentages: List<Double>? = null,
    val range_method: String,
    val unit: String,
)

data class CorrelationData(
    val ci_high: Double? = null,
    val ci_low: Double? = null,
    val day_basis: String,
    val direction: String? = null,
    val intercept: Double? = null,
    val lag_days: Int? = null,
    val likely_chance: Boolean? = null,
    val n: Int,
    val points: List<CorrelationPoint>,
    val r: Double? = null,
    val slope: Double? = null,
    val strength: String? = null,
    val x_label: String,
    val x_unit: String? = null,
    val y_label: String,
    val y_unit: String? = null,
)

data class CorrelationPoint(
    val day: String,
    val x: Double,
    val y: Double,
)

data class CorrelationTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val lag_days: Int? = null,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
    val x: SeriesRef,
    val y: SeriesRef,
)

data class CountryAvailabilityCheckOut(
    val available: Boolean,
    val country: String,
    val message: String? = null,
)

data class CrisisLineOut(
    val hours: String,
    val name: String,
    val number: String,
    val sms: String? = null,
    val url: String? = null,
)

data class CrisisResourcesOut(
    val country: String? = null,
    val emergency_hint: String,
    val fallback_url: String,
    val lines: List<CrisisLineOut>? = null,
)

data class CycleLogCreate(
    val bbt: Double? = null,
    val cervical_mucus: String? = null,
    val exclude_from_processing: Boolean? = null,
    val expected_updated_at: String? = null,
    val flow: String? = null,
    val lh_test: String? = null,
    val logged_on: String,
    val member_id: String,
    val mood: String? = null,
    val notes: String? = null,
    val sexual_activity: String? = null,
    val symptoms: List<String>? = null,
)

data class CycleLogOut(
    val bbt: Double? = null,
    val cervical_mucus: String? = null,
    val exclude_from_processing: Boolean? = null,
    val flow: String? = null,
    val id: String,
    val lh_test: String? = null,
    val logged_on: String,
    val member_id: String,
    val mood: String? = null,
    val notes: String? = null,
    val sexual_activity: String? = null,
    val symptoms: List<String>? = null,
    val updated_at: String? = null,
)

data class CycleLogPatch(
    val bbt: Double? = null,
    val cervical_mucus: String? = null,
    val exclude_from_processing: Boolean? = null,
    val expected_updated_at: String? = null,
    val flow: String? = null,
    val lh_test: String? = null,
    val logged_on: String,
    val member_id: String,
    val mood: String? = null,
    val notes: String? = null,
    val sexual_activity: String? = null,
    val symptoms: List<String>? = null,
)

data class CyclePreferenceOut(
    val expected_cycle_length: Int? = null,
    val expected_period_length: Int? = null,
    val member_id: String,
    val suppresses_ovulation: Boolean? = null,
)

data class CyclePreferencePatch(
    val expected_cycle_length: Int? = null,
    val expected_period_length: Int? = null,
    val suppresses_ovulation: Boolean? = null,
)

data class CyclePreferenceUpdate(
    val expected_cycle_length: Int? = null,
    val expected_period_length: Int? = null,
    val suppresses_ovulation: Boolean? = null,
)

data class DailyCheckinCreate(
    val logged_on: String,
    val member_id: String,
    val notes: String? = null,
    val stress: Int? = null,
    val toggles: Map<String, Any?>? = null,
)

data class DailyCheckinOut(
    val id: String,
    val logged_on: String,
    val member_id: String,
    val notes: String? = null,
    val stress: Int? = null,
    val toggles: Map<String, Any?>? = null,
)

data class DailyTotalsSummaryOut(
    val basis: String? = null,
    val by_weekday: List<WeekdayStat>? = null,
    val days_logged: Int,
    val first: Double,
    val histogram: List<HistogramBin>? = null,
    val last: Double,
    val max: Double,
    val mean: Double,
    val median: Double? = null,
    val min: Double,
    val p25: Double? = null,
    val p75: Double? = null,
    val sd: Double? = null,
    val sd_population: Double? = null,
    val total: Double,
)

data class DataQualityOut(
    val documents_failed: Int,
    val documents_pending: Int,
    val documents_skipped: Int,
    val members: List<MemberDataQuality>,
    val overdue_events: Int,
)

data class DemoVaultBundleOut(
    val dk_private: String? = null,
    val dk_standard: String,
    val family_id: String,
    val key_epoch: Int,
    val priv_vault_private_seed: String? = null,
    val priv_vault_seed: String? = null,
)

data class DeviceOut(
    val browser_name: String? = null,
    val created_at: String,
    val current: Boolean? = null,
    val id: String,
    val ip_source: String? = null,
    val label: String,
    val last_ip: String? = null,
    val last_seen_at: String,
    val os_name: String? = null,
    val platform: String? = null,
)

data class DocumentExtractOut(
    val candidates: List<ExtractedMeasurement>? = null,
    val extraction_review_version: Int? = null,
    val member_id: String,
    val text_preview: String,
)

data class DocumentLabExtractOut(
    val candidates: List<ExtractedLabResult>? = null,
    val collected_on: String? = null,
    val extraction_review_version: Int? = null,
    val member_id: String,
    val panel_type_guess: String? = null,
    val text_preview: String,
)

data class DocumentLinkCreate(
    val record_id: String,
)

data class DocumentOut(
    val collection_id: String? = null,
    val content_type: String,
    val created_at: String,
    val display_name: String? = null,
    val document_date: String? = null,
    val document_type: DocumentType,
    val exclude_from_processing: Boolean,
    val extracted_count: Int? = null,
    val extraction_review_method: String? = null,
    val extraction_review_version: Int? = null,
    val extraction_reviewed_at: String? = null,
    val file_available: Boolean? = null,
    val filename: String,
    val id: String,
    val linked_record_ids: List<String>? = null,
    val member_id: String,
    val parse_status: ParseStatus,
    val scan_status: ScanStatus,
    val size_bytes: Int,
    val tags: List<String>? = null,
)

typealias DocumentType = String // enum: letter | lab_report | imaging | sleep_study | discharge_summary | prescription | vaccination_record | insurance | other | email

data class DocumentUpdate(
    val display_name: String? = null,
    val document_date: String? = null,
    val document_type: DocumentType? = null,
    val extraction_reviewed: Boolean? = null,
    val review_version: Int? = null,
    val tags: List<String>? = null,
)

data class DocumentsTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class DomainFreshness(
    val count: Int,
    val last: String? = null,
)

data class DoseLogCreate(
    val amount: Double? = null,
    val kind: String? = null,
    val member_id: String,
    val name: String,
    val notes: String? = null,
    val source: ObservationSource? = null,
    val taken_at: String? = null,
    val unit: String? = null,
)

data class DoseLogOut(
    val amount: Double? = null,
    val id: String,
    val kind: String,
    val member_id: String,
    val name: String,
    val notes: String? = null,
    val source: ObservationSource,
    val taken_at: String,
    val unit: String? = null,
)

data class DoseSchedule(
    val anchor_date: String? = null,
    val cycle_off: Int? = null,
    val cycle_on: Int? = null,
    val every: Int? = null,
    val month_day: Int? = null,
    val pattern: String,
    val remind: Boolean? = null,
    val slots: List<DoseSlot>? = null,
    val tz: String? = null,
    val weekdays: List<Int>? = null,
)

data class DoseSlot(
    val label: String? = null,
    val time: String? = null,
)

data class DroppedItem(
    val reason: String,
    val series_label: String? = null,
    val tile_id: String,
    val tile_title: String? = null,
)

data class EmailLinkResult(
    val access_token: String? = null,
    val email: String,
    val purpose: String,
    val recovery_code: String? = null,
    val recovery_message: String? = null,
    val refresh_token: String? = null,
    val token_type: String? = null,
)

data class EmailNonIssuingOut(
    val email: String,
    val purpose: String,
)

data class EmergencyContactKeyOut(
    val family_id: String,
    val key_epoch: Int,
    val pub_vault: String,
    val pub_vault_owner_sig: String? = null,
)

data class EmergencyKeys(
    val approval: String,
    val epoch: Int,
    val wrapped_emergency_key: String,
    val wrapped_share_a: String,
    val wrapped_share_b: String,
)

data class EmergencyReleaseOut(
    val epoch: Int? = null,
    val owner_family_id: String,
    val request_id: String,
    val snapshot: EmergencySnapshotLink? = null,
    val wrapped_share_a: String? = null,
    val wrapped_share_b_release: String? = null,
)

data class EmergencySnapshotActivate(
    val blob_id: String,
    val epoch: Int,
)

data class EmergencySnapshotLink(
    val as_of: String,
    val expires_at: String,
    val token: String,
    val url: String,
)

data class EpisodeCreate(
    val ended_at: String? = null,
    val fields: Map<String, Any?>? = null,
    val kind: String,
    val member_id: String,
    val notes: String? = null,
    val severity: Int? = null,
    val started_at: String,
)

data class EpisodeOut(
    val ended_at: String? = null,
    val fields: Map<String, Any?>? = null,
    val id: String,
    val kind: String,
    val member_id: String,
    val notes: String? = null,
    val severity: Int? = null,
    val started_at: String,
)

data class EpisodeUpdate(
    val ended_at: String? = null,
    val fields: Map<String, Any?>? = null,
    val kind: String? = null,
    val notes: String? = null,
    val severity: Int? = null,
    val started_at: String? = null,
)

data class EpisodesTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val kinds: List<String>? = null,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class ErasureAcceptedOut(
    val request_id: String,
)

data class ErasureRequestOut(
    val accepted_at: String,
    val completed_at: String? = null,
    val id: String,
    val scope: String,
    val status: String,
)

data class EstimatedItemOut(
    val confidence: Double? = null,
    val name: String,
    val nutrients: Nutrients? = null,
    val quantity: Double? = null,
    val raw_text: String? = null,
    val serving_unit: String? = null,
    val source: FoodEntrySource,
)

data class EventCreate(
    val custom_metric: String? = null,
    val event_type: EventType? = null,
    val is_reminder: Boolean? = null,
    val location: String? = null,
    val member_id: String,
    val metric_type: MetricType? = null,
    val notes: String? = null,
    val questionnaire_key: String? = null,
    val record_id: String? = null,
    val recurrence_count: Int? = null,
    val recurrence_interval: Int? = null,
    val recurrence_unit: RecurrenceUnit? = null,
    val recurrence_until: String? = null,
    val recurrence_weekdays: String? = null,
    val reminder_days_before: Int? = null,
    val scheduled_for: String,
    val scheduled_time: String? = null,
    val timezone: String? = null,
    val title: String,
)

data class EventOut(
    val completed_on: String? = null,
    val created_at: String,
    val custom_metric: String? = null,
    val document_id: String? = null,
    val effective_private: Boolean? = null,
    val event_type: EventType,
    val exclude_from_processing: Boolean? = null,
    val external_uid_hash: String? = null,
    val id: String,
    val is_reminder: Boolean? = null,
    val location: String? = null,
    val member_id: String,
    val metric_type: MetricType? = null,
    val notes: String? = null,
    val questionnaire_key: String? = null,
    val record_id: String? = null,
    val recurrence_count: Int? = null,
    val recurrence_interval: Int? = null,
    val recurrence_unit: RecurrenceUnit? = null,
    val recurrence_until: String? = null,
    val recurrence_weekdays: String? = null,
    val reminder_days_before: Int,
    val reminder_due_at: String? = null,
    val reminder_due_on: String? = null,
    val scheduled_for: String,
    val scheduled_time: String? = null,
    val status: EventStatus,
    val supplement_id: String? = null,
    val timezone: String? = null,
    val title: String,
    val treatment_cycle_id: String? = null,
)

data class EventResolve(
    val scheduled_for: String,
    val status: EventStatus,
)

typealias EventStatus = String // enum: scheduled | completed | cancelled | missed

typealias EventType = String // enum: appointment | test | screening | vaccination | treatment | review | medication | measurement | supplement | sleep | cycle | class | assessment | checkin | journal | other

data class EventUpdate(
    val custom_metric: String? = null,
    val event_type: EventType? = null,
    val is_reminder: Boolean? = null,
    val location: String? = null,
    val metric_type: MetricType? = null,
    val notes: String? = null,
    val questionnaire_key: String? = null,
    val recurrence_count: Int? = null,
    val recurrence_interval: Int? = null,
    val recurrence_unit: RecurrenceUnit? = null,
    val recurrence_until: String? = null,
    val recurrence_weekdays: String? = null,
    val reminder_days_before: Int? = null,
    val scheduled_for: String? = null,
    val scheduled_time: String? = null,
    val status: EventStatus? = null,
    val timezone: String? = null,
    val title: String? = null,
)

data class EvidenceBlock(
    val field_path: String? = null,
    val id: String,
    val label: String,
    val source: SourceRef,
    val text: String,
)

data class ExerciseCatalogCreate(
    val category: String? = null,
    val default_unit: String? = null,
    val equipment: String? = null,
    val is_distance_based: Boolean? = null,
    val measurement_type: String? = null,
    val met: Double? = null,
    val name: String,
    val primary_muscles: List<String>? = null,
)

data class ExerciseCatalogItemOut(
    val category: String? = null,
    val default_unit: String? = null,
    val equipment: String? = null,
    val force: String? = null,
    val id: String,
    val is_custom: Boolean? = null,
    val is_distance_based: Boolean? = null,
    val measurement_type: String? = null,
    val mechanic: String? = null,
    val met: Double? = null,
    val name: String,
    val primary_muscles: List<String>? = null,
    val secondary_muscles: List<String>? = null,
    val verified: Boolean? = null,
)

data class ExplainedTerm(
    val evidence_ids: List<String>,
    val reference_id: String,
    val term: String,
)

data class ExplanationCreate(
    val block_ids: List<String>? = null,
    val comparison: Boolean? = null,
    val mode: String? = null,
    val refresh: Boolean? = null,
    val related_sources: List<SourceRef>? = null,
    val source: SourceRef,
)

data class ExplanationOut(
    val id: String,
    val reason: ExplanationReason? = null,
    val result: ExplanationResult? = null,
    val state: String,
)

typealias ExplanationReason = String // enum: excluded_from_processing | no_readable_text | selection_required | source_changed | provider_unavailable | invalid_model_output | model_context_limit | cancelled

data class ExplanationResult(
    val comparison: RecordComparison? = null,
    val generated_at: String,
    val historical: Boolean? = null,
    val mode: String,
    val provenance: GenerationProvenance? = null,
    val references: List<ReferenceDefinition>,
    val saved_question_indices: List<Int>? = null,
    val schema_version: Int? = null,
    val sources: List<SourceSnapshot>,
    val statements: List<ExplanationStatement>,
    val terms: List<ExplainedTerm>,
)

data class ExplanationStatement(
    val evidence_ids: List<String>,
    val section: String,
    val text: String,
)

data class ExportJobOut(
    val byte_size: Int? = null,
    val created_at: String,
    val created_member_ids: List<String>? = null,
    val error: String? = null,
    val expires_at: String? = null,
    val filename: String? = null,
    val id: String,
    val kind: String,
    val result: Map<String, Any?>? = null,
    val status: String,
    val suggested_self_member_id: String? = null,
)

data class ExportRequest(
    val kind: String,
)

data class ExtractedLabResult(
    val analyte: String,
    val analyte_label: String,
    val confidence: Double? = null,
    val conflict: String? = null,
    val context: String? = null,
    val label: String? = null,
    val range_unread: Boolean? = null,
    val ref_high: Double? = null,
    val ref_low: Double? = null,
    val report_flag: ResultFlag? = null,
    val source: String? = null,
    val unit: String? = null,
    val value: Double,
)

data class ExtractedMeasurement(
    val confidence: Double? = null,
    val conflict: String? = null,
    val context: String? = null,
    val label: String,
    val measured_at: String? = null,
    val metric_type: MetricType,
    val qualifier: String? = null,
    val source: String? = null,
    val unit: String? = null,
    val value: Double,
    val value2: Double? = null,
)

data class ExtractionNotReadyDetail(
    val code: String,
    val message: String,
)

data class ExtractionNotReadyOut(
    val detail: ExtractionNotReadyDetail,
)

data class FamilyBusyOut(
    val detail: String? = null,
)

data class FamilyClaimFinishIn(
    val attempt_grant: String? = null,
    val confirm: String,
    val family_id: String,
    val key_epoch: Int,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val password: String? = null,
    val possession_proof: String,
    val preauth_nonce: String? = null,
    val replace_family_id: String,
    val signature: String,
    val token: String,
    val totp_code: String? = null,
    val wrapped_vk: String,
)

data class FamilyClaimFinishOut(
    val family_id: String,
)

data class FamilyClaimStartIn(
    val family_id: String,
    val token: String,
)

data class FamilyClaimStartOut(
    val family_id: String,
    val key_epoch: Int,
    val possession_challenge: String,
    val pub_vault: String,
    val recovery_wrapped: String,
)

data class FamilyEraseOut(
    val erased: Boolean? = null,
    val new_family_id: String? = null,
    val request_id: String,
)

data class FamilyErasePreviewOut(
    val documents: Int,
    val logins_affected: Int,
    val members: Int,
    val records: Int,
    val shares_revoked: Int,
)

data class FamilyEraseRequest(
    val attempt_grant: String? = null,
    val confirm: String,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val password: String,
    val preauth_nonce: String? = null,
    val totp_code: String? = null,
)

data class FamilyHistoryEntry(
    val body: String? = null,
    val date_precision: String? = null,
    val degree: Int? = null,
    val inheritance_pattern: InheritancePattern? = null,
    val linked_member_id: String? = null,
    val occurred_on: String? = null,
    val occurred_on_approximate: Boolean? = null,
    val occurred_year: Int? = null,
    val onset_age_precision: String? = null,
    val onset_age_years: Int? = null,
    val owner_family_id: String,
    val owner_family_name: String? = null,
    val record_type: RecordType,
    val relatedness_known: Boolean? = null,
    val shared_at: String,
    val shared_id: String,
    val source_member_id: String,
    val source_member_name: String? = null,
    val title: String,
)

data class FamilyHistoryResponse(
    val entries: List<FamilyHistoryEntry>,
)

data class FamilyKeyChangeAttempt(
    val attempt_id: String,
    val error: String? = null,
    val status: String,
    val status_at: String,
)

data class FamilyKeyChangeIn(
    val attempt_grant: String? = null,
    val attempt_id: String,
    val member_copies: List<KeyChangeMemberCopy>,
    val new_keys: String,
    val new_pub_vault_private_sig: String,
    val new_pub_vault_sig: String,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val password: String? = null,
    val preauth_nonce: String? = null,
    val recovery_hsm_wrapped: String? = null,
    val recovery_wrapped: String,
    val totp_code: String? = null,
)

data class FamilyKeyChangeOut(
    val attempt: FamilyKeyChangeAttempt? = null,
    val recommended: Boolean,
)

data class FamilyMemberCreate(
    val birth_date: String? = null,
    val birth_year: Int? = null,
    val blood_type: String? = null,
    val cause_of_death: String? = null,
    val cause_of_death_hereditary: Boolean? = null,
    val deceased_on: String? = null,
    val deceased_on_approximate: Boolean? = null,
    val display_name: String,
    val is_deceased: Boolean? = null,
    val relationship: NewMemberRelationship? = null,
    val relationship_label: String? = null,
    val sex: BiologicalSex? = null,
)

data class FamilyMemberKeyOut(
    val family_id: String,
    val key_epoch: Int,
    val pub_vault: String? = null,
    val pub_vault_owner_sig: String? = null,
    val pub_vault_private: String? = null,
    val pub_vault_private_owner_sig: String? = null,
    val recovery_escrow_active: Boolean,
    val recovery_escrow_stale: Boolean? = null,
    val signature: String? = null,
    val signer_pub_user_sign: String? = null,
    val signer_user_id: String? = null,
    val strict_tno: Boolean,
    val wrapped_vk: String,
)

data class FamilyMemberOut(
    val birth_date: String? = null,
    val birth_year: Int? = null,
    val blood_type: String? = null,
    val deceased_on: String? = null,
    val deceased_on_approximate: Boolean? = null,
    val display_name: String,
    val has_photo: Boolean? = null,
    val id: String,
    val is_deceased: Boolean,
    val is_self: Boolean,
    val journal_sealed: Boolean? = null,
    val journal_visibility: JournalVisibility? = null,
    val linked_unit_name: String? = null,
    val photo_scan_status: ScanStatus? = null,
    val relationship_label: String? = null,
    val sex: BiologicalSex? = null,
    val sleep_target_min: Int? = null,
    val user_id: String? = null,
)

data class FamilyMemberUpdate(
    val birth_date: String? = null,
    val birth_year: Int? = null,
    val blood_type: String? = null,
    val cause_of_death: String? = null,
    val cause_of_death_hereditary: Boolean? = null,
    val deceased_on: String? = null,
    val deceased_on_approximate: Boolean? = null,
    val display_name: String? = null,
    val is_deceased: Boolean? = null,
    val relationship_label: String? = null,
    val sex: BiologicalSex? = null,
    val sleep_target_min: Int? = null,
)

data class FeatureFlagCreate(
    val default_enabled: Boolean? = null,
    val description: String? = null,
    val key: String,
    val rules: FeatureFlagRulesIn? = null,
)

data class FeatureFlagOut(
    val created_at: String,
    val default_enabled: Boolean,
    val description: String,
    val id: String,
    val key: String,
    val rules: FeatureFlagRules,
    val updated_at: String,
    val updated_by: String? = null,
)

data class FeatureFlagRules(
    val allow: FlagTargets? = null,
    val deny: FlagTargets? = null,
)

data class FeatureFlagRulesIn(
    val allow: FlagTargetsIn? = null,
    val deny: FlagTargetsIn? = null,
)

data class FeatureFlagUpdate(
    val default_enabled: Boolean? = null,
    val description: String? = null,
    val rules: FeatureFlagRulesIn? = null,
)

data class FlagTargets(
    val countries: List<String>? = null,
    val families: List<String>? = null,
    val users: List<String>? = null,
)

data class FlagTargetsIn(
    val countries: List<String>? = null,
    val families: List<String>? = null,
    val users: List<String>? = null,
)

data class FoodCatalogCreate(
    val brand: String? = null,
    val calcium_mg: Double? = null,
    val calories: Double? = null,
    val carbs_g: Double? = null,
    val cholesterol_mg: Double? = null,
    val fat_g: Double? = null,
    val fiber_g: Double? = null,
    val folate_ug: Double? = null,
    val iron_mg: Double? = null,
    val magnesium_mg: Double? = null,
    val name: String,
    val potassium_mg: Double? = null,
    val protein_g: Double? = null,
    val saturated_fat_g: Double? = null,
    val serving_qty: Double? = null,
    val serving_unit: String? = null,
    val sodium_mg: Double? = null,
    val sugar_g: Double? = null,
    val vitamin_a_ug: Double? = null,
    val vitamin_b12_ug: Double? = null,
    val vitamin_c_mg: Double? = null,
    val vitamin_d_iu: Double? = null,
    val zinc_mg: Double? = null,
)

data class FoodCatalogItemOut(
    val brand: String? = null,
    val calcium_mg: Double? = null,
    val calories: Double? = null,
    val carbs_g: Double? = null,
    val cholesterol_mg: Double? = null,
    val fat_g: Double? = null,
    val fiber_g: Double? = null,
    val folate_ug: Double? = null,
    val id: String,
    val iron_mg: Double? = null,
    val is_custom: Boolean? = null,
    val magnesium_mg: Double? = null,
    val name: String,
    val potassium_mg: Double? = null,
    val protein_g: Double? = null,
    val saturated_fat_g: Double? = null,
    val serving_qty: Double? = null,
    val serving_unit: String? = null,
    val sodium_mg: Double? = null,
    val source: String? = null,
    val sugar_g: Double? = null,
    val verified: Boolean? = null,
    val vitamin_a_ug: Double? = null,
    val vitamin_b12_ug: Double? = null,
    val vitamin_c_mg: Double? = null,
    val vitamin_d_iu: Double? = null,
    val zinc_mg: Double? = null,
)

data class FoodEntryBatch(
    val entries: List<FoodEntryItem>,
    val logged_on: String,
    val meal: String? = null,
    val meal_photo_id: String? = null,
    val member_id: String,
)

data class FoodEntryBatchReplayOut(
    val id: String,
    val idempotent_replay: Boolean,
)

data class FoodEntryCreate(
    val brand: String? = null,
    val confidence: Double? = null,
    val logged_on: String,
    val meal: String? = null,
    val meal_photo_id: String? = null,
    val member_id: String,
    val name: String,
    val nutrients: Nutrients,
    val quantity: Double? = null,
    val serving_unit: String? = null,
    val source: FoodEntrySource? = null,
)

data class FoodEntryItem(
    val brand: String? = null,
    val confidence: Double? = null,
    val name: String,
    val nutrients: Nutrients,
    val quantity: Double? = null,
    val serving_unit: String? = null,
    val source: FoodEntrySource? = null,
)

data class FoodEntryOut(
    val brand: String? = null,
    val confidence: Double? = null,
    val id: String,
    val logged_on: String,
    val meal: String,
    val meal_photo_id: String? = null,
    val member_id: String,
    val name: String,
    val nutrients: Nutrients,
    val quantity: Double? = null,
    val serving_unit: String? = null,
    val source: FoodEntrySource? = null,
)

typealias FoodEntrySource = String // enum: manual | catalog | barcode | preset | text_estimate | photo_estimate

data class FoodEstimateOut(
    val ai_disclosure: String? = null,
    val items: List<EstimatedItemOut>? = null,
    val meal_photo_id: String? = null,
)

data class FoodEstimateRequest(
    val description: String? = null,
    val meal_photo_id: String? = null,
    val member_id: String,
)

data class FoodEstimateStatusOut(
    val consent_granted: Boolean? = null,
    val consent_required: Boolean? = null,
    val external: Boolean? = null,
    val photo: Boolean? = null,
    val provider: String? = null,
    val provider_host: String? = null,
    val text: Boolean? = null,
)

data class FoodImportRequest(
    val max_items: Int? = null,
    val ref: String? = null,
    val require_nutrition: Boolean? = null,
)

data class FoodNutrientDayOut(
    val assessments: Map<String, Any?>? = null,
    val day: String,
    val nutrients: Map<String, Any?>? = null,
)

data class FoodNutrientInterpretationOut(
    val basis: String? = null,
    val complete: Boolean? = null,
    val days: List<FoodNutrientDayOut>? = null,
    val reference_version: String,
    val references: List<NutrientUpperReferenceOut>? = null,
)

data class FoodSourceStatusOut(
    val imported_release: String? = null,
    val last_delta_at: String? = null,
    val last_delta_imported: Int? = null,
    val last_error: String? = null,
    val last_import_at: String? = null,
    val last_import_imported: Int? = null,
    val last_import_seen: Int? = null,
    val last_import_skipped: Int? = null,
    val latest_release: String? = null,
    val latest_release_url: String? = null,
    val release_check_error: String? = null,
    val release_checked_at: String? = null,
    val running_progress: Int? = null,
    val schedule: String? = null,
    val source: String,
    val status: String,
    val total_items: Int? = null,
    val update_available: Boolean? = null,
)

data class ForegroundErrorDetail(
    val code: String,
    val message: String,
)

data class ForegroundErrorOut(
    val detail: ForegroundErrorDetail,
)

data class GenerationProvenance(
    val evidence_builder_version: String,
    val model: String,
    val model_revision: String? = null,
    val profile_version: String,
    val prompt_version: String,
    val reference_versions: Map<String, Any?>? = null,
    val tokenizer_revision: String,
)

data class GeneticVariantCreate(
    val classification: String? = null,
    val condition: String? = null,
    val exclude_from_processing: Boolean? = null,
    val gene: String,
    val lab: String? = null,
    val member_id: String,
    val notes: String? = null,
    val tested_on: String? = null,
    val variant: String? = null,
    val zygosity: String? = null,
)

data class GeneticVariantOut(
    val classification: String? = null,
    val condition: String? = null,
    val created_at: String,
    val exclude_from_processing: Boolean,
    val gene: String,
    val id: String,
    val lab: String? = null,
    val member_id: String,
    val notes: String? = null,
    val tested_on: String? = null,
    val variant: String? = null,
    val zygosity: String? = null,
)

data class GeneticVariantUpdate(
    val classification: String? = null,
    val condition: String? = null,
    val exclude_from_processing: Boolean? = null,
    val gene: String? = null,
    val lab: String? = null,
    val notes: String? = null,
    val tested_on: String? = null,
    val variant: String? = null,
    val zygosity: String? = null,
)

data class GlucoseEstimatesOut(
    val coverage_note: String? = null,
    val cv_population_percent: Double? = null,
    val gmi_percent: Double? = null,
    val observed_days: Int,
)

data class GlucoseTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class GraduationInviteCreate(
    val create_connection: Boolean? = null,
    val email: String,
    val retention: String? = null,
)

data class GrowthOut(
    val days: Int,
    val series: Map<String, Any?>,
)

data class HTTPValidationError(
    val detail: List<ValidationError>? = null,
)

data class HealthSourceCreate(
    val external_id: String? = null,
    val kind: app__models__measurement__SourceKind? = null,
    val label: String,
    val member_id: String,
)

data class HealthSourceOut(
    val external_id: String? = null,
    val id: String,
    val kind: app__models__measurement__SourceKind,
    val label: String,
    val last_synced_at: String? = null,
    val member_id: String,
    val reading_count: Int,
)

data class HereditaryRiskItem(
    val date_precision: String? = null,
    val degree: Int? = null,
    val inheritance_pattern: String? = null,
    val occurred_on: String? = null,
    val occurred_on_approximate: Boolean? = null,
    val occurred_year: Int? = null,
    val onset_age_precision: String? = null,
    val onset_age_years: Int? = null,
    val relation: String? = null,
    val relative_id: String,
    val relative_name: String? = null,
    val title: String,
)

data class HistogramBin(
    val count: Int,
    val hi: Double,
    val lo: Double,
)

data class HistoryPoint(
    val ai_chat_total: Double? = null,
    val ai_fallback_total: Double? = null,
    val captured_at: String,
    val connections: Double? = null,
    val db_size_bytes: Double? = null,
    val errors_total: Double? = null,
    val pool_capacity: Double? = null,
    val pool_in_use: Double? = null,
    val queue_depth: Double? = null,
    val req_avg_ms: Double? = null,
    val req_p95_ms: Double? = null,
    val requests_total: Double? = null,
    val role: String,
)

data class HistoryReadErrorDetail(
    val code: String,
    val message: String,
)

data class HistoryReadErrorOut(
    val detail: HistoryReadErrorDetail,
)

data class HourStat(
    val hour: Int,
    val mean: Double,
    val n: Int,
)

data class HttpMetrics(
    val avg_ms: Double? = null,
    val by_class: Map<String, Any?>? = null,
    val by_method: Map<String, Any?>? = null,
    val err_5xx: Double? = null,
    val max_ms: Double? = null,
    val p50_ms: Double? = null,
    val p95_ms: Double? = null,
    val p99_ms: Double? = null,
    val requests_total: Double? = null,
    val top_routes: List<Map<String, Any?>>? = null,
)

data class HubCreate(
    val from_hub_id: String? = null,
    val mode: String,
    val record_id: String? = null,
    val template_key: String? = null,
    val title: String? = null,
)

data class HubDataOut(
    val generated_at: String,
    val tiles: List<TileResult>,
    val tz: String,
    val window: ResolvedWindow,
)

data class HubDataRequest(
    val egress: Boolean? = null,
    val hub_id: String? = null,
    val tiles: List<Any>? = null,
    val tz: String? = null,
    val window: HubWindow? = null,
)

data class HubOut(
    val created_at: String? = null,
    val customized: Boolean,
    val default_window: HubWindow,
    val hidden: Boolean,
    val id: String,
    val inherited_private: Boolean,
    val is_virtual: Boolean,
    val member_id: String,
    val position: Int,
    val record_id: String? = null,
    val template_key: String? = null,
    val template_restorable: Boolean? = null,
    val tile_count: Int,
    val tiles: List<Any>,
    val title: String,
    val updated_at: String? = null,
    val version: Int,
)

data class HubSeriesOut(
    val count: Int,
    val cumulative: Boolean,
    val first_at: String? = null,
    val label: String,
    val last_at: String? = null,
    val native_grain: String,
    val ref: SeriesRef,
    val unit: String? = null,
)

data class HubShareOut(
    val data: HubDataOut? = null,
    val tiles: List<Any>,
    val title: String,
    val unavailable: Boolean? = null,
)

data class HubSharePreviewOut(
    val blocked: Boolean,
    val dropped: List<DroppedItem>,
    val included: List<String>,
    val tiles: List<Any>,
)

data class HubSummaryOut(
    val customized: Boolean,
    val hidden: Boolean,
    val id: String,
    val inherited_private: Boolean,
    val is_virtual: Boolean,
    val member_id: String,
    val position: Int,
    val record_id: String? = null,
    val template_key: String? = null,
    val template_restorable: Boolean? = null,
    val tile_count: Int,
    val title: String,
)

data class HubTemplateOut(
    val key: String,
    val label: String,
    val tiles: List<Any>,
    val title: String,
)

data class HubUpdate(
    val default_window: HubWindow,
    val position: Int? = null,
    val record_id: String? = null,
    val tiles: List<Any>,
    val title: String,
    val version: Int,
)

data class HubVersionConflict(
    val code: String? = null,
    val current: HubOut,
)

data class HubVersionConflictResponse(
    val detail: HubVersionConflict,
)

data class HubWindow(
    val end: String? = null,
    val preset: String? = null,
    val start: String? = null,
)

data class IdempotencyConflictResponse(
    val detail: String,
)

data class IdempotentReplayOut(
    val id: String,
    val idempotent_replay: Boolean,
)

data class ImmunizationCreate(
    val dose_number: Int? = null,
    val given_on: String? = null,
    val lot: String? = null,
    val member_id: String,
    val notes: String? = null,
    val provider: String? = null,
    val site: String? = null,
    val vaccine_code: String,
)

data class ImmunizationOut(
    val dose_number: Int? = null,
    val given_on: String? = null,
    val id: String,
    val lot: String? = null,
    val member_id: String,
    val notes: String? = null,
    val provider: String? = null,
    val site: String? = null,
    val vaccine_code: String,
)

data class ImportDedupWindowTooLargeDetail(
    val code: String,
    val max_readings: Int,
    val message: String,
)

data class ImportDedupWindowTooLargeOut(
    val detail: ImportDedupWindowTooLargeDetail,
)

data class ImportIssue(
    val code: String,
    val column: String? = null,
    val message: String,
    val row: Int? = null,
    val value: String? = null,
)

data class ImportLimits(
    val max_import_rows: Int,
    val max_parse_rows: Int,
    val max_upload_mb: Int,
)

data class ImportPreviewOut(
    val detection: String,
    val duplicates: Int,
    val errors: List<String>? = null,
    val expires_at: String,
    val filename: String,
    val format: String,
    val issues: List<ImportIssue>? = null,
    val limits: ImportLimits,
    val member_id: String,
    val normalised_units: Map<String, Any?>? = null,
    val rejected: List<ImportRejection>? = null,
    val rows: Int,
    val run_id: String,
    val series: List<ImportSeriesSummary>? = null,
    val skipped: Int,
    val span_end: String? = null,
    val span_start: String? = null,
    val staged: Int,
    val truncated: Int,
    val warnings: List<String>? = null,
)

data class ImportRejection(
    val measured_at: String? = null,
    val metric: String? = null,
    val reason: String,
    val unit: String? = null,
    val value: Double? = null,
)

data class ImportRunListOut(
    val limits: ImportLimits,
    val runs: List<ImportRunOut>? = null,
)

data class ImportRunOut(
    val completed_at: String? = null,
    val created: Int,
    val created_at: String,
    val duplicates: Int,
    val filename: String,
    val format: String,
    val id: String,
    val member_id: String,
    val rejected_count: Int,
    val rows: Int,
    val skipped: Int,
    val source_id: String? = null,
    val status: String,
    val truncated: Int,
)

data class ImportSeriesSummary(
    val count: Int,
    val custom_metric: String? = null,
    val first_at: String,
    val label: String,
    val last_at: String,
    val max_value: Double,
    val max_value2: Double? = null,
    val metric_type: MetricType,
    val min_value: Double,
    val min_value2: Double? = null,
    val unit: String? = null,
    val value2_count: Int? = null,
)

data class InboundAddressAction(
    val action: String,
    val previous_address_id: String? = null,
    val processor_consent: InboundProcessorConsent? = null,
)

data class InboundAddressOut(
    val address: String? = null,
    val address_id: String? = null,
    val attachments_scanned: Boolean,
    val consent_current: Boolean? = null,
    val consent_required: Boolean? = null,
    val enabled: Boolean,
    val processor_disclosure: String? = null,
    val processor_policy: InboundProcessorPolicyOut? = null,
    val setup_available: Boolean? = null,
)

data class InboundDropCount(
    val last_24h: Int,
    val last_7d: Int,
    val reason: String,
)

data class InboundHealthOut(
    val configured: Boolean,
    val drops: List<InboundDropCount>? = null,
    val receipts: List<InboundReceiptOut>,
    val scanner: InboundScannerOut,
    val statuses: List<InboundStatusCount>,
    val switched_on: Boolean,
)

data class InboundProcessorConsent(
    val accepted: Boolean,
    val fingerprint: String? = null,
    val version: String,
)

data class InboundProcessorPolicyOut(
    val disclosure: String,
    val fingerprint: String,
    val privacy_url: String,
    val processing_region: String,
    val processor: String,
    val retention_days: Int,
    val version: String,
)

data class InboundReceiptOut(
    val configured: Boolean,
    val last_received_at: String? = null,
    val via: InboundVia,
)

data class InboundScannerOut(
    val checked_at: String? = null,
    val state: String,
)

typealias InboundStatus = String // enum: received | processing | policy_paused | ready | held | failed | filed | discarded | expired

data class InboundStatusCount(
    val last_24h: Int,
    val last_7d: Int,
    val status: InboundStatus,
)

typealias InboundVia = String // enum: postmark | imap | cli

data class InboxAcceptRequest(
    val always_trust: Boolean? = null,
)

data class InboxCountsOut(
    val failed: Int,
    val held: Int,
    val paused: Int? = null,
    val processing: Int,
    val ready: Int,
)

data class InboxFileAppointment(
    val action: String,
    val date: String? = null,
    val event_id: String? = null,
    val location: String? = null,
    val proposal_id: String,
    val time: String? = null,
    val title: String? = null,
)

data class InboxFileClaim(
    val claim_id: String? = null,
    val create: InsuranceClaimCreate? = null,
    val file: String? = null,
    val update: InsuranceClaimUpdate? = null,
)

data class InboxFileExpense(
    val create: MedicalExpenseCreate? = null,
    val expense_id: String? = null,
    val file: String? = null,
    val update: MedicalExpenseUpdate? = null,
)

data class InboxFileMedication(
    val create: SupplementCreate? = null,
    val supplement_id: String? = null,
    val update: SupplementUpdate? = null,
)

data class InboxFileNewAppointment(
    val date: String,
    val location: String? = null,
    val time: String? = null,
    val title: String,
)

data class InboxFilePart(
    val document_type: DocumentType? = null,
    val include: Boolean? = null,
    val part_id: String,
    val password: String? = null,
)

data class InboxFileRequest(
    val appointments: List<InboxFileAppointment>? = null,
    val claims: List<InboxFileClaim>? = null,
    val expenses: List<InboxFileExpense>? = null,
    val keep_email: Boolean? = null,
    val medications: List<InboxFileMedication>? = null,
    val member_id: String,
    val new_appointments: List<InboxFileNewAppointment>? = null,
    val parts: List<InboxFilePart>? = null,
    val private: Boolean? = null,
)

data class InboxFileResult(
    val claim_ids: List<String>? = null,
    val collection_id: String? = null,
    val document_ids: List<String>,
    val event_ids: List<String>,
    val expense_ids: List<String>? = null,
    val supplement_ids: List<String>? = null,
)

data class InboxItemDetailOut(
    val attachment_count: Int,
    val body_text: String? = null,
    val can_add: List<String>? = null,
    val expires_at: String,
    val from_address: String? = null,
    val id: String,
    val is_private: Boolean,
    val lab_hint_count: Int,
    val original_from: String? = null,
    val parts: List<InboxPartOut>? = null,
    val proposal_count: Int,
    val proposals: List<InboxProposalOut>? = null,
    val received_at: String,
    val sender_trust: String? = null,
    val sent_at: String? = null,
    val status: String,
    val subject: String? = null,
    val suggested_member_id: String? = null,
    val suggestion_reason: String? = null,
)

data class InboxItemOut(
    val attachment_count: Int,
    val expires_at: String,
    val from_address: String? = null,
    val id: String,
    val is_private: Boolean,
    val lab_hint_count: Int,
    val proposal_count: Int,
    val received_at: String,
    val sender_trust: String? = null,
    val status: String,
    val subject: String? = null,
    val suggested_member_id: String? = null,
)

data class InboxPartOut(
    val content_type: String,
    val drop_reason: String? = null,
    val filename: String,
    val infected: Boolean? = null,
    val kind: String,
    val lab_hint: Int? = null,
    val part_id: String,
    val password_needed: Boolean? = null,
    val size: Int,
    val suggested_type: DocumentType? = null,
)

data class InboxProposalOut(
    val clinician: String? = null,
    val confidence: Double,
    val date: String,
    val end_time: String? = null,
    val kind: String,
    val location: String? = null,
    val match_event_id: String? = null,
    val proposal_id: String,
    val source: String,
    val time: String? = null,
    val title: String? = null,
    val tz: String? = null,
)

typealias InheritancePattern = String // enum: autosomal_dominant | autosomal_recessive | x_linked | mitochondrial | multifactorial | unknown

data class InstanceInfoOut(
    val demo_enabled: Boolean,
)

data class InsulinTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class InsuranceClaimCreate(
    val allowed_amount: Double? = null,
    val billed_amount: Double? = null,
    val claim_number: String? = null,
    val currency: String? = null,
    val description: String? = null,
    val document_id: String? = null,
    val insurer_paid: Double? = null,
    val member_id: String? = null,
    val notes: String? = null,
    val patient_owes: Double? = null,
    val policy_id: String? = null,
    val provider: String? = null,
    val service_date: String? = null,
    val status: String? = null,
)

data class InsuranceClaimOut(
    val allowed_amount: Double? = null,
    val billed_amount: Double? = null,
    val claim_number: String? = null,
    val created_at: String,
    val currency: String? = null,
    val description: String? = null,
    val document_id: String? = null,
    val id: String,
    val insurer_paid: Double? = null,
    val member_id: String? = null,
    val notes: String? = null,
    val patient_owes: Double? = null,
    val policy_id: String? = null,
    val provider: String? = null,
    val service_date: String? = null,
    val status: String,
)

data class InsuranceClaimUpdate(
    val allowed_amount: Double? = null,
    val billed_amount: Double? = null,
    val claim_number: String? = null,
    val currency: String? = null,
    val description: String? = null,
    val document_id: String? = null,
    val insurer_paid: Double? = null,
    val member_id: String? = null,
    val notes: String? = null,
    val patient_owes: Double? = null,
    val policy_id: String? = null,
    val provider: String? = null,
    val service_date: String? = null,
    val status: String? = null,
)

data class InsurancePolicyCreate(
    val coverage_notes: String? = null,
    val coverage_type: String? = null,
    val currency: String? = null,
    val deductible: Double? = null,
    val group_number: String? = null,
    val insurer: String,
    val member_id: String? = null,
    val member_number: String? = null,
    val out_of_pocket_max: Double? = null,
    val plan_name: String? = null,
    val policy_number: String? = null,
    val premium: Double? = null,
    val renewal_date: String? = null,
)

data class InsurancePolicyOut(
    val coverage_notes: String? = null,
    val coverage_type: String? = null,
    val created_at: String,
    val currency: String? = null,
    val deductible: Double? = null,
    val group_number: String? = null,
    val id: String,
    val insurer: String,
    val member_id: String? = null,
    val member_number: String? = null,
    val out_of_pocket_max: Double? = null,
    val plan_name: String? = null,
    val policy_number: String? = null,
    val premium: Double? = null,
    val renewal_date: String? = null,
)

data class InsurancePolicyUpdate(
    val coverage_notes: String? = null,
    val coverage_type: String? = null,
    val currency: String? = null,
    val deductible: Double? = null,
    val group_number: String? = null,
    val insurer: String? = null,
    val member_id: String? = null,
    val member_number: String? = null,
    val out_of_pocket_max: Double? = null,
    val plan_name: String? = null,
    val policy_number: String? = null,
    val premium: Double? = null,
    val renewal_date: String? = null,
)

data class IntakeAdmissionDetail(
    val code: String,
    val message: String,
)

data class IntakeAdmissionErrorOut(
    val detail: IntakeAdmissionDetail,
)

data class IntakeAllergyAnswer(
    val code: String? = null,
    val code_system: TaxonomySystem? = null,
    val reaction: String? = null,
    val severity: String? = null,
    val substance: String,
    val type: String? = null,
)

data class IntakeAnswers(
    val allergies: List<IntakeAllergyAnswer>? = null,
    val conditions: List<IntakeConditionAnswer>? = null,
    val demographics: IntakeDemographics? = null,
    val family_history: List<IntakeFamilyHistoryAnswer>? = null,
    val immunizations: List<IntakeImmunizationAnswer>? = null,
    val lifestyle: IntakeLifestyle? = null,
    val medications: List<IntakeMedicationAnswer>? = null,
    val procedures: List<IntakeProcedureAnswer>? = null,
    val screeners: List<IntakeScreenerAnswer>? = null,
)

data class IntakeApplyValidationResponse(
    val detail: Any? = null,
)

data class IntakeCatalogOut(
    val groups: List<IntakeGroup>,
    val version: Int,
)

data class IntakeConcept(
    val icd10: String? = null,
    val label: String,
    val snomed: String? = null,
)

data class IntakeConditionAnswer(
    val code: String? = null,
    val code_system: TaxonomySystem? = null,
    val display: String? = null,
    val label: String,
)

data class IntakeConditionSystem(
    val items: List<IntakeConcept>? = null,
    val key: String,
    val label: String,
)

data class IntakeDemographics(
    val birth_date: String? = null,
    val birth_year: Int? = null,
    val blood_type: String? = null,
    val sex: String? = null,
)

data class IntakeFamilyHistoryAnswer(
    val code: String? = null,
    val code_system: TaxonomySystem? = null,
    val condition: String,
    val hereditary: Boolean? = null,
    val inheritance_pattern: String? = null,
    val relative: String? = null,
)

data class IntakeField(
    val concept_category: String? = null,
    val group: String,
    val id: String,
    val kind: String,
    val label: String,
    val optional: Boolean? = null,
    val options: List<IntakeOption>? = null,
)

data class IntakeGroup(
    val by_system: List<IntakeConditionSystem>? = null,
    val description: String? = null,
    val entry_fields: List<IntakeField>? = null,
    val key: String,
    val kind: String,
    val label: String,
    val questions: List<IntakeField>? = null,
    val screeners: List<String>? = null,
)

data class IntakeImmunizationAnswer(
    val date: String? = null,
    val vaccine: String,
)

data class IntakeLifestyle(
    val alcohol: String? = null,
    val exercise: String? = null,
    val smoking: String? = null,
)

data class IntakeLinkCreate(
    val expires_in_days: Int? = null,
    val max_uses: Int? = null,
    val password_protect: Boolean? = null,
    val recipient_email: String? = null,
)

data class IntakeLinkOut(
    val created_at: String,
    val emailed: Boolean? = null,
    val expires_at: String,
    val id: String,
    val last_used_at: String? = null,
    val max_uses: Int,
    val member_id: String,
    val password: String? = null,
    val password_protected: Boolean? = null,
    val revoked_at: String? = null,
    val token: String? = null,
    val url: String? = null,
    val use_count: Int? = null,
)

data class IntakeMedicationAnswer(
    val dose: Double? = null,
    val dose_unit: String? = null,
    val frequency: String? = null,
    val name: String,
    val route: String? = null,
)

data class IntakeOption(
    val label: String,
    val value: String,
)

data class IntakeProcedureAnswer(
    val facility: String? = null,
    val name: String,
    val year: Int? = null,
)

data class IntakePublicSubmitResult(
    val ok: Boolean? = null,
)

data class IntakeRegimenConflictResponse(
    val detail: Any? = null,
)

data class IntakeRegimenValidationResponse(
    val detail: Any? = null,
)

data class IntakeScreenerAnswer(
    val answers: Map<String, Any?>? = null,
    val key: String,
)

data class IntakeShareMeta(
    val expires_at: String,
    val family_name: String,
    val person_name: String,
    val requires_password: Boolean? = null,
)

data class IntakeSubmissionCreate(
    val answers: IntakeAnswers,
)

data class IntakeSubmissionOut(
    val answers: Map<String, Any?>? = null,
    val applied_at: String? = null,
    val created_at: String,
    val id: String,
    val member_id: String,
    val source: String,
    val status: String,
    val summary: Map<String, Any?>? = null,
)

data class IntakeSubmissionSummaryOut(
    val applied_at: String? = null,
    val created_at: String,
    val id: String,
    val member_id: String,
    val source: String,
    val status: String,
)

data class IntegrationAdminOut(
    val available: Boolean,
    val beta: Boolean,
    val category: String,
    val configured: Boolean,
    val default_enabled: Boolean,
    val description: String,
    val flag_key: String,
    val key: String,
    val label: String,
    val platforms: List<String>,
    val provider: String? = null,
    val rules: FeatureFlagRules,
    val switched_off: Boolean,
    val updated_at: String? = null,
    val updated_by: String? = null,
)

data class IntegrationAdminUpdate(
    val default_enabled: Boolean? = null,
    val rules: FeatureFlagRulesIn? = null,
)

data class IntegrationOut(
    val beta: Boolean,
    val id: String,
    val last_error: String? = null,
    val last_synced_at: String? = null,
    val member_id: String,
    val member_name: String? = null,
    val provider: String,
    val reading_count: Int? = null,
    val region: String? = null,
    val status: String,
    val unavailable: List<String>? = null,
)

data class IntimacyLogCreate(
    val logged_on: String,
    val member_id: String,
    val sexual_activity: String? = null,
)

data class InvalidEmergencyContactDetail(
    val code: String,
    val message: String,
)

data class InvitationAcceptedOut(
    val access_token: String,
    val kind: String? = null,
    val refresh_token: String,
    val token_type: String? = null,
)

data class InvitationCreate(
    val email: String,
    val member_id: String? = null,
    val name: String? = null,
    val role: Role? = null,
)

data class InvitationGraduatedOut(
    val access_token: String,
    val kind: String? = null,
    val recovery_code: String,
    val recovery_message: String? = null,
    val refresh_token: String,
    val token_type: String? = null,
)

data class InvitationLookup(
    val email: String? = null,
    val family_id: String? = null,
    val family_name: String? = null,
    val invited_name: String? = null,
    val keep_connected: Boolean? = null,
    val kind: String? = null,
    val role: Role? = null,
    val valid: Boolean,
)

data class InvitationOut(
    val created_at: String,
    val email: String,
    val email_delivery: String? = null,
    val expires_at: String,
    val family_id: String,
    val id: String,
    val kind: String? = null,
    val member_id: String? = null,
    val role: Role,
    val status: InvitationStatus,
    val token: String? = null,
)

data class InvitationProofSentOut(
    val challenge_id: String,
    val status: String? = null,
)

typealias InvitationStatus = String // enum: pending | accepted | revoked

data class InvitationVerifyRequest(
    val challenge_id: String? = null,
    val code: String? = null,
    val password: String,
)

data class JobMetrics(
    val by_name: Map<String, Any?>? = null,
    val durations_ms: Map<String, Any?>? = null,
    val failed: Double? = null,
    val failed_by_name: Map<String, Any?>? = null,
    val total: Double? = null,
)

data class JournalEntryOut(
    val author_user_id: String? = null,
    val encrypted_text: String? = null,
    val entry_date: String,
    val id: String,
    val member_id: String,
    val mood: Int? = null,
    val record_ids: List<String>? = null,
    val tags: List<String>? = null,
    val text: String,
    val updated_at: String? = null,
)

data class JournalEntryUpsert(
    val encrypted_text: String? = null,
    val entry_date: String,
    val expected_updated_at: String? = null,
    val member_id: String,
    val mood: Int? = null,
    val record_ids: List<String>? = null,
    val tags: List<String>? = null,
    val text: String? = null,
)

typealias JournalVisibility = String // enum: private | family

data class JournalVisibilityOut(
    val journal_visibility: JournalVisibility,
    val member_id: String,
)

data class JournalVisibilityUpdate(
    val journal_visibility: JournalVisibility,
)

data class KeyChangeMemberCopy(
    val sealed_to: String,
    val signature: String,
    val user_id: String,
    val wrapped_vk: String,
)

data class LabPanelCreate(
    val collected_on: String,
    val document_id: String? = null,
    val exclude_from_processing: Boolean? = null,
    val fasting: Boolean? = null,
    val lab_name: String? = null,
    val member_id: String,
    val notes: String? = null,
    val panel_name: String,
    val panel_type: String,
    val results: List<LabResultIn>? = null,
    val source: ObservationSource? = null,
)

data class LabPanelOut(
    val collected_on: String,
    val created_at: String,
    val document_id: String? = null,
    val exclude_from_processing: Boolean? = null,
    val fasting: Boolean,
    val id: String,
    val lab_name: String? = null,
    val member_id: String,
    val notes: String? = null,
    val panel_name: String,
    val panel_type: String,
    val results: List<LabResultOut>,
    val source: ObservationSource,
)

data class LabPanelUpdate(
    val collected_on: String? = null,
    val document_id: String? = null,
    val exclude_from_processing: Boolean? = null,
    val fasting: Boolean? = null,
    val lab_name: String? = null,
    val notes: String? = null,
    val panel_name: String? = null,
    val panel_type: String? = null,
    val results: List<LabResultIn>? = null,
    val source: ObservationSource? = null,
)

data class LabResultIn(
    val analyte: String,
    val flag: ResultFlag? = null,
    val notes: String? = null,
    val ref_high: Double? = null,
    val ref_low: Double? = null,
    val ref_source: String? = null,
    val ref_text: String? = null,
    val unit: String? = null,
    val value: Double? = null,
    val value_text: String? = null,
)

data class LabResultOut(
    val analyte: String,
    val flag: ResultFlag,
    val id: String,
    val notes: String? = null,
    val ref_high: Double? = null,
    val ref_low: Double? = null,
    val ref_source: String? = null,
    val ref_text: String? = null,
    val report_flag: ResultFlag? = null,
    val unit: String? = null,
    val value: Double? = null,
    val value_text: String? = null,
)

data class LabTrendPoint(
    val collected_on: String,
    val flag: ResultFlag,
    val id: String,
    val panel_id: String,
    val ref_high: Double? = null,
    val ref_low: Double? = null,
    val ref_source: String? = null,
    val unit: String? = null,
    val value: Double? = null,
)

data class LabTrendTileConfig(
    val analyte: String,
    val height: String? = null,
    val id: String,
    val kind: String,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class LatestReadingOut(
    val id: String,
    val measured_at: String,
    val value: Double,
    val value2: Double? = null,
)

data class LeaveFamilyOut(
    val copy_family_id: String? = null,
    val new_family_id: String? = null,
    val recovery_code: String? = null,
    val request_id: String? = null,
)

data class LeaveFamilyRequest(
    val attempt_grant: String? = null,
    val new_owner_user_id: String? = null,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val password: String,
    val preauth_nonce: String? = null,
    val stays: String,
    val take_copy: Boolean? = null,
    val totp_code: String? = null,
)

data class LegacyLinkRetiredDetail(
    val code: String,
    val message: String,
)

data class LegacyLinkRetiredResponse(
    val detail: LegacyLinkRetiredDetail,
)

data class LegacySessionErrorOut(
    val detail: String,
)

data class LegacySessionValidationOut(
    val detail: List<SessionValidationItem>,
)

data class LibreViewConnect(
    val email: String,
    val member_id: String,
    val password: String,
    val region: String? = null,
)

data class LinkCandidateOut(
    val birth_year: Int? = null,
    val display_name: String,
    val id: String,
    val is_deceased: Boolean,
    val is_self: Boolean,
    val sex: BiologicalSex? = null,
)

typealias LinkStatus = String // enum: pending | confirmed | removed

data class LiveObservability(
    val api_pool: PoolStat,
    val assistant: AssistantMetrics,
    val db: Map<String, Any?>,
    val http: HttpMetrics,
    val jobs: JobMetrics,
    val redis: RedisHealth,
    val role: String,
    val uptime_s: Double,
    val worker_age_s: Double? = null,
    val worker_pool: PoolStat? = null,
)

data class LoginBegin(
    val email: String? = null,
)

data class LoginComplete(
    val credential: Map<String, Any?>,
    val handle: String,
)

data class LoginOptions(
    val handle: String,
    val options: Map<String, Any?>,
)

data class LoginRequest(
    val attempt_grant: String? = null,
    val email: String,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val password: String,
    val preauth_nonce: String? = null,
)

data class LoginResult(
    val access_token: String? = null,
    val challenge: String? = null,
    val refresh_token: String? = null,
    val token_type: String? = null,
    val totp_required: Boolean? = null,
)

data class McpAuthorizeDecision(
    val approve: Boolean,
    val family_id: String,
    val scope: String? = null,
)

data class McpAuthorizeFamilyOut(
    val can_write: Boolean,
    val existing_connections: Int,
    val id: String,
    val name: String,
)

data class McpAuthorizeRedirectOut(
    val redirect_to: String,
)

data class McpAuthorizeRequestOut(
    val client_host: String? = null,
    val client_kind: String,
    val client_name: String,
    val families: List<McpAuthorizeFamilyOut>,
    val redirect_host: String,
    val scope_requested: String,
)

data class McpGrantOut(
    val client_name: String? = null,
    val created_at: String,
    val expires_at: String? = null,
    val family_id: String,
    val family_name: String,
    val id: String,
    val kind: String,
    val last_used_at: String? = null,
    val name: String,
    val redirect_host: String? = null,
    val scope: String,
)

data class McpOverviewOut(
    val available: Boolean,
    val endpoint_url: String,
    val grants: List<McpGrantOut>,
)

data class McpTokenCreate(
    val expires_in: String? = null,
    val family_id: String,
    val name: String,
    val scope: String? = null,
)

data class McpTokenCreatedOut(
    val grant: McpGrantOut,
    val token: String,
)

data class MeResponse(
    val country: String? = null,
    val date_style: String? = null,
    val disclaimer_acknowledged_at: String? = null,
    val display_name: String,
    val email: String,
    val email_configured: Boolean? = null,
    val email_status: String,
    val favorite_hubs: List<String>? = null,
    val goals: List<String>? = null,
    val hidden_features: List<String>? = null,
    val id: String,
    val is_demo: Boolean? = null,
    val is_superuser: Boolean? = null,
    val location_cell: String? = null,
    val mfa_enrolled: Boolean? = null,
    val onboarding: Map<String, Any?>? = null,
    val pending_email: String? = null,
    val reset_hold_kind: String? = null,
    val reset_hold_release_at: String? = null,
    val temperature_unit: String? = null,
    val time_style: String? = null,
    val timezone: String? = null,
    val unit_system: String? = null,
    val units: List<UnitOut>,
)

data class MealPhotoOut(
    val content_type: String? = null,
    val id: String,
    val logged_on: String,
    val meal: String,
    val member_id: String,
    val size_bytes: Int? = null,
)

data class MealPresetCreate(
    val items: String? = null,
    val meal: String? = null,
    val member_id: String? = null,
    val name: String,
    val nutrients: Nutrients,
)

data class MealPresetLog(
    val logged_on: String,
    val meal: String? = null,
    val member_id: String,
)

data class MealPresetOut(
    val id: String,
    val items: String? = null,
    val meal: String,
    val member_id: String? = null,
    val name: String,
    val nutrients: Nutrients,
)

data class MeasurementAnnotationCreate(
    val at: String,
    val custom_metric: String? = null,
    val member_id: String,
    val metric_type: MetricType,
    val note: String,
)

data class MeasurementAnnotationOut(
    val at: String,
    val custom_metric: String? = null,
    val id: String,
    val member_id: String,
    val metric_type: MetricType,
    val note: String,
)

data class MeasurementBatch(
    val measurements: List<Map<String, Any?>>,
    val source: ObservationSource? = null,
    val source_id: String? = null,
)

data class MeasurementBatchOut(
    val measurements: List<MeasurementOut>,
    val rejected: List<MeasurementBatchRejectionOut>? = null,
    val skipped_cloud: Int? = null,
    val skipped_invalid: Int? = null,
)

data class MeasurementBatchRejectionOut(
    val detail: Any? = null,
    val index: Int,
)

data class MeasurementBoundsOut(
    val hard_max: Double,
    val hard_min: Double,
    val soft_max: Double,
    val soft_min: Double,
    val value2_hard_max: Double? = null,
    val value2_hard_min: Double? = null,
)

data class MeasurementCreate(
    val custom_metric: String? = null,
    val measured_at: String? = null,
    val member_id: String,
    val metric_type: MetricType,
    val notes: String? = null,
    val overwrite: Boolean? = null,
    val source: ObservationSource? = null,
    val source_app: String? = null,
    val unit: String? = null,
    val value: Double,
    val value2: Double? = null,
)

data class MeasurementCreateReplayOut(
    val id: String,
    val idempotent_replay: Boolean,
)

data class MeasurementDailyOut(
    val canonical_version: Int? = null,
    val count: Int,
    val custom_metric: String? = null,
    val day: String,
    val excluded_unconvertible: Int? = null,
    val first: Double? = null,
    val grain: String? = null,
    val hour: Int? = null,
    val input_units: Map<String, Any?>? = null,
    val last: Double? = null,
    val max: Double? = null,
    val max_at: String? = null,
    val mean: Double? = null,
    val member_id: String,
    val metric_type: MetricType,
    val min: Double? = null,
    val min_at: String? = null,
    val mixed_units: Boolean? = null,
    val n_total: Int? = null,
    val original_units: Map<String, Any?>? = null,
    val sd: Double? = null,
    val sd_sample: Double? = null,
    val sources: List<String>? = null,
    val total: Double? = null,
    val unavailable_reason: String? = null,
    val unit: String? = null,
    val value2_count: Int? = null,
    val value2_first: Double? = null,
    val value2_last: Double? = null,
    val value2_max: Double? = null,
    val value2_mean: Double? = null,
    val value2_min: Double? = null,
    val value2_sd: Double? = null,
)

data class MeasurementDailyResponse(
    val coverage: RollupCoverage,
    val days: List<MeasurementDailyOut>? = null,
)

data class MeasurementImportResult(
    val created: Int,
    val duplicates: Int? = null,
    val errors: List<String>? = null,
    val issues: List<ImportIssue>? = null,
    val normalised_units: Map<String, Any?>? = null,
    val rejected: List<ImportRejection>? = null,
    val skipped: Int,
)

data class MeasurementOut(
    val canonical_status: String? = null,
    val canonical_unit: String? = null,
    val canonical_value: Double? = null,
    val canonical_value2: Double? = null,
    val canonical_version: Int? = null,
    val custom_metric: String? = null,
    val id: String,
    val measured_at: String,
    val member_id: String,
    val metric_type: MetricType,
    val notes: String? = null,
    val original_unit: String? = null,
    val source: ObservationSource,
    val source_app: String? = null,
    val source_id: String? = null,
    val source_label: String? = null,
    val unit: String? = null,
    val value: Double,
    val value2: Double? = null,
)

data class MeasurementReferenceOut(
    val metrics: Map<String, Any?>,
    val registry_version: Int,
    val urgent_resources: UrgentMedicalResourcesOut,
)

data class MeasurementRefusalOut(
    val allowed_units: List<String>,
    val code: String,
    val entered_unit: String? = null,
    val field: String,
    val max: Double? = null,
    val metric_type: MetricType,
    val min: Double? = null,
)

data class MeasurementRefusalResponse(
    val detail: MeasurementRefusalOut,
)

data class MeasurementSchemaRejectionOut(
    val code: String? = null,
    val loc: List<Any>,
    val message: String,
)

data class MeasurementSchemaValidationResponse(
    val detail: Any? = null,
)

data class MeasurementServerDerivedFieldOut(
    val code: String? = null,
    val reason: String? = null,
)

data class MeasurementSummaryQueryRefusalResponse(
    val detail: String,
)

data class MeasurementSummaryRefusalDetail(
    val code: String,
    val message: String,
)

data class MeasurementSummaryRefusalResponse(
    val detail: MeasurementSummaryRefusalDetail,
)

data class MeasurementUpdate(
    val measured_at: String? = null,
    val notes: String? = null,
    val unit: String? = null,
    val value: Double? = null,
    val value2: Double? = null,
)

data class MeasurementUrgencyOut(
    val basis: String? = null,
    val guidance_key: String? = null,
    val guidance_version: Int? = null,
    val observation_id: String,
    val observed_at: String,
    val trigger: String,
    val value: Double? = null,
    val value2: Double? = null,
)

data class MeasurementValidationErrorOut(
    val ctx: Map<String, Any?>? = null,
    val loc: List<Any>,
    val msg: String,
    val type: String,
)

data class MeasurementVerdictOut(
    val basis: String,
    val code: String,
    val method: String,
    val observation_id: String? = null,
    val observed_at: String? = null,
    val severity: String,
    val value: Double? = null,
    val value2: Double? = null,
    val window_end_exclusive: String? = null,
    val window_start: String? = null,
)

data class MeasurementWindowErrorOut(
    val code: String? = null,
    val message: String? = null,
)

data class MeasurementWindowErrorResponse(
    val detail: MeasurementWindowErrorOut,
)

data class MeasurementWindowOut(
    val assumed_utc: Boolean,
    val end_exclusive: String? = null,
    val start: String? = null,
    val tz: String,
)

data class MedicalExpenseCreate(
    val amount: Double,
    val category: String? = null,
    val claim_id: String? = null,
    val currency: String? = null,
    val description: String? = null,
    val document_id: String? = null,
    val expense_date: String,
    val member_id: String? = null,
    val notes: String? = null,
    val paid_to: String? = null,
    val policy_id: String? = null,
    val reimbursable: Boolean? = null,
    val reimbursed_amount: Double? = null,
)

data class MedicalExpenseOut(
    val amount: Double,
    val category: String,
    val claim_id: String? = null,
    val created_at: String,
    val currency: String? = null,
    val description: String? = null,
    val document_id: String? = null,
    val expense_date: String,
    val id: String,
    val member_id: String? = null,
    val notes: String? = null,
    val paid_to: String? = null,
    val policy_id: String? = null,
    val reimbursable: Boolean,
    val reimbursed_amount: Double? = null,
)

data class MedicalExpenseUpdate(
    val amount: Double? = null,
    val category: String? = null,
    val claim_id: String? = null,
    val currency: String? = null,
    val description: String? = null,
    val document_id: String? = null,
    val expense_date: String? = null,
    val member_id: String? = null,
    val notes: String? = null,
    val paid_to: String? = null,
    val policy_id: String? = null,
    val reimbursable: Boolean? = null,
    val reimbursed_amount: Double? = null,
)

data class MedicationsTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val supplement_ids: List<String>? = null,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class MemberDataQuality(
    val domains: Map<String, Any?>,
    val is_deceased: Boolean? = null,
    val member_id: String,
    val missing_demographics: List<String>,
    val problems: List<String>,
)

data class MemberDeleteRequest(
    val attempt_grant: String? = null,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val password: String? = null,
    val preauth_nonce: String? = null,
    val totp_code: String? = null,
)

data class MemberKeyWrapIn(
    val key_epoch: Int,
    val signature: String,
    val user_id: String,
    val wrapped_vk: String,
)

data class MemberKeyWrapOut(
    val family_id: String,
    val key_epoch: Int,
    val signer_user_id: String,
    val user_id: String,
)

data class MemberLinkConfirm(
    val member_id: String,
)

data class MemberLinkOut(
    val a_family_id: String,
    val a_member_id: String,
    val a_member_name: String? = null,
    val b_family_id: String,
    val b_member_id: String? = null,
    val b_member_name: String? = null,
    val connection_id: String,
    val id: String,
    val status: LinkStatus,
    val suggested_member_id: String? = null,
    val suggested_member_name: String? = null,
)

data class MemberLinkPropose(
    val member_id: String,
    val suggested_member_id: String? = null,
)

data class MemberPublicKeyOut(
    val has_family_key: Boolean? = null,
    val pub_user_kem: String? = null,
    val pub_user_sign: String? = null,
    val user_id: String,
)

data class MembershipOut(
    val display_name: String,
    val email: String,
    val email_status: String,
    val is_self: Boolean? = null,
    val member_id: String? = null,
    val pending_role: Role? = null,
    val role: Role,
    val user_id: String,
)

data class MembershipUpdate(
    val role: Role,
)

data class MessageOut(
    val citations: List<Citation>? = null,
    val content: String,
    val id: String,
    val role: String,
    val sent_at: String,
)

data class MetricBoundsOut(
    val hard_max: Double,
    val hard_min: Double,
    val metric_type: MetricType,
    val soft_max: Double,
    val soft_min: Double,
    val unit: String? = null,
    val value2_hard_max: Double? = null,
    val value2_hard_min: Double? = null,
)

data class MetricRangeFavorite(
    val custom_metric: String? = null,
    val favorite: Boolean,
    val member_id: String,
    val metric_type: MetricType,
)

data class MetricRangeOut(
    val custom_metric: String? = null,
    val favorite: Boolean? = null,
    val high: Double? = null,
    val id: String,
    val low: Double? = null,
    val member_id: String,
    val metric_type: MetricType,
    val target: Double? = null,
    val unit: String? = null,
    val value2_high: Double? = null,
    val value2_low: Double? = null,
)

data class MetricRangeUpsert(
    val custom_metric: String? = null,
    val high: Double? = null,
    val low: Double? = null,
    val member_id: String,
    val metric_type: MetricType,
    val target: Double? = null,
    val unit: String? = null,
    val value2_high: Double? = null,
    val value2_low: Double? = null,
)

typealias MetricType = String // enum: weight | height | bmi | blood_pressure | heart_rate | blood_glucose | temperature | oxygen_saturation | respiratory_rate | waist | hip | head_circumference | peak_flow | inr | steps | hrv | hrv_sdnn | resting_heart_rate | vo2max | calories_burned | active_calories | cigarettes | alcohol_units | screen_time | other

data class MetricUnitDefinitionOut(
    val aliases: Map<String, Any?>,
    val allowed_units: List<String>,
    val bounds: MeasurementBoundsOut? = null,
    val canonical_unit: String,
    val dimension: String,
    val scale_offset: Map<String, Any?>,
)

data class MoodPoint(
    val entry_date: String,
    val mood: Int? = null,
    val tags: List<String>? = null,
)

data class MoodTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class MoveOutRequest(
    val attempt_grant: String? = null,
    val create_connection: Boolean? = null,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val password: String? = null,
    val preauth_nonce: String? = null,
    val retention: String? = null,
    val totp_code: String? = null,
)

data class MoveOutResult(
    val connection_id: String? = null,
    val imported_counts: Map<String, Any?>? = null,
    val new_family_id: String,
    val purged_counts: Map<String, Any?>? = null,
    val recovery_phrase: String,
)

data class NativeInvitationAcceptedOut(
    val access_token: String,
    val idle_expires_at: String,
    val kind: String? = null,
    val refresh_generation: Long,
    val refresh_token: String,
    val session_expires_at: String,
    val session_id: String,
    val token_type: String? = null,
    val transport: String? = null,
)

data class NativeInvitationGraduatedOut(
    val access_token: String,
    val idle_expires_at: String,
    val kind: String? = null,
    val recovery_code: String,
    val recovery_message: String,
    val refresh_generation: Long,
    val refresh_token: String,
    val session_expires_at: String,
    val session_id: String,
    val token_type: String? = null,
    val transport: String? = null,
)

data class NativeLogoutRequest(
    val refresh_token: String? = null,
)

data class NativeRefreshRequest(
    val change_id: String? = null,
    val refresh_token: String,
    val request_id: String,
)

data class NativeRegisterResponse(
    val access_token: String,
    val idle_expires_at: String,
    val recovery_code: String,
    val recovery_message: String,
    val refresh_generation: Long,
    val refresh_token: String,
    val session_expires_at: String,
    val session_id: String,
    val token_type: String? = null,
    val transport: String? = null,
)

data class NativeSessionOut(
    val access_token: String,
    val idle_expires_at: String,
    val refresh_generation: Long,
    val refresh_token: String,
    val session_expires_at: String,
    val session_id: String,
    val token_type: String? = null,
    val transport: String? = null,
)

data class NativeSignupLinkOut(
    val access_token: String,
    val email: String,
    val idle_expires_at: String,
    val purpose: String? = null,
    val recovery_code: String,
    val recovery_message: String,
    val refresh_generation: Long,
    val refresh_token: String,
    val session_expires_at: String,
    val session_id: String,
    val token_type: String? = null,
    val transport: String? = null,
)

data class NewMemberRelationship(
    val biological: Boolean? = null,
    val half: Boolean? = null,
    val link_shared_parents: Boolean? = null,
    val new_is_parent: Boolean? = null,
    val other_member_id: String,
    val relation_type: RelationType,
)

data class NewbornLogCreate(
    val diaper: String? = null,
    val ended_at: String? = null,
    val kind: String,
    val member_id: String,
    val notes: String? = null,
    val side: String? = null,
    val started_at: String,
    val volume_ml: Double? = null,
)

data class NewbornLogOut(
    val diaper: String? = null,
    val ended_at: String? = null,
    val id: String,
    val kind: String,
    val member_id: String,
    val notes: String? = null,
    val side: String? = null,
    val started_at: String,
    val volume_ml: Double? = null,
)

data class NewbornLogUpdate(
    val diaper: String? = null,
    val ended_at: String? = null,
    val notes: String? = null,
    val side: String? = null,
    val started_at: String? = null,
    val volume_ml: Double? = null,
)

data class NextDueOut(
    val next_due_at: String? = null,
)

data class NoteTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val text: String? = null,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class NotificationOut(
    val connection_id: String? = null,
    val custom_metric: String? = null,
    val document_id: String? = null,
    val due_on: String,
    val event_id: String? = null,
    val event_type: EventType? = null,
    val id: String,
    val inbound_message_id: String? = null,
    val kind: String? = null,
    val link_id: String? = null,
    val member_id: String,
    val member_name: String,
    val metric_type: MetricType? = null,
    val questionnaire_key: String? = null,
    val read: Boolean,
    val record_id: String? = null,
    val regimen_kind: String? = null,
    val scheduled_for: String? = null,
    val scheduled_time: String? = null,
    val shared: Boolean? = null,
    val supplement_id: String? = null,
    val ticket_id: String? = null,
    val title: String? = null,
)

data class NutrientSourceOut(
    val name: String,
    val per_100g: Double,
)

data class NutrientUpperReferenceOut(
    val amount: Double? = null,
    val availability: String,
    val form: String? = null,
    val key: String,
    val max_age: Int? = null,
    val min_age: Int,
    val population: String,
    val scope: String,
    val source: String,
    val source_url: String,
    val unit: String,
    val version: String,
)

data class Nutrients(
    val calcium_mg: Double? = null,
    val calories: Double? = null,
    val carbs_g: Double? = null,
    val cholesterol_mg: Double? = null,
    val fat_g: Double? = null,
    val fiber_g: Double? = null,
    val folate_ug: Double? = null,
    val iron_mg: Double? = null,
    val magnesium_mg: Double? = null,
    val potassium_mg: Double? = null,
    val protein_g: Double? = null,
    val saturated_fat_g: Double? = null,
    val sodium_mg: Double? = null,
    val sugar_g: Double? = null,
    val vitamin_a_ug: Double? = null,
    val vitamin_b12_ug: Double? = null,
    val vitamin_c_mg: Double? = null,
    val vitamin_d_iu: Double? = null,
    val zinc_mg: Double? = null,
)

data class NutritionGoalOut(
    val calorie_target: Int,
    val carbs_g: Int,
    val dri_preset: String? = null,
    val fat_g: Int,
    val meals: List<String>? = null,
    val member_id: String,
    val nutrient_targets: Map<String, Any?>? = null,
    val protein_g: Int,
    val water_target_ml: Int? = null,
)

data class NutritionGoalUpdate(
    val calorie_target: Int,
    val carbs_g: Int,
    val dri_preset: String? = null,
    val fat_g: Int,
    val meals: List<String>? = null,
    val nutrient_targets: Map<String, Any?>? = null,
    val protein_g: Int,
    val water_target_ml: Int? = null,
)

typealias NutritionUnits = String // enum: metric | imperial

data class OAuthAuthorizeOut(
    val authorize_url: String,
    val provider: String,
)

data class OAuthComplete(
    val code: String,
    val member_id: String,
    val state: String,
)

typealias ObservationSource = String // enum: manual | home_test | device | lab_import | health_app | voice | assistant

data class OmittedSeries(
    val label: String,
    val reason: String,
)

data class OpaqueChangePasswordFinishIn(
    val ceremony_id: String,
    val change_id: String? = null,
    val cred_version: Int,
    val ke3: String,
    val opaque_record: String,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val totp_code: String? = null,
    val wrapped_user_keys: String,
    val wrapped_vk_journal: String? = null,
)

data class OpaqueChangePasswordStartIn(
    val blinded_element: String,
    val ke1: String,
)

data class OpaqueChangePasswordStartOut(
    val ceremony_id: String,
    val cred_version: Int,
    val evaluated_element: String,
    val ke2: String,
    val server_public_key: String,
)

data class OpaqueInviteFinishIn(
    val ceremony_secret: String,
    val challenge_id: String? = null,
    val code: String? = null,
    val has_secret_key: Boolean? = null,
    val opaque_record: String,
    val pub_user_kem: String,
    val pub_user_sign: String,
    val wrapped_user_keys: String,
    val wrapped_vk_journal: String? = null,
)

data class OpaqueInviteStartIn(
    val acceptance: AccountAcceptanceRequest,
    val blinded_element: String,
    val ceremony_secret: String,
    val country: String,
    val display_name: String? = null,
    val kind: String,
)

data class OpaqueInviteStartOut(
    val challenge_id: String,
    val evaluated_element: String,
    val server_public_key: String,
    val status: String? = null,
    val user_id: String,
)

data class OpaqueLoginFinishIn(
    val ceremony_id: String,
    val ke3: String,
)

data class OpaqueLoginStartIn(
    val email: String,
    val ke1: String,
)

data class OpaqueLoginStartOut(
    val ceremony_id: String,
    val ke2: String,
)

data class OpaqueProofFinishIn(
    val ceremony_id: String,
    val ke3: String,
)

data class OpaqueProofStartIn(
    val blinded_element: String? = null,
    val ke1: String,
)

data class OpaqueProofStartOut(
    val ceremony_id: String,
    val cred_version: Int? = null,
    val evaluated_element: String? = null,
    val ke2: String,
    val server_public_key: String? = null,
)

data class OpaqueRebindRequest(
    val cred_version: Int,
    val opaque_record: String,
    val wrapped_user_keys: String,
    val wrapped_vk_journal: String? = null,
)

data class OpaqueRegisterFinishIn(
    val ceremony_id: String,
    val email_code: String? = null,
    val has_secret_key: Boolean? = null,
    val kc_priv: String,
    val kc_std: String,
    val opaque_record: String,
    val pub_user_kem: String,
    val pub_user_sign: String,
    val pub_vault: String,
    val pub_vault_owner_sig: String? = null,
    val pub_vault_private: String,
    val pub_vault_private_owner_sig: String? = null,
    val recovery_hsm_wrapped: String? = null,
    val recovery_wrapped: String,
    val setup_token: String? = null,
    val strict_tno: Boolean? = null,
    val wrapped_user_keys: String,
    val wrapped_vk: String,
    val wrapped_vk_journal: String? = null,
    val wrapped_vk_sig: String? = null,
)

data class OpaqueRegisterStartIn(
    val acceptance: AccountAcceptanceRequest,
    val blinded_element: String,
    val country: String,
    val display_name: String,
    val email: String,
    val family_name: String,
    val setup_token: String? = null,
)

data class OpaqueRegisterStartOut(
    val ceremony_id: String,
    val evaluated_element: String,
    val family_id: String,
    val pub_recovery: String? = null,
    val recovery_escrow_enabled: Boolean? = null,
    val server_public_key: String,
    val user_id: String,
    val verification_required: Boolean? = null,
)

data class OpaqueResetFinishIn(
    val ceremony_id: String,
    val cred_version: Int,
    val email: String,
    val family_keys: List<ResetFamilyKeyIn>? = null,
    val has_secret_key: Boolean? = null,
    val opaque_record: String,
    val pub_user_kem: String,
    val pub_user_sign: String,
    val recovery_grant: String? = null,
    val reset_token: String? = null,
    val wrapped_user_keys: String,
    val wrapped_vk_journal: String? = null,
)

data class OpaqueResetOut(
    val held: Boolean,
    val release_at: String? = null,
)

data class OpaqueResetStartIn(
    val blinded_element: String,
    val email: String,
    val recovery_grant: String? = null,
    val recovery_phrase: String? = null,
    val reset_token: String? = null,
)

data class OpaqueResetStartOut(
    val ceremony_id: String,
    val cred_version: Int,
    val evaluated_element: String,
    val families: List<ResetFamilyOut>,
    val server_public_key: String,
    val user_id: String,
)

data class OperatorAssigneeOut(
    val display_name: String,
    val id: String,
)

data class OrthostaticSummaryOut(
    val avg_peak_delta: Double? = null,
    val count: Int,
    val latest_peak_delta: Double? = null,
    val max_peak_delta: Double? = null,
    val pct_meeting_threshold: Double? = null,
    val threshold: Int,
    val trend: List<OrthostaticTrendPoint>? = null,
)

data class OrthostaticTrendPoint(
    val date: String,
    val peak_delta: Double,
)

data class OutlierOut(
    val canonical_status: String? = null,
    val canonical_unit: String? = null,
    val canonical_value: Double? = null,
    val canonical_value2: Double? = null,
    val canonical_version: Int? = null,
    val custom_metric: String? = null,
    val id: String,
    val measured_at: String,
    val member_id: String,
    val metric_type: MetricType,
    val notes: String? = null,
    val original_unit: String? = null,
    val reason: String,
    val source: ObservationSource,
    val source_app: String? = null,
    val source_id: String? = null,
    val source_label: String? = null,
    val unit: String? = null,
    val value: Double,
    val value2: Double? = null,
)

data class OutwardKdfOut(
    val params: String,
    val salt: String,
)

data class OutwardPendingEmergency(
    val grant_id: String,
    val reason: String,
)

data class OutwardPendingOut(
    val emergency: List<OutwardPendingEmergency>? = null,
    val schedules: List<OutwardPendingSchedule>? = null,
)

data class OutwardPendingSchedule(
    val reason: String,
    val run_for: String,
    val schedule_id: String,
)

data class OutwardPrepared(
    val as_of: String,
    val blob_id: String,
    val blob_ids: List<String>? = null,
    val document_ids: List<String>? = null,
    val epoch: Int? = null,
    val expires_at: String,
    val grant_id: String? = null,
    val link_id: String? = null,
    val member_id: String? = null,
    val purpose: String,
    val report: ReportOut? = null,
    val run_id: String? = null,
    val schedule_id: String? = null,
    val wrapped_key: String? = null,
)

data class OverlaySeries(
    val axis: String? = null,
    val ref: SeriesRef,
)

data class OverlayTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val markers: List<String>? = null,
    val series: List<OverlaySeries>,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class OwnerCandidate(
    val display_name: String,
    val pending_role: Role? = null,
    val user_id: String,
)

data class PairedSummary(
    val by_hour: List<HourStat>? = null,
    val by_weekday: List<WeekdayStat>? = null,
    val counts: RangeCountsOut? = null,
    val first: Double,
    val histogram: List<HistogramBin>? = null,
    val last: Double,
    val max: Double,
    val mean: Double,
    val median: Double? = null,
    val min: Double,
    val n: Int,
    val p25: Double? = null,
    val p75: Double? = null,
    val percentages: RangePercentagesOut? = null,
    val range_method: String? = null,
    val sd: Double? = null,
    val sd_population: Double? = null,
    val trend: SummaryTrendOut? = null,
)

typealias ParseStatus = String // enum: pending | processing | parsed | failed | skipped

data class ParserErrorDetail(
    val code: String,
    val message: String,
)

data class ParserErrorOut(
    val detail: Any? = null,
)

data class PasskeyFactorBeginRequest(
    val challenge: String,
)

data class PasskeyFactorChallengeOut(
    val challenge: String,
    val passkey_required: Boolean? = null,
)

data class PasskeyFactorCompleteRequest(
    val challenge: String,
    val credential: Map<String, Any?>,
    val handle: String,
)

data class PasskeyFactorOptionsOut(
    val handle: String,
    val options: Map<String, Any?>,
)

data class PasskeyOut(
    val created_at: String,
    val id: String,
    val last_used_at: String? = null,
    val name: String,
)

data class PasskeyRegisterBeginRequest(
    val attempt_grant: String? = null,
    val current_password: String,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val preauth_nonce: String? = null,
    val totp_code: String? = null,
)

data class PasswordPolicyDetail(
    val code: String,
    val field: String,
    val message: String,
)

data class PasswordPolicyErrorOut(
    val detail: Any? = null,
)

data class PasswordResetHeldOut(
    val held: Boolean? = null,
    val release_at: String,
)

data class PayloadDetail(
    val code: String,
    val message: String,
)

data class PayloadError(
    val detail: PayloadDetail,
)

data class PendingFamilyKeyOut(
    val code: String? = null,
    val family_id: String,
    val key_epoch: Int,
)

data class PhenoAgeContributorOut(
    val detail: String,
    val direction: String,
    val effect_years: Double,
    val key: String,
    val label: String,
    val unit: String,
    val value: Double,
)

data class PhenoAgeOut(
    val age_delta: Double,
    val chronological_age: Double,
    val contributors: List<PhenoAgeContributorOut>,
    val headline: String,
    val phenotypic_age: Double,
)

data class PlanFeatureOut(
    val key: String,
    val label: String,
)

data class PoolStat(
    val capacity: Int? = null,
    val checkedin: Int? = null,
    val in_use: Int? = null,
    val overflow: Int? = null,
    val size: Int? = null,
)

data class PregnancyCreate(
    val due_date: String? = null,
    val last_period_date: String? = null,
    val member_id: String,
    val notes: String? = null,
    val started_on: String? = null,
)

data class PregnancyLogCreate(
    val count: Int? = null,
    val ended_at: String? = null,
    val intensity: Int? = null,
    val kind: String,
    val notes: String? = null,
    val pregnancy_id: String,
    val started_at: String,
)

data class PregnancyLogOut(
    val count: Int? = null,
    val ended_at: String? = null,
    val id: String,
    val intensity: Int? = null,
    val kind: String,
    val member_id: String,
    val notes: String? = null,
    val pregnancy_id: String,
    val started_at: String,
)

data class PregnancyOut(
    val active: Boolean? = null,
    val due_date: String? = null,
    val ended_on: String? = null,
    val id: String,
    val last_period_date: String? = null,
    val member_id: String,
    val notes: String? = null,
    val started_on: String,
)

data class PregnancyUpdate(
    val active: Boolean? = null,
    val due_date: String? = null,
    val ended_on: String? = null,
    val last_period_date: String? = null,
    val notes: String? = null,
)

data class ProfileUpdate(
    val acknowledge_disclaimer: Boolean? = null,
    val country: String? = null,
    val date_style: String? = null,
    val display_name: String? = null,
    val favorite_hubs: List<String>? = null,
    val goals: List<String>? = null,
    val hidden_features: List<String>? = null,
    val location_cell: String? = null,
    val onboarding: Map<String, Any?>? = null,
    val temperature_unit: String? = null,
    val time_style: String? = null,
    val timezone: String? = null,
    val unit_system: String? = null,
)

data class PruneResult(
    val deleted: Int,
    val enqueued: Boolean? = null,
)

data class QuestionnaireBandOut(
    val advice: String? = null,
    val label: String,
    val max: Int,
    val min: Int,
    val severity: String,
)

data class QuestionnaireCatalogOut(
    val crisis_resources: CrisisResourcesOut,
    val questionnaires: List<QuestionnaireDefOut>,
)

data class QuestionnaireDefOut(
    val attribution: String? = null,
    val available_for_new: Boolean? = null,
    val bands: List<QuestionnaireBandOut>,
    val category: String,
    val citation: String,
    val description: String,
    val disclaimer: String,
    val higher_is_worse: Boolean? = null,
    val instructions: String,
    val item_flags: List<QuestionnaireItemFlagOut>? = null,
    val key: String,
    val max_age: Int? = null,
    val max_score: Int,
    val min_age: Int? = null,
    val name: String,
    val questions: List<QuestionnaireQuestionOut>,
    val sex: String? = null,
    val short_name: String,
)

data class QuestionnaireItemFlagOut(
    val advice: String,
    val crisis: Boolean? = null,
    val label: String,
    val min_value: Int,
    val question_id: String,
    val severity: String,
)

data class QuestionnaireOptionOut(
    val label: String,
    val value: Int,
)

data class QuestionnaireQuestionOut(
    val count_max: Int? = null,
    val count_min: Int? = null,
    val id: String,
    val input: String? = null,
    val options: List<QuestionnaireOptionOut>,
    val text: String,
)

data class QuotaConflictOut(
    val detail: Any? = null,
)

data class QuotaRefusalDetail(
    val code: String,
    val message: String,
)

data class QuotaRefusalOut(
    val detail: QuotaRefusalDetail,
)

data class RangeCountsOut(
    val above: Int,
    val basis: String,
    val below: Int,
    val denominator: Int,
    val within: Int,
)

data class RangePercentagesOut(
    val above: Double,
    val below: Double,
    val denominator: Double,
    val denominator_unit: String,
    val within: Double,
)

data class RangeSourcesOut(
    val high: String? = null,
    val low: String? = null,
    val target: String? = null,
    val value2_high: String? = null,
    val value2_low: String? = null,
)

data class RangeStatesOut(
    val high: String? = null,
    val low: String? = null,
    val target: String? = null,
    val value2_high: String? = null,
    val value2_low: String? = null,
)

data class RateLimitError(
    val detail: RetryDetail,
)

data class RawWindowTooLargeDetail(
    val code: String,
    val max_readings: Int,
    val message: String,
)

data class RawWindowTooLargeOut(
    val detail: RawWindowTooLargeDetail,
)

data class ReauthFailedDetail(
    val code: String? = null,
    val message: String? = null,
)

data class ReauthFailedResponse(
    val detail: ReauthFailedDetail,
)

data class RecentAuthRequiredDetail(
    val code: String? = null,
    val max_age_seconds: Int? = null,
    val message: String? = null,
    val purpose: String? = null,
)

data class RecentAuthRequiredResponse(
    val detail: RecentAuthRequiredDetail,
)

data class RecordComparison(
    val items: List<ComparisonItem>,
    val method: String? = null,
)

data class RecordCreate(
    val body: String? = null,
    val code: String? = null,
    val code_display: String? = null,
    val code_system: TaxonomySystem? = null,
    val date_precision: String? = null,
    val details: Map<String, Any?>? = null,
    val ended_on: String? = null,
    val exclude_from_processing: Boolean? = null,
    val inheritance_pattern: InheritancePattern? = null,
    val is_hereditary: Boolean? = null,
    val member_id: String,
    val occurred_on: String? = null,
    val occurred_on_approximate: Boolean? = null,
    val occurred_year: Int? = null,
    val onset_age_precision: String? = null,
    val onset_age_years: Int? = null,
    val record_type: RecordType,
    val title: String,
)

data class RecordDocumentsOut(
    val collections: List<CollectionOut>? = null,
    val documents: List<DocumentOut>? = null,
)

data class RecordErrorDetail(
    val code: String,
    val message: String,
)

data class RecordErrorOut(
    val detail: RecordErrorDetail,
)

data class RecordOut(
    val body: String? = null,
    val catalog_repair_status: String? = null,
    val code: String? = null,
    val code_display: String? = null,
    val code_system: TaxonomySystem? = null,
    val date_precision: String,
    val details: Map<String, Any?>? = null,
    val ended_on: String? = null,
    val exclude_from_processing: Boolean,
    val id: String,
    val inheritance_pattern: InheritancePattern? = null,
    val is_hereditary: Boolean,
    val member_id: String,
    val occurred_on: String? = null,
    val occurred_on_approximate: Boolean? = null,
    val occurred_year: Int? = null,
    val onset_age_precision: String? = null,
    val onset_age_years: Int? = null,
    val record_type: RecordType,
    val title: String,
)

typealias RecordType = String // enum: condition | medication | allergy | intolerance | procedure | visit | incident | lab_result | immunization | family_history | note

data class RecordUpdate(
    val body: String? = null,
    val code: String? = null,
    val code_display: String? = null,
    val code_system: TaxonomySystem? = null,
    val date_precision: String? = null,
    val details: Map<String, Any?>? = null,
    val ended_on: String? = null,
    val exclude_from_processing: Boolean? = null,
    val inheritance_pattern: InheritancePattern? = null,
    val is_hereditary: Boolean? = null,
    val occurred_on: String? = null,
    val occurred_on_approximate: Boolean? = null,
    val occurred_year: Int? = null,
    val onset_age_precision: String? = null,
    val onset_age_years: Int? = null,
    val record_type: RecordType? = null,
    val title: String? = null,
)

data class RecoverAccountRequest(
    val email: String,
    val new_password: String,
    val recovery_code: String,
)

data class RecoveryCodesReplacedError(
    val detail: String,
)

data class RecoveryEscrowReleaseIn(
    val email: String,
    val hold_id: String,
)

data class RecoveryEscrowReleaseOut(
    val families: List<ReleasedFamilyBundleOut>,
    val hold_id: String,
    val sealed_recovery_grant: String,
)

data class RecoveryEscrowStartIn(
    val email: String,
    val pub_client_rec: String,
    val reset_token: String? = null,
)

data class RecoveryEscrowStartOut(
    val hold_id: String,
    val release_at: Int,
    val user_id: String,
)

data class RecoveryReissueOut(
    val recovery_phrase: String,
)

data class RecoveryReissueRequest(
    val attempt_grant: String? = null,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val password: String,
    val preauth_nonce: String? = null,
    val totp_code: String? = null,
)

data class RecoveryVerifyRequest(
    val phrase: String,
)

data class RecoveryVerifyResponse(
    val valid: Boolean,
    val well_formed: Boolean,
)

data class RecoveryWrapOut(
    val pub_vault: String? = null,
    val recovery_wrapped: String? = null,
)

typealias RecurrenceUnit = String // enum: day | week | month | year

data class RedisHealth(
    val connected_clients: Double? = null,
    val queue_depth: Double? = null,
    val reachable: Boolean? = null,
    val used_memory_bytes: Double? = null,
    val used_memory_peak_bytes: Double? = null,
)

data class ReferenceDefinition(
    val definition: String,
    val id: String,
    val review_status: String,
    val reviewed_on: String,
    val source_title: String,
    val source_url: String? = null,
    val version: String,
)

data class RefreshRequest(
    val refresh_token: String,
)

data class RegimenClassInvalidDetail(
    val code: String,
)

data class RegimenClassInvalidResponse(
    val detail: Any? = null,
)

data class RegimenConflictResponse(
    val detail: Any? = null,
)

data class RegimenDoseInvalidDetail(
    val code: String,
    val message: String,
)

data class RegimenDuplicateCandidate(
    val dose: Double? = null,
    val dose_unit: String? = null,
    val ended_on: String? = null,
    val id: String,
    val is_course: Boolean,
    val kind: String,
    val member_id: String,
    val name: String,
    val started_on: String? = null,
)

data class RegimenDuplicateReviewDetail(
    val candidates: List<RegimenDuplicateCandidate>,
    val code: String,
    val kind: String,
    val member_id: String,
    val message: String,
    val review_version: String? = null,
)

data class RegimenIntentChangedDetail(
    val code: String,
    val member_id: String,
    val resource_id: String,
)

data class RegisterAndAcceptRequest(
    val acceptance: AccountAcceptanceRequest,
    val country: String,
    val display_name: String? = null,
    val password: String,
)

data class RegisterAndGraduateRequest(
    val acceptance: AccountAcceptanceRequest,
    val country: String,
    val password: String,
)

data class RegisterComplete(
    val credential: Map<String, Any?>,
    val name: String? = null,
)

data class RegisterRequest(
    val acceptance: AccountAcceptanceRequest,
    val country: String,
    val display_name: String,
    val email: String,
    val family_name: String,
    val password: String,
)

data class RegisterResponse(
    val access_token: String,
    val recovery_code: String,
    val recovery_message: String? = null,
    val refresh_token: String,
    val token_type: String? = null,
)

typealias RelationType = String // enum: parent | sibling | partner

data class RelationshipCreate(
    val biological: Boolean? = null,
    val from_member_id: String,
    val half: Boolean? = null,
    val link_shared_parents: Boolean? = null,
    val note: String? = null,
    val relation_type: RelationType,
    val to_member_id: String,
)

data class RelationshipOut(
    val biological: Boolean? = null,
    val from_member_id: String,
    val half: Boolean? = null,
    val id: String,
    val note: String? = null,
    val relation_type: RelationType,
    val to_member_id: String,
)

data class ReleasedFamilyBundleOut(
    val family_id: String,
    val sealed_bundle: String,
)

data class ReportAssessmentItem(
    val interpretation: String? = null,
    val label: String,
    val max_score: Int,
    val questionnaire_key: String,
    val score: Int,
    val severity: String? = null,
    val taken_on: String,
)

data class ReportCycleSummary(
    val avg_cycle_length: Int? = null,
    val avg_period_length: Int? = null,
    val last_period_start: String? = null,
    val logged_days: Int,
    val recent_period_starts: List<String>? = null,
    val recent_symptoms: List<String>? = null,
    val regularity: String? = null,
)

data class ReportDocumentItem(
    val display_name: String? = null,
    val document_date: String? = null,
    val document_type: String,
    val filename: String,
    val size_bytes: Int,
)

data class ReportFoodItem(
    val calories: Double? = null,
    val carbs_g: Double? = null,
    val estimated: Boolean? = null,
    val fat_g: Double? = null,
    val meal: String,
    val name: String,
    val protein_g: Double? = null,
    val source: FoodEntrySource? = null,
)

data class ReportImmunizationItem(
    val dose_number: Int? = null,
    val given_on: String? = null,
    val lot: String? = null,
    val provider: String? = null,
    val vaccine_code: String,
)

data class ReportLabPanelItem(
    val collected_on: String,
    val fasting: Boolean? = null,
    val panel_name: String,
    val panel_type: String,
    val results: List<ReportLabResultItem>? = null,
)

data class ReportLabResultItem(
    val analyte: String,
    val flag: String? = null,
    val ref_high: Double? = null,
    val ref_low: Double? = null,
    val ref_source: String? = null,
    val unit: String? = null,
    val value: Double? = null,
    val value_text: String? = null,
)

data class ReportLifestyle(
    val alcohol_units_per_week: Double? = null,
    val cigarettes_per_day: Double? = null,
    val smoke_free_days: Int? = null,
    val smoking_quit_date: String? = null,
    val smoking_status: String? = null,
    val smoking_years: Double? = null,
)

data class ReportLinkPrepare(
    val condition_ids: List<String>? = null,
    val expires_in_days: Int? = null,
    val hub_ref: String? = null,
    val label: String? = null,
    val password: Boolean? = null,
    val review_token: String? = null,
    val sections: List<String>? = null,
    val window_days: Int? = null,
)

data class ReportMeasurementItem(
    val canonical_status: String? = null,
    val canonical_unit: String? = null,
    val canonical_value: Double? = null,
    val canonical_value2: Double? = null,
    val canonical_version: Int? = null,
    val counted_in_day_total: Boolean? = null,
    val custom_metric: String? = null,
    val measured_at: String,
    val metric_type: String,
    val original_unit: String? = null,
    val unit: String? = null,
    val value: Double? = null,
    val value2: Double? = null,
)

data class ReportNutritionDay(
    val day: String,
    val entries: List<ReportFoodItem>? = null,
    val estimated_share: Double? = null,
    val nutrient_interpretation: FoodNutrientInterpretationOut? = null,
    val total_calories: Double? = null,
    val total_carbs_g: Double? = null,
    val total_fat_g: Double? = null,
    val total_protein_g: Double? = null,
)

data class ReportOut(
    val adult_bmi_bands: Boolean? = null,
    val assessments: List<ReportAssessmentItem>? = null,
    val cycle: ReportCycleSummary? = null,
    val documents: List<ReportDocumentItem>? = null,
    val exercise: List<ReportWorkoutItem>? = null,
    val expires_at: String,
    val generated_at: String,
    val hereditary: List<HereditaryRiskItem>? = null,
    val hub: HubShareOut? = null,
    val immunizations: List<ReportImmunizationItem>? = null,
    val labs: List<ReportLabPanelItem>? = null,
    val lifestyle: ReportLifestyle? = null,
    val measurement_excluded_unconvertible: Int? = null,
    val measurement_summaries: List<SeriesSummaryOut>? = null,
    val measurement_unavailable_reason: String? = null,
    val measurement_window: MeasurementWindowOut? = null,
    val measurements: List<ReportMeasurementItem>? = null,
    val member_name: String,
    val nutrition: List<ReportNutritionDay>? = null,
    val nutrition_note: String? = null,
    val profile: ReportProfile? = null,
    val records: List<ReportRecordItem>? = null,
    val sections: List<String>,
    val sleep: ReportSleepSummary? = null,
    val supplements: List<ReportSupplementItem>? = null,
    val treatments: List<ReportTreatmentItem>? = null,
    val triggers: List<ReportTriggerPack>? = null,
    val window_days: Int? = null,
)

data class ReportPreviewOut(
    val report: ReportOut,
    val review_expires_at: String,
    val review_token: String,
)

data class ReportPreviewRequest(
    val condition_ids: List<String>? = null,
    val expires_in_days: Int? = null,
    val hub_ref: String? = null,
    val sections: List<String>? = null,
    val window_days: Int? = null,
)

data class ReportProfile(
    val birth_year: Int? = null,
    val blood_type: String? = null,
    val deceased_on: String? = null,
    val deceased_on_approximate: Boolean? = null,
    val is_deceased: Boolean? = null,
    val name: String,
    val sex: String? = null,
)

data class ReportRecordItem(
    val body: String? = null,
    val date_precision: String? = null,
    val details: Map<String, Any?>? = null,
    val ended_on: String? = null,
    val is_hereditary: Boolean? = null,
    val occurred_on: String? = null,
    val occurred_on_approximate: Boolean? = null,
    val occurred_year: Int? = null,
    val record_type: String,
    val title: String,
)

data class ReportReviewErrorDetail(
    val code: String,
    val message: String,
)

data class ReportReviewErrorResponse(
    val detail: ReportReviewErrorDetail,
)

data class ReportScheduleCreate(
    val cadence: String,
    val recipient_email: String,
    val shows_password: Boolean? = null,
    val template_id: String,
)

data class ReportScheduleCreated(
    val active: Boolean,
    val cadence: String,
    val created_at: String,
    val id: String,
    val last_run_at: String? = null,
    val last_status: String? = null,
    val member_id: String,
    val next_run_at: String,
    val password: String? = null,
    val password_set: Boolean,
    val prepared_as_of: String? = null,
    val recipient_email: String,
    val sealed: Boolean? = null,
    val template_id: String,
    val template_name: String,
)

data class ReportScheduleOut(
    val active: Boolean,
    val cadence: String,
    val created_at: String,
    val id: String,
    val last_run_at: String? = null,
    val last_status: String? = null,
    val member_id: String,
    val next_run_at: String,
    val password_set: Boolean,
    val prepared_as_of: String? = null,
    val recipient_email: String,
    val sealed: Boolean? = null,
    val template_id: String,
    val template_name: String,
)

data class ReportScheduleOverviewItem(
    val active: Boolean,
    val cadence: String,
    val created_at: String,
    val created_by_name: String? = null,
    val id: String,
    val last_status: String? = null,
    val member_id: String,
    val password_protected: Boolean? = null,
    val recipient_email: String,
    val template_id: String,
    val title: String,
)

data class ReportSchedulePasswordOut(
    val password: String,
)

data class ReportScheduleUpdate(
    val active: Boolean? = null,
    val cadence: String? = null,
    val recipient_email: String? = null,
    val sealed_keys: SealedScheduleKeys? = null,
)

data class ReportSelectionErrorDetail(
    val code: String,
    val message: String,
)

data class ReportSelectionErrorResponse(
    val detail: ReportSelectionErrorDetail,
)

data class ReportShareCreate(
    val condition_ids: List<String>? = null,
    val expires_in_days: Int? = null,
    val hub_ref: String? = null,
    val label: String? = null,
    val password_protect: Boolean? = null,
    val recipient_email: String? = null,
    val review_token: String? = null,
    val sections: List<String>? = null,
    val window_days: Int? = null,
)

data class ReportShareLinkOut(
    val access_count: Int,
    val can_revoke: Boolean? = null,
    val created_at: String,
    val emailed: Boolean? = null,
    val expires_at: String,
    val hub_ref: String? = null,
    val id: String,
    val label: String? = null,
    val last_accessed_at: String? = null,
    val member_id: String,
    val password: String? = null,
    val password_protected: Boolean? = null,
    val review_required: Boolean? = null,
    val revoked_at: String? = null,
    val sections: List<String>,
    val selection_policy_version: String? = null,
    val token: String? = null,
    val url: String? = null,
)

data class ReportShareMeta(
    val as_of: String? = null,
    val expires_at: String,
    val kdf: OutwardKdfOut? = null,
    val needs_link_key: Boolean? = null,
    val requires_password: Boolean? = null,
    val sealed: Boolean? = null,
)

data class ReportSleepNight(
    val awakenings: Int? = null,
    val duration_basis: String? = null,
    val duration_min: Double? = null,
    val in_bed_min: Double? = null,
    val legacy_duration_min: Double? = null,
    val night_of: String,
    val quality: Int? = null,
)

data class ReportSleepSummary(
    val avg_duration_min: Double? = null,
    val avg_in_bed_min: Double? = null,
    val avg_quality: Double? = null,
    val eligible_nights: Int? = null,
    val in_bed_nights: Int? = null,
    val nights: List<ReportSleepNight>? = null,
    val nights_logged: Int,
)

data class ReportSupplementItem(
    val brand: String? = null,
    val dose: String? = null,
    val dose_unit: String? = null,
    val form: String? = null,
    val frequency: String? = null,
    val intake_timing: String? = null,
    val kind: String? = null,
    val name: String,
    val prescriber: String? = null,
    val route: String? = null,
)

data class ReportTemplateCreate(
    val member_id: String,
    val name: String,
    val review_token: String? = null,
    val sections: List<String>? = null,
    val window_days: Int? = null,
)

data class ReportTemplateOut(
    val created_at: String,
    val id: String,
    val member_id: String,
    val name: String,
    val sections: List<String>,
    val selection_policy_version: String? = null,
    val window_days: Int? = null,
)

data class ReportTemplateUpdate(
    val member_id: String? = null,
    val name: String? = null,
    val review_token: String? = null,
    val sections: List<String>? = null,
    val window_days: Int? = null,
)

data class ReportTreatmentItem(
    val current_cycle: Int? = null,
    val cycle_length_days: Int,
    val cycles_planned: Int? = null,
    val notes: String? = null,
    val regimen: String,
    val started_on: String,
    val status: String,
)

data class ReportTriggerFinding(
    val after: Double? = null,
    val before: Double? = null,
    val ci_high: Double? = null,
    val ci_low: Double? = null,
    val delta: Double? = null,
    val direction: String,
    val feature: String,
    val label: String,
    val odds_ratio: Double? = null,
    val tier: String,
)

data class ReportTriggerPack(
    val attacks_logged: Int,
    val attacks_needed: Int,
    val change_label: String? = null,
    val disclaimer: String,
    val findings: List<ReportTriggerFinding>? = null,
    val label: String,
    val mode: String? = null,
    val pack: String,
    val status: String,
    val window_days: Int,
)

data class ReportWorkoutExerciseItem(
    val name: String,
    val sets: List<String>? = null,
)

data class ReportWorkoutItem(
    val activity_type: String,
    val distance_km: Double? = null,
    val duration_minutes: Int? = null,
    val duration_seconds: Double? = null,
    val exercises: List<ReportWorkoutExerciseItem>? = null,
    val performed_on: String,
    val title: String? = null,
)

data class RequestResetRequest(
    val email: String,
    val prior_mail_token: String? = null,
    val prior_signin_code: String? = null,
)

data class RescueSharesEndedOut(
    val claim_grants: Int? = null,
    val connection_codes: Int? = null,
    val connection_requests: Int? = null,
    val connections_made: Int? = null,
    val document_links: Int? = null,
    val emergency_grants: Int? = null,
    val incomplete: Boolean? = null,
    val intake_links: Int? = null,
    val invitations: Int? = null,
    val members_joined: Int? = null,
    val report_links: Int? = null,
    val schedules_paused: Int? = null,
)

data class ResendSignupRequest(
    val email: String,
)

data class ResetFamilyKeyIn(
    val family_id: String,
    val key_epoch: Int,
    val possession_proof: String,
    val signature: String,
    val wrapped_vk: String,
)

data class ResetFamilyOut(
    val family_id: String,
    val key_epoch: Int,
    val possession_challenge: String? = null,
    val pub_vault: String? = null,
    val recovery_escrow: Boolean? = null,
    val recovery_salt: String? = null,
    val recovery_wrapped: String? = null,
    val role: Role,
    val sole_key_holder: Boolean,
)

data class ResetHoldCancelRequest(
    val attempt_grant: String? = null,
    val current_password: String? = null,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val preauth_nonce: String? = null,
)

data class ResetPasswordRequest(
    val new_password: String,
    val token: String,
)

data class ResolvedRangeOut(
    val hi2_inclusive: Boolean? = null,
    val hi_inclusive: Boolean? = null,
    val high: Double? = null,
    val label: String,
    val lo2_inclusive: Boolean? = null,
    val lo_inclusive: Boolean? = null,
    val low: Double? = null,
    val sources: RangeSourcesOut,
    val states: RangeStatesOut,
    val target: Double? = null,
    val unit: String? = null,
    val value2_high: Double? = null,
    val value2_low: Double? = null,
)

data class ResolvedWindow(
    val end: String,
    val preset: String? = null,
    val start: String,
)

typealias ResultFlag = String // enum: normal | low | high | critical_low | critical_high | abnormal | indeterminate

data class RetryDetail(
    val code: String,
    val email_link_available: Boolean? = null,
    val message: String,
    val next_action: String? = null,
    val retry_after_seconds: Int,
)

typealias Role = String // enum: owner | admin | member | viewer

data class RollupCoverage(
    val built_at: String? = null,
    val built_through: String? = null,
    val complete: Boolean,
    val rebuilding: Boolean? = null,
    val truncated: Boolean? = null,
    val version: Int,
)

data class RoutePoint(
    val cad: Int? = null,
    val ele: Double? = null,
    val hr: Int? = null,
    val lat: Double,
    val lng: Double,
    val t: Double? = null,
)

data class RoutineCopy(
    val routine_id: String,
)

data class RoutineCreate(
    val activity_type: String? = null,
    val exercises: List<RoutineExercise>? = null,
    val member_id: String? = null,
    val name: String,
    val notes: String? = null,
    val shared: Boolean? = null,
)

data class RoutineExercise(
    val catalog_item_id: String? = null,
    val measurement_type: String? = null,
    val name: String,
    val rest_seconds: Int? = null,
    val sets: List<RoutineSet>? = null,
    val superset_group: Int? = null,
)

data class RoutineOut(
    val activity_type: String? = null,
    val exercises: List<RoutineExercise>? = null,
    val id: String,
    val member_id: String? = null,
    val name: String,
    val notes: String? = null,
    val shared: Boolean? = null,
)

data class RoutineSet(
    val distance_m: Double? = null,
    val duration_seconds: Int? = null,
    val reps: Int? = null,
    val set_type: String? = null,
    val weight: Double? = null,
)

data class RoutineUpdate(
    val name: String? = null,
    val shared: Boolean? = null,
)

data class SSETicket(
    val ticket: String,
)

data class SavedQuestionsPage(
    val items: List<ExplanationOut>,
    val next_cursor: String? = null,
)

data class SavedQuestionsUpdate(
    val indices: List<Int>,
)

typealias ScanStatus = String // enum: pending | clean | not_scanned | blocked

data class ScheduleLabelTimeConflictDetail(
    val code: String,
    val default_time: String,
    val label: String,
    val message: String,
    val slot_index: Int,
    val time: String,
)

data class ScreeningTileConfig(
    val height: String? = null,
    val id: String,
    val keys: List<String>? = null,
    val kind: String,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class SealedDocumentLinkPrepare(
    val expires_in_days: Int? = null,
    val password: Boolean? = null,
)

data class SealedLinkActivate(
    val auth_salt: String? = null,
    val auth_verifier: String? = null,
)

data class SealedLinkCreated(
    val as_of: String,
    val expires_at: String,
    val link_id: String,
    val token: String,
    val url: String,
)

data class SealedScheduleKeys(
    val auth_verifier: String,
    val kdf_params: String? = null,
    val kdf_salt: String,
    val wrapped_schedule_key: String,
)

data class SearchHit(
    val id: String,
    val kind: String,
    val member_id: String? = null,
    val regimen_kind: String? = null,
    val subtitle: String? = null,
    val title: String,
)

data class SearchResults(
    val hits: List<SearchHit>,
    val query: String,
    val truncated: Boolean? = null,
)

data class SecopsAccountPanelOut(
    val credential_changes: List<SecopsCredentialChangeOut>? = null,
    val devices: List<SecopsDeviceOut>? = null,
    val email: String? = null,
    val is_active: Boolean,
    val passkeys: List<SecopsPasskeyOut>? = null,
    val signins: List<SecopsSigninOut>? = null,
    val tokens: List<SecopsTokenOut>? = null,
    val totp_enabled: Boolean,
    val user_id: String,
)

data class SecopsActivityOut(
    val bulk_downloads: Int,
    val foreign_family_refusals: Int,
    val generated_at: String,
    val hours: Int,
    val link_probes: Int,
    val logins_failed: Int,
    val logins_ok: Int,
    val network_changes: Int,
    val new_device_logins: Int,
    val passkey_failed: Int,
    val pat_denied: Int,
    val pat_invalid: Int,
    val pat_limited: Int,
    val probes_by_class: Map<String, Any?>? = null,
    val rate_limited_by_route: Map<String, Any?>? = null,
    val resets_completed: Int,
    val resets_requested: Int,
    val token_invalid: Int,
    val tor_exit_seen: Int,
    val twofa_failed: Int,
    val webhook_forged: Int,
)

data class SecopsAlertDetailOut(
    val actions_taken: List<String>? = null,
    val assignee_admin_id: String? = null,
    val attack_id: String,
    val attack_url: String,
    val breach_assessment: String? = null,
    val breach_aware_at: String? = null,
    val breach_deadline_at: String? = null,
    val category: String,
    val checks_performed: List<String>? = null,
    val description: String,
    val disposition: String? = null,
    val entity_key: String,
    val entity_label: String,
    val entity_type: String,
    val evidence: SecopsEvidenceOut,
    val external_ref: String? = null,
    val first_seen_at: String,
    val id: String,
    val last_seen_at: String,
    val mode: String,
    val notified_at: String? = null,
    val notify_state: String,
    val occurrences: Int,
    val recent_events: List<SecopsEventOut>? = null,
    val resolved_at: String? = null,
    val resolved_by: String? = null,
    val rule_id: String,
    val runbook: String,
    val severity: String,
    val state: String,
    val title: String,
)

data class SecopsAlertListOut(
    val items: List<SecopsAlertOut>,
    val next_offset: Int? = null,
)

data class SecopsAlertOut(
    val assignee_admin_id: String? = null,
    val attack_id: String,
    val breach_assessment: String? = null,
    val breach_aware_at: String? = null,
    val breach_deadline_at: String? = null,
    val category: String,
    val disposition: String? = null,
    val entity_key: String,
    val entity_label: String,
    val entity_type: String,
    val external_ref: String? = null,
    val first_seen_at: String,
    val id: String,
    val last_seen_at: String,
    val mode: String,
    val notified_at: String? = null,
    val notify_state: String,
    val occurrences: Int,
    val rule_id: String,
    val severity: String,
    val state: String,
    val title: String,
)

data class SecopsAlertTransitionRequest(
    val action: String,
    val actions_taken: List<String>? = null,
    val assignee_admin_id: String? = null,
    val breach_assessment: String? = null,
    val checks_performed: List<String>? = null,
    val disposition: String? = null,
    val external_ref: String? = null,
)

data class SecopsBlockListOut(
    val history: List<SecopsResponseEventOut>? = null,
    val items: List<SecopsBlockOut>,
)

data class SecopsBlockOut(
    val alert_id: String? = null,
    val created_at: String,
    val enforced: Boolean,
    val expires_at: String,
    val id: String,
    val label: String,
    val level: String,
    val lifted_at: String? = null,
    val network_key: String,
)

data class SecopsBlockPreviewOut(
    val accounts_seen_lower_bound: Int? = null,
    val confirmation_phrase: String? = null,
    val coverage_complete: Boolean,
    val coverage_days: Int,
    val label: String,
    val level: String,
    val network_key: String,
)

data class SecopsBlockRequest(
    val alert_id: String? = null,
    val confirmation: String? = null,
    val duration: String,
    val level: String,
    val network_key: String,
    val target: String,
)

data class SecopsCredentialChangeOut(
    val action: String,
    val at: String,
)

data class SecopsDeviceOut(
    val first_seen_at: String,
    val id: String,
    val last_seen_at: String,
    val platform: String? = null,
    val revoked_at: String? = null,
)

data class SecopsEntityLookupRequest(
    val kind: String,
    val reason: String,
    val target: String,
    val value: String,
)

data class SecopsEntityOut(
    val account: SecopsAccountPanelOut? = null,
    val entity_key: String,
    val entity_type: String,
    val label: String,
    val network: SecopsNetworkPanelOut? = null,
    val open_alerts: List<SecopsAlertOut>? = null,
    val token_id: String? = null,
)

data class SecopsEventListOut(
    val items: List<SecopsEventOut>,
    val next_offset: Int? = null,
)

data class SecopsEventOut(
    val attrs: Map<String, Any?>? = null,
    val bucket: String,
    val category: String,
    val count: Int,
    val first_seen_at: String,
    val kind: String,
    val last_seen_at: String,
    val route_class: String? = null,
    val threat_tag: String? = null,
)

data class SecopsEvidenceOut(
    val observed: Int,
    val threshold: Int,
    val window_seconds: Int,
)

data class SecopsFeedOut(
    val count: Int,
    val enabled: Boolean,
    val fetched_at: String? = null,
    val id: String,
    val licence: String,
)

data class SecopsHealthOut(
    val blind_sensors: List<String>? = null,
    val enabled: Boolean,
    val generated_at: String,
    val open_critical: Int,
    val open_high: Int,
    val tick_age_seconds: Int? = null,
    val tick_at: String? = null,
    val tick_stale: Boolean,
)

data class SecopsMuteOut(
    val created_at: String,
    val enforced: Boolean,
    val entity_key: String? = null,
    val entity_type: String? = null,
    val expires_at: String,
    val id: String,
    val reason: String,
    val rule_id: String,
)

data class SecopsMuteRequest(
    val days: Int,
    val entity_key: String? = null,
    val entity_type: String? = null,
    val reason: String,
    val rule_id: String,
    val target: String,
)

data class SecopsNetworkPanelOut(
    val accounts_seen_lower_bound: Int? = null,
    val blocks: List<SecopsBlockOut>? = null,
    val failure_ratio: Double? = null,
    val failures: Int,
    val first_seen_at: String? = null,
    val label: String,
    val level: String,
    val network_key: String,
    val successes: Int,
)

data class SecopsOverviewOut(
    val attention: List<SecopsAlertOut>,
    val generated_at: String,
    val hours: Int,
    val open_by_severity: SecopsSeverityCounts,
    val posture_failures: Int,
    val sensors: List<SecopsSensorOut>,
    val shadow_fires_24h: Int,
    val trends: List<SecopsTrendPoint>,
)

data class SecopsPasskeyOut(
    val created_at: String,
    val id: String,
    val last_used_at: String? = null,
)

data class SecopsPlantedEndedOut(
    val claim_grants: Int,
    val connection_codes: Int,
    val document_links: Int,
    val emergency_grants: Int,
    val failed: Boolean,
    val intake_links: Int,
    val invitations: Int,
    val report_links: Int,
    val schedules_paused: Int,
)

data class SecopsPostureCheckOut(
    val detail: String,
    val id: String,
    val label: String,
    val status: String,
)

data class SecopsPostureOut(
    val checks: List<SecopsPostureCheckOut>,
    val generated_at: String,
)

data class SecopsResponseEventOut(
    val action: String,
    val at: String,
    val reason: String? = null,
    val resource: String? = null,
)

data class SecopsRevokeTokenOut(
    val notice: String,
    val revoked_at: String,
    val token_id: String,
)

data class SecopsRevokeTokenRequest(
    val alert_id: String? = null,
    val target: String,
    val token_id: String,
)

data class SecopsRuleListOut(
    val attack_version: String,
    val items: List<SecopsRuleOut>,
)

data class SecopsRuleOut(
    val attack_id: String,
    val attack_url: String,
    val category: String,
    val description: String,
    val entity_unmutable: Boolean,
    val fires_30d: Int,
    val id: String,
    val last_failure_at: String? = null,
    val mode: String,
    val mutes: List<SecopsMuteOut>? = null,
    val reported_off: Boolean,
    val runbook: String,
    val severity: String,
    val shape: String,
    val threshold: Int,
    val title: String,
    val unmutable: Boolean,
    val window_seconds: Int,
)

data class SecopsSecureAccountOut(
    val notice: String,
    val passkeys_removed: Int,
    val password_invalidated: Boolean,
    val planted: SecopsPlantedEndedOut,
    val sessions_revoked: Boolean,
    val tokens_revoked: Int,
    val user_id: String,
)

data class SecopsSecureAccountRequest(
    val alert_id: String? = null,
    val target: String,
    val user_id: String,
)

data class SecopsSensorListOut(
    val feeds: List<SecopsFeedOut>? = null,
    val items: List<SecopsSensorOut>,
)

data class SecopsSensorOut(
    val cannot_see: String,
    val id: String,
    val label: String,
    val since: String? = null,
    val state: String,
)

data class SecopsSeverityCounts(
    val critical: Int,
    val high: Int,
    val low: Int,
    val medium: Int,
)

data class SecopsSigninOut(
    val at: String,
    val first_seen: Boolean,
    val network_key: String? = null,
    val network_label: String? = null,
    val new_device: Boolean,
)

data class SecopsTokenOut(
    val created_at: String,
    val expires_at: String? = null,
    val id: String,
    val last_four: String,
    val last_used_at: String? = null,
    val read_only: Boolean,
    val revoked_at: String? = null,
    val scope_count: Int,
)

data class SecopsTrendPoint(
    val account: Int,
    val bucket: String,
    val data: Int,
    val operator: Int,
    val platform: Int,
)

data class SecurityActivityOut(
    val action: String,
    val at: String,
    val client: String? = null,
    val id: String,
    val ip: String? = null,
)

data class SecurityHoldDetail(
    val code: String,
    val message: String,
    val retry_after_seconds: Int,
)

data class SecurityHoldError(
    val detail: SecurityHoldDetail,
)

data class SecurityStoreDetail(
    val code: String,
    val message: String,
)

data class SecurityStoreError(
    val detail: SecurityStoreDetail,
)

data class SeriesData(
    val band: Band? = null,
    val markers: List<ChartMarker>? = null,
    val omitted: List<OmittedSeries>? = null,
    val series: List<SeriesPayload>,
)

data class SeriesPayload(
    val axis: String? = null,
    val cumulative: Boolean? = null,
    val excluded: Int? = null,
    val fallback_reason: String? = null,
    val grain: String,
    val label: String,
    val nutrient_interpretation: FoodNutrientInterpretationOut? = null,
    val points: List<SeriesPoint>,
    val ref: SeriesRef,
    val total_count: Int? = null,
    val unit: String? = null,
)

data class SeriesPoint(
    val hi: Double? = null,
    val lo: Double? = null,
    val n: Int? = null,
    val t: String,
    val v: Double? = null,
    val v2: Double? = null,
)

data class SeriesRef(
    val domain: String,
    val field: String? = null,
    val key: String,
)

data class SeriesSummaryOut(
    val analytics_count: Int? = null,
    val analytics_tier: String? = null,
    val assumed_utc: Boolean? = null,
    val bands: List<BandStat>? = null,
    val bp_below_stage1: BpBelowStage1Out? = null,
    val by_hour: List<HourStat>? = null,
    val by_weekday: List<WeekdayStat>? = null,
    val canonical_version: Int? = null,
    val complete: Boolean? = null,
    val consensus_distributions: Map<String, Any?>? = null,
    val counts: RangeCountsOut? = null,
    val covered_seconds: Double? = null,
    val custom_metric: String? = null,
    val daily_totals: DailyTotalsSummaryOut? = null,
    val end: String? = null,
    val excluded_unconvertible: Int? = null,
    val first: Double? = null,
    val generated_at: String? = null,
    val glucose_estimates: GlucoseEstimatesOut? = null,
    val histogram: List<HistogramBin>? = null,
    val histogram_basis: String? = null,
    val last: Double? = null,
    val latest: LatestReadingOut? = null,
    val latest_observation_excluded: Boolean? = null,
    val max: Double? = null,
    val mean: Double? = null,
    val median: Double? = null,
    val member_id: String? = null,
    val metric_type: MetricType,
    val min: Double? = null,
    val mixed_units: Boolean? = null,
    val n: Int,
    val n_total: Int? = null,
    val p25: Double? = null,
    val p75: Double? = null,
    val patterns_basis: String? = null,
    val percentages: RangePercentagesOut? = null,
    val policy_version: Int? = null,
    val primary_counts: RangeCountsOut? = null,
    val primary_percentages: RangePercentagesOut? = null,
    val profile: List<AgpSlot>? = null,
    val prompts: List<TargetPromptOut>? = null,
    val range_method: String? = null,
    val resolved_range: ResolvedRangeOut? = null,
    val sd: Double? = null,
    val sd_population: Double? = null,
    val start: String? = null,
    val suggested_range: ResolvedRangeOut? = null,
    val suppressed: List<SuppressionOut>? = null,
    val trend: SummaryTrendOut? = null,
    val tz: String? = null,
    val unavailable_reason: String? = null,
    val unit: String? = null,
    val urgency: MeasurementUrgencyOut? = null,
    val value2: PairedSummary? = null,
    val verdicts: List<MeasurementVerdictOut>? = null,
    val window_end_exclusive: String? = null,
    val window_start: String? = null,
)

data class SessionErrorDetail(
    val code: String,
    val message: String,
)

data class SessionErrorOut(
    val detail: SessionErrorDetail,
)

data class SessionRefusalDetail(
    val code: String,
    val message: String,
)

data class SessionRefusalOut(
    val detail: SessionRefusalDetail,
)

data class SessionValidationItem(
    val loc: List<Any>,
    val msg: String,
    val type: String,
)

data class ShareCreate(
    val recipient_family_id: String,
)

data class ShareLinkCreate(
    val expires_in_days: Int? = null,
    val password_protect: Boolean? = null,
    val recipient_email: String? = null,
)

data class ShareLinkMeta(
    val as_of: String? = null,
    val content_type: String? = null,
    val display_name: String? = null,
    val expires_at: String,
    val filename: String? = null,
    val files: Int? = null,
    val kdf: OutwardKdfOut? = null,
    val kind: String,
    val needs_link_key: Boolean? = null,
    val requires_password: Boolean? = null,
    val sealed: Boolean? = null,
)

data class ShareLinkOut(
    val access_count: Int,
    val can_revoke: Boolean? = null,
    val created_at: String,
    val emailed: Boolean? = null,
    val expires_at: String,
    val id: String,
    val last_accessed_at: String? = null,
    val password: String? = null,
    val password_protected: Boolean? = null,
    val token: String? = null,
    val url: String? = null,
)

data class ShareOverviewItem(
    val access_count: Int? = null,
    val can_revoke: Boolean? = null,
    val created_at: String,
    val expires_at: String? = null,
    val id: String,
    val kind: String,
    val last_accessed_at: String? = null,
    val password_protected: Boolean? = null,
    val review_required: Boolean? = null,
    val status: String? = null,
    val subtitle: String? = null,
    val title: String,
)

typealias ShareStatus = String // enum: active | revoked

data class SharedFamilyChoice(
    val family_id: String,
    val new_owner_user_id: String? = null,
    val stays: String,
)

data class SharedRecordContent(
    val body: String? = null,
    val date_precision: String? = null,
    val id: String,
    val inheritance_pattern: InheritancePattern? = null,
    val is_hereditary: Boolean,
    val occurred_on: String? = null,
    val occurred_on_approximate: Boolean? = null,
    val occurred_year: Int? = null,
    val onset_age_precision: String? = null,
    val onset_age_years: Int? = null,
    val owner_family_id: String,
    val owner_family_name: String? = null,
    val record_type: RecordType,
    val shared_at: String,
    val source_member_id: String,
    val source_member_name: String? = null,
    val status: ShareStatus,
    val title: String,
)

data class SharedRecordSummary(
    val created_at: String,
    val id: String,
    val owner_family_id: String,
    val recipient_family_id: String,
    val source_member_id: String,
    val status: ShareStatus,
)

data class SharesOverview(
    val items: List<ShareOverviewItem>,
    val report_schedules: List<ReportScheduleOverviewItem>? = null,
)

data class SharingPolicyOut(
    val enabled: Boolean,
    val family_id: String,
    val id: String,
    val max_degree: Int,
    val only_hereditary: Boolean,
    val receive_history_alerts: Boolean,
)

data class SharingPolicyUpdate(
    val enabled: Boolean? = null,
    val max_degree: Int? = null,
    val only_hereditary: Boolean? = null,
    val receive_history_alerts: Boolean? = null,
)

data class SigninLinkExchangeRequest(
    val code: String,
    val email: String,
    val preauth_nonce: String,
    val stage: String,
)

data class SigninLinkRequest(
    val email: String,
)

data class SleepDataUnreadableOut(
    val code: String,
)

data class SleepDataUnreadableResponse(
    val detail: SleepDataUnreadableOut,
)

data class SleepEntryCreate(
    val awakenings: Int? = null,
    val duration_basis: String? = null,
    val duration_min: Double? = null,
    val journal: String? = null,
    val latency_min: Double? = null,
    val member_id: String,
    val night_of: String,
    val nocturia: Int? = null,
    val quality: Int? = null,
    val sleep_end: String? = null,
    val sleep_start: String? = null,
    val source: ObservationSource? = null,
    val source_app: String? = null,
    val stages: List<SleepStageIn>? = null,
    val synced_night_of: String? = null,
    val tz_offset_min: Int? = null,
)

data class SleepEntryOut(
    val awakenings: Int? = null,
    val duration_basis: String? = null,
    val duration_min: Double? = null,
    val id: String,
    val in_bed_min: Double? = null,
    val journal: String? = null,
    val latency_min: Double? = null,
    val legacy_duration_min: Double? = null,
    val member_id: String,
    val night_of: String,
    val nocturia: Int? = null,
    val quality: Int? = null,
    val sleep_end: String? = null,
    val sleep_start: String? = null,
    val source: ObservationSource,
    val source_app: String? = null,
    val stages: List<SleepStage>? = null,
    val synced_night_of: String? = null,
    val tz_offset_min: Int? = null,
)

data class SleepEntryUpdate(
    val awakenings: Int? = null,
    val duration_basis: String? = null,
    val duration_min: Double? = null,
    val journal: String? = null,
    val latency_min: Double? = null,
    val night_of: String? = null,
    val nocturia: Int? = null,
    val quality: Int? = null,
    val sleep_end: String? = null,
    val sleep_start: String? = null,
    val source: ObservationSource? = null,
    val stages: List<SleepStageIn>? = null,
    val tz_offset_min: Int? = null,
)

data class SleepNightConflictOut(
    val entry_id: String,
    val message: String,
    val night_of: String,
)

data class SleepNightConflictResponse(
    val detail: SleepNightConflictOut,
)

data class SleepStage(
    val end: String,
    val stage: String,
    val start: String,
)

data class SleepStageIn(
    val end: String,
    val stage: String,
    val start: String,
)

data class SleepTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class SocialHistoryOut(
    val alcohol_notes: String? = null,
    val alcohol_units_per_week: Double? = null,
    val cigarettes_per_day: Double? = null,
    val drug_use_notes: String? = null,
    val member_id: String,
    val smoking_quit_date: String? = null,
    val smoking_status: String? = null,
    val smoking_years: Double? = null,
    val updated_at: String? = null,
)

data class SocialHistoryUpdate(
    val alcohol_notes: String? = null,
    val alcohol_units_per_week: Double? = null,
    val cigarettes_per_day: Double? = null,
    val drug_use_notes: String? = null,
    val smoking_quit_date: String? = null,
    val smoking_status: String? = null,
    val smoking_years: Double? = null,
)

data class SourceCoverage(
    val completeness: String,
    val method: String? = null,
    val pages_read: Int? = null,
    val pages_total: Int? = null,
    val scope: String,
    val text_truncated: Boolean? = null,
    val warnings: List<String>? = null,
)

data class SourcePreviewOut(
    val latest_comparison_result_id: String? = null,
    val latest_historical_result_id: String? = null,
    val latest_result_id: String? = null,
    val reason: ExplanationReason? = null,
    val source: SourceSnapshot? = null,
)

data class SourceRef(
    val id: String,
    val kind: app__schemas__record_explanations__SourceKind,
)

data class SourceSnapshot(
    val blocks: List<EvidenceBlock>,
    val canonical: Map<String, Any?>,
    val coverage: SourceCoverage,
    val family_id: String,
    val member_id: String,
    val occurred_on: String? = null,
    val record_type: RecordType? = null,
    val revision: String,
    val source: SourceRef,
    val title: String,
)

data class StandTestCreate(
    val fluids: Boolean? = null,
    val member_id: String,
    val notes: String? = null,
    val readings: List<StandTestReading>? = null,
    val salt: Boolean? = null,
    val supine_hr: Int,
    val symptoms: List<String>? = null,
    val taken_at: String,
)

data class StandTestOut(
    val fluids: Boolean? = null,
    val id: String,
    val member_id: String,
    val notes: String? = null,
    val peak_delta: Int? = null,
    val readings: List<StandTestReading>? = null,
    val salt: Boolean? = null,
    val supine_hr: Int? = null,
    val sustained_delta: Int? = null,
    val symptoms: List<String>? = null,
    val taken_at: String,
)

data class StandTestReading(
    val hr: Int,
    val minute: Int,
)

data class StandTestTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class StatData(
    val band: Band? = null,
    val delta: Double? = null,
    val in_range: String? = null,
    val label: String? = null,
    val latest_at: String? = null,
    val n: Int? = null,
    val nutrient_interpretation: FoodNutrientInterpretationOut? = null,
    val previous: Double? = null,
    val previous_n: Int? = null,
    val previous_value2: Double? = null,
    val stat: String,
    val unit: String? = null,
    val value: Double? = null,
    val value2: Double? = null,
)

data class StatTileConfig(
    val compare: String? = null,
    val height: String? = null,
    val id: String,
    val kind: String,
    val ref: SeriesRef,
    val stat: String? = null,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class StepUpOut(
    val expires_at: String,
    val step_up_token: String,
)

data class StepUpPasskeyBeginOut(
    val handle: String,
    val options: Map<String, Any?>,
)

data class StepUpPasskeyBeginRequest(
    val family_id: String,
    val purpose: Any? = null,
)

data class StepUpRequest(
    val attempt_grant: String? = null,
    val credential: Map<String, Any?>? = null,
    val current_password: String? = null,
    val family_id: String,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_handle: String? = null,
    val preauth_nonce: String? = null,
    val purpose: String,
    val totp_code: String? = null,
)

data class StockEventIn(
    val kind: String,
    val quantity: Double,
)

data class StockEventOut(
    val id: String,
    val kind: String,
    val quantity: Double,
    val recorded_at: String,
    val removable: Boolean,
    val unit: String,
)

data class StrictTnoIn(
    val cred_version: Int? = null,
    val family_id: String,
    val has_secret_key: Boolean? = null,
    val opaque_record: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val rebind_blinded_element: String? = null,
    val rebind_ceremony_id: String? = null,
    val rebind_ke1: String? = null,
    val rebind_ke3: String? = null,
    val recovery_hsm_wrapped: String? = null,
    val strict_tno: Boolean? = null,
    val totp_code: String? = null,
    val wrapped_user_keys: String? = null,
    val wrapped_vk_journal: String? = null,
)

data class StrictTnoOut(
    val family_id: String,
    val has_secret_key: Boolean,
    val rebind_ceremony_id: String? = null,
    val rebind_cred_version: Int? = null,
    val rebind_evaluated_element: String? = null,
    val rebind_ke2: String? = null,
    val rebind_server_public_key: String? = null,
    val recovery_escrow_active: Boolean,
    val recovery_escrow_stale: Boolean? = null,
    val strict_tno: Boolean,
    val tokens: Any? = null,
)

data class SummaryTrendOut(
    val basis: String,
    val delta: Double,
    val newer_count: Int,
    val older_count: Int,
)

data class SupplementCatalogCreate(
    val category: String? = null,
    val default_dose: Double? = null,
    val default_unit: String? = null,
    val form: String? = null,
    val kind: String? = null,
    val name: String,
    val unii: String? = null,
)

data class SupplementCatalogItemOut(
    val category: String? = null,
    val default_dose: Double? = null,
    val default_unit: String? = null,
    val form: String? = null,
    val id: String,
    val is_custom: Boolean? = null,
    val kind: String? = null,
    val name: String,
    val source: String? = null,
    val unii: String? = null,
)

data class SupplementCreate(
    val brand: String? = null,
    val confirm_duplicate: Boolean? = null,
    val dose: Double? = null,
    val dose_unit: String? = null,
    val ended_on: String? = null,
    val exclude_from_processing: Boolean? = null,
    val form: String? = null,
    val frequency: String? = null,
    val intake_timing: String? = null,
    val is_course: Boolean? = null,
    val kind: String? = null,
    val member_id: String,
    val name: String,
    val notes: String? = null,
    val nutrients: Map<String, Any?>? = null,
    val prescriber: String? = null,
    val reminder_days_before: Int? = null,
    val reminder_times: List<String>? = null,
    val review_version: String? = null,
    val route: String? = null,
    val schedule: DoseSchedule? = null,
    val source_url: String? = null,
    val started_on: String? = null,
    val storage: String? = null,
    val supplement_class: String? = null,
    val supply: SupplyIn? = null,
    val timing: String? = null,
    val unii_code: String? = null,
    val unii_display: String? = null,
)

data class SupplementImportRequest(
    val max_items: Int? = null,
    val ref: String? = null,
)

data class SupplementIntakeCreate(
    val dose: String? = null,
    val source: String? = null,
    val taken_at: String? = null,
    val taken_on: String? = null,
)

data class SupplementIntakeOut(
    val dose: String? = null,
    val id: String,
    val member_id: String,
    val source: String? = null,
    val supplement_id: String,
    val taken_at: String? = null,
    val taken_on: String,
)

data class SupplementOut(
    val active: Boolean,
    val adherence_30d: Double? = null,
    val adherence_availability: AdherenceAvailabilityOut? = null,
    val brand: String? = null,
    val code_system: String? = null,
    val course_complete: Boolean? = null,
    val days_remaining: Int? = null,
    val dose: Double? = null,
    val dose_unit: String? = null,
    val doses_today: Int? = null,
    val due_today: Boolean? = null,
    val ended_on: String? = null,
    val exclude_from_processing: Boolean? = null,
    val form: String? = null,
    val frequency: String,
    val id: String,
    val intake_timing: String? = null,
    val is_course: Boolean? = null,
    val kind: String? = null,
    val member_id: String,
    val name: String,
    val notes: String? = null,
    val nutrients: Map<String, Any?>? = null,
    val prescriber: String? = null,
    val reminder_event_id: String? = null,
    val reminder_times: List<String>? = null,
    val route: String? = null,
    val schedule: DoseSchedule,
    val schedule_from: String? = null,
    val source_url: String? = null,
    val spans: List<SupplementSpanOut>? = null,
    val started_on: String? = null,
    val storage: String? = null,
    val supplement_class: String? = null,
    val supply: SupplyOut? = null,
    val taken_today: Boolean? = null,
    val target_per_day: Int? = null,
    val timing: String? = null,
    val unii_code: String? = null,
    val unii_display: String? = null,
)

data class SupplementSourceStatusOut(
    val last_error: String? = null,
    val last_import_at: String? = null,
    val last_import_imported: Int? = null,
    val last_import_seen: Int? = null,
    val last_import_skipped: Int? = null,
    val running_progress: Int? = null,
    val schedule: String? = null,
    val source: String,
    val status: String,
    val total_items: Int? = null,
)

data class SupplementSpanOut(
    val ended_on: String? = null,
    val started_on: String,
)

data class SupplementUpdate(
    val active: Boolean? = null,
    val brand: String? = null,
    val confirm_duplicate: Boolean? = null,
    val dose: Double? = null,
    val dose_unit: String? = null,
    val ended_on: String? = null,
    val exclude_from_processing: Boolean? = null,
    val form: String? = null,
    val frequency: String? = null,
    val intake_timing: String? = null,
    val is_course: Boolean? = null,
    val name: String? = null,
    val notes: String? = null,
    val nutrients: Map<String, Any?>? = null,
    val prescriber: String? = null,
    val reminder_days_before: Int? = null,
    val reminder_times: List<String>? = null,
    val review_version: String? = null,
    val route: String? = null,
    val schedule: DoseSchedule? = null,
    val source_url: String? = null,
    val started_on: String? = null,
    val storage: String? = null,
    val supplement_class: String? = null,
    val supply: SupplyIn? = null,
    val timing: String? = null,
    val unii_code: String? = null,
    val unii_display: String? = null,
)

data class SupplyConflictResponse(
    val detail: Any? = null,
)

data class SupplyErrorDetail(
    val code: String,
    val message: String,
)

data class SupplyIn(
    val on_hand: Double? = null,
    val pack_size: Double? = null,
    val per_dose: Double,
    val unit: String,
    val warn_days: Int? = null,
    val warn_left: Double? = null,
)

data class SupplyOut(
    val as_needed: Boolean,
    val as_of: String,
    val beyond_horizon: Boolean,
    val counted_at: String? = null,
    val days_left: Int? = null,
    val enough_until: String? = null,
    val last_refill_at: String? = null,
    val on_hand: Double? = null,
    val pack_size: Double? = null,
    val per_dose: Double,
    val runs_out_on: String? = null,
    val status: String,
    val unit: String,
    val warn_days: Int,
    val warn_left: Double,
)

data class SuppressionOut(
    val component: String? = null,
    val feature: String,
    val message: String? = null,
    val reason: String,
)

data class TargetPromptOut(
    val action: String? = null,
    val code: String? = null,
    val text: String? = null,
)

typealias TaxonomySystem = String // enum: icd10 | snomed | loinc | none

data class ThreadCreate(
    val member_id: String? = null,
    val title: String? = null,
)

data class ThreadDetail(
    val id: String,
    val member_id: String? = null,
    val member_name: String? = null,
    val messages: List<MessageOut>,
    val title: String,
)

data class ThreadRename(
    val title: String,
)

data class ThreadSummary(
    val id: String,
    val member_id: String? = null,
    val member_name: String? = null,
    val message_count: Int,
    val title: String,
    val updated_at: String,
)

data class TileDetail(
    val excluded: Int? = null,
    val have: Int? = null,
    val need: Int? = null,
)

data class TileResult(
    val assessments: List<AssessmentOut>? = null,
    val carb_days: List<CarbDay>? = null,
    val compare: CompareData? = null,
    val correlation: CorrelationData? = null,
    val detail: TileDetail? = null,
    val documents: List<DocumentOut>? = null,
    val doses: List<DoseLogOut>? = null,
    val episodes: List<EpisodeOut>? = null,
    val events: List<EventOut>? = null,
    val glucose_summary: SeriesSummaryOut? = null,
    val intakes: List<SupplementIntakeOut>? = null,
    val kind: String,
    val lab_results: List<LabResultOut>? = null,
    val measurement_summary: SeriesSummaryOut? = null,
    val mood_points: List<MoodPoint>? = null,
    val orthostatic: OrthostaticSummaryOut? = null,
    val reason: String? = null,
    val series: SeriesData? = null,
    val sleep_entries: List<SleepEntryOut>? = null,
    val stat: StatData? = null,
    val status: String,
    val supplements: List<SupplementOut>? = null,
    val tile_id: String,
    val trigger_analysis: TriggerAnalysisOut? = null,
    val window: ResolvedWindow,
)

data class TokenPair(
    val access_token: String,
    val refresh_token: String,
    val token_type: String? = null,
)

data class TreatmentCycleCreate(
    val cycle_length_days: Int,
    val cycles_planned: Int? = null,
    val exclude_from_processing: Boolean? = null,
    val member_id: String,
    val notes: String? = null,
    val regimen: String,
    val started_on: String,
    val status: TreatmentStatus? = null,
)

data class TreatmentCycleOut(
    val created_at: String,
    val cycle_length_days: Int,
    val cycles_planned: Int? = null,
    val exclude_from_processing: Boolean? = null,
    val id: String,
    val member_id: String,
    val notes: String? = null,
    val regimen: String,
    val reminders_event_id: String? = null,
    val started_on: String,
    val status: TreatmentStatus,
)

data class TreatmentCycleUpdate(
    val cycle_length_days: Int? = null,
    val cycles_planned: Int? = null,
    val exclude_from_processing: Boolean? = null,
    val notes: String? = null,
    val regimen: String? = null,
    val started_on: String? = null,
    val status: TreatmentStatus? = null,
)

typealias TreatmentStatus = String // enum: active | completed | paused | stopped

data class TreeEdge(
    val from_member_id: String,
    val relation_type: RelationType,
    val to_member_id: String,
)

data class TreeNode(
    val birth_date: String? = null,
    val birth_year: Int? = null,
    val blood_type: String? = null,
    val deceased_on: String? = null,
    val deceased_on_approximate: Boolean? = null,
    val degree: Int? = null,
    val display_name: String,
    val generation: Int? = null,
    val has_photo: Boolean? = null,
    val id: String,
    val is_deceased: Boolean,
    val is_self: Boolean,
    val journal_sealed: Boolean? = null,
    val journal_visibility: JournalVisibility? = null,
    val linked_unit_name: String? = null,
    val photo_scan_status: ScanStatus? = null,
    val relation: String? = null,
    val relationship_label: String? = null,
    val sex: BiologicalSex? = null,
    val sleep_target_min: Int? = null,
    val user_id: String? = null,
)

data class TreeRepresentation(
    val family_id: String,
    val has_photo: Boolean? = null,
    val is_self: Boolean,
    val member_id: String,
)

data class TreeResponse(
    val edges: List<TreeEdge>,
    val nodes: List<TreeNode>,
    val root_member_id: String,
)

data class TriggerAnalysisOut(
    val attacks_logged: Int,
    val attacks_needed: Int,
    val change_at: String? = null,
    val change_label: String? = null,
    val findings: List<TriggerFindingOut>? = null,
    val measurement_excluded_unconvertible: Int? = null,
    val mode: String? = null,
    val pack: String,
    val status: String,
    val window_days: Int,
)

data class TriggerFindingOut(
    val after: Double? = null,
    val before: Double? = null,
    val ci_high: Double? = null,
    val ci_low: Double? = null,
    val delta: Double? = null,
    val direction: String,
    val feature: String,
    val label: String,
    val n_attacks_with_data: Int? = null,
    val n_case_exposed: Int? = null,
    val odds_ratio: Double? = null,
    val p_value: Double? = null,
    val tier: String,
)

data class TriggersTileConfig(
    val height: String? = null,
    val id: String,
    val kind: String,
    val pack: String,
    val title: String? = null,
    val width: String? = null,
    val window: HubWindow? = null,
)

data class TrustedSenderCreate(
    val address: String,
)

data class TrustedSenderOut(
    val address: String,
    val confirmed: Boolean,
    val created_at: String,
    val id: String,
    val origin: String,
)

data class TwoFACodeRequest(
    val attempt_grant: String? = null,
    val code: String,
    val current_password: String? = null,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val preauth_nonce: String? = null,
)

data class TwoFADisableResponse(
    val session: Any? = null,
)

data class TwoFAEnableRequest(
    val attempt_grant: String? = null,
    val code: String,
    val current_password: String,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val preauth_nonce: String? = null,
)

data class TwoFAEnableResponse(
    val recovery_codes: List<String>,
    val recovery_generation: String,
    val session: Any? = null,
)

data class TwoFARecoveryAcknowledgeRequest(
    val recovery_generation: String,
    val saved: Boolean,
)

data class TwoFASetupRequest(
    val attempt_grant: String? = null,
    val current_password: String? = null,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val preauth_nonce: String? = null,
    val totp_code: String? = null,
)

data class TwoFASetupResponse(
    val secret: String,
    val uri: String,
)

data class TwoFAStatus(
    val enabled: Boolean,
    val recovery_acknowledged: Boolean,
    val recovery_codes_remaining: Int,
)

data class TwoFAVerifyRequest(
    val attempt_grant: String? = null,
    val challenge: String,
    val code: String,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val preauth_nonce: String? = null,
)

data class TwofaChallengeOut(
    val challenge: String,
    val totp_required: Boolean? = null,
)

data class UnitCreate(
    val attempt_grant: String? = null,
    val name: String,
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val passkey_assertion: Map<String, Any?>? = null,
    val passkey_handle: String? = null,
    val password: String? = null,
    val preauth_nonce: String? = null,
    val totp_code: String? = null,
)

data class UnitCreated(
    val id: String,
    val is_personal: Boolean,
    val name: String,
    val pending_role: Role? = null,
    val recovery_code: String,
    val recovery_message: String? = null,
    val role: Role,
)

data class UnitOut(
    val id: String,
    val is_personal: Boolean,
    val name: String,
    val pending_role: Role? = null,
    val role: Role,
)

data class UnitUpdate(
    val caregiver_digest_enabled: Boolean? = null,
    val default_private: Boolean? = null,
    val digest_email_enabled: Boolean? = null,
    val hide_past_reminders: Boolean? = null,
    val name: String? = null,
    val nutrition_units: NutritionUnits? = null,
    val preferred_taxonomy: TaxonomySystem? = null,
)

data class UpperLimitAssessmentOut(
    val amount: Double? = null,
    val basis: String,
    val reason: String,
    val reference: NutrientUpperReferenceOut? = null,
    val status: String,
)

data class UrgentMedicalResourcesOut(
    val country: String? = null,
    val emergency_action: String,
    val fallback_emergency_action: String,
    val version: Int,
)

data class UsageOut(
    val archive_import_enabled: Boolean? = null,
    val billing_enabled: Boolean? = null,
    val cancel_at_period_end: Boolean? = null,
    val caregiver_digest_enabled: Boolean? = null,
    val current_period_end: String? = null,
    val default_private: Boolean? = null,
    val digest_email_enabled: Boolean? = null,
    val hide_past_reminders: Boolean? = null,
    val member_seats: Int? = null,
    val members_used: Int,
    val nutrition_units: NutritionUnits? = null,
    val plan: String? = null,
    val plan_status: String? = null,
    val plan_summary: UsagePlanSummaryOut? = null,
    val preferred_taxonomy: TaxonomySystem,
    val storage_quota_bytes: Int? = null,
    val storage_used_bytes: Int,
    val trial_ends_at: String? = null,
    val user_seats: Int? = null,
    val users_used: Int? = null,
)

data class UsagePlanSummaryOut(
    val display_name: String,
    val excluded_features: List<PlanFeatureOut>,
    val included_features: List<PlanFeatureOut>,
    val manage_available: Boolean,
    val mode: String,
    val upgrade_available: Boolean,
)

data class ValidationError(
    val ctx: Map<String, Any?>? = null,
    val input: Any? = null,
    val loc: List<Any>,
    val msg: String,
    val type: String,
)

data class ValidationErrorResponse(
    val detail: Any? = null,
)

data class ValidationIssue(
    val ctx: Map<String, Any?>? = null,
    val loc: List<Any>,
    val msg: String,
    val type: String,
)

data class VaultEpochOut(
    val epoch: Map<String, Any?>,
    val pub_recovery: String? = null,
    val recovery_escrow_enabled: Boolean? = null,
    val tno_mode: String? = null,
)

data class VaultKeysOut(
    val demo_bundles: List<DemoVaultBundleOut>? = null,
    val family_keys: List<FamilyMemberKeyOut>? = null,
    val has_secret_key: Boolean,
    val pending_family_keys: List<PendingFamilyKeyOut>? = null,
    val pub_user_kem: String? = null,
    val pub_user_sign: String? = null,
    val user_id: String,
    val vault_epoch: Map<String, Any?>,
    val wrapped_user_keys: String? = null,
    val wrapped_vk_journal: String? = null,
)

data class VerificationSentOut(
    val status: String? = null,
)

data class VerifySignupRequest(
    val code: String,
    val email: String,
    val password: String? = null,
)

data class VoiceAction(
    val activity_type: String? = null,
    val candidates: List<VoiceIntentCandidate>? = null,
    val confidence: Double,
    val custom_metric: String? = null,
    val distance_m: Double? = null,
    val dose_amount: Double? = null,
    val dose_kind: String? = null,
    val dose_name: String? = null,
    val dose_unit: String? = null,
    val duration_min: Int? = null,
    val food_items: List<VoiceFoodItem>? = null,
    val intake_dose: String? = null,
    val journal_tags: List<String>? = null,
    val journal_text: String? = null,
    val kind: String,
    val meal: String? = null,
    val member_id: String,
    val member_name: String,
    val metric_type: MetricType? = null,
    val mood: Int? = null,
    val night_of: String? = null,
    val occurred_at: String? = null,
    val ongoing: Boolean? = null,
    val reason: String? = null,
    val severity: Int? = null,
    val spoken_count: Int? = null,
    val summary: String,
    val supplement_id: String? = null,
    val supplement_name: String? = null,
    val symptom_kind: String? = null,
    val unit: String? = null,
    val value: Double? = null,
    val value2: Double? = null,
)

data class VoiceApplyBatch(
    val actions: List<VoiceApplyRequest>,
)

data class VoiceApplyBatchOut(
    val idempotent_replay: Boolean? = null,
    val results: List<VoiceApplyOut>,
)

data class VoiceApplyOut(
    val created_id: String? = null,
    val created_ids: List<String>? = null,
    val kind: String,
    val resource: String,
    val summary: String,
)

data class VoiceApplyRequest(
    val activity_type: String? = null,
    val custom_metric: String? = null,
    val distance_m: Double? = null,
    val dose_amount: Double? = null,
    val dose_kind: String? = null,
    val dose_name: String? = null,
    val dose_unit: String? = null,
    val duration_min: Int? = null,
    val encrypted_text: String? = null,
    val food_items: List<VoiceFoodItemIn>? = null,
    val intake_dose: String? = null,
    val journal_expected_updated_at: String? = null,
    val journal_tags: List<String>? = null,
    val journal_text: String? = null,
    val kind: String,
    val meal: String? = null,
    val member_id: String,
    val metric_type: MetricType? = null,
    val mood: Int? = null,
    val night_of: String? = null,
    val notes: String? = null,
    val occurred_at: String? = null,
    val ongoing: Boolean? = null,
    val severity: Int? = null,
    val supplement_id: String? = null,
    val supplement_name: String? = null,
    val symptom_kind: String? = null,
    val taken_on: String? = null,
    val tz: String? = null,
    val unit: String? = null,
    val value: Double? = null,
    val value2: Double? = null,
)

data class VoiceFoodItem(
    val confidence: Double? = null,
    val matched_catalog_id: String? = null,
    val name: String,
    val nutrients: Map<String, Any?>? = null,
    val quantity: Double? = null,
    val raw_text: String? = null,
    val serving_unit: String? = null,
)

data class VoiceFoodItemIn(
    val confidence: Double? = null,
    val name: String,
    val nutrients: Map<String, Any?>,
    val quantity: Double? = null,
    val serving_unit: String? = null,
)

data class VoiceIntentCandidate(
    val intake_dose: String? = null,
    val name: String,
    val supplement_id: String,
)

data class VoiceIntentOut(
    val actions: List<VoiceAction>? = null,
    val activity_type: String? = null,
    val candidates: List<VoiceIntentCandidate>? = null,
    val confidence: Double,
    val custom_metric: String? = null,
    val distance_m: Double? = null,
    val dose_amount: Double? = null,
    val dose_kind: String? = null,
    val dose_name: String? = null,
    val dose_unit: String? = null,
    val duration_min: Int? = null,
    val food_items: List<VoiceFoodItem>? = null,
    val intake_dose: String? = null,
    val journal_tags: List<String>? = null,
    val journal_text: String? = null,
    val kind: String,
    val meal: String? = null,
    val member_id: String,
    val member_name: String,
    val metric_type: MetricType? = null,
    val mood: Int? = null,
    val night_of: String? = null,
    val occurred_at: String? = null,
    val ongoing: Boolean? = null,
    val reason: String? = null,
    val severity: Int? = null,
    val spoken_count: Int? = null,
    val summary: String,
    val supplement_id: String? = null,
    val supplement_name: String? = null,
    val symptom_kind: String? = null,
    val tier: String? = null,
    val transcript: String,
    val unit: String? = null,
    val value: Double? = null,
    val value2: Double? = null,
)

data class VoiceIntentRequest(
    val alternatives: List<String>? = null,
    val member_id: String? = null,
    val text: String,
    val tz: String? = null,
)

data class VoiceTranscribeOut(
    val text: String,
)

data class WeekdayStat(
    val mean: Double,
    val n: Int,
    val weekday: Int,
)

data class WeightGoalOut(
    val active: Boolean? = null,
    val member_id: String,
    val start_date: String? = null,
    val start_value: Double? = null,
    val target_date: String? = null,
    val target_value: Double,
    val unit: String? = null,
    val updated_at: String? = null,
)

data class WeightGoalUpdate(
    val active: Boolean? = null,
    val start_date: String? = null,
    val start_value: Double? = null,
    val target_date: String? = null,
    val target_value: Double,
    val unit: String? = null,
)

data class WorkoutExerciseIn(
    val catalog_item_id: String? = null,
    val measurement_type: String? = null,
    val name: String,
    val note: String? = null,
    val rest_seconds: Int? = null,
    val sets: List<WorkoutSetIn>? = null,
    val superset_group: Int? = null,
)

data class WorkoutExerciseOut(
    val catalog_item_id: String? = null,
    val id: String,
    val measurement_type: String? = null,
    val name: String,
    val note: String? = null,
    val rest_seconds: Int? = null,
    val sets: List<WorkoutSetOut>? = null,
    val superset_group: Int? = null,
)

data class WorkoutGoalOut(
    val max_hr_override: Int? = null,
    val member_id: String,
    val resting_hr: Int? = null,
    val weekly_active_minutes_target: Int? = null,
    val weekly_distance_m_target: Int? = null,
    val weekly_sessions_target: Int? = null,
    val weekly_sets_target: Int? = null,
)

data class WorkoutGoalUpdate(
    val max_hr_override: Int? = null,
    val resting_hr: Int? = null,
    val weekly_active_minutes_target: Int? = null,
    val weekly_distance_m_target: Int? = null,
    val weekly_sessions_target: Int? = null,
    val weekly_sets_target: Int? = null,
)

data class WorkoutPlanCreate(
    val days: List<WorkoutPlanDay>? = null,
    val member_id: String? = null,
    val name: String,
    val notes: String? = null,
)

data class WorkoutPlanDay(
    val label: String,
    val routine_id: String? = null,
)

data class WorkoutPlanOut(
    val days: List<WorkoutPlanDay>? = null,
    val id: String,
    val member_id: String? = null,
    val name: String,
    val notes: String? = null,
)

data class WorkoutRouteOut(
    val points: List<RoutePoint>? = null,
)

data class WorkoutSessionCreate(
    val activity_type: String? = null,
    val class_name: String? = null,
    val duration_min: Double? = null,
    val ended_at: String? = null,
    val exercises: List<WorkoutExerciseIn>? = null,
    val instructor: String? = null,
    val member_id: String,
    val notes: String? = null,
    val performed_on: String,
    val route: List<RoutePoint>? = null,
    val source: String? = null,
    val source_app: String? = null,
    val started_at: String? = null,
    val status: String? = null,
    val studio: String? = null,
    val title: String? = null,
)

data class WorkoutSessionOut(
    val activity_type: String,
    val avg_hr: Int? = null,
    val break_count: Int? = null,
    val calories: Double? = null,
    val class_name: String? = null,
    val duration_min: Double? = null,
    val elapsed_seconds: Int? = null,
    val elevation_gain_m: Double? = null,
    val elevation_loss_m: Double? = null,
    val ended_at: String? = null,
    val exercises: List<WorkoutExerciseOut>? = null,
    val external_id: String? = null,
    val has_route: Boolean? = null,
    val id: String,
    val instructor: String? = null,
    val max_hr: Int? = null,
    val member_id: String,
    val moving_seconds: Int? = null,
    val notes: String? = null,
    val performed_on: String,
    val position: Int? = null,
    val source: String? = null,
    val source_app: String? = null,
    val started_at: String? = null,
    val status: String,
    val studio: String? = null,
    val title: String? = null,
    val total_distance_m: Double? = null,
    val tz_offset_min: Int? = null,
)

data class WorkoutSetIn(
    val completed: Boolean? = null,
    val distance_m: Double? = null,
    val duration_seconds: Int? = null,
    val note: String? = null,
    val reps: Int? = null,
    val rir: Int? = null,
    val rpe: Double? = null,
    val set_type: String? = null,
    val weight: Double? = null,
)

data class WorkoutSetOut(
    val completed: Boolean? = null,
    val distance_m: Double? = null,
    val duration_seconds: Int? = null,
    val id: String,
    val note: String? = null,
    val reps: Int? = null,
    val rir: Int? = null,
    val rpe: Double? = null,
    val set_type: String? = null,
    val weight: Double? = null,
)

typealias app__models__measurement__SourceKind = String // enum: google_health | apple_health | device | file_import | other

typealias app__schemas__record_explanations__SourceKind = String // enum: record | document | lab_panel | supplement
