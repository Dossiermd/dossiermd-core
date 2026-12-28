package com.dossiermd.data

import com.google.gson.annotations.SerializedName

/**
 * Wire models for the DossierMD API (Gson). Mirror the FastAPI schemas in
 * `app/schemas/__init__.py`. Timestamps are ISO-8601 strings (the API's format);
 * nullable where the server may omit them. Gson maps snake_case field names
 * directly (no annotations needed since names match).
 * Unchosen create privacy stays null/omitted; explicit toggles survive. Twins:
 * iOS ApiModelsClinical/Nutrition/Lifestyle and web lib/api.ts. Record/supplement
 * omission uses app/services/private_egress.py creation_private; genetics stays private.
 */

// TWIN: iOS Data/ApiModelsCore.swift PasswordPolicyErrorOut; every OpenAPI 422 alternative.
data class PasswordPolicyDetail(val code: String, val field: String, val message: String)
data class AccountPolicyChangedDetail(val code: String, val message: String)
data class ValidationIssue(
    val loc: List<com.google.gson.JsonElement>,
    val msg: String,
    val type: String,
    val ctx: Map<String, com.google.gson.JsonElement>? = null,
)

@com.google.gson.annotations.JsonAdapter(PasswordPolicyErrorDetailAdapter::class)
sealed class PasswordPolicyErrorDetail {
    data class Policy(val value: PasswordPolicyDetail) : PasswordPolicyErrorDetail()
    data class AccountPolicy(val value: AccountPolicyChangedDetail) : PasswordPolicyErrorDetail()
    data class Message(val value: String) : PasswordPolicyErrorDetail()
    data class Validation(val issues: List<ValidationIssue>) : PasswordPolicyErrorDetail()
}

data class PasswordPolicyErrorOut(val detail: PasswordPolicyErrorDetail)

class PasswordPolicyErrorDetailAdapter : com.google.gson.JsonDeserializer<PasswordPolicyErrorDetail>,
    com.google.gson.JsonSerializer<PasswordPolicyErrorDetail> {
    override fun deserialize(json: com.google.gson.JsonElement, type: java.lang.reflect.Type,
        context: com.google.gson.JsonDeserializationContext): PasswordPolicyErrorDetail =
        when {
            json.isJsonArray -> PasswordPolicyErrorDetail.Validation(json.asJsonArray.map {
                context.deserialize<ValidationIssue>(it, ValidationIssue::class.java)
            })
            json.isJsonPrimitive && json.asJsonPrimitive.isString -> PasswordPolicyErrorDetail.Message(json.asString)
            json.asJsonObject.get("code")?.asString in setOf(
                "password_too_common", "password_contains_context", "password_length",
            ) -> PasswordPolicyErrorDetail.Policy(context.deserialize(json, PasswordPolicyDetail::class.java))
            else -> PasswordPolicyErrorDetail.AccountPolicy(context.deserialize(json, AccountPolicyChangedDetail::class.java))
        }

    override fun serialize(src: PasswordPolicyErrorDetail, type: java.lang.reflect.Type,
        context: com.google.gson.JsonSerializationContext): com.google.gson.JsonElement = when (src) {
            is PasswordPolicyErrorDetail.Policy -> context.serialize(src.value)
            is PasswordPolicyErrorDetail.AccountPolicy -> context.serialize(src.value)
            is PasswordPolicyErrorDetail.Message -> context.serialize(src.value)
            is PasswordPolicyErrorDetail.Validation -> context.serialize(src.issues)
        }
}

// TWIN: iOS ApiModelsNutrition.swift; dose/class refusals and pre-existing string/list 422s.
data class RegimenClassInvalidDetail(val code: String)
data class RegimenDoseInvalidDetail(val code: String, val message: String)
// ↔ iOS Data/ApiModelsNutrition.swift; review fields are request-only.
data class RegimenDuplicateCandidate(
    val id: String, val member_id: String, val kind: String, val name: String,
    val dose: Double? = null, val dose_unit: String? = null, val is_course: Boolean = false,
    val started_on: String? = null, val ended_on: String? = null,
)
data class RegimenDuplicateReviewDetail(
    val code: String, val message: String, val member_id: String, val kind: String,
    val candidates: List<RegimenDuplicateCandidate> = emptyList(), val review_version: String? = null,
)
data class RegimenIntentChangedDetail(val code: String, val resource_id: String, val member_id: String)
data class RegimenConflictResponse(val detail: com.google.gson.JsonElement)
data class IntakeRegimenConflictResponse(val detail: com.google.gson.JsonElement)
data class IntakeRegimenValidationResponse(val detail: com.google.gson.JsonElement)
data class RegimenClassInvalidResponse(val detail: com.google.gson.JsonElement)

data class LoginRequest(val email: String, val password: String, val preauth_nonce: String? = null, val attempt_grant: String? = null)

// TWIN: ios Data/ApiModelsCore.swift.
@com.google.gson.annotations.JsonAdapter(NativeCredentialResponseAdapter::class)
data class TokenPair(
    val access_token: String,
    val refresh_token: String,
    val token_type: String = "bearer",
    val session_id: String? = null,
    val refresh_generation: Long? = null,
    val session_expires_at: String? = null,
    val idle_expires_at: String? = null,
    val transport: String? = null,
) {
    override fun toString() = "TokenPair([redacted])"
}

// TWIN: ios/DossierMD/Data/ApiModelsCore.swift; app/schemas/sessions.py.
data class NativeSessionOut(
    val access_token: String,
    val refresh_token: String,
    val session_id: String,
    val refresh_generation: Long,
    val session_expires_at: String,
    val idle_expires_at: String,
    val transport: String? = null,
    val token_type: String? = null,
)

data class BrowserSessionOut(
    val access_token: String,
    val session_id: String,
    val refresh_generation: Long,
    val session_expires_at: String,
    val idle_expires_at: String,
    val transport: String? = null,
    val token_type: String? = null,
)

data class NativeRefreshRequest(val refresh_token: String, val request_id: String, val change_id: String? = null)
data class BrowserRefreshRequest(val request_id: String, val change_id: String? = null)

// Additive browser/flow contracts; optional discriminators tolerate older servers.
data class BrowserContextRead(
    val action: String,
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

data class BrowserLogoutRequest(
    val context_id: String,
    val operation_id: String,
    val target_epoch: Long,
)

data class SessionErrorDetail(
    val code: String,
    val message: String,
)

data class SessionErrorOut(
    val detail: SessionErrorDetail,
)

data class LegacySessionErrorOut(
    val detail: String,
)

data class SessionValidationItem(
    val loc: List<Any>,
    val msg: String,
    val type: String,
)

data class LegacySessionValidationOut(
    val detail: List<SessionValidationItem>,
)

data class TwofaChallengeOut(
    val challenge: String,
    val totp_required: Boolean? = null,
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

data class EmailNonIssuingOut(
    val email: String,
    val purpose: String,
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

/** Login outcome: tokens when no 2FA, else `totp_required` + a `challenge` for the OTP step. */
@com.google.gson.annotations.JsonAdapter(NativeCredentialResponseAdapter::class)
data class LoginResult(
    val access_token: String? = null,
    val refresh_token: String? = null,
    val token_type: String = "bearer",
    val totp_required: Boolean = false,
    val passkey_required: Boolean = false,
    val challenge: String? = null,
    val session_id: String? = null,
    val refresh_generation: Long? = null,
    val session_expires_at: String? = null,
    val idle_expires_at: String? = null,
    val transport: String? = null,
) {
    override fun toString() = "LoginResult([redacted])"
}

// The second login step on an account whose only factor is a passkey.
// TWIN: iOS Data/ApiModelsCore.swift. Memory only: a challenge is a credential.
class PasskeyFactorBeginRequest(val challenge: String) {
    override fun toString() = "PasskeyFactorBeginRequest([redacted])"
}
class PasskeyFactorOptionsOut(val handle: String, val options: com.google.gson.JsonObject) {
    override fun toString() = "PasskeyFactorOptionsOut([redacted])"
}
class PasskeyFactorCompleteRequest(val challenge: String, val handle: String, val credential: com.google.gson.JsonObject) {
    override fun toString() = "PasskeyFactorCompleteRequest([redacted])"
}

// Passkey management. TWIN: iOS Data/ApiModelsCore.swift.
data class PasskeyOut(val id: String, val name: String, val created_at: String, val last_used_at: String? = null)

class PasskeyRegisterCompleteRequest(val credential: com.google.gson.JsonObject, val name: String) {
    override fun toString() = "PasskeyRegisterCompleteRequest([redacted])"
}

data class TwoFASetupResponse(val secret: String, val uri: String)
data class TwoFACodeRequest(val code: String, val preauth_nonce: String? = null, val attempt_grant: String? = null, val current_password: String? = null, val change_id: String? = null)
data class TwoFAEnableRequest(val code: String, val current_password: String, val preauth_nonce: String? = null, val attempt_grant: String? = null, val change_id: String? = null)
// TWIN: iOS Data/ApiModelsCore.swift. Missing additive fields mean unknown on old servers.
data class TwoFAEnableResponse(
    val recovery_codes: List<String> = emptyList(),
    val recovery_generation: String? = null,
    // The caller's replacement session, published by the credential-change fence.
    val session: TokenPair? = null,
) {
    override fun toString() = "TwoFAEnableResponse([redacted])"
}
data class TwoFASetupRequest(
    val current_password: String? = null,
    val totp_code: String? = null,
    val preauth_nonce: String? = null,
    val attempt_grant: String? = null,
) {
    override fun toString() = "TwoFASetupRequest([redacted])"
}
// The caller's replacement session.
data class TwoFADisableResponse(val session: TokenPair? = null) {
    override fun toString() = "TwoFADisableResponse([redacted])"
}
data class TwoFARecoveryAcknowledgeRequest(val recovery_generation: String, val saved: Boolean)
data class TwoFAVerifyRequest(val challenge: String, val code: String, val preauth_nonce: String? = null, val attempt_grant: String? = null)
data class TwoFAStatus(
    val enabled: Boolean = false,
    val recovery_acknowledged: Boolean? = null,
    val recovery_codes_remaining: Int? = null,
    val has_passkey: Boolean? = null,
)

/** Short-lived, stream-only credential for opening the SSE stream (POST /events/ticket) —
 *  keeps the access token out of the query string / proxy logs. */
data class SseTicket(val ticket: String)

/** Result of a password login: a ready session, or a 2FA challenge to complete. */
sealed class LoginOutcome {
    data class Ok(val session: Session) : LoginOutcome()
    data class Totp(val challenge: String) : LoginOutcome()
    data class Passkey(val challenge: String) : LoginOutcome()
}

/** One signed-in install of the app (GET /me/devices). `current` marks the device making
 *  the call (matched by its X-Device-Id header). */
data class DeviceOut(
    val id: String,
    val label: String,
    val platform: String? = null, // "web" | "android" | "ios"; null = unknown
    val created_at: String,
    val last_seen_at: String,
    val last_ip: String? = null,
    val ip_source: String? = null,
    val os_name: String? = null,
    val browser_name: String? = null,
    val current: Boolean? = null,
)

/** A personal API key for the public developer API. `token` is the raw key, returned
 *  once at creation and null on list. */
data class ApiScopeOut(val key: String, val description: String)

/** A body that names the family whose keys its request needs, because the path names none: a new
 *  API key or AI assistant connection wraps them. Read by [addressedFamilyId].
 *  TWIN: web lib/api.ts `familyIdOverride` ↔ iOS ApiService.swift `keysOf`. */
interface NamesFamily { val family_id: String? }

// TWIN: iOS Data/ApiModelsCore.swift ApiTokenCreate.encode. Never is explicit JSON null.
@com.google.gson.annotations.JsonAdapter(ApiTokenCreateAdapter::class)
data class ApiTokenCreate(
    val name: String,
    val current_password: String,
    override val family_id: String? = null,
    val scopes: List<String> = listOf("read"),
    val read_only: Boolean = true,
    val expires_in: String? = "90d",
    val totp_code: String? = null,
    val preauth_nonce: String? = null,
    val attempt_grant: String? = null,
    val passkey_handle: String? = null,
    val passkey_assertion: com.google.gson.JsonObject? = null,
    val write_only: Boolean? = null,
) : NamesFamily {
    override fun toString() = "ApiTokenCreate([redacted])"
}

/** Only this request writes null expiry; ordinary optional fields retain Gson's omission. */
class ApiTokenCreateAdapter : com.google.gson.TypeAdapterFactory {
    override fun <T> create(gson: com.google.gson.Gson, type: com.google.gson.reflect.TypeToken<T>): com.google.gson.TypeAdapter<T>? {
        if (type.rawType != ApiTokenCreate::class.java) return null
        val delegate = gson.getDelegateAdapter(this, type)
        val jsonAdapter = gson.getAdapter(com.google.gson.JsonElement::class.java)
        return object : com.google.gson.TypeAdapter<T>() {
            override fun read(input: com.google.gson.stream.JsonReader): T = delegate.read(input)
            override fun write(output: com.google.gson.stream.JsonWriter, value: T) {
                val json = delegate.toJsonTree(value).asJsonObject
                for (key in listOf("family_id", "write_only", "totp_code", "preauth_nonce", "attempt_grant", "passkey_handle", "passkey_assertion")) {
                    if (json[key]?.isJsonNull == true) json.remove(key)
                }
                val serializeNulls = output.serializeNulls
                output.serializeNulls = true
                try { jsonAdapter.write(output, json) }
                finally { output.serializeNulls = serializeNulls }
            }
        }.nullSafe()
    }
}

// --- AI assistants (patient MCP connector; Settings → Advanced → AI assistants) ---
// TWIN: iOS Data/ApiModelsCore.swift; web Schemas["Mcp…"]. GET /me/mcp, POST /me/mcp/tokens,
// DELETE /me/mcp/grants/{id}.

data class McpGrantOut(
    val id: String,
    val family_id: String,
    val family_name: String,
    val name: String,
    val client_name: String? = null,
    val redirect_host: String? = null,
    val scope: String, // read | write
    val kind: String, // oauth | connector
    val created_at: String,
    val last_used_at: String? = null,
    val expires_at: String? = null,
)

data class McpOverviewOut(
    val available: Boolean,
    val endpoint_url: String,
    val grants: List<McpGrantOut> = emptyList(),
)

data class McpTokenCreate(
    override val family_id: String,
    val name: String,
    val scope: String = "read",
    val expires_in: String = "90d", // 30d | 90d | 365d
) : NamesFamily

/** The raw `dmc_` token is shown once; it never reaches a log through this DTO's toString. */
data class McpTokenCreatedOut(
    val grant: McpGrantOut,
    val token: String,
) {
    override fun toString() = "McpTokenCreatedOut(grant=$grant, token=[redacted])"
}

data class ApiTokenOut(
    val id: String,
    val name: String,
    val family_id: String,
    val scopes: List<String> = emptyList(),
    val read_only: Boolean = false,
    val last_four: String,
    val token: String? = null,
    val expires_at: String? = null,
    val revoked_at: String? = null,
    val last_used_at: String? = null,
    val created_at: String,
)

/** Per-day request counts for one API key (GET /me/api-tokens/{id}/usage). */
data class ApiUsageOut(
    val key_id: String,
    val points: List<ApiUsagePoint> = emptyList(),
)

data class ApiUsagePoint(
    val day: String, // YYYY-MM-DD
    val requests: Int = 0,
    val errors: Int = 0,
)

data class UnitDto(
    val id: String,
    val name: String,
    val is_personal: Boolean = false,
    // Null when the payload has no "role". Callers default to "member" (fail open, not viewer).
    val role: String? = null,
    val pending_role: String? = null,
)

/** Partial update of a unit (only non-null fields are changed server-side). */
data class UnitUpdate(
    val name: String? = null,
    val preferred_taxonomy: String? = null,
    val default_private: Boolean? = null,
    val nutrition_units: String? = null,
    val hide_past_reminders: Boolean? = null,
    val caregiver_digest_enabled: Boolean? = null,
    val digest_email_enabled: Boolean? = null,
)

data class SharedFamilyChoice(
    val family_id: String,
    val stays: String, // "everything" | "placeholder" | "placeholder_hereditary" | "nothing"
    val new_owner_user_id: String? = null,
    val accept_no_owner: Boolean = false,
)

data class OwnerCandidate(
    val user_id: String,
    val display_name: String,
    val pending_role: String? = null,
)

data class ClosePreviewFamily(
    val family_id: String,
    val name: String,
    val members: Int,
    val records: Int,
    val documents: Int,
)

data class ClosePreviewShared(
    val family_id: String,
    val name: String,
    val is_last_owner: Boolean,
    val left_without_owner: Boolean = false,
    val candidates: List<OwnerCandidate>,
)

data class ClosePreviewOut(
    val erase: List<ClosePreviewFamily>,
    val shared: List<ClosePreviewShared>,
)

/** Close the signed-in account, choosing what happens to data shared with relatives. */
data class CloseAccountRequest(
    val confirm: Boolean = true,
    val shared_data: String = "revoke", // "revoke" | "keep"
    // Required for every account closure (400 password_required if omitted).
    // Missing choices retain everything for older clients; credentials stay nullable for refusal.
    val password: String? = null,
    val totp_code: String? = null,
    val shared_families: List<SharedFamilyChoice>? = null,
    val preauth_nonce: String? = null,
    val attempt_grant: String? = null,
    val passkey_handle: String? = null,
    val passkey_assertion: com.google.gson.JsonObject? = null,
) {
    override fun toString() = "CloseAccountRequest([redacted])"
}

data class CloseAccountResponse(
    val closed: Boolean = false,
    val shared_data: String = "revoke",
    val shares_revoked: Int = 0,
    val families_erased: Int = 0,
    val request_id: String? = null,
)

data class ErasureAcceptedOut(
    val request_id: String,
)

data class LeaveFamilyRequest(
    val stays: String, // "everything" | "placeholder" | "placeholder_hereditary" | "nothing"
    val take_copy: Boolean = false,
    val new_owner_user_id: String? = null,
    val accept_no_owner: Boolean = false,
    val password: String,
    val totp_code: String? = null,
    val preauth_nonce: String? = null,
    val attempt_grant: String? = null,
    val passkey_handle: String? = null,
    val passkey_assertion: com.google.gson.JsonObject? = null,
) {
    override fun toString() = "LeaveFamilyRequest([redacted])"
}

data class LeaveFamilyOut(
    val new_family_id: String? = null,
    val request_id: String? = null,
    val copy_family_id: String? = null,
    val recovery_code: String? = null,
)

// Whole-family erasure (crypto-shred) — K20. Distinct from CloseAccountRequest: this
// deletes the FAMILY itself, immediately and irreversibly (not the login).
data class FamilyErasePreviewOut(
    val members: Int,
    val logins_affected: Int,
    val records: Int,
    val documents: Int,
    val shares_revoked: Int,
)

data class FamilyEraseRequest(
    val password: String,
    val totp_code: String? = null,
    val confirm: String, // must be the literal string "DELETE",
    val preauth_nonce: String? = null,
    val attempt_grant: String? = null,
    val passkey_handle: String? = null,
    val passkey_assertion: com.google.gson.JsonObject? = null,
) {
    override fun toString() = "FamilyEraseRequest([redacted])"
}

data class FamilyEraseOut(
    val erased: Boolean = true,
    // Set when the erasing owner had no other family left afterwards: a fresh, empty
    // personal unit was created for them in the same transaction ("no family-less
    // accounts") — switch to it without a re-login. Its recovery phrase is NOT
    // surfaced here; Settings -> Security -> reissue covers it.
    val new_family_id: String? = null,
    val request_id: String? = null,
)

data class ErasureRequestOut(
    val id: String,
    val scope: String,
    val status: String,
    val accepted_at: String,
    val completed_at: String? = null,
)

data class Me(
    val id: String,
    val email: String,
    val display_name: String,
    val is_superuser: Boolean = false,
    val country: String? = null,
    val timezone: String? = null, // preferred IANA timezone (account default for display)
    val date_style: String? = null, // null = legacy Automatic; twin: iOS ApiModelsCore.swift
    val time_style: String? = null, // independent clock style; null = Automatic
    val temperature_unit: String? = null, // "c" | "f"; null = °C
    val unit_system: String? = null, // "metric" | "imperial"; null = metric (synced across devices)
    // Feature keys the user hid from their own nav (personal preference, synced). Client shows a
    // feature iff its operator flag is on AND its key isn't here; hiding never gates the backend.
    val hidden_features: List<String> = emptyList(),
    // Starred condition hubs (record ids) — the nav's quick-access list, synced like
    // hidden_features (Android favourites UI is a recorded follow-up).
    val favorite_hubs: List<String> = emptyList(),
    // Onboarding progress per step key ("welcome"/"nutrition"/… → "done"|"skipped"; an absent key
    // means not started). Synced across devices via the `profile` realtime event; PATCH /me MERGES
    // it (marking one step never wipes another). The generated reference types this loosely
    // (Map<String, Any?>); we narrow to strings — the server only ever persists "done"/"skipped".
    val onboarding: Map<String, String> = emptyMap(),
    // What the user wants from the app (welcome-wizard goal gate): a subset of condition / family /
    // documents / everyday in that fixed order. PATCH /me replaces the whole list. Null in a
    // /me from an older server or a vault written before this field existed. Read it
    // with `.orEmpty()` (iOS: @DefaultEmptyList).
    val goals: List<String>? = null,
    // When the user accepted the one-time "not medical advice" notice; null = not yet → gate.
    val disclaimer_acknowledged_at: String? = null,
    // Shared public-demo account (read-only server-side). Android has
    // no demo entry point yet — the field rides along for contract parity with web.
    val is_demo: Boolean = false,
    // No default: "no families" wipes this device's offline copy, so an answer without them is refused.
    val units: List<UnitDto>,
    val email_status: String = "unchecked",
    val pending_email: String? = null,
    // Whether this instance really sends email (twin of web `email_configured`); an older server omits it.
    val email_configured: Boolean = true,
    // TOTP on, or any passkey. Null (an older server, an old snapshot) is unknown: no prompt.
    val mfa_enrolled: Boolean? = null,
    // Families this person owns whose recovery phrase nobody holds. Null in an old snapshot.
    val recovery_phrase_needed: List<String>? = null,
    // When a held password reset takes effect; null = none waiting.
    val reset_hold_release_at: String? = null,
    // What is held: "reset" | "recovery" | "recovery_ready" (a 72-hour recovery whose keys were
    // released). Null = none, or an older server (a release time alone then means "reset").
    val reset_hold_kind: String? = null,
)

// One row of GET /me/security-activity; the caller's own account events, newest first.
data class SecurityActivityOut(
    val id: String,
    val at: String,
    val action: String,
    val ip: String? = null,
    val client: String? = null,
)

// Patient self-service profile edit (PATCH /me). Site administration lives in the
// SEPARATE operator console app — not in this patient app.
data class ProfileUpdate(
    val display_name: String? = null,
    val country: String? = null,
    val timezone: String? = null,
    val date_style: String? = null,
    val time_style: String? = null,
    val temperature_unit: String? = null, // "c" | "f"
    val unit_system: String? = null, // "metric" | "imperial"
    val hidden_features: List<String>? = null, // replace-whole-list; [] un-hides everything
    val favorite_hubs: List<String>? = null, // replace-whole-list; [] unstars everything
    val acknowledge_disclaimer: Boolean? = null, // true = record one-time disclaimer acceptance
    val onboarding: Map<String, String>? = null, // MERGES server-side: {step: "done"|"skipped"}
    val goals: List<String>? = null, // replace-whole-list; [] clears; unknown ids dropped server-side
)

data class MemberDto(
    val id: String,
    val display_name: String,
    val relationship_label: String? = null,
    val is_self: Boolean = false,
    val user_id: String? = null,
    val sex: String? = null,
    val birth_year: Int? = null,
    val birth_date: String? = null, // YYYY-MM-DD
    val is_deceased: Boolean = false,
    val deceased_on: String? = null, // YYYY-MM-DD
    val deceased_on_approximate: Boolean = false,
    val blood_type: String? = null, // "O+", "AB−", …
    val sleep_target_min: Int? = null, // 240-840 minutes; null = the 8-hour default
    val has_photo: Boolean = false,
    val photo_scan_status: String? = null, // same vocabulary as DocumentOut.scan_status
    val linked_unit_name: String? = null,
    // Who may READ this person's journal: "private" (default) or "family". Only the
    // author may change it.
    val journal_visibility: String = "private",
)

data class RecordOut(
    val id: String,
    val member_id: String,
    val record_type: String,
    val occurred_on: String? = null,
    val occurred_on_approximate: Boolean = false,
    val ended_on: String? = null,
    val title: String,
    val body: String? = null,
    val is_hereditary: Boolean = false,
    val inheritance_pattern: String? = null,
    val code_system: String? = null,
    val code: String? = null,
    val code_display: String? = null,
    val details: Map<String, String>? = null,
    // "Keep private": exclude from reports, caregiver digest, and the assistant.
    val exclude_from_processing: Boolean = false,
    // Day | year | unknown (required on the wire; nullable so an old vault snapshot still
    // decodes — read through ui/Records.kt recordPrecision). occurred_year is set only for "year".
    val date_precision: String? = null,
    val occurred_year: Int? = null,
    // Typed age at onset (years | approximate | unknown). Optional on old payloads, which
    // read as unknown (ui/RecordOnset.kt onsetAgeLabel); never derived from a date or a birth date.
    val onset_age_years: Int? = null,
    val onset_age_precision: String? = null,
)

data class CollectionOut(
    val id: String,
    val member_id: String,
    val name: String,
    val document_type: String,
    val collection_date: String? = null,
    val document_count: Int = 0,
    val size_bytes: Long = 0,
    val created_at: String? = null,
    val linked_record_ids: List<String> = emptyList(),
)

data class CollectionDetailOut(
    val id: String,
    val member_id: String,
    val name: String,
    val document_type: String,
    val collection_date: String? = null,
    val document_count: Int = 0,
    val size_bytes: Long = 0,
    val created_at: String? = null,
    val documents: List<DocumentOut> = emptyList(),
    // Plain Gson can bypass constructor defaults, so the wire field stays nullable and the
    // getter supplies the empty list for an older server (twin: iOS @DefaultEmptyList).
    @SerializedName("linked_record_ids") val linkedRecordIdsWire: List<String>? = null,
) {
    val linked_record_ids: List<String> get() = linkedRecordIdsWire.orEmpty()
}

/** Everything linked to one record (GET /records/{id}/document-links), metadata only. */
data class RecordDocumentsOut(
    @SerializedName("documents") val documentsWire: List<DocumentOut>? = null,
    @SerializedName("collections") val collectionsWire: List<CollectionOut>? = null,
) {
    val documents: List<DocumentOut> get() = documentsWire.orEmpty()
    val collections: List<CollectionOut> get() = collectionsWire.orEmpty()
}

data class LabResultOut(
    val id: String,
    val analyte: String,
    val value: Double? = null,
    val value_text: String? = null,
    val unit: String? = null,
    val ref_low: Double? = null,
    val ref_high: Double? = null,
    val ref_text: String? = null,
    // Unknown until the server says so: a missing flag must never read as normal.
    val flag: String = "indeterminate",
    val notes: String? = null,
    /** Where the range came from: "report" | "user" | "suggested", or null when there is no range or
     *  it was saved before sources were recorded (never inferred). */
    val ref_source: String? = null,
    /** The flag recorded from the report (sent as `flag`), else null; `flag` stays the resolved one. */
    val report_flag: String? = null,
)

data class DocumentOut(
    val id: String,
    val member_id: String,
    val collection_id: String? = null,
    val filename: String,
    val content_type: String,
    val size_bytes: Long = 0,
    val document_type: String,
    val document_date: String? = null,
    val parse_status: String? = null,
    val exclude_from_processing: Boolean = false,
    val extracted_count: Int = 0, // candidate readings the parser found (review via extract)
    // When those readings were reviewed; null = still waiting (a re-parse clears it).
    val extraction_reviewed_at: String? = null,
    val created_at: String? = null,
    val linked_record_ids: List<String> = emptyList(),
    // User-applied folder tags (Tier-0 metadata, like the filename).
    val tags: List<String> = emptyList(),
    // pending | clean | not_scanned | blocked; null (unknown) is NOT servable — isFileServable
    // admits only clean/not_scanned, so the gate reads REMOVED and file controls stay hidden.
    val scan_status: String? = null,
    val display_name: String? = null,
    val extraction_review_method: String? = null,
    val extraction_review_version: Int? = null,
    // False only for a metadata-only archive import (the original never arrived). Nullable
    // wire field: absent (older server / vault copy) means available; Gson may skip defaults.
    @SerializedName("file_available") val fileAvailableWire: Boolean? = null,
) {
    // Twin: iOS Data/ApiModelsClinical.swift @DefaultTrue file_available.
    val file_available: Boolean get() = fileAvailableWire != false
    // Twin: iOS Data/ApiModelsClinical.swift; web lib/documents.ts documentName.
    val displayName: String get() = display_name ?: filename
    // Twin: iOS Data/ApiModelsClinical.swift reviewMethod; old vault stamps have unknown intent.
    val reviewMethod: String? get() = if (extraction_reviewed_at != null)
        extraction_review_method ?: "legacy_unknown" else null
}

// Edit a document's own date (letter/collection date) and/or type. Only provided fields change.
data class DocumentUpdate(
    val document_date: String? = null,
    val document_type: String? = null,
    // Replace the folder tags wholesale ([] clears); normalised server-side.
    val tags: List<String>? = null,
    // Only the explicit review action sends true with the version opened for review.
    val extraction_reviewed: Boolean? = null,
    val display_name: String? = null,
    val review_version: Int? = null,
)

/** Body for linking a document (or collection) to a medical record. */
data class DocumentLinkCreate(val record_id: String)

data class LabPanelOut(
    val id: String,
    val member_id: String,
    val document_id: String? = null,
    val panel_type: String,
    val panel_name: String,
    val collected_on: String,
    val fasting: Boolean = false,
    val source: String = "lab_import",
    val lab_name: String? = null,
    val notes: String? = null,
    /** "Keep private": excluded from reports/share links, /api/v1, the assistant and the
     *  caregiver overview, while staying fully visible in-app. TWIN: web LabPanel. */
    val exclude_from_processing: Boolean = false,
    val results: List<LabResultOut> = emptyList(),
    val created_at: String? = null,
)

// --- lab panel create + catalog (mirrors AddLabPanelDialog / LabResultsCard) ---

/** One analyte's value/unit/range in a new panel. `flag` is the flag the REPORT gives ("Flag on the
 *  report"), recorded as the person's choice; null = not marked, and the server then compares the
 *  value with this result's own range. `ref_source` says where that range came from. */
data class LabResultIn(
    val analyte: String,
    val value: Double? = null,
    val value_text: String? = null,
    val unit: String? = null,
    val ref_low: Double? = null,
    val ref_high: Double? = null,
    val ref_text: String? = null,
    /** The report's own flag ("Flag on the report"); null = not marked, the server compares the range. */
    val flag: String? = null,
    val notes: String? = null,
    /** "report" | "user" | "suggested"; null when the row has no range. */
    val ref_source: String? = null,
)

data class LabPanelCreate(
    val member_id: String,
    val panel_type: String,
    val panel_name: String,
    val collected_on: String,
    val fasting: Boolean = false,
    val source: String = "lab_import",
    val document_id: String? = null,
    val lab_name: String? = null,
    val notes: String? = null,
    val exclude_from_processing: Boolean? = null,
    val results: List<LabResultIn> = emptyList(),
)

/** Edit a recorded panel (PATCH). `member_id` is absent on purpose — a panel can't change
 *  person; results are replaced wholesale. TWIN: web `api.updateLabPanel`. */
data class LabPanelUpdate(
    val panel_type: String? = null,
    val panel_name: String? = null,
    val collected_on: String? = null,
    val fasting: Boolean? = null,
    val source: String? = null,
    val document_id: String? = null,
    val lab_name: String? = null,
    val notes: String? = null,
    val exclude_from_processing: Boolean? = null,
    val results: List<LabResultIn>? = null,
)

/** One analyte's value over time (across panels) — feeds the per-analyte trend chart. */
data class LabTrendPoint(
    val panel_id: String,
    val collected_on: String,
    val value: Double? = null,
    val unit: String? = null,
    val ref_low: Double? = null,
    val ref_high: Double? = null,
    /** Where this result's range came from: "report" | "user" | "suggested", or null (no range, or
     *  saved before sources were recorded — never inferred). A trend draws each result with its own
     *  range and calls a suggested one so. */
    val ref_source: String? = null,
    val flag: String = "indeterminate",
    // The lab RESULT id: trend pages are deduplicated by it; `panel_id` is the association.
    val id: String,
)

/** Catalog entry for a known analyte (canonical unit + typical reference range). */
data class AnalyteCatalogEntry(
    val key: String,
    val label: String,
    val unit: String? = null,
    val ref_low: Double? = null,
    val ref_high: Double? = null,
    val category: String? = null,
    val loinc: String? = null,
)

/** A panel template — the analyte keys it pre-fills. */
data class PanelCatalogEntry(
    val key: String,
    val label: String,
    val analytes: List<String> = emptyList(),
)

data class LabCatalog(
    val analytes: List<AnalyteCatalogEntry> = emptyList(),
    val panels: List<PanelCatalogEntry> = emptyList(),
)

/** One blood marker's contribution to the PhenoAge estimate, so it always shows its inputs.
 *  `direction` is "older" | "younger" | "neutral". */
data class PhenoAgeContributorOut(
    val key: String,
    val label: String,
    val value: Double,
    val unit: String,
    val direction: String,
    val effect_years: Double,
    val detail: String,
)

/** Biological age (Levine 2018 PhenoAge) from a member's recent bloodwork. The endpoint 404s
 *  — a normal "not available" answer — when any of the nine markers is missing or stale. */
data class PhenoAgeOut(
    val phenotypic_age: Double,
    val chronological_age: Double,
    val age_delta: Double,
    val headline: String,
    val contributors: List<PhenoAgeContributorOut> = emptyList(),
)

data class MeasurementCreate(
    val member_id: String,
    val metric_type: String,
    val value: Double,
    val value2: Double? = null,
    val unit: String? = null,
    val measured_at: String? = null, // ISO-8601; omit -> server uses now
    val source: String = "health_app",
    // Originating app under the integration (Health Connect writer: Fitbit / Samsung Health / …).
    val source_app: String? = null,
    val custom_metric: String? = null,
    // The document this reading was read from (document review only).
    val document_id: String? = null,
    // Replace a same-(member,metric,time) reading instead of duplicating (re-import).
    val overwrite: Boolean = false,
    val notes: String? = null,
    // The local day a running total counts (batch uploads): `overwrite` replaces that day's total.
    val total_day: String? = null,
)

// TWIN: iOS Data/ApiModelsMeasurements.swift. A replay never supplies reading values.
// Twin: iOS Data/ApiModelsMeasurements.swift; queue marker in the generated contract.
data class IdempotentReplayOut(val id: String, val idempotent_replay: Boolean)

data class MeasurementCreateReplayOut(val id: String, val idempotent_replay: Boolean)

// TWIN: iOS CreateReceipt. Strict acknowledgement projection; full read DTOs stay unchanged.
@com.google.gson.annotations.JsonAdapter(CreateReceipt.Adapter::class)
data class CreateReceipt(val id: String, val idempotent_replay: Boolean = false) {
    fun verifiedId(): String = id.takeIf { it.isNotBlank() } ?: error("Create response was not confirmed")
    class Adapter : com.google.gson.JsonDeserializer<CreateReceipt> {
        override fun deserialize(json: com.google.gson.JsonElement, type: java.lang.reflect.Type,
            context: com.google.gson.JsonDeserializationContext): CreateReceipt {
            val obj = json.takeIf { it.isJsonObject }?.asJsonObject
                ?: throw com.google.gson.JsonParseException("Create response was not confirmed")
            val id = obj.get("id")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
                ?.takeIf { it.isNotBlank() } ?: throw com.google.gson.JsonParseException("Create response was not confirmed")
            val replay = obj.get("idempotent_replay")?.let {
                if (!it.isJsonPrimitive || !it.asJsonPrimitive.isBoolean)
                    throw com.google.gson.JsonParseException("Create response was not confirmed")
                it.asBoolean
            } ?: false
            return CreateReceipt(id, replay)
        }
    }
}
typealias MeasurementCreateReceipt = CreateReceipt

data class MeasurementOut(
    val id: String,
    val member_id: String,
    val metric_type: String,
    val unit: String? = null,
    val measured_at: String,
    val value: Double,
    val value2: Double? = null,
    val notes: String? = null,
    // Blank is unknown (`isUserEntered`, `sourceLabel`): a missing source is not the person's own entry.
    val source: String = "",
    // The registered source this reading came through, with its friendly label
    // ("Android · Health Connect", a CSV's name…); null for manual entry.
    val source_id: String? = null,
    val source_label: String? = null,
    // The originating app under the integration ("Fitbit", "Samsung Health"…); null otherwise.
    val source_app: String? = null,
    // The document this reading was read from; null for every other reading.
    val document_id: String? = null,
    val custom_metric: String? = null,
    val original_unit: String? = null,
    // TWIN: iOS ApiModelsMeasurements.swift / web types.ts. GET readers hydrate canonical fields; write receipts may omit them;
    // strings remain forward tolerant for future conversion states.
    val canonical_value: Double? = null,
    val canonical_value2: Double? = null,
    val canonical_unit: String? = null,
    val canonical_status: String? = null,
    val canonical_version: Int? = null,
)

/** Which series a person has, from the last 90 days. [complete]: every reading of them; else each
 *  series' first and newest readings, its newest in each unit, and the body measurements left out
 *  of calculations. Mirrors backend MeasurementIndexOut. */
data class MeasurementIndexOut(
    val complete: Boolean = false,
    val readings: List<MeasurementOut> = emptyList(),
)

/** One rollup BUCKET for a metric series (the wide-window chart shape). Every number is EXACT
 *  for the bucket, never sampled — `min`/`max` are the true extremes, so a chart can draw the
 *  bucket as a real range band. `grain` is "day" or "hour"; `hour` is -1 for a whole-day bucket,
 *  else 0-23 (UTC). Mirrors backend MeasurementDailyOut. */
data class MeasurementDailyOut(
    val member_id: String,
    val metric_type: String,
    val custom_metric: String? = null,
    val day: String,
    val grain: String = "day",
    val hour: Int = -1,
    val count: Int = 0,
    val n_total: Int = 0,
    val excluded_unconvertible: Int = 0,
    val canonical_version: Int? = null,
    val unavailable_reason: String? = null,
    val input_units: Map<String, Int>? = null,
    val original_units: Map<String, Int>? = null,
    val mean: Double? = null,
    val min: Double? = null,
    val max: Double? = null,
    val first: Double? = null,
    val last: Double? = null,
    val total: Double? = null, // the bucket's SUM (the day total for a cumulative metric)
    val sd: Double? = null, // POPULATION sd of the bucket's readings
    val sd_sample: Double? = null, // SAMPLE sd (what analyzeSeries computes over readings)
    val min_at: String? = null,
    val max_at: String? = null,
    // The bucket's modal unit; `mixed_units` = this bucket mixed units (e.g. lb and kg), so it
    // must NOT be unit-converted — the client falls back to raw readings for that series.
    val unit: String? = null,
    val mixed_units: Boolean = false,
    val sources: List<String> = emptyList(),
    val value2_mean: Double? = null,
    val value2_min: Double? = null,
    val value2_max: Double? = null,
    val value2_first: Double? = null,
    val value2_last: Double? = null,
    val value2_count: Int? = null,
    val value2_sd: Double? = null,
)

/** Whether the aggregate cache may be drawn at all. `complete=false` = never built / being
 *  rebuilt (a restored, imported or newly-upgraded family) — the client must fall back to raw
 *  within a bounded window instead of rendering a confidently empty chart. `truncated=true` =
 *  the OLDEST buckets were dropped from this response; never imply the history is complete. */
data class RollupCoverage(
    val version: Int = 0,
    val complete: Boolean = false,
    val rebuilding: Boolean = false,
    val built_through: String? = null,
    val built_at: String? = null,
    val truncated: Boolean = false,
)

/** Full nullable summary contract. Twin: iOS SeriesSummaryOut. */
// TWIN: iOS ApiModelsMeasurements.swift; full server summary, legacy subset remains readable.
data class HistogramBin(
    val count: Int = 0,
    val hi: Double,
    val lo: Double,
)

data class BandStat(
    val count: Int = 0,
    val hi: Double? = null,
    val lo: Double? = null,
    val seconds: Double = 0.0,
    val hi_inclusive: Boolean = false,
    val key: String? = null,
    val lo_inclusive: Boolean = false,
    val unit: String? = null,
)

data class HourStat(
    val hour: Int = 0,
    val mean: Double,
    val n: Int = 0,
)

data class WeekdayStat(
    val mean: Double,
    val n: Int = 0,
    val weekday: Int = 0,
)

data class PairedSummary(
    val by_hour: List<HourStat> = emptyList(),
    val by_weekday: List<WeekdayStat> = emptyList(),
    val first: Double = 0.0,
    val histogram: List<HistogramBin> = emptyList(),
    val last: Double = 0.0,
    val max: Double = 0.0,
    val mean: Double = 0.0,
    val median: Double? = null,
    val min: Double = 0.0,
    val n: Int = 0,
    val p25: Double? = null,
    val p75: Double? = null,
    val sd: Double? = null,
    val sd_population: Double? = null,
    val counts: RangeCountsOut? = null,
    val percentages: RangePercentagesOut? = null,
    val range_method: String = "unavailable",
    val trend: SummaryTrendOut? = null,
)

data class AgpSlot(
    val days_observed: Int = 0,
    val from_minute: Int = 0,
    val n: Int = 0,
    val p25: Double? = null,
    val p5: Double? = null,
    val p50: Double? = null,
    val p75: Double? = null,
    val p95: Double? = null,
    val slot: Int = 0,
    val to_minute: Int = 0,
)

data class SeriesSummaryOut(
    val bands: List<BandStat> = emptyList(),
    val by_hour: List<HourStat> = emptyList(),
    val by_weekday: List<WeekdayStat> = emptyList(),
    val canonical_version: Int? = null,
    val custom_metric: String? = null,
    val end: String? = null,
    val excluded_unconvertible: Int = 0,
    val first: Double? = null,
    val histogram: List<HistogramBin> = emptyList(),
    val last: Double? = null,
    val max: Double? = null,
    val mean: Double? = null,
    val median: Double? = null,
    val metric_type: String = "",
    val min: Double? = null,
    val mixed_units: Boolean = false,
    val n: Int = 0,
    val n_total: Int = 0,
    val p25: Double? = null,
    val p75: Double? = null,
    val profile: List<AgpSlot> = emptyList(),
    val sd: Double? = null,
    val sd_population: Double? = null,
    val start: String? = null,
    val unavailable_reason: String? = null,
    val unit: String? = null,
    val value2: PairedSummary? = null,
    val analytics_count: Int = 0,
    val analytics_tier: String = "hidden",
    val assumed_utc: Boolean = false,
    val bp_below_stage1: BpBelowStage1Out? = null,
    val complete: Boolean = false,
    val consensus_distributions: Map<String, ConsensusDistributionOut> = emptyMap(),
    val counts: RangeCountsOut? = null,
    val covered_seconds: Double = 0.0,
    val daily_totals: DailyTotalsSummaryOut? = null,
    val generated_at: String? = null,
    val glucose_estimates: GlucoseEstimatesOut? = null,
    val histogram_basis: String = "per_reading",
    val latest: LatestReadingOut? = null,
    val latest_observation_excluded: Boolean = false,
    val member_id: String? = null,
    val patterns_basis: String = "per_reading",
    val percentages: RangePercentagesOut? = null,
    val policy_version: Int? = null,
    val primary_counts: RangeCountsOut? = null,
    val primary_percentages: RangePercentagesOut? = null,
    val prompts: List<TargetPromptOut> = emptyList(),
    val range_method: String = "unavailable",
    val resolved_range: ResolvedRangeOut? = null,
    // User-owned ranges: the general/condition suggestion for the components the person has not set
    // (app mode only). Never judged against — offered in the range editor. Twin: iOS SeriesSummaryOut.
    val suggested_range: ResolvedRangeOut? = null,
    val suppressed: List<SuppressionOut> = emptyList(),
    val trend: SummaryTrendOut? = null,
    val tz: String = "UTC",
    val urgency: MeasurementUrgencyOut? = null,
    val verdicts: List<MeasurementVerdictOut> = emptyList(),
    val window_end_exclusive: String? = null,
    val window_start: String? = null,
)

// TWIN: iOS ApiModelsMeasurements.swift. Defaults run through Gson's no-arg constructors.
data class BpBelowStage1Out(
    val denominator: Int = 0,
    val numerator: Int = 0,
    val percentage: Double? = null,
)

data class ConsensusDistributionOut(
    val bands: List<BandStat> = emptyList(),
    val covered_seconds: Double = 0.0,
    val denominator: Double = 0.0,
    val denominator_unit: String = "",
    val label: String = "Consensus bands",
    val percentages: List<Double>? = null,
    val range_method: String = "",
    val unit: String = "",
)

data class DailyTotalsSummaryOut(
    val basis: String = "daily_total",
    val by_weekday: List<WeekdayStat> = emptyList(),
    val days_logged: Int = 0,
    val first: Double,
    val histogram: List<HistogramBin> = emptyList(),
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

data class GlucoseEstimatesOut(
    val coverage_note: String = "Estimate from logged readings",
    val cv_population_percent: Double? = null,
    val gmi_percent: Double? = null,
    val observed_days: Int = 0,
)

data class LatestReadingOut(
    val id: String,
    val measured_at: String,
    val value: Double,
    val value2: Double? = null,
)

data class MeasurementUrgencyOut(
    val basis: String = "latest_reading",
    val guidance_key: String = "urgent_result",
    val guidance_version: Int = 1,
    val observation_id: String = "",
    val observed_at: String = "",
    val trigger: String = "",
    val value: Double? = null,
    val value2: Double? = null,
)

data class MeasurementVerdictOut(
    val basis: String = "",
    val code: String = "",
    val method: String = "",
    val observation_id: String? = null,
    val observed_at: String? = null,
    val severity: String = "",
    val value: Double? = null,
    val value2: Double? = null,
    val window_end_exclusive: String? = null,
    val window_start: String? = null,
)

data class RangeCountsOut(
    val above: Int = 0,
    val basis: String = "",
    val below: Int = 0,
    val denominator: Int = 0,
    val within: Int = 0,
)

data class RangePercentagesOut(
    val above: Double,
    val below: Double,
    val denominator: Double,
    val denominator_unit: String = "",
    val within: Double,
)

data class RangeSourcesOut(
    val high: String = "none",
    val low: String = "none",
    val target: String = "none",
    val value2_high: String = "none",
    val value2_low: String = "none",
)

// ↔ Python/iOS RangeStatesOut: missing metadata must not imply open bounds.
data class RangeStatesOut(
    val high: String = "unavailable",
    val low: String = "unavailable",
    val target: String = "unavailable",
    val value2_high: String = "unavailable",
    val value2_low: String = "unavailable",
)

data class ResolvedRangeOut(
    val hi2_inclusive: Boolean = false,
    val hi_inclusive: Boolean = false,
    val high: Double? = null,
    val label: String = "",
    val lo2_inclusive: Boolean = false,
    val lo_inclusive: Boolean = false,
    val low: Double? = null,
    val sources: RangeSourcesOut = RangeSourcesOut(),
    val states: RangeStatesOut = RangeStatesOut(),
    val target: Double? = null,
    val unit: String? = null,
    val value2_high: Double? = null,
    val value2_low: Double? = null,
)

data class SummaryTrendOut(
    val basis: String = "",
    val delta: Double,
    val newer_count: Int = 0,
    val older_count: Int = 0,
)

data class SuppressionOut(
    val component: String? = null,
    val feature: String = "",
    val message: String? = null,
    val reason: String = "",
)

data class TargetPromptOut(
    val action: String = "edit_metric_range",
    val code: String = "set_personal_bp_target",
    val text: String = "Set a personal blood pressure target with your clinician.",
)

/** The `/measurements/daily` envelope: the buckets plus the coverage that says whether they may
 *  be drawn. Mirrors backend MeasurementDailyResponse. */
data class MeasurementDailyResponse(
    val coverage: RollupCoverage = RollupCoverage(),
    val days: List<MeasurementDailyOut> = emptyList(),
)

// Per-person reference range for a metric (Tier-0). Unset metrics fall back to the
// client's built-in defaults (metricNormalRange). Mirrors backend MetricRangeOut.
data class MetricRangeOut(
    val id: String,
    val member_id: String,
    val metric_type: String,
    val custom_metric: String? = null,
    val unit: String? = null,
    val low: Double? = null,
    val high: Double? = null,
    val target: Double? = null,
    // The band for a paired metric's SECOND value (BP diastolic). Without it the chart shaded
    // the systolic band across the diastolic series too.
    val value2_low: Double? = null,
    val value2_high: Double? = null,
    val favorite: Boolean = false, // pinned into the person's sparklines
)

// Toggle whether a metric series is pinned into the sparklines (separate from the band upsert).
data class MetricRangeFavorite(
    val member_id: String,
    val metric_type: String,
    val custom_metric: String? = null,
    val favorite: Boolean,
)

data class MetricRangeUpsert(
    val member_id: String,
    val metric_type: String,
    val custom_metric: String? = null,
    val unit: String? = null,
    val low: Double? = null,
    val high: Double? = null,
    val target: Double? = null,
    // Paired metrics (BP) carry a second band for the diastolic series.
    val value2_low: Double? = null,
    val value2_high: Double? = null,
)

// Ad-hoc dose log (insulin units, one-off meds). Tier-1 name/amount/unit/notes.
data class DoseLogOut(
    val id: String,
    val member_id: String,
    val taken_at: String,
    val kind: String,
    val source: String = "",
    val name: String,
    val amount: Double? = null,
    val unit: String? = null,
    val notes: String? = null,
)

data class DoseLogCreate(
    val member_id: String,
    val name: String,
    val amount: Double? = null,
    val unit: String? = null,
    val kind: String = "other",
    val notes: String? = null,
    val taken_at: String? = null,
    val source: String = "manual",
)

// --- trigger / pattern-finder (care hub) ---
// The analysis + check-in DTOs mirror the OpenAPI schemas; the condition-pack CATALOG is a
// plain-dict endpoint (no generated schema) so it's hand-declared here to mirror
// app/services/condition_pack_catalog.py. The engine (odds ratios, FDR, tiers) is
// authoritative server-side. TWIN: web `web/src/lib/triggers.ts`.
data class TriggerFindingOut(
    val feature: String,
    val label: String,
    val direction: String,
    val tier: String,
    val odds_ratio: Double? = null,
    val ci_low: Double? = null,
    val ci_high: Double? = null,
    val p_value: Double? = null,
    val n_case_exposed: Int = 0,
    val n_attacks_with_data: Int = 0,
    // Interrupted-time-series (analysis_mode="interrupted_time_series"): mean before vs after.
    val before: Double? = null,
    val after: Double? = null,
    val delta: Double? = null,
)

data class TriggerAnalysisOut(
    val measurement_excluded_unconvertible: Int = 0,
    val pack: String,
    val status: String,
    // "case_crossover" (odds ratios) | "interrupted_time_series" (before/after).
    val mode: String = "case_crossover",
    val attacks_logged: Int,
    val attacks_needed: Int,
    val window_days: Int,
    val findings: List<TriggerFindingOut> = emptyList(),
    // ITS only: the change point analysed + a short label.
    val change_at: String? = null,
    val change_label: String? = null,
)

data class DailyCheckinOut(
    val id: String,
    val member_id: String,
    val logged_on: String,
    val stress: Int? = null,
    val toggles: Map<String, Boolean> = emptyMap(),
    val notes: String? = null,
)

data class DailyCheckinCreate(
    val member_id: String,
    val logged_on: String,
    val stress: Int? = null,
    val toggles: Map<String, Boolean> = emptyMap(),
    val notes: String? = null,
)

// --- POTS active-stand test (orthostatic HR-rise evidence pack) ---
// Mirrors the OpenAPI StandTest* / Orthostatic* schemas. Deltas/summary are computed
// authoritatively server-side. TWIN: web `components/StandTestPanel.tsx`.
data class StandTestReading(
    val minute: Int,
    val hr: Int,
)

data class StandTestCreate(
    val member_id: String,
    val taken_at: String,
    val supine_hr: Int,
    val readings: List<StandTestReading> = emptyList(),
    val symptoms: List<String> = emptyList(),
    val salt: Boolean = false,
    val fluids: Boolean = false,
    val notes: String? = null,
)

data class StandTestOut(
    val id: String,
    val member_id: String,
    val taken_at: String,
    val supine_hr: Int? = null,
    val readings: List<StandTestReading> = emptyList(),
    val symptoms: List<String> = emptyList(),
    val salt: Boolean = false,
    val fluids: Boolean = false,
    val notes: String? = null,
    val peak_delta: Int? = null,
    val sustained_delta: Int? = null,
)

data class OrthostaticTrendPoint(
    val date: String,
    val peak_delta: Double,
)

data class OrthostaticSummaryOut(
    val count: Int = 0,
    val threshold: Int = 30,
    val avg_peak_delta: Double? = null,
    val max_peak_delta: Double? = null,
    val latest_peak_delta: Double? = null,
    val pct_meeting_threshold: Double? = null,
    val trend: List<OrthostaticTrendPoint> = emptyList(),
)

// The condition-pack catalog (Tier-0 reference; a plain-dict endpoint, hand-written like the
// food/condition catalogs). Mirrors app/services/condition_pack_catalog.py.
data class PackCheckinField(
    val key: String,
    val label: String,
    val kind: String, // "scale" | "toggle"
)

data class PackFeatureDef(
    val key: String,
    val label: String,
    val source: String,
    val kind: String, // "continuous" | "binary"
    val direction: String, // "low" | "high" | "present"
    val metric: String? = null,
    val percentile: Double? = null,
)

data class ConditionPackDef(
    val key: String,
    val label: String,
    val symptom_kinds: List<String> = emptyList(),
    val checkin_fields: List<PackCheckinField> = emptyList(),
    val features: List<PackFeatureDef> = emptyList(),
    val lag_days: List<Int> = emptyList(),
    val min_attacks: Int = 0,
    val analysis_mode: String = "",
    val disclaimer: String = "",
)

data class ConditionPackCatalog(
    val packs: List<ConditionPackDef> = emptyList(),
)

// --- clinical assessments (standardized questionnaires: PHQ-9, GAD-7, …) ---
// Catalog definitions are Tier-0 reference data the client renders; a completed
// assessment's answers + score are Tier-1. Scoring is authoritative server-side.
data class QuestionnaireOptionOut(
    val label: String,
    val value: Int,
)

data class QuestionnaireQuestionOut(
    val id: String,
    val text: String,
    val options: List<QuestionnaireOptionOut>,
    // "options" (pick one) or "count" (bounded integer answer, value = score).
    val input: String = "options",
    val count_min: Int = 0,
    val count_max: Int = 0,
)

data class QuestionnaireBandOut(
    val min: Int,
    val max: Int,
    val label: String,
    val severity: String,
    val advice: String? = null,
)

data class QuestionnaireDefOut(
    val key: String,
    val name: String,
    val short_name: String,
    val category: String,
    val description: String,
    val instructions: String,
    val sex: String? = null,
    val min_age: Int? = null,
    val max_age: Int? = null,
    val higher_is_worse: Boolean = true,
    val disclaimer: String,
    val citation: String,
    val attribution: String? = null,
    val max_score: Int,
    val questions: List<QuestionnaireQuestionOut>,
    // Item-level rules that fire regardless of the total score (PHQ-9 item 9, EPDS item 10).
    val item_flags: List<QuestionnaireItemFlagOut> = emptyList(),
    val bands: List<QuestionnaireBandOut>,
    val available_for_new: Boolean? = null,
)

/** A per-item rule that fires regardless of the total. `crisis` also attaches the region's
 *  crisis resources. */
data class QuestionnaireItemFlagOut(
    val question_id: String,
    val min_value: Int,
    val severity: String,
    val label: String,
    val advice: String,
    val crisis: Boolean = false,
)

/** One crisis line, as dialled. */
data class CrisisLineOut(
    val name: String,
    val number: String,
    val hours: String,
    val sms: String? = null,
    val url: String? = null,
)

/** Where to actually get help, for this account's country. `lines` may be empty for an
 *  unseeded country, but `fallback_url` never is — we never print the instruction without
 *  the means. */
data class CrisisResourcesOut(
    val country: String? = null,
    val lines: List<CrisisLineOut> = emptyList(),
    val fallback_url: String,
    val emergency_hint: String,
)

data class QuestionnaireCatalogOut(
    val questionnaires: List<QuestionnaireDefOut>,
    val crisis_resources: CrisisResourcesOut,
)

data class AssessmentCreate(
    val member_id: String,
    val questionnaire_key: String,
    val taken_on: String,
    val answers: Map<String, Int>,
    val notes: String? = null,
)

data class AssessmentOut(
    val id: String,
    val member_id: String,
    val questionnaire_key: String,
    val taken_on: String,
    val score: Int,
    val max_score: Int,
    val interpretation: String? = null,
    // The severity to COLOUR BY: the band's, raised by any fired item flag and never lowered.
    val severity: String? = null,
    // The un-escalated band severity, for surfaces that want the band on its own.
    val band_severity: String? = null,
    val flags: List<AssessmentFlagOut> = emptyList(),
    val answers: Map<String, Int>,
    val notes: String? = null,
    val created_at: String,
)

/** An item-level rule this take tripped, carried with the stored result. */
data class AssessmentFlagOut(
    val question_id: String,
    val severity: String,
    val label: String,
    val advice: String,
    val crisis: Boolean = false,
)

// Timeline note on a metric's chart.
data class MeasurementAnnotationOut(
    val id: String,
    val member_id: String,
    val metric_type: String,
    val custom_metric: String? = null,
    val at: String,
    val note: String,
)

data class MeasurementAnnotationCreate(
    val member_id: String,
    val metric_type: String,
    val custom_metric: String? = null,
    val at: String,
    val note: String,
)

data class HealthSourceCreate(
    val member_id: String,
    val kind: String = "google_health",
    val label: String,
    val external_id: String? = null,
)

data class HealthSourceOut(
    val id: String,
    val member_id: String,
    val kind: String,
    val label: String,
    val external_id: String? = null,
    val last_synced_at: String? = null,
    val reading_count: Int = 0,
)

data class MeasurementImportResult(
    val created: Int = 0,
    val skipped: Int = 0,
    val errors: List<String> = emptyList(),
    val issues: List<ImportIssue>? = null,
    val duplicates: Int = 0,
    val rejected: List<ImportRejection> = emptyList(),
    val normalised_units: Map<String, String> = emptyMap(),
)

/** Twin: iOS ApiModelsMeasurements.swift; generated web Schemas["ImportIssue"]. */
data class ImportIssue(
    val row: Int? = null,
    val column: String? = null,
    val code: String,
    val value: String? = null,
    val message: String,
)

/** One reading the import declined, and why — so "N imported" stops being the whole story.
 *  Mirrors backend `ImportRejection` (app/schemas/__init__.py). */
data class ImportRejection(
    val metric: String? = null,
    val value: Double? = null,
    val unit: String? = null,
    val measured_at: String? = null,
    val reason: String,
)

/** Server-owned ceilings, echoed to the client so no client hardcodes a promise. Both row
 *  caps and the body cap travel in the payload rather than into three copies of a string. */
data class ImportLimits(
    val max_import_rows: Int = 0,
    val max_parse_rows: Int = 0,
    val max_upload_mb: Int = 0,
)

/** One metric series inside a staged import: how many, over what range, in what unit. The
 *  unit is the CANONICAL one, so a lb/kg mis-parse is visible BEFORE commit. */
data class ImportSeriesSummary(
    val metric_type: String,
    val custom_metric: String? = null,
    val label: String,
    val unit: String? = null,
    val count: Int = 0,
    val min_value: Double = 0.0,
    val max_value: Double = 0.0,
    val first_at: String,
    val last_at: String,
    val min_value2: Double? = null,
    val max_value2: Double? = null,
    val value2_count: Int? = null,
)

/** A dry run: what committing this file WOULD do. Nothing has been written yet — the samples
 *  sit on a `pending` ImportRun until the commit call. `staged` is "would be written";
 *  `created` (on [ImportRunOut]) is "was written" — they are deliberately different names. */
data class ImportPreviewOut(
    val run_id: String,
    val member_id: String,
    val format: String,
    val detection: String,
    val filename: String,
    val rows: Int = 0,
    val staged: Int = 0,
    val duplicates: Int = 0,
    val skipped: Int = 0,
    val truncated: Int = 0,
    val rejected: List<ImportRejection> = emptyList(),
    val normalised_units: Map<String, String> = emptyMap(),
    val span_start: String? = null,
    val span_end: String? = null,
    val series: List<ImportSeriesSummary> = emptyList(),
    val warnings: List<String> = emptyList(),
    val errors: List<String> = emptyList(),
    val limits: ImportLimits,
    val expires_at: String,
    val issues: List<ImportIssue>? = null,
)

/** One row of import history — Tier-0 only, listable without opening the crypto boundary. */
data class ImportRunOut(
    val id: String,
    val member_id: String,
    val format: String,
    val filename: String,
    val status: String,
    val rows: Int = 0,
    val created: Int = 0,
    val duplicates: Int = 0,
    val skipped: Int = 0,
    val truncated: Int = 0,
    val rejected_count: Int = 0,
    val source_id: String? = null,
    val created_at: String,
    val completed_at: String? = null,
)

/** The history list plus the ceilings, so the Import data screen can state "up to 25 MB"
 *  before any file exists without a second round trip. */
data class ImportRunListOut(
    val runs: List<ImportRunOut> = emptyList(),
    val limits: ImportLimits,
)

data class MeasurementBatch(
    val source: String = "health_app",
    val source_id: String? = null,
    val measurements: List<MeasurementCreate>,
)

/** The counted batch receipt (`?report_skipped_cloud=true`). An older server ignores the query
 *  and answers the plain array: [MeasurementBatchOutAdapter] reads that as the list with
 *  skipped_cloud = 0. Twin: iOS MeasurementBatchOut.init(from:). */
@com.google.gson.annotations.JsonAdapter(MeasurementBatchOutAdapter::class)
data class MeasurementBatchOut(
    val measurements: List<MeasurementOut>,
    val skipped_cloud: Int = 0,
    val skipped_invalid: Int = 0,
    val skipped_stored: Int = 0,
    val rejected: List<MeasurementBatchRejectionOut> = emptyList(),
)

class MeasurementBatchOutAdapter : com.google.gson.JsonDeserializer<MeasurementBatchOut> {
    private val listType =
        object : com.google.gson.reflect.TypeToken<List<MeasurementOut>>() {}.type

    override fun deserialize(
        json: com.google.gson.JsonElement,
        typeOfT: java.lang.reflect.Type,
        context: com.google.gson.JsonDeserializationContext,
    ): MeasurementBatchOut {
        if (json.isJsonArray) return MeasurementBatchOut(context.deserialize(json, listType), 0)
        val body = json.asJsonObject
        return MeasurementBatchOut(
            measurements = context.deserialize<List<MeasurementOut>?>(body.get("measurements"), listType)
                ?: emptyList(),
            skipped_cloud = body.get("skipped_cloud")?.takeUnless { it.isJsonNull }?.asInt ?: 0,
            skipped_invalid = body.get("skipped_invalid")?.takeUnless { it.isJsonNull }?.asInt ?: 0,
            skipped_stored = body.get("skipped_stored")?.takeUnless { it.isJsonNull }?.asInt ?: 0,
            rejected = body.get("rejected")?.takeUnless { it.isJsonNull }?.let {
                context.deserialize<List<MeasurementBatchRejectionOut>>(it, object : com.google.gson.reflect.TypeToken<List<MeasurementBatchRejectionOut>>() {}.type)
            } ?: emptyList(),
        )
    }
}

// --- read-only companion screens ---

data class EventOut(
    val id: String,
    val member_id: String,
    val record_id: String? = null,
    val supplement_id: String? = null,
    val treatment_cycle_id: String? = null,
    val exclude_from_processing: Boolean = false,
    val document_id: String? = null,
    val external_uid_hash: String? = null,
    val event_type: String,
    // A custom reminder (event_type "other"), as opposed to a custom appointment.
    val is_reminder: Boolean = false,
    val scheduled_for: String, // YYYY-MM-DD
    val scheduled_time: String? = null,
    // IANA zone scheduled_time is a wall time in; null on a row that never named one.
    val timezone: String? = null,
    // When its reminder is due, resolved by the server: a UTC instant and its civil day; null once
    // the event is resolved.
    val reminder_due_at: String? = null,
    val reminder_due_on: String? = null,
    val status: String,
    val completed_on: String? = null,
    val recurrence_interval: Int? = null,
    val recurrence_unit: String? = null,
    val recurrence_weekdays: String? = null,
    val recurrence_until: String? = null,
    val recurrence_count: Int? = null,
    val reminder_days_before: Int = 7,
    val title: String,
    val notes: String? = null,
    val location: String? = null,
    val metric_type: String? = null,
    val custom_metric: String? = null,
    val questionnaire_key: String? = null, // event_type=="assessment": which questionnaire to re-take
    val created_at: String? = null,
    // Server-resolved: this event OR its linked record/document/supplement/treatment is "Keep
    // private". Glanceable surfaces show a neutral title for it. Absent on older servers.
    val effective_private: Boolean = false,
)

data class NotificationOut(
    val id: String,
    val kind: String = "reminder",
    val member_id: String? = null,
    val member_name: String? = null,
    val due_on: String? = null,
    val read: Boolean = false,
    val event_id: String? = null,
    val event_type: String? = null,
    // For supplement reminders (event_type == "supplement"): which supplement to
    // log, so tapping opens a regimen-aware "mark taken" dialog.
    val supplement_id: String? = null,
    // For measurement reminders: which metric to log (drives the deep-link to a
    // pre-filled logging form).
    val metric_type: String? = null,
    val custom_metric: String? = null,
    // For assessment reminders (event_type == "assessment"): which questionnaire to re-take.
    val questionnaire_key: String? = null,
    // For check-in reminders (event_type == "checkin"): the linked condition, so tapping
    // opens that condition hub's daily check-in.
    val record_id: String? = null,
    // For support replies (kind == "support"): the ticket an operator replied to, so
    // tapping opens that thread.
    val ticket_id: String? = null,
    // For forwarded-email notifications (kind == "inbox" | "inbox_held"): the Inbox item to open.
    val inbound_message_id: String? = null,
    // For file_blocked notifications: the blocked document to open (null for a member photo).
    val document_id: String? = null,
    // For supply alerts (kind == "supply_low" | "supply_out"): whether the item is a
    // "medication" or a "supplement", so a tap opens the right page. Null for every other kind.
    val regimen_kind: String? = null,
    // security_reset_hold: "reset", "recovery" or "recovery_ready", what is waiting now.
    val reset_hold_kind: String? = null,

    val title: String? = null,
    val scheduled_for: String? = null,
    val scheduled_time: String? = null,
    val connection_id: String? = null,
    val link_id: String? = null,
    val shared: Boolean = false,
)

data class TreeNode(
    val id: String,
    val display_name: String,
    val relationship_label: String? = null,
    val is_self: Boolean = false,
    val sex: String? = null,
    val birth_year: Int? = null,
    val is_deceased: Boolean = false,
    val has_photo: Boolean = false,
    val photo_scan_status: String? = null, // same vocabulary as DocumentOut.scan_status
    val degree: Int? = null,
    val generation: Int? = null,
    // Kinship label relative to the root ("Father", "Daughter", "Father-in-law"),
    // derived server-side from the edges + sex. Null = no relation derivable.
    val relation: String? = null,
)

data class TreeEdge(
    val from_member_id: String,
    val to_member_id: String,
    val relation_type: String, // parent | sibling | partner
)

data class TreeResponse(
    val root_member_id: String,
    val nodes: List<TreeNode> = emptyList(),
    val edges: List<TreeEdge> = emptyList(),
)

// --- connected (cross-unit) tree -----------------------------------------
// Merges linked people across accepted connections into one logical graph
// (`GET /families/{id}/tree/connected`). A node may have `degree == null` when it's
// not a blood relative of the root (e.g. a connected relative's spouse); `relation`
// then still carries a kinship label ("Sister-in-law") so the node can be shown
// with a name instead of being dropped under a generic bucket.

data class TreeRepresentation(
    val family_id: String,
    val member_id: String,
    val is_self: Boolean = false,
    val has_photo: Boolean = false,
)

data class ConnectedTreeNode(
    val logical_id: String,
    val display_name: String,
    val sex: String? = null,
    val birth_year: Int? = null,
    val is_deceased: Boolean = false,
    val degree: Int? = null,
    // Generation relative to the root (0 = your level; -1 parents; +1 children); drives
    // the connected-tree graph rows. Null = not connected.
    val generation: Int? = null,
    // Kinship relative to the root, derived from the merged edges + sex (e.g.
    // "Sister-in-law" for a connected relative's spouse). Null = not derivable.
    val relation: String? = null,
    val representations: List<TreeRepresentation> = emptyList(),
)

data class ConnectedTreeEdge(
    val from_logical_id: String,
    val to_logical_id: String,
    val relation_type: String, // parent | sibling | partner
)

data class ConnectedUnitRef(
    val family_id: String,
    val name: String,
)

data class ConnectedTreeResponse(
    val root_logical_id: String,
    val units: List<ConnectedUnitRef> = emptyList(),
    val nodes: List<ConnectedTreeNode> = emptyList(),
    val edges: List<ConnectedTreeEdge> = emptyList(),
)

data class FamilyMemberCreate(
    val display_name: String,
    val relationship_label: String? = null,
    val sex: String? = null,
    val birth_year: Int? = null,
    val birth_date: String? = null, // YYYY-MM-DD
    val is_deceased: Boolean = false,
    val deceased_on: String? = null, // YYYY-MM-DD
    val deceased_on_approximate: Boolean = false,
    val blood_type: String? = null,
    // Write-only: on the transition to deceased the server records this as a hereditary
    // condition (not a member column). Only sent when a cause is entered.
    val cause_of_death: String? = null,
    val cause_of_death_hereditary: Boolean = true,
    // Create the person AND relate them to `other_member_id` in ONE request, so a failure saves
    // neither (web `newMemberRelationship`). Null = no link.
    val relationship: NewMemberRelationship? = null,
)

/** The `relationship` of a POST /members body. `new_is_parent` only matters for a "parent" edge:
 *  true = the NEW person is `other_member_id`'s parent, false = their child. */
data class NewMemberRelationship(
    val other_member_id: String,
    val relation_type: String, // parent | sibling | partner
    val new_is_parent: Boolean = true,
    val link_shared_parents: Boolean = true,
    val half: Boolean = false,
    val biological: Boolean = true,
)

data class RelationshipCreate(
    val from_member_id: String,
    val to_member_id: String,
    val relation_type: String, // parent | sibling | partner
    val note: String? = null,
    val link_shared_parents: Boolean = true,
    val half: Boolean = false,
    val biological: Boolean = true,
)

data class RelationshipOut(
    val id: String,
    val from_member_id: String,
    val to_member_id: String,
    val relation_type: String,
    val note: String? = null,
    val half: Boolean = false,
    val biological: Boolean = true,
)

data class FamilyHistoryEntry(
    val shared_id: String,
    val owner_family_id: String? = null,
    val owner_family_name: String? = null,
    val source_member_id: String? = null,
    val source_member_name: String? = null,
    val linked_member_id: String? = null, // the person here this is identity-linked to
    val degree: Int? = null,
    // With no degree: true = not a close blood relative, false or absent = relationship unknown.
    val relatedness_known: Boolean? = null,
    val record_type: String,
    val title: String,
    val body: String? = null,
    val occurred_on: String? = null,
    val inheritance_pattern: String? = null,
    val shared_at: String? = null,
    // Optional on old payloads (read as day when occurred_on is set, else unknown).
    val occurred_on_approximate: Boolean = false,
    val date_precision: String? = null,
    val occurred_year: Int? = null,
    // Typed age at onset (years | approximate | unknown). Optional on old payloads, which
    // read as unknown (ui/RecordOnset.kt onsetAgeLabel); never derived from a date or a birth date.
    val onset_age_years: Int? = null,
    val onset_age_precision: String? = null,
)

data class FamilyHistoryResponse(val entries: List<FamilyHistoryEntry> = emptyList())

data class EpisodeOut(
    val id: String,
    val member_id: String,
    val started_at: String,
    val ended_at: String? = null,
    val kind: String = "other",
    val severity: Int? = null,
    val notes: String? = null,
    val fields: Map<String, String>? = null,
)

data class EpisodeCreate(
    val member_id: String,
    val started_at: String,
    val ended_at: String? = null,
    val kind: String,
    val severity: Int? = null,
    val notes: String? = null,
    val fields: Map<String, String>? = null,
)

data class EpisodeUpdate(
    val started_at: String? = null,
    val ended_at: String? = null,
    val kind: String? = null,
    val severity: Int? = null,
    val notes: String? = null,
)

data class CareProviderOut(
    val id: String,
    val member_id: String? = null,
    val name: String,
    val specialty: String? = null,
    val phone: String? = null,
    val email: String? = null,
    val address: String? = null,
    val notes: String? = null,
    val record_ids: List<String>? = null,
    val created_at: String? = null,
    val roles: List<String>? = null,
    val contact_relationship: String? = null,
) {
    // Twin: iOS CareProviderOut.providerRoles (ApiModelsCare.swift). Gson can supply null.
    val providerRoles: List<String> get() = roles ?: listOf("care_provider")
}

data class CaregiverMemberRow(
    val member_id: String,
    val member_name: String,
    val is_self: Boolean = false,
    val overdue_reminders: Int = 0,
    val upcoming_events: Int = 0,
    val abnormal_labs_recent: Int = 0,
    val critical_labs_recent: Int = 0,
    val supplements_tracked: Int = 0,
    val supplements_behind: Int = 0,
    val supplement_adherence: Double? = null,
    val labs_recent: Int = 0,
    val appointments_tracked: Int = 0,
    // New servers emit counts; old server/cache payloads have unknown assessment coverage.
    val supplements_assessed: Int? = null,
    val supplements_unassessed: Int? = null,
    // The days supplement_adherence covers; the overview's own window when null.
    val supplement_adherence_window_days: Int? = null,
    val last_lab_on: String? = null,
    val last_appointment_on: String? = null,
)

data class CaregiverOverviewOut(
    val generated_on: String,
    val members: List<CaregiverMemberRow> = emptyList(),
    val adherence_window_days: Int? = null,
)

data class CareProviderCreate(
    val member_id: String? = null,
    val name: String,
    val specialty: String? = null,
    val phone: String? = null,
    val email: String? = null,
    val address: String? = null,
    val notes: String? = null,
    // Replace-set on PATCH; Gson drops null so an absent list leaves links untouched.
    val record_ids: List<String>? = null,
    // Omitted on PATCH preserves roles; [] removes every role. Clear relationship with "".
    val roles: List<String>? = null,
    val contact_relationship: String? = null,
)

data class InsurancePolicyOut(
    val id: String,
    val member_id: String? = null,
    val renewal_date: String? = null,
    val insurer: String,
    val plan_name: String? = null,
    val group_number: String? = null,
    val coverage_type: String? = null,
    val policy_number: String? = null,
    val member_number: String? = null,
    val premium: Double? = null,
    val deductible: Double? = null,
    val out_of_pocket_max: Double? = null,
    val currency: String? = null,
    val coverage_notes: String? = null,
    val created_at: String? = null,
)

data class InsurancePolicyCreate(
    val member_id: String? = null,
    val renewal_date: String? = null,
    val insurer: String,
    val plan_name: String? = null,
    val group_number: String? = null,
    val coverage_type: String? = null,
    val policy_number: String? = null,
    val member_number: String? = null,
    val premium: Double? = null,
    val deductible: Double? = null,
    val out_of_pocket_max: Double? = null,
    val currency: String? = null,
    val coverage_notes: String? = null,
)

// --- insurance claims (a claim from submission to payment) ---
data class InsuranceClaimOut(
    val id: String,
    val member_id: String? = null,
    val policy_id: String? = null,
    val provider: String? = null,
    val status: String,
    val service_date: String? = null,
    val claim_number: String? = null,
    val billed_amount: Double? = null,
    val allowed_amount: Double? = null,
    val insurer_paid: Double? = null,
    val patient_owes: Double? = null,
    val currency: String? = null,
    val description: String? = null,
    val notes: String? = null,
    val document_id: String? = null,
    val created_at: String? = null,
)

data class InsuranceClaimCreate(
    val member_id: String? = null,
    val policy_id: String? = null,
    val provider: String? = null,
    val status: String? = null,
    val service_date: String? = null,
    val claim_number: String? = null,
    val billed_amount: Double? = null,
    val allowed_amount: Double? = null,
    val insurer_paid: Double? = null,
    val patient_owes: Double? = null,
    val currency: String? = null,
    val description: String? = null,
    val notes: String? = null,
    val document_id: String? = null,
)

data class InsuranceClaimUpdate(
    val member_id: String? = null,
    val policy_id: String? = null,
    val provider: String? = null,
    val status: String? = null,
    val service_date: String? = null,
    val claim_number: String? = null,
    val billed_amount: Double? = null,
    val allowed_amount: Double? = null,
    val insurer_paid: Double? = null,
    val patient_owes: Double? = null,
    val currency: String? = null,
    val description: String? = null,
    val notes: String? = null,
    val document_id: String? = null,
)

// --- out-of-pocket medical expenses ---
data class MedicalExpenseOut(
    val id: String,
    val member_id: String? = null,
    val policy_id: String? = null,
    val claim_id: String? = null,
    val expense_date: String,
    val category: String,
    val amount: Double,
    val currency: String? = null,
    val paid_to: String? = null,
    val reimbursable: Boolean,
    val reimbursed_amount: Double? = null,
    val description: String? = null,
    val notes: String? = null,
    val document_id: String? = null,
    val created_at: String? = null,
)

data class MedicalExpenseCreate(
    val member_id: String? = null,
    val policy_id: String? = null,
    val claim_id: String? = null,
    val expense_date: String,
    val category: String? = null,
    val amount: Double,
    val currency: String? = null,
    val paid_to: String? = null,
    val reimbursable: Boolean? = null,
    val reimbursed_amount: Double? = null,
    val description: String? = null,
    val notes: String? = null,
    val document_id: String? = null,
)

data class MedicalExpenseUpdate(
    val member_id: String? = null,
    val policy_id: String? = null,
    val claim_id: String? = null,
    val expense_date: String? = null,
    val category: String? = null,
    val amount: Double? = null,
    val currency: String? = null,
    val paid_to: String? = null,
    val reimbursable: Boolean? = null,
    val reimbursed_amount: Double? = null,
    val description: String? = null,
    val notes: String? = null,
    val document_id: String? = null,
)

// --- structured genetics (variant records) — Tier-2 by default ---
data class GeneticVariantOut(
    val id: String,
    val member_id: String,
    val gene: String,
    val variant: String? = null,
    val zygosity: String? = null,
    val classification: String? = null,
    val condition: String? = null,
    val lab: String? = null,
    val tested_on: String? = null,
    val notes: String? = null,
    val exclude_from_processing: Boolean,
    val created_at: String? = null,
)

// PATCH reuses this Create DTO (like CareProvider/Insurance): the server pops empty
// strings on update, so a cleared optional field sends "" (Gson drops null).
data class GeneticVariantCreate(
    val member_id: String,
    val gene: String,
    val variant: String? = null,
    val zygosity: String? = null,
    val classification: String? = null,
    val condition: String? = null,
    val lab: String? = null,
    val tested_on: String? = null,
    val notes: String? = null,
    val exclude_from_processing: Boolean = true,
)

// --- treatment cycles (chemo / biologics / infusions) ---
data class TreatmentCycleOut(
    val id: String,
    val member_id: String,
    val started_on: String,
    val cycle_length_days: Int,
    val cycles_planned: Int? = null,
    val status: String,
    val regimen: String,
    val notes: String? = null,
    // Tier-2 "Keep private" — kept out of reports and any agent path.
    val exclude_from_processing: Boolean = false,
    // The armed infusion-reminder series, if any. Server-owned; drives the bell toggle so a
    // second tap can't fork a duplicate series.
    val reminders_event_id: String? = null,
    val created_at: String? = null,
)

data class TreatmentCycleCreate(
    val member_id: String,
    val regimen: String,
    val started_on: String,
    val cycle_length_days: Int,
    val cycles_planned: Int? = null,
    val status: String = "active",
    val notes: String? = null,
    val exclude_from_processing: Boolean? = null,
)

data class NewbornLogOut(
    val id: String,
    val member_id: String,
    val kind: String,
    val started_at: String,
    val ended_at: String? = null,
    val side: String? = null,
    val volume_ml: Double? = null,
    val diaper: String? = null,
    val notes: String? = null,
)

data class NewbornLogCreate(
    val member_id: String,
    val kind: String,
    val started_at: String,
    val ended_at: String? = null,
    val side: String? = null,
    val volume_ml: Double? = null,
    val diaper: String? = null,
    val notes: String? = null,
)

data class NewbornLogUpdate(
    val started_at: String? = null,
    val ended_at: String? = null,
    val side: String? = null,
    val volume_ml: Double? = null,
    val diaper: String? = null,
    val notes: String? = null,
)

data class DomainFreshness(
    val count: Int = 0,
    val last: String? = null,
)

data class MemberDataQuality(
    val member_id: String,
    val is_deceased: Boolean = false,
    val missing_demographics: List<String> = emptyList(),
    // impossible_dates | ancestry_loop. Null from an older server.
    val problems: List<String>? = null,
    val domains: Map<String, DomainFreshness> = emptyMap(),
)

data class DataQualityOut(
    val members: List<MemberDataQuality> = emptyList(),
    val documents_pending: Int = 0,
    val documents_failed: Int = 0,
    val documents_skipped: Int = 0,
    val overdue_events: Int = 0,
)

data class EventCreate(
    val member_id: String,
    val event_type: String = "appointment",
    val is_reminder: Boolean? = null,
    val scheduled_for: String, // YYYY-MM-DD
    val scheduled_time: String? = null, // HH:MM
    val timezone: String? = null, // IANA zone of scheduled_time
    val title: String,
    val notes: String? = null,
    val location: String? = null,
    val recurrence_interval: Int? = null,
    val recurrence_unit: String? = null, // day | week | month | year
    // CSV of weekday indexes (Mon=0..Sun=6), weekly recurrence only.
    val recurrence_weekdays: String? = null,
    val recurrence_until: String? = null,
    val recurrence_count: Int? = null,
    val reminder_days_before: Int = 7,
    val metric_type: String? = null,
    val custom_metric: String? = null,
    val questionnaire_key: String? = null, // event_type=="assessment": which questionnaire to re-take
    val record_id: String? = null, // event_type=="checkin": linked condition (for the deep-link)
)

data class EventResolve(
    val status: String, // completed | cancelled | missed
    val scheduled_for: String, // the occurrence the person answered for; the row may have moved on
)

data class RecordCreate(
    val member_id: String,
    val record_type: String,
    val title: String,
    val body: String? = null,
    val occurred_on: String? = null,
    val occurred_on_approximate: Boolean = false,
    val ended_on: String? = null,
    val is_hereditary: Boolean = false,
    val inheritance_pattern: String? = null,
    val code_system: String? = null, // icd10 | snomed (the unit's preferred taxonomy)
    val code: String? = null,
    val code_display: String? = null,
    val details: Map<String, String>? = null,
    // "Keep private": exclude from reports, caregiver digest, and the assistant.
    val exclude_from_processing: Boolean? = null,
    // Day | year | unknown; omitted, the server derives day/unknown from occurred_on.
    val date_precision: String? = null,
    val occurred_year: Int? = null,
    // Typed onset pair. A create omits a null pair (unknown); an update sends both whenever
    // the precision is set — a deliberate clear is `null` + "unknown" — and omits both otherwise
    // (ui/Records.kt recordUpdateBody). Never echo the reserved keys inside [details].
    val onset_age_years: Int? = null,
    val onset_age_precision: String? = null,
    // Client-only (never serialised — Gson skips transient fields): the full editor's coding
    // decision for a PATCH, a [com.dossiermd.ui.RecordCoding] wire name. Null = the legacy rule.
    @Transient val coding: String? = null,
)

/** The full record editor's PATCH: every date key explicitly (nulls included) and the coding triad
 *  per [RecordCreate.coding] (preserve omits it, clear sends three nulls, replace sends the chosen
 *  term). Without a decision a coded body replaces and an uncoded one clears, as before.
 *  Never enable serializeNulls globally. Twin: iOS RecordUpdateBody, web recordUpdateBody. */
fun RecordCreate.toUpdateBody(): okhttp3.RequestBody = com.dossiermd.ui.recordUpdateBody(
    this,
    coding?.let(com.dossiermd.ui.RecordCoding::of)
        ?: if (code.isNullOrBlank()) com.dossiermd.ui.RecordCoding.CLEAR else com.dossiermd.ui.RecordCoding.REPLACE,
)

// app/schemas ↔ web lib/types.ts ↔ iOS Data/ApiModelsClinical.swift.
// The server emits all five strings; nullable/default fields deliberately keep
// older cached/test payloads readable when optional coding fields are absent.
data class ConditionConceptOut(
    val label: String,
    val icd10: String? = null,
    val snomed: String? = null,
    val loinc: String? = null,
    val category: String? = null,
)

data class ConditionCatalogOut(val concepts: List<ConditionConceptOut> = emptyList())

typealias ConditionConcept = ConditionConceptOut
typealias ConditionCatalog = ConditionCatalogOut

data class ConnectionOut(
    val id: String,
    val status: String, // pending | accepted | rejected | revoked
    val direction: String, // outgoing (we requested) | incoming (we were asked)
    val other_family_id: String,
    val other_family_name: String,
    val relationship_label: String? = null,
    val created_at: String? = null,
)

/** A connection just ended. [relationships_not_kept]: family links that keeping their people left out. */
data class ConnectionRevokeOut(val id: String, val status: String, val relationships_not_kept: Int = 0)

// Code-only clients ship before the server removes its temporary legacy selector.
data class ConnectionCreate(val connection_code: String, val relationship_label: String? = null)
data class ConnectionCodeStatus(val exists: Boolean, val expires_at: String? = null, val revoked_at: String? = null)
data class ConnectionCodeIssued(val code: String, val expires_at: String)

data class MemberLinkOut(
    val id: String,
    val connection_id: String,
    val status: String, // pending | confirmed | removed
    val a_family_id: String,
    val a_member_id: String,
    val a_member_name: String = "",
    val b_family_id: String,
    val b_member_id: String? = null,
    val b_member_name: String? = null,
    val suggested_member_id: String? = null,
    val suggested_member_name: String? = null,
)

data class LinkCandidateOut(
    val id: String,
    val display_name: String,
    val sex: String? = null,
    val birth_year: Int? = null,
    val is_deceased: Boolean = false,
    val is_self: Boolean = false,
)

data class MemberLinkPropose(val member_id: String, val suggested_member_id: String? = null)
data class MemberLinkConfirm(val member_id: String)

// --- break-glass emergency access (per accepted connection) ---
// Owner grants a connected family the standing right to request an emergency copy of a
// person's chosen report sections, after a veto window, optionally including private items.
data class BreakGlassGrantOut(
    val id: String,
    val member_id: String,
    val member_name: String? = null,
    val connection_id: String,
    val other_family_name: String? = null,
    val sections: List<String> = emptyList(),
    val delay_hours: Int,
    val include_private: Boolean,
    val link_expires_days: Int,
    val active: Boolean,
    val created_at: String? = null,
    // ADR-0061 (device-held families): the open emergency key epoch, whether this device must
    // set new keys before a copy can be prepared, and when the current copy was built.
    val key_epoch: Int = 0,
    val rekey_required: Boolean = false,
    val snapshot_as_of: String? = null,
    // The settings a person approved, sealed on their device under the family key
    // (b64u); null before any keys were made. Opened only by `OutwardShares.rekeyEmergencyGrant`.
    val sealed_approval: String? = null,
    // Read-only, true only for the grant's creator (the one login whose device may
    // set its keys). Review and an edit that sets keys are offered only then.
    val can_set_keys: Boolean = false,
    /** What the live released link(s) carry (owner view only); null = none out. */
    val live_release: BreakGlassLiveReleaseOut? = null,
)

/** A live released emergency link's scope. Empty `sections` = a scope no longer known. */
data class BreakGlassLiveReleaseOut(
    val sections: List<String> = emptyList(),
    val include_private: Boolean = false,
)

data class BreakGlassGrantCreate(
    val member_id: String,
    val connection_id: String,
    val sections: List<String> = emptyList(),
    val delay_hours: Int = 24,
    val include_private: Boolean = false,
    val link_expires_days: Int = 7,
    val emergency_keys: EmergencyKeys? = null,
)

data class BreakGlassGrantUpdate(
    val sections: List<String>? = null,
    val delay_hours: Int? = null,
    val include_private: Boolean? = null,
    val link_expires_days: Int? = null,
    val active: Boolean? = null,
    val emergency_keys: EmergencyKeys? = null,
)

/** One emergency key epoch made on the owner's device (ADR-0061); base64url fields. */
data class EmergencyKeys(
    val epoch: Int,
    val wrapped_share_a: String,
    val wrapped_share_b: String,
    val wrapped_emergency_key: String,
    // `OutwardSeal.sealEmergencyApproval` of the settings these keys are made for.
    val approval: String,
)

/** A released emergency copy, for the contact's own device to open. */
data class EmergencyReleaseOut(
    val request_id: String,
    // The owner family: part of K_emergency's derivation info (ADR-0061).
    val owner_family_id: String? = null,
    // All null for a grant released with no emergency key (the explicit empty block).
    val epoch: Int? = null,
    val wrapped_share_a: String? = null,
    val wrapped_share_b_release: String? = null,
    val snapshot: EmergencySnapshotLink? = null,
)

/** [url] is the report page with the token in its fragment and no key: the device appends
 *  `&k=` and never builds the origin itself. */
data class EmergencySnapshotLink(val token: String, val as_of: String, val expires_at: String, val url: String? = null)

/** `GET …/break-glass-contacts/{connectionId}/key`: the contact family's vault public key, for
 *  wrapping Share A to (ADR-0061). Nothing else about that family. */
data class EmergencyContactKeyOut(
    val family_id: String,
    val key_epoch: Int,
    val pub_vault: String,
    val pub_vault_owner_sig: String? = null,
)

data class EmergencySnapshotActivate(val blob_id: String, val epoch: Int)

data class BreakGlassRequestOut(
    val id: String,
    val grant_id: String,
    val member_id: String,
    val member_name: String? = null,
    val requester_family_name: String? = null,
    val sections: List<String> = emptyList(),
    val include_private: Boolean = false,
    val status: String, // pending | released | vetoed | cancelled
    val reason: String? = null,
    val veto_deadline: String,
    val released_at: String? = null,
    val created_at: String,
    val url: String? = null,
    // ADR-0061: a device-held family's release carries the wrapped shares instead of a url.
    val emergency: EmergencyReleaseOut? = null,
)

data class BreakGlassRequestCreate(val member_id: String, val reason: String? = null)
data class ChangePasswordRequest(val current_password: String, val new_password: String, val preauth_nonce: String? = null, val attempt_grant: String? = null, val totp_code: String? = null, val change_id: String? = null)

data class ChangeEmailRequest(
    val new_email: String, val current_password: String, val preauth_nonce: String? = null, val attempt_grant: String? = null, val totp_code: String? = null, val passkey_handle: String? = null, val passkey_assertion: com.google.gson.JsonObject? = null,
    // A password-never-sent account: the proof of the current password (with
    // `current_password` empty) and its login record rebuilt under the new address.
    val opaque_ceremony_id: String? = null, val opaque_ke3: String? = null, val opaque_rebind: OpaqueRebindRequest? = null,
) {
    override fun toString() = "ChangeEmailRequest([redacted])"
}

// A password-never-sent account proves its current password without sending it
// (`security/OpaqueAccount.kt`). TWIN: web api.gen.ts `OpaqueProofStartIn` … `OpaqueRebindRequest`.
data class OpaqueProofStartIn(val ke1: String, val blinded_element: String? = null)
data class OpaqueProofStartOut(
    val ceremony_id: String,
    val ke2: String,
    val cred_version: Int? = null,
    val evaluated_element: String? = null,
    val server_public_key: String? = null,
)
data class OpaqueRebindRequest(
    val cred_version: Int,
    val opaque_record: String,
    val wrapped_user_keys: String,
    val wrapped_vk_journal: String? = null,
) {
    override fun toString() = "OpaqueRebindRequest([redacted])"
}
data class OpaqueChangePasswordStartIn(val ke1: String, val blinded_element: String)
data class OpaqueChangePasswordStartOut(
    val ceremony_id: String,
    val ke2: String,
    val cred_version: Int,
    val evaluated_element: String,
    val server_public_key: String,
)
data class OpaqueChangePasswordFinishIn(
    val ceremony_id: String,
    val ke3: String,
    val cred_version: Int,
    val opaque_record: String,
    val wrapped_user_keys: String,
    val wrapped_vk_journal: String? = null,
    val totp_code: String? = null,
    val passkey_handle: String? = null,
    val passkey_assertion: com.google.gson.JsonObject? = null,
    val change_id: String? = null,
) {
    override fun toString() = "OpaqueChangePasswordFinishIn([redacted])"
}

data class VerificationSentOut(val status: String? = null)
data class ResendSignupRequest(val email: String)
data class ChangeEmailStartOut(val pending_email: String, val status: String? = null)
data class ConfirmEmailRequest(val code: String)
data class RequestResetRequest(val email: String, val prior_mail_token: String? = null, val prior_signin_code: String? = null)

// Reissue a unit's recovery phrase (re-auth with the caller's current password); the fresh
// 24-word phrase is returned ONCE and the previous one is invalidated.
data class RecoveryReissueRequest(val password: String, val preauth_nonce: String? = null, val attempt_grant: String? = null, val totp_code: String? = null, val passkey_handle: String? = null, val passkey_assertion: com.google.gson.JsonObject? = null) {
    override fun toString() = "RecoveryReissueRequest([redacted])"
}
data class RecoveryReissueOut(val recovery_phrase: String)
data class RecoveryVerifyRequest(val phrase: String)
data class RecoveryVerifyResponse(val valid: Boolean = false, val well_formed: Boolean = false)
data class RecoveryWrapOut(val recovery_wrapped: String? = null, val pub_vault: String? = null)

// Move a login member out to their own personal family (seeded with their slice; their person
// stays here as managed). create_connection auto-links the two families (default true).
// retention: what the OLD family keeps — full_copy (server default when omitted, so an
// older client keeps its exact behaviour) | placeholder | placeholder_hereditary.
data class MoveOutRequest(
    val create_connection: Boolean? = null,
    val retention: String? = null,
    // The same re-auth fields as leave (the new family's phrase is shown here).
    val password: String? = null,
    val totp_code: String? = null,
    val preauth_nonce: String? = null,
    val attempt_grant: String? = null,
    val passkey_handle: String? = null,
    val passkey_assertion: com.google.gson.JsonObject? = null,
) {
    override fun toString() = "MoveOutRequest([redacted])"
}

// Deleting a person re-authenticates like leave (a JSON body on the DELETE).
data class MemberDeleteRequest(
    val password: String,
    val totp_code: String? = null,
    val preauth_nonce: String? = null,
    val attempt_grant: String? = null,
    val passkey_handle: String? = null,
    val passkey_assertion: com.google.gson.JsonObject? = null,
) {
    override fun toString() = "MemberDeleteRequest([redacted])"
}

// Result of a move-out. recovery_phrase is the NEW family's one-time phrase — shown ONCE;
// purged_counts is what a placeholder retention removed from the old family (null otherwise).
data class MoveOutResult(
    val new_family_id: String,
    val recovery_phrase: String,
    val connection_id: String? = null,
    val imported_counts: Map<String, Any?>? = null,
    val purged_counts: Map<String, Any?>? = null,
)

data class AuditEntryOut(
    val id: String,
    val created_at: String,
    val actor_type: String,
    val actor_label: String,
    val action: String,
    val resource: String? = null,
    val reason: String? = null,
)

// Twin: ios/DossierMD/Data/ApiModelsCore.swift (server-owned feature labels/order).
data class PlanFeatureOut(
    val key: String = "",
    val label: String = "",
)

data class UsagePlanSummaryOut(
    // Keep unknown/missing modes distinct: consumers must require a recognized mode.
    val mode: String? = null,
    val display_name: String = "",
    val included_features: List<PlanFeatureOut> = emptyList(),
    val excluded_features: List<PlanFeatureOut> = emptyList(),
    val upgrade_available: Boolean = false,
    val manage_available: Boolean = false,
)

data class UsageOut(
    val members_used: Int = 0,
    val member_seats: Int? = null,
    val users_used: Int = 0,
    val user_seats: Int? = null,
    val storage_used_bytes: Long = 0,
    val storage_quota_bytes: Long? = null,
    val preferred_taxonomy: String = "none",
    val nutrition_units: String = "metric",
    // When true, new records/medications default their "Keep private" toggle on.
    val default_private: Boolean = false,
    val hide_past_reminders: Boolean = true,
    val caregiver_digest_enabled: Boolean = false,
    // Weekly "what changed" summary email (counts + a link, no PHI). Opt-in; the toggle is
    // web-only today, same as caregiver_digest_enabled.
    val digest_email_enabled: Boolean = false,
    // Off by default at launch — clients hide the "Import an archive" UI when false.
    val archive_import_enabled: Boolean = false,
    val plan_summary: UsagePlanSummaryOut? = null,
    // Read-only plan status (Google Play posture: no purchase flow on Android).
    val billing_enabled: Boolean? = null,
    val plan: String? = null, // "free" | "personal" | "family" ("premium" = legacy family tier)
    val plan_status: String? = null, // none|trialing|active|past_due|canceled|unpaid|…
    val trial_ends_at: String? = null,
    val current_period_end: String? = null,
    val cancel_at_period_end: Boolean? = null,
)

// --- billing growth surfaces (Google Play posture: NO purchase flows, NO subscription
// prices, NO checkout links on Android — referral sharing + the promo checklist only) ---

data class BillingPriceOut(
    val amount_cents: Int = 0,
    val currency: String = "usd",
    val interval: String = "month",
)

data class BillingStatusOut(
    val plan: String = "free",
    val status: String = "none",
    val trial_ends_at: String? = null,
    val current_period_end: String? = null,
    val cancel_at_period_end: Boolean? = null,
    val trial_available: Boolean? = null,
    val trial_days: Int? = null,
    val monthly: BillingPriceOut? = null, // never shown on Android (Play posture)
    val annual: BillingPriceOut? = null, // never shown on Android (Play posture)
    // The contract also carries personal_monthly/personal_annual (personal-tier prices) —
    // deliberately NOT mapped: Android never shows prices (Play posture).
    val referral_enabled: Boolean? = null,
    val gift_cards_enabled: Boolean? = null, // no gift-card UI on Android (parity exception)
    val promo_enabled: Boolean? = null,
    val gift_card_month_options: List<Int>? = null,
    val gift_card_price_cents_per_month: Int? = null,
    val gift_card_currency: String? = null,
    val banked_months: Int? = null,
)

data class ReferralEntryOut(
    val status: String = "pending", // pending | rewarded | rejected
    val created_at: String = "",
    val rewarded_at: String? = null,
    val months: Int? = null,
)

data class ReferralInfoOut(
    val code: String? = null,
    val link: String? = null,
    val months_referrer: Int = 0,
    val months_referee: Int = 0,
    val banked_months: Int = 0,
    val earned_months: Int = 0,
    val referrals: List<ReferralEntryOut> = emptyList(),
)

data class ReferralCodeOut(
    val code: String = "",
    val link: String = "",
)

data class PromoChecklistItem(
    val key: String = "", // web | android | integration
    val met: Boolean = false,
    val met_at: String? = null,
)

data class PromoStatusOut(
    val enrolled: Boolean = false,
    val status: String? = null, // active | qualified | granted | expired
    val deadline: String? = null,
    val checklist: List<PromoChecklistItem>? = null,
    val invoices_paid: Int? = null,
    val invoices_required: Int? = null,
    val amount_cents: Int? = null,
    val grant_mode: String? = null, // credit | refund
)

// --- sleep ---------------------------------------------------------------

data class SleepStage(val stage: String, val start: String, val end: String)

data class SleepEntryOut(
    val id: String,
    val member_id: String,
    val night_of: String, // YYYY-MM-DD (morning you woke)
    val source: String = "",
    val sleep_start: String? = null,
    val sleep_end: String? = null,
    val duration_min: Double? = null,
    val quality: Int? = null, // 1–5 perceived
    val awakenings: Int? = null,
    val nocturia: Int? = null, // times up to urinate
    val latency_min: Double? = null,
    val journal: String? = null,
    // Minutes east of UTC the clock times were ENTERED in, so a night logged abroad still
    // reads back as the bedtime that was typed.
    val tz_offset_min: Int? = null,
    val stages: List<SleepStage>? = null,
    val source_app: String? = null,
    val duration_basis: String? = null,
    val in_bed_min: Double? = null,
    val legacy_duration_min: Double? = null,
    val synced_night_of: String? = null, // the vendor's date of a synced night that was moved
)

data class SleepEntryCreate(
    val member_id: String,
    val night_of: String,
    val sleep_start: String? = null,
    val sleep_end: String? = null,
    val duration_min: Double? = null,
    val quality: Int? = null,
    val awakenings: Int? = null,
    val nocturia: Int? = null,
    val latency_min: Double? = null,
    val journal: String? = null,
    val tz_offset_min: Int? = null,
    val stages: List<SleepStage>? = null,
    val source: String = "manual",
    val source_app: String? = null,
    val duration_basis: String? = null,
    val synced_night_of: String? = null,
)

// Edit a logged night in place (PATCH). No member_id — a night can't change person. Gson omits
// nulls by default, so only set fields are sent — matching the backend's exclude_unset semantics
// (omitted = unchanged). Clock-time edits preserve the stored asleep total.
data class SleepEntryUpdate(
    val night_of: String? = null,
    val sleep_start: String? = null,
    val sleep_end: String? = null,
    val duration_min: Double? = null,
    val quality: Int? = null,
    val awakenings: Int? = null,
    val nocturia: Int? = null,
    val latency_min: Double? = null,
    val journal: String? = null,
    val tz_offset_min: Int? = null,
    val stages: List<SleepStage>? = null,
    val source: String? = null,
    val duration_basis: String? = null,
)

private val sleepBodyGson = AppGson

/**
 * This patch as a request body, writing the keys named in [clear] as explicit JSON nulls.
 *
 * Gson omits null fields, and "omitted" is exactly what the endpoint reads as *unchanged* —
 * so a field the editor means to CLEAR cannot simply be left null. Switching an already-timed
 * night to "Just how long" is the case that needs it: without an explicit null the new
 * duration lands but the old `sleep_start`/`sleep_end` survive, and that night keeps counting
 * toward the schedule card and `timedEfficiency`.
 *
 * Scoped to this one body rather than `GsonBuilder().serializeNulls()`, which would turn every
 * unset field into a null on every PATCH in the app — i.e. make each edit wipe what it omits.
 */
fun SleepEntryUpdate.toBody(clear: Set<String> = emptySet()): com.google.gson.JsonObject {
    val o = sleepBodyGson.toJsonTree(this).asJsonObject
    for (key in clear) if (!o.has(key)) o.add(key, com.google.gson.JsonNull.INSTANCE)
    return o
}

// --- cycle (menstrual tracking) ------------------------------------------

data class CycleLogOut(
    val id: String,
    val member_id: String,
    val logged_on: String, // YYYY-MM-DD
    val flow: String? = null, // "spotting" | "light" | "medium" | "heavy"
    val symptoms: List<String> = emptyList(),
    val mood: String? = null,
    val notes: String? = null,
    // Fertility-awareness fields (Tier-1, all optional).
    val bbt: Double? = null, // basal body temperature, °C
    val lh_test: String? = null, // "positive" | "negative"
    val cervical_mucus: String? = null, // "dry"|"sticky"|"creamy"|"eggwhite"|"watery"
    val sexual_activity: String? = null, // "none"|"protected"|"unprotected"
    // "Keep private" (Tier-0): this day is withheld from the physician report, the caregiver
    // digest and the assistant's context — same contract as SupplementOut.
    val exclude_from_processing: Boolean = false,
    // The day's revision: sent back as CycleLogCreate.expected_updated_at to replace this day.
    // Null only in an offline copy saved before the server sent one.
    val updated_at: String? = null,
)

data class CyclePreferenceOut(
    val member_id: String,
    val expected_cycle_length: Int? = null,
    val expected_period_length: Int? = null,
    // User-declared contraception that suppresses ovulation (continuous pill, hormonal IUD,
    // implant): periods stay predicted, the fertile window is not drawn. Never inferred.
    val suppresses_ovulation: Boolean = false,
)

data class CyclePreferenceUpdate(
    val expected_cycle_length: Int? = null,
    val expected_period_length: Int? = null,
    val suppresses_ovulation: Boolean = false,
)

/** PARTIAL preference update — an unsent field keeps its stored value (PUT replaces). */
data class CyclePreferencePatch(
    val expected_cycle_length: Int? = null,
    val expected_period_length: Int? = null,
    val suppresses_ovulation: Boolean? = null,
)

data class CycleLogCreate(
    val member_id: String,
    val logged_on: String,
    val flow: String? = null,
    val symptoms: List<String> = emptyList(),
    val mood: String? = null,
    val notes: String? = null,
    val bbt: Double? = null,
    val lh_test: String? = null,
    val cervical_mucus: String? = null,
    val sexual_activity: String? = null,
    val exclude_from_processing: Boolean? = null,
    // The revision of the saved day this whole-day write replaces (null: none was saved). A
    // stale one is refused with 409 `cycle_day_conflict`, so a late capture can't erase a newer day.
    val expected_updated_at: String? = null,
)

/**
 * PARTIAL update of one day. Only the fields actually sent are written — POST is a whole-day
 * replace that nulls anything omitted, so a caller touching one field must use this.
 * Nullable everywhere (including the flag) so Gson omits what wasn't set.
 */
data class CycleLogPatch(
    val member_id: String,
    val logged_on: String,
    val flow: String? = null,
    val symptoms: List<String>? = null,
    val mood: String? = null,
    val notes: String? = null,
    val bbt: Double? = null,
    val lh_test: String? = null,
    val cervical_mucus: String? = null,
    val sexual_activity: String? = null,
    val exclude_from_processing: Boolean? = null,
    // When set, checked like CycleLogCreate's; Gson omits it when null (an unchecked merge).
    val expected_updated_at: String? = null,
)

/** Standalone intimacy log — sexual activity only, no period/fertility fields. */
data class IntimacyLogCreate(
    val member_id: String,
    val logged_on: String,
    val sexual_activity: String? = null,
)

// --- in-app feedback + help-article helpfulness (operator-visible, not encrypted) ---

data class FeedbackCreate(
    val category: String = "other", // bug | idea | praise | other
    val message: String,
    val page: String? = null,
)

data class HelpVoteCreate(val article_slug: String, val helpful: Boolean)

// --- support tickets ---

data class SupportTicketOut(
    val id: String,
    val subject: String,
    val category: String, // question | bug | account | data | billing | other
    val status: String, // open | pending | resolved | closed
    val priority: String,
    val created_at: String,
    val last_message_at: String,
    // Set when an operator replied since the user last opened the ticket.
    val unread: Boolean = false,
    val message_count: Int = 0,
)

data class SupportMessageOut(
    val id: String,
    val author_type: String, // "user" | "admin"
    val author_name: String? = null,
    val body: String,
    val internal: Boolean = false,
    val created_at: String,
)

/** Ticket + its full message thread. Opening clears the unread flag server-side. */
data class SupportTicketDetailOut(
    val id: String,
    val subject: String,
    val category: String,
    val status: String,
    val priority: String,
    val created_at: String,
    val last_message_at: String,
    val unread: Boolean = false,
    val message_count: Int = 0,
    val messages: List<SupportMessageOut> = emptyList(),
)

data class SupportTicketCreate(
    val subject: String,
    val category: String = "question", // question | bug | account | data | billing | other
    val message: String,
)

data class SupportMessageCreate(val body: String)

// --- pregnancy (week-by-week, kicks, contractions) -----------------------

data class PregnancyOut(
    val id: String,
    val member_id: String,
    val due_date: String? = null, // YYYY-MM-DD
    val last_period_date: String? = null, // YYYY-MM-DD
    val started_on: String,
    val active: Boolean? = null,
    val ended_on: String? = null,
    val notes: String? = null,
    val exclude_from_processing: Boolean = false,
)

data class PregnancyCreate(
    val member_id: String,
    val due_date: String? = null,
    val last_period_date: String? = null,
    val started_on: String? = null,
    val notes: String? = null,
    val exclude_from_processing: Boolean? = null,
)

data class PregnancyUpdate(
    val due_date: String? = null,
    val last_period_date: String? = null,
    val active: Boolean? = null,
    val ended_on: String? = null,
    val notes: String? = null,
    val exclude_from_processing: Boolean? = null,
)

data class PregnancyLogOut(
    val id: String,
    val member_id: String,
    val pregnancy_id: String,
    val kind: String, // "kick_session" | "contraction"
    val started_at: String, // ISO-8601 instant
    val ended_at: String? = null,
    val count: Int? = null,
    val intensity: Int? = null,
    val notes: String? = null,
)

data class PregnancyLogCreate(
    val pregnancy_id: String,
    val kind: String,
    val started_at: String,
    val ended_at: String? = null,
    val count: Int? = null,
    val intensity: Int? = null,
    val notes: String? = null,
)

// --- immunizations -------------------------------------------------------

data class ImmunizationOut(
    val id: String,
    val member_id: String,
    val vaccine_code: String,
    val dose_number: Int? = null,
    val given_on: String? = null, // YYYY-MM-DD
    val lot: String? = null,
    val provider: String? = null,
    val site: String? = null,
    val notes: String? = null,
)

// Travel-health catalog (curated Tier-0 reference data; served as a plain dict).
data class TravelCatalogOut(
    val disclaimer: String = "",
    val destinations: List<TravelDestinationOut> = emptyList(),
)

data class TravelDestinationOut(
    val key: String,
    val name: String,
    val region: String = "",
    val vaccines: List<TravelVaccineOut> = emptyList(),
    val medications: List<TravelMedicationOut> = emptyList(),
    val advice: List<String> = emptyList(),
)

data class TravelVaccineOut(
    val code: String,
    val name: String,
    val requirement: String, // "required" | "recommended" | "routine"
    val note: String = "",
)

data class TravelMedicationOut(
    val name: String,
    val category: String, // "malaria" | "travellers_diarrhoea" | "altitude"
    val note: String = "",
)

data class ImmunizationCreate(
    val member_id: String,
    val vaccine_code: String,
    val dose_number: Int? = null,
    val given_on: String? = null,
    val lot: String? = null,
    val provider: String? = null,
    val site: String? = null,
    val notes: String? = null,
)

// --- nutrition -----------------------------------------------------------

/** Nutrient set — flat fields matching the API's Nutrients schema. */
data class Nutrients(
    val calories: Double = 0.0,
    val protein_g: Double = 0.0,
    val carbs_g: Double = 0.0,
    val fat_g: Double = 0.0,
    val saturated_fat_g: Double = 0.0,
    val fiber_g: Double = 0.0,
    val sugar_g: Double = 0.0,
    val sodium_mg: Double = 0.0,
    val cholesterol_mg: Double = 0.0,
    val potassium_mg: Double = 0.0,
    // micronutrients (vitamins + minerals)
    val vitamin_a_ug: Double = 0.0,
    val vitamin_c_mg: Double = 0.0,
    val vitamin_d_iu: Double = 0.0,
    val vitamin_b12_ug: Double = 0.0,
    val folate_ug: Double = 0.0,
    val iron_mg: Double = 0.0,
    val calcium_mg: Double = 0.0,
    val magnesium_mg: Double = 0.0,
    val zinc_mg: Double = 0.0,
)

/** Catalog item — the API flattens the nutrients onto the item (FoodCatalogItemOut
 *  extends Nutrients), so these are top-level fields, not a nested object. */
data class FoodCatalogItemOut(
    val id: String,
    val name: String,
    val brand: String? = null,
    val serving_qty: Double = 1.0,
    val serving_unit: String = "serving",
    val verified: Boolean = false,
    val is_custom: Boolean = false,
    // custom | seed | off | usda. Null from an older server.
    val source: String? = null,
    val calories: Double = 0.0,
    val protein_g: Double = 0.0,
    val carbs_g: Double = 0.0,
    val fat_g: Double = 0.0,
    val saturated_fat_g: Double = 0.0,
    val fiber_g: Double = 0.0,
    val sugar_g: Double = 0.0,
    val sodium_mg: Double = 0.0,
    val cholesterol_mg: Double = 0.0,
    val potassium_mg: Double = 0.0,
    // micronutrients (vitamins + minerals) — present when the source DB carries them
    val vitamin_a_ug: Double = 0.0,
    val vitamin_c_mg: Double = 0.0,
    val vitamin_d_iu: Double = 0.0,
    val vitamin_b12_ug: Double = 0.0,
    val folate_ug: Double = 0.0,
    val iron_mg: Double = 0.0,
    val calcium_mg: Double = 0.0,
    val magnesium_mg: Double = 0.0,
    val zinc_mg: Double = 0.0,
)

/** Create a family-custom catalog food (nutrients per serving, flat). */
data class FoodCatalogCreate(
    val name: String,
    val brand: String? = null,
    val serving_qty: Double = 1.0,
    val serving_unit: String = "serving",
    val calories: Double = 0.0,
    val protein_g: Double = 0.0,
    val carbs_g: Double = 0.0,
    val fat_g: Double = 0.0,
    val saturated_fat_g: Double = 0.0,
    val fiber_g: Double = 0.0,
    val sugar_g: Double = 0.0,
    val sodium_mg: Double = 0.0,
    val cholesterol_mg: Double = 0.0,
    val potassium_mg: Double = 0.0,
    // micronutrients (vitamins + minerals) — so a saved custom food carries them too
    val vitamin_a_ug: Double = 0.0,
    val vitamin_c_mg: Double = 0.0,
    val vitamin_d_iu: Double = 0.0,
    val vitamin_b12_ug: Double = 0.0,
    val folate_ug: Double = 0.0,
    val iron_mg: Double = 0.0,
    val calcium_mg: Double = 0.0,
    val magnesium_mg: Double = 0.0,
    val zinc_mg: Double = 0.0,
)

data class FoodEntryOut(
    val id: String,
    val member_id: String,
    val logged_on: String, // YYYY-MM-DD
    val meal: String, // breakfast | lunch | dinner | snack
    val name: String,
    val brand: String? = null,
    val quantity: Double = 1.0,
    val serving_unit: String = "serving",
    val nutrients: Nutrients = Nutrients(),
    // How these numbers were arrived at (Tier-0 provenance) — see ui/Nutrients.kt isApprox.
    val source: String = "manual",
    val confidence: Double? = null, // estimates only
    val meal_photo_id: String? = null,
)

data class FoodEntryCreate(
    val member_id: String,
    val logged_on: String,
    val meal: String = "snack",
    val name: String,
    val brand: String? = null,
    val quantity: Double = 1.0,
    val serving_unit: String = "serving",
    val nutrients: Nutrients,
    // The SERVER cannot infer this — every tab posts an identical body — so the client says
    // which path produced the row and the server only re-validates it.
    val source: String = "manual",
    val confidence: Double? = null,
    val meal_photo_id: String? = null,
)

/** One row of a batch confirm (what an estimate saves). */
data class FoodEntryItem(
    val name: String,
    val brand: String? = null,
    val quantity: Double = 1.0,
    val serving_unit: String = "serving",
    val nutrients: Nutrients,
    val source: String = "manual",
    val confidence: Double? = null,
)

data class FoodEntryBatch(
    val member_id: String,
    val logged_on: String,
    val meal: String = "snack",
    val meal_photo_id: String? = null,
    val entries: List<FoodEntryItem>,
)

data class FoodEntryBatchReplayOut(val id: String, val idempotent_replay: Boolean)

/** TWIN: iOS ApiModelsNutrition.swift / web api.ts foodBatchResult. No invented replay rows. */
@com.google.gson.annotations.JsonAdapter(FoodBatchCreateResult.Adapter::class)
sealed class FoodBatchCreateResult {
    data class Created(val entries: List<FoodEntryOut>) : FoodBatchCreateResult()
    data class Replayed(val memberId: String) : FoodBatchCreateResult()

    fun verifiedFor(memberId: String): FoodBatchCreateResult {
        val matches = when (this) {
            is Created -> entries.isNotEmpty() && entries.all { it.member_id == memberId }
            is Replayed -> this.memberId == memberId
        }
        if (memberId.isBlank() || !matches) throw com.google.gson.JsonParseException("Food batch response was not confirmed")
        return this
    }

    class Adapter : com.google.gson.JsonDeserializer<FoodBatchCreateResult> {
        override fun deserialize(json: com.google.gson.JsonElement, type: java.lang.reflect.Type,
            context: com.google.gson.JsonDeserializationContext): FoodBatchCreateResult {
            fun invalid(): Nothing = throw com.google.gson.JsonParseException("Food batch response was not confirmed")
            fun string(obj: com.google.gson.JsonObject, key: String): String {
                val value = obj.get(key) ?: invalid()
                if (!value.isJsonPrimitive || !value.asJsonPrimitive.isString) invalid()
                return value.asString
            }
            if (json.isJsonArray && json.asJsonArray.size() > 0) {
                return Created(json.asJsonArray.map { value ->
                    if (!value.isJsonObject) invalid()
                    val obj = value.asJsonObject
                    if (string(obj, "id").isBlank() || string(obj, "member_id").isBlank()) invalid()
                    for (key in listOf("logged_on", "meal", "name")) string(obj, key)
                    val nutrients = obj.get("nutrients") ?: invalid()
                    if (!nutrients.isJsonObject || nutrients.asJsonObject.entrySet().any {
                        !it.value.isJsonPrimitive || !it.value.asJsonPrimitive.isNumber || !it.value.asDouble.isFinite()
                    }) invalid()
                    for (key in listOf("quantity", "confidence")) {
                        val scalar = obj.get(key) ?: continue
                        if (key == "confidence" && scalar.isJsonNull) continue
                        if (!scalar.isJsonPrimitive || !scalar.asJsonPrimitive.isNumber || !scalar.asDouble.isFinite()) invalid()
                    }
                    for (key in listOf("serving_unit", "source", "brand", "meal_photo_id")) {
                        val scalar = obj.get(key) ?: continue
                        if (key in listOf("brand", "meal_photo_id") && scalar.isJsonNull) continue
                        if (!scalar.isJsonPrimitive || !scalar.asJsonPrimitive.isString) invalid()
                    }
                    context.deserialize<FoodEntryOut>(value, FoodEntryOut::class.java)
                })
            }
            if (!json.isJsonObject) invalid()
            val obj = json.asJsonObject
            val id = string(obj, "id")
            val replay = obj.get("idempotent_replay") ?: invalid()
            if (id.isBlank() || !replay.isJsonPrimitive || !replay.asJsonPrimitive.isBoolean || !replay.asBoolean) invalid()
            return Replayed(id)
        }
    }
}

data class MealPhotoOut(
    val id: String,
    val member_id: String,
    val logged_on: String,
    val meal: String,
    val content_type: String = "image/jpeg",
    val size_bytes: Int = 0,
)

data class FoodEstimateRequest(
    val member_id: String,
    val description: String? = null,
    val meal_photo_id: String? = null,
)

data class EstimatedItemOut(
    val name: String,
    val quantity: Double = 1.0,
    val serving_unit: String = "serving",
    val nutrients: Nutrients? = null, // null = unresolved; the user must say what it was
    val confidence: Double? = null,
    val source: String = "text_estimate",
    val raw_text: String = "",
)

data class FoodEstimateOut(
    val meal_photo_id: String? = null,
    val items: List<EstimatedItemOut> = emptyList(),
    // EU AI Act Art. 50 disclosure — present only when a generative model was involved.
    val ai_disclosure: String = "",
)

/** What this deployment can actually do, so the camera is hidden rather than failing. */
data class FoodEstimateStatusOut(
    val text: Boolean = true,
    val photo: Boolean = false,
    val provider: String = "",
    val external: Boolean = false,
    val provider_host: String? = null,
    val consent_required: Boolean = false,
    val consent_granted: Boolean = false,
)

data class NutritionGoalOut(
    val member_id: String,
    val calorie_target: Int = 2000,
    val protein_g: Int = 100,
    val carbs_g: Int = 250,
    val fat_g: Int = 67,
    val water_target_ml: Int = 2000, // daily hydration target (ml); 0 = no target
    val dri_preset: String = "",
    val nutrient_targets: Map<String, Double> = emptyMap(),
    val meals: List<String>? = null, // custom meal slots; null = default meals
)

// One food that is a rich source of a nutrient, per 100 g. No `unit`: the caller already
// knows which nutrient it asked for (see NUTRIENT_UNITS in Nutrients.kt).
data class NutrientSourceOut(
    val name: String,
    val per_100g: Double,
)

// --- saved meals (meal presets) ------------------------------------------
// A reusable meal (name + defined macros) re-logged to the diary in one tap.

data class MealPresetOut(
    val id: String,
    val name: String,
    val meal: String = "snack", // breakfast | lunch | dinner | snack
    val items: String? = null, // optional free-text list of what's in the meal
    val member_id: String? = null,
    val nutrients: Nutrients = Nutrients(),
)

data class MealPresetCreate(
    val name: String,
    val meal: String = "snack",
    val items: String? = null,
    val member_id: String? = null,
    val nutrients: Nutrients,
)

data class MealPresetLog(
    val member_id: String,
    val logged_on: String, // YYYY-MM-DD
    val meal: String? = null, // override the preset's meal; null = use the preset's
)

data class NutritionGoalUpdate(
    val calorie_target: Int,
    val protein_g: Int,
    val carbs_g: Int,
    val fat_g: Int,
    val water_target_ml: Int = 2000, // daily hydration target (ml); 0 = no target
    val dri_preset: String = "",
    val nutrient_targets: Map<String, Double> = emptyMap(),
    val meals: List<String>? = null, // custom meal slots; null = leave unchanged / default
)

// --- exercise / workouts -------------------------------------------------

data class ExerciseCatalogItemOut(
    val id: String,
    val name: String,
    val measurement_type: String = "weight_reps",
    val category: String = "strength",
    val primary_muscles: List<String> = emptyList(),
    val secondary_muscles: List<String> = emptyList(),
    val equipment: String? = null,
    val mechanic: String? = null,
    val force: String? = null,
    val met: Double = 3.5,
    val default_unit: String? = null,
    val is_distance_based: Boolean = false,
    val verified: Boolean = false,
    val is_custom: Boolean = false,
)

/** One logged set. Used for both create + read (id null on create). Only the fields
 *  relevant to the exercise's measurement type are populated. */
data class WorkoutSetDto(
    val id: String? = null,
    val set_type: String = "working",
    val completed: Boolean = true,
    val weight: Double? = null,
    val reps: Int? = null,
    val distance_m: Double? = null,
    val duration_seconds: Int? = null,
    val rpe: Double? = null,
    val rir: Int? = null,
    val note: String? = null,
)

data class WorkoutExerciseDto(
    val id: String? = null,
    val catalog_item_id: String? = null,
    val name: String,
    val measurement_type: String = "weight_reps",
    val superset_group: Int? = null,
    val rest_seconds: Int? = null,
    val note: String? = null,
    val sets: List<WorkoutSetDto> = emptyList(),
)

data class WorkoutSessionOut(
    val id: String,
    val member_id: String,
    val performed_on: String,
    val activity_type: String = "strength_training",
    val status: String = "completed",
    val started_at: String? = null,
    val ended_at: String? = null,
    // Nullable: optional in the contract. Readers fall back to "manual".
    val source: String? = null,
    val position: Int = 0,
    val title: String? = null,
    val notes: String? = null,
    // Attended-class metadata (classes-family sessions).
    val class_name: String? = null,
    val studio: String? = null,
    val instructor: String? = null,
    // Retrospective session duration in minutes (live sessions carry started/ended).
    val duration_min: Double? = null,
    val exercises: List<WorkoutExerciseDto> = emptyList(),
    // Tier-0 GPS route summary (the full track is at .../workout-sessions/{id}/route).
    val has_route: Boolean = false,
    val total_distance_m: Double? = null,
    val elevation_gain_m: Double? = null,
    val elevation_loss_m: Double? = null,
    val moving_seconds: Int? = null,
    val break_count: Int? = null,
    val source_app: String? = null,
    val external_id: String? = null,
    val elapsed_seconds: Int? = null,
    val avg_hr: Int? = null,
    val max_hr: Int? = null,
    val calories: Double? = null,
    val tz_offset_min: Int? = null,
)

data class WorkoutSessionCreate(
    val member_id: String,
    val performed_on: String,
    val activity_type: String = "strength_training",
    val status: String = "completed",
    val started_at: String? = null,
    val ended_at: String? = null,
    val source: String = "manual",
    val title: String? = null,
    val notes: String? = null,
    val class_name: String? = null,
    val studio: String? = null,
    val instructor: String? = null,
    val duration_min: Double? = null,
    val exercises: List<WorkoutExerciseDto> = emptyList(),
    val route: List<RoutePoint>? = null,
    val source_app: String? = null,
)

/** One GPS fix on a cardio route (Tier-1). t = epoch seconds; ele metres; hr/cad optional. */
data class RoutePoint(
    val lat: Double,
    val lng: Double,
    val ele: Double? = null,
    val t: Double? = null,
    val hr: Int? = null,
    val cad: Int? = null,
)

/** The decrypted GPS track for a session — lazy-loaded, never in the session list. */
data class WorkoutRouteOut(
    val points: List<RoutePoint> = emptyList(),
)

data class WorkoutGoalOut(
    val member_id: String,
    val weekly_sessions_target: Int = 3,
    val weekly_active_minutes_target: Int = 150,
    val weekly_sets_target: Int? = null,
    val weekly_distance_m_target: Int? = null,
    val max_hr_override: Int? = null,
    val resting_hr: Int? = null,
)

data class WorkoutGoalUpdate(
    val weekly_sessions_target: Int = 3,
    val weekly_active_minutes_target: Int = 150,
    val weekly_sets_target: Int? = null,
    val weekly_distance_m_target: Int? = null,
    val max_hr_override: Int? = null,
    val resting_hr: Int? = null,
)

/** A planned set in a routine — the numbers are targets (no completion flag). */
data class RoutineSetDto(
    val set_type: String = "working",
    val weight: Double? = null,
    val reps: Int? = null,
    val distance_m: Double? = null,
    val duration_seconds: Int? = null,
)

data class RoutineExerciseDto(
    val catalog_item_id: String? = null,
    val name: String,
    val measurement_type: String = "weight_reps",
    val superset_group: Int? = null,
    val rest_seconds: Int? = null,
    val sets: List<RoutineSetDto> = emptyList(),
)

data class RoutineOut(
    val id: String,
    val name: String,
    val activity_type: String = "strength_training",
    val member_id: String? = null,
    val notes: String? = null,
    val exercises: List<RoutineExerciseDto> = emptyList(),
    val shared: Boolean = false,
)

data class RoutineCreate(
    val name: String,
    val activity_type: String = "strength_training",
    val member_id: String? = null,
    val notes: String? = null,
    val exercises: List<RoutineExerciseDto> = emptyList(),
    val shared: Boolean = false,
)

data class RoutineUpdate(val shared: Boolean? = null, val name: String? = null)

data class RoutineCopy(val routine_id: String)

// --- training plans (multi-day programs) ---------------------------------
data class WorkoutPlanDayDto(
    val label: String,
    val routine_id: String? = null,
)

data class WorkoutPlanOut(
    val id: String,
    val name: String,
    val member_id: String? = null,
    val notes: String? = null,
    val days: List<WorkoutPlanDayDto> = emptyList(),
)

data class WorkoutPlanCreate(
    val name: String,
    val member_id: String? = null,
    val notes: String? = null,
    val days: List<WorkoutPlanDayDto> = emptyList(),
)

// --- integrations (server-pulled sources, e.g. Withings) ------------

data class IntegrationOut(
    val id: String,
    val provider: String,
    val member_id: String,
    val member_name: String? = null,
    val status: String = "active",
    val region: String? = null,
    val last_synced_at: String? = null,
    val last_error: String? = null,
    val reading_count: Int = 0,
    val beta: Boolean = false,
    val unavailable: List<String>? = null,
)

data class OAuthAuthorizeOut(val provider: String, val authorize_url: String)

data class OAuthComplete(val member_id: String, val code: String, val state: String)

// --- family users / memberships + invitations ----------------------------

data class MembershipOut(
    val user_id: String,
    val email: String,
    val display_name: String,
    val role: String,
    val is_self: Boolean = false,
    val member_id: String? = null,
    val pending_role: String? = null,
    val email_status: String? = null,
)

data class MembershipUpdate(val role: String)

// TWIN: iOS Data/ApiModelsCore.swift InvitationOut; invitation acceptance opens the web flow.
data class InvitationOut(
    val id: String,
    val family_id: String,
    val email: String,
    val role: String,
    val status: String,
    val member_id: String? = null,
    // "join" (become a co-member here) | "graduation" (leave with your own account).
    // Null on an older server → treat as "join".
    val kind: String? = null,
    val created_at: String,
    val expires_at: String,
    // The RAW token, present only on create/resend (stored hashed at rest → null on list).
    val token: String? = null,
    val email_delivery: String? = null,
)

data class InvitationCreate(
    val email: String,
    val role: String = "member",
    val member_id: String? = null,
    val name: String? = null,
)

// --- automatic family sharing policy --------------------------------------

data class SharingPolicyOut(
    val id: String,
    val family_id: String,
    val enabled: Boolean = false,
    val max_degree: Int = 1,
    val only_hereditary: Boolean = true,
    val receive_history_alerts: Boolean = true,
)

/** A partial update: set only what changed. Resending the other fields from a stale read could undo
 *  another admin's narrowing. An omitted field must stay out of the body (null is refused). */
data class SharingPolicyUpdate(
    val enabled: Boolean? = null,
    val max_degree: Int? = null,
    val only_hereditary: Boolean? = null,
    val receive_history_alerts: Boolean? = null,
)

// --- temporary document share links ---------------------------------------

data class ShareLinkOut(
    val id: String,
    // token/url are returned only in the create response; the list endpoint
    // omits them (tokens are hashed at rest).
    val token: String? = null,
    val url: String? = null,
    // The generated one-time password is returned ONCE, in the create response.
    val password: String? = null,
    val password_protected: Boolean = false,
    // True when the link was emailed to recipient_email by the server.
    val emailed: Boolean = false,
    val expires_at: String,
    val created_at: String,
    val last_accessed_at: String? = null,
    val access_count: Int = 0,
    // Whether THIS caller may revoke it: its creator, or an owner/admin. Nullable on
    // purpose: an older server omits it (and let any member revoke), so null reads as allowed.
    val can_revoke: Boolean? = null,
)

/** One active outbound grant for the central "Sharing & access" dashboard. `kind`
 *  selects the revoke endpoint (document_link/report_link/connection/record_share). */
data class ShareOverviewItem(
    val kind: String,
    val id: String,
    val title: String,
    val subtitle: String? = null,
    val status: String = "active", // active | expired | revoked
    val created_at: String,
    val expires_at: String? = null,
    val access_count: Int? = null,
    val last_accessed_at: String? = null,
    val password_protected: Boolean = false,
    // report_link only: a legacy link whose sections need review.
    val review_required: Boolean = false,
    // document_link/report_link only: whether THIS caller may revoke it — its creator, or an
    // owner/admin. Null from an older server, which let any member revoke.
    val can_revoke: Boolean? = null,
    // Client-only (never on the wire): a report_schedule row's state from its `active` —
    // active | paused | unknown (an older server omits `active`). Set by sharingAccessItems.
    @Transient val schedule_state: String? = null,
)

/** Active and review-paused report schedules are additive, keeping the share-item kinds stable. */
data class ReportScheduleOverviewItem(
    val id: String,
    val title: String,
    val created_at: String,
    val password_protected: Boolean = false,
    val created_by_name: String? = null,
    val member_id: String,
    val cadence: String,
    val recipient_email: String,
    // An older server omits them (active then stays unknown, never guessed paused).
    val template_id: String? = null,
    val active: Boolean? = null,
    val last_status: String? = null,
)

data class SharesOverview(
    val items: List<ShareOverviewItem> = emptyList(),
    val report_schedules: List<ReportScheduleOverviewItem> = emptyList(),
)

/** One global-search result; `kind` + `member_id` route to the person page. */
data class SearchHit(
    val kind: String,
    val id: String,
    val title: String,
    val subtitle: String? = null,
    val member_id: String? = null,
    val regimen_kind: String? = null,
)

data class SearchResults(
    val query: String = "",
    val hits: List<SearchHit> = emptyList(),
    val truncated: Boolean = false,
)

data class ShareLinkCreate(
    val expires_in_days: Int = 14,
    val password_protect: Boolean = true,
    val recipient_email: String? = null,
)

// --- device-sealed outward sharing (ADR-0061) -------------------------------
// The server never receives a link key or a password: prepare returns what the device seals,
// the envelope goes up as bytes, activate mints the token. Nothing here is queued offline.

data class ReportLinkPrepare(
    val sections: List<String>? = null,
    val condition_ids: List<String> = emptyList(),
    val expires_in_days: Int = 14,
    val password: Boolean = true,
    val window_days: Int? = null,
    val hub_ref: String? = null,
    val label: String? = null,
    val review_token: String? = null,
)

data class SealedDocumentLinkPrepare(
    val expires_in_days: Int = 14,
    val password: Boolean = true,
)

data class OutwardPrepared(
    // What the server reserved, checked against what the device asked for before it seals:
    // the copy's purpose, its person and the owning link / schedule / run / grant.
    val purpose: String? = null,
    val member_id: String? = null,
    val schedule_id: String? = null,
    val grant_id: String? = null,
    val blob_id: String,
    // Plain Gson bypasses constructor defaults, so the list fields stay nullable on the wire and
    // the getters below read a missing one as empty (as CollectionDetailOut does).
    @SerializedName("blob_ids") val blobIdsWire: List<String>? = null,
    @SerializedName("document_ids") val documentIdsWire: List<String>? = null,
    val as_of: String,
    val expires_at: String,
    val link_id: String? = null,
    val run_id: String? = null,
    val epoch: Int? = null,
    // The report JSON the device seals, verbatim (never re-serialised from a DTO, which would
    // drop fields this client does not model).
    val report: com.google.gson.JsonObject? = null,
    val wrapped_key: String? = null,
) {
    val blob_ids: List<String> get() = blobIdsWire.orEmpty()
    val document_ids: List<String> get() = documentIdsWire.orEmpty()
}

data class SealedLinkActivate(val auth_salt: String? = null, val auth_verifier: String? = null)

/** [url] is the public page with the token in its fragment and no key; the device appends `&k=`. */
data class SealedLinkCreated(val link_id: String, val token: String, val expires_at: String, val as_of: String, val url: String? = null)

data class OutwardPendingSchedule(val schedule_id: String, val run_for: String, val reason: String)
data class OutwardPendingEmergency(val grant_id: String, val reason: String)
data class OutwardPendingOut(
    @SerializedName("schedules") val schedulesWire: List<OutwardPendingSchedule>? = null,
    @SerializedName("emergency") val emergencyWire: List<OutwardPendingEmergency>? = null,
) {
    val schedules: List<OutwardPendingSchedule> get() = schedulesWire.orEmpty()
    val emergency: List<OutwardPendingEmergency> get() = emergencyWire.orEmpty()
}

/** A sealed schedule's keys: the server stores the salt, a verifier and pw_root sealed
 *  under DK_Standard; never the password. */
data class SealedScheduleKeys(
    val kdf_salt: String,
    val kdf_params: String = "argon2id-19456-2-1",
    val auth_verifier: String,
    val wrapped_schedule_key: String,
)

// --- document measurement extraction --------------------------------------

data class ExtractedMeasurement(
    val metric_type: String,
    val value: Double,
    val value2: Double? = null,
    val unit: String? = null,
    val label: String,
    val context: String = "", // surrounding line, so the reviewer sees where it came from
    val measured_at: String? = null, // ISO datetime detected on the reading's line, if any
    // Aggregate qualifier ("mean"/"min"/"max"/…): a summary statistic, not a point-in-time
    // reading — badge + default-exclude in the review UI.
    val qualifier: String? = null,
    // Two-reader provenance (backend app/services/extract_llm.py): "regex" is the
    // deterministic parser, "llm" the optional AI second reader, "both" when they agreed.
    // Defaults keep an older server's response decoding cleanly.
    val source: String = "regex",
    val confidence: Double = 1.0,
    // Set when the readers disagreed — names the other reading so the reviewer can adjudicate.
    val conflict: String? = null,
)

data class DocumentExtract(
    val member_id: String,
    val text_preview: String = "",
    val candidates: List<ExtractedMeasurement> = emptyList(),
    val extraction_review_version: Int? = null,
)

data class ExtractedLabResult(
    val analyte: String,
    val analyte_label: String,
    // Null when the report prints only a limit: [value_text] ("< 0.5") and [ref_text] hold it.
    val value: Double? = null,
    val unit: String? = null,
    val ref_low: Double? = null,
    val ref_high: Double? = null,
    val value_text: String? = null,
    val ref_text: String? = null,
    val label: String = "",
    val context: String = "",
    // Same two-reader provenance as ExtractedMeasurement.
    val source: String = "regex",
    val confidence: Double = 1.0,
    val conflict: String? = null,
    // The report's own marker (null when none could be read).
    val report_flag: String? = null,
    // The report prints a range or marker the parser couldn't read: suggest no range.
    val range_unread: Boolean = false,
)

data class DocumentLabExtract(
    val member_id: String,
    val text_preview: String = "",
    val panel_type_guess: String = "custom",
    val collected_on: String? = null,
    val candidates: List<ExtractedLabResult> = emptyList(),
    val extraction_review_version: Int? = null,
)

// Site-admin DTOs (stats, user directory, food/code ingestion) live only in the
// SEPARATE operator console app — removed from this patient app.

// --- supplements ---------------------------------------------------------

/** Whether a regimen's adherence figure can exist yet:
 *  `available` | `waiting` (with [minimum_days]/[available_on]) | `start_unknown` | `too_sparse`.
 *  Twins: web `AdherenceAvailability`, iOS `AdherenceAvailabilityOut`. */
data class AdherenceAvailabilityOut(
    val status: String,
    val minimum_days: Int? = null,
    val available_on: String? = null,
)

data class SupplementOut(
    val id: String,
    val member_id: String,
    val kind: String = "supplement", // supplement | medication
    val active: Boolean = true,
    // daily | twice_daily | thrice_daily | weekly | as_needed | custom — DERIVED from `schedule`
    // since the dose-schedule change (custom = anything richer than the five legacy values).
    val frequency: String = "daily",
    // A finite course (antibiotics) vs an ongoing regimen (blood pressure); course_complete
    // = past its planned end; days_remaining = days left in an active course (0 = today).
    val is_course: Boolean = false,
    val course_complete: Boolean = false,
    val days_remaining: Int? = null,
    val started_on: String? = null,
    val ended_on: String? = null,
    // Every recorded period, oldest first. started_on/ended_on above are only the CURRENT
    // period (reactivation clears the end date); this is the history the regimen overlay
    // draws. Null on a response from a server older than that change.
    val spans: List<SupplementSpanOut>? = null,
    val name: String,
    val brand: String? = null,
    val dose: Double? = null,
    val dose_unit: String? = null,
    val form: String? = null,
    val timing: String? = null, // time-of-day label (morning/noon/…); null = any time
    // How to take it relative to food/water (no_preference/with_food/empty_stomach/…);
    // distinct from `timing` (time of day). Null = unset.
    val intake_timing: String? = null,
    val route: String? = null, // medication route (oral/topical/injection/…)
    val prescriber: String? = null,
    val source_url: String? = null, // optional reference/product link
    // Clock-times ("HH:MM") of the supplement's current reminders, for edit prefill.
    val reminder_times: List<String> = emptyList(),
    val notes: String? = null,
    val storage: String? = null, // optional storage instructions ("Keep refrigerated", …)
    // taken_today = today's target met; doses_today = #logged today; target_per_day =
    // doses per dose day (the schedule's slot count; null only for as_needed).
    val taken_today: Boolean = false,
    val doses_today: Int = 0,
    val target_per_day: Int? = null,
    // adherence_30d = doses taken / the doses the SCHEDULE expected over the days the regimen was
    // active (schedule-aware: a skipped day expects nothing). Its null means TWO different things
    // and must never be collapsed: as_needed (no schedule to be adherent to) OR a scheduled
    // regimen the server declined to score yet (too little history, or nothing expected in the
    // window). Render the second with ADHERENCE_NO_HISTORY(availability), never "As needed"
    // (decide "as needed" from the schedule: `takenAsNeeded`).
    val adherence_30d: Double? = null,
    // Why there is no figure yet, and when there will be; null for as needed. Absent
    // from responses cached before it existed (null): `regimenHistoryMessage` then
    // works it out with the same pure helper.
    val adherence_availability: AdherenceAvailabilityOut? = null,
    val reminder_event_id: String? = null,
    // Optional nutrient contributions per dose-day (nutrient key -> amount).
    val nutrients: Map<String, Double> = emptyMap(),
    // Structured identity. supplement_class is always populated (stored override or derived
    // from supplement names server-side; medication defaults to other); code_system = "unii" when coded; unii_code/_display decrypted.
    val supplement_class: String? = null,
    val code_system: String? = null,
    val unii_code: String? = null,
    val unii_display: String? = null,
    // "Keep private": excluded from reports, the caregiver digest, and the assistant.
    val exclude_from_processing: Boolean = false,
    // When it is taken — the source of truth `frequency` is derived from. due_today = today is
    // a dose day. Both are null from an older server and in cached snapshots written before
    // them, so read them through scheduleOf()/isDueToday() in ui/DoseSchedule.kt, never raw.
    val schedule: DoseScheduleDto? = null,
    val due_today: Boolean? = null,
    // The server's supply projection; null when the
    // item does not track supply, from an older server, and in snapshots cached before it existed.
    val supply: SupplyOut? = null,
    // The first day the current schedule set the doses (YYYY-MM-DD); null = since the start.
    // Adherence leaves earlier days out, because an older schedule set their doses.
    val schedule_from: String? = null,
)

/**
 * A regimen item's supply as the server computed it (`SupplyOut`). Clients only FORMAT it, through
 * the copy twin in ui/Supply.kt. Every field has a default, so Gson builds it through the no-arg
 * constructor and a field an older payload lacks reads as its default (a missing `status` is
 * `needs_count`: "Supply unknown"), never as a null in a non-null field. Dates are ISO strings:
 * `runs_out_on`/`enough_until`/`as_of` civil dates, `counted_at`/`last_refill_at` instants.
 */
data class SupplyOut(
    val unit: String = "dose",
    val per_dose: Double = 1.0,
    val pack_size: Double? = null,
    val warn_days: Int = 7,
    val warn_left: Double = 0.0,
    val on_hand: Double? = null,
    val status: String = "needs_count", // ok | low | out | enough | paused | needs_count
    val as_needed: Boolean = false,
    val runs_out_on: String? = null,
    val enough_until: String? = null,
    val days_left: Int? = null,
    val beyond_horizon: Boolean = false,
    val counted_at: String? = null,
    val last_refill_at: String? = null,
    val as_of: String = "",
)

/**
 * A regimen item's supply settings on create/update (`SupplyIn`). On create, and to start tracking
 * or change the unit, [on_hand] is required (422 `supply_count_required`); clients send it only then
 * or when the person changed the number. A blank refill size or warn-left is null here: a create
 * OMITS it (Gson drops a null field), and an update's patch writes it as an explicit null
 * (`supplementEditPatch`, so all five settings are on the wire). The server reads omitted
 * and null alike and defaults them. Built by ui/SupplyFields.kt `supplyBody`.
 */
data class SupplyIn(
    val unit: String,
    val per_dose: Double,
    val pack_size: Double? = null,
    val warn_days: Int? = null,
    val warn_left: Double? = null,
    val on_hand: Double? = null,
)

/** POST …/supplements/{id}/stock — a refill (> 0) or a count (≥ 0). Answers the item (`SupplementOut`). */
data class StockEventIn(
    val kind: String, // refill | count
    val quantity: Double,
)

/**
 * One supply-history entry (GET …/supplements/{id}/stock, newest first, at most 100). [unit] is the
 * unit in force when it was written, which can differ from the item's current `supply.unit`:
 * every row and its remove label are worded in it. [removable] is exactly what
 * DELETE accepts.
 */
data class StockEventOut(
    val id: String = "",
    val kind: String = "", // refill | count | dose_size | rebase
    val quantity: Double = 0.0,
    val unit: String = "dose",
    val recorded_at: String = "",
    val removable: Boolean = false,
)

/**
 * When a regimen item is taken. Tier-0, so reminders and adherence run without a key. This IS the
 * schedule type on Android — the twin maths and the editor operations in ui/DoseSchedule.kt work
 * on it directly (no separate domain model). Every field has a default so Gson can build it
 * through the no-arg constructor.
 */
data class DoseScheduleDto(
    val pattern: String = "daily", // daily | weekdays | interval | monthly | cycle | as_needed
    // weekdays: every N weeks (1–52); interval: every N days (2–366); monthly: every N months
    // (1–12); 1 for the rest.
    val every: Int = 1,
    val weekdays: List<Int> = emptyList(), // 0 = Mon … 6 = Sun; non-empty iff pattern = weekdays
    val month_day: Int? = null, // 1–28 iff monthly
    val cycle_on: Int? = null, // 1–90 iff cycle
    val cycle_off: Int? = null, // 1–90 iff cycle
    val anchor_date: String? = null, // YYYY-MM-DD phase reference; the server always fills it
    val slots: List<DoseSlotDto> = emptyList(), // [] iff as_needed, else 1–12
    val remind: Boolean = false, // reminders at every timed slot
    val tz: String? = null, // IANA zone the times are in; null = legacy day-granular reminders
)

/** One dose time in a [DoseScheduleDto]. `time` = "HH:MM" 24h or null ("any time"); `label` =
 *  a routine/meal slot label (with_breakfast, bedtime, … — SLOT_LABELS) or null. Tier-0. */
data class DoseSlotDto(
    val time: String? = null,
    val label: String? = null,
)

/** GET /notifications/next-due — the earliest upcoming timed reminder the bell would show once
 *  due (ISO-8601 instant, null = none), so the reminder poller can arm a one-shot wake for it. */
data class NextDueOut(
    val next_due_at: String? = null,
)

data class SupplementCreate(
    val member_id: String,
    val kind: String = "supplement",
    val name: String,
    val brand: String? = null,
    // A positive finite amount with a nonblank unit, or both null (dose not known).
    val dose: Double? = null,
    val dose_unit: String? = null,
    val form: String? = null,
    val timing: String? = null, // time-of-day label chosen from a dropdown; null = unset
    val intake_timing: String? = null, // food/water relationship; distinct from `timing`
    val route: String? = null,
    val prescriber: String? = null,
    val source_url: String? = null,
    val notes: String? = null,
    val storage: String? = null,
    val nutrients: Map<String, Double> = emptyMap(),
    // Structured identity: class (auto-derived server-side when null) + FDA UNII code/display.
    val supplement_class: String? = null,
    val unii_code: String? = null,
    val unii_display: String? = null,
    val frequency: String = "daily",
    val is_course: Boolean = false,
    val started_on: String? = null,
    val ended_on: String? = null,
    val exclude_from_processing: Boolean? = null,
    val reminder_times: List<String> = emptyList(), // each "HH:MM"
    val reminder_days_before: Int = 0,
    // When present, `frequency` and `reminder_times` in the same request are ignored.
    val schedule: DoseScheduleDto? = null,
    // ↔ iOS SupplementCreate/Update; a changed review requires another deliberate confirmation.
    // Null (omitted; the server default is false) unless the person confirmed a duplicate: a false here
    // leaked into every Inbox medication draft, so an untouched change was never {} ("Nothing to change").
    val confirm_duplicate: Boolean? = null,
    val review_version: String? = null,
    // Track supply from the start (with `on_hand`); null = not tracked. Never set in draft mode.
    val supply: SupplyIn? = null,
)

data class SupplementUpdate(
    val name: String? = null,
    val brand: String? = null,
    // The server validates changed effective pairs; clear both with toBody(clear).
    val dose: Double? = null,
    val dose_unit: String? = null,
    val form: String? = null,
    val timing: String? = null,
    val intake_timing: String? = null,
    val route: String? = null,
    val prescriber: String? = null,
    val source_url: String? = null,
    val notes: String? = null,
    val storage: String? = null,
    val nutrients: Map<String, Double>? = null,
    val supplement_class: String? = null,
    val unii_code: String? = null,
    val unii_display: String? = null,
    val frequency: String? = null,
    val is_course: Boolean? = null,
    val active: Boolean? = null,
    val started_on: String? = null,
    val ended_on: String? = null,
    val exclude_from_processing: Boolean? = null,
    // On PATCH this REPLACES all reminders ([] clears them).
    val reminder_times: List<String>? = null,
    val reminder_days_before: Int = 0,
    // When present, `frequency` and `reminder_times` in the same request are ignored.
    val schedule: DoseScheduleDto? = null,
    // ↔ iOS SupplementCreate/Update; a changed review requires another deliberate confirmation.
    // Null (omitted; the server default is false) unless the person confirmed a duplicate: a false here
    // leaked into every Inbox medication draft, so an untouched change was never {} ("Nothing to change").
    val confirm_duplicate: Boolean? = null,
    val review_version: String? = null,
    // An object replaces every stored supply setting; null here is OMITTED (unchanged).
    // Stopping tracking is an explicit JSON null, which only `supplementEditPatch(…, stopSupply =
    // true)` writes — Gson drops a null field.
    val supply: SupplyIn? = null,
)

/** One contiguous period a regimen item was being taken. Tier-0; backs the chart overlay. */
data class SupplementSpanOut(
    val started_on: String, // YYYY-MM-DD
    val ended_on: String? = null, // null = still open (the item is active)
)

data class SupplementIntakeOut(
    val id: String,
    val supplement_id: String,
    val member_id: String,
    val taken_on: String, // YYYY-MM-DD
    val taken_at: String? = null,
    // The dose recorded for this intake when it differed from the regimen (e.g. an
    // adjusted "Taken — adjust" entry); null = took the prescribed dose.
    val dose: String? = null,
    val source: String = "manual",
)

data class SupplementIntakeCreate(
    val taken_on: String? = null,
    val source: String? = null,
    // ISO-8601 instant of when it was actually taken (for an adjusted intake); the
    // server derives taken_on from it when taken_on is omitted.
    val taken_at: String? = null,
    // Free-text dose taken when it differed from the regimen (e.g. "10 mg").
    val dose: String? = null,
)

data class SupplementCatalogItemOut(
    val id: String,
    val kind: String = "supplement",
    val name: String,
    val default_dose: Double? = null,
    val default_unit: String? = null,
    val form: String? = null,
    val category: String? = null, // ingredient class — same vocabulary as SUPPLEMENT_CLASSES
    val unii: String? = null, // FDA UNII substance code (seeded / DSLD-imported), if known
    val source: String = "seed", // seed | custom | dsld
    val is_custom: Boolean = false,
)

data class SupplementCatalogCreate(
    val kind: String = "supplement",
    val name: String,
    val default_dose: Double? = null,
    val default_unit: String? = null,
    val form: String? = null,
    val category: String? = null,
    val unii: String? = null,
)

// (Site-admin food/code ingestion DTOs moved to the separate operator console app.)

// --- hereditary risk (per person) ----------------------------------------

/** One hereditary condition a blood relative of this person carries — surfaced on
 *  the person page. relation/degree/inheritance_pattern/occurred_on may be null. */
data class HereditaryRiskOut(
    val title: String,
    val relative_id: String? = null,
    val relative_name: String? = null,
    val relation: String? = null,
    val degree: Int? = null,
    val inheritance_pattern: String? = null,
    val occurred_on: String? = null,
    // Optional on old payloads (read as day when occurred_on is set, else unknown).
    val occurred_on_approximate: Boolean = false,
    val date_precision: String? = null,
    val occurred_year: Int? = null,
    // Typed age at onset (years | approximate | unknown). Optional on old payloads, which
    // read as unknown (ui/RecordOnset.kt onsetAgeLabel); never derived from a date or a birth date.
    val onset_age_years: Int? = null,
    val onset_age_precision: String? = null,
)

// --- physician report share links -----------------------------------------

/** A time-boxed link that opens a read-only report (in the web app) showing the
 *  chosen sections of a person's record. Section keys: profile, records,
 *  measurements, labs, hereditary, supplements, documents. Empty list = all. */
data class ReportLinkOut(
    val id: String,
    // token/url are returned only in the create response; the list endpoint
    // omits them (tokens are hashed at rest).
    val token: String? = null,
    val url: String? = null,
    // The generated one-time password is returned ONCE, in the create response.
    val password: String? = null,
    val password_protected: Boolean = false,
    // True when the link was emailed to recipient_email by the server.
    val emailed: Boolean = false,
    val sections: List<String> = emptyList(),
    val member_id: String? = null,
    val expires_at: String,
    val created_at: String,
    val revoked_at: String? = null,
    val last_accessed_at: String? = null,
    val access_count: Int = 0,
    val hub_ref: String? = null,
    // Server-owned provenance; absent from older servers.
    val selection_policy_version: String? = null,
    val label: String? = null,
    val review_required: Boolean = false,
    // Whether THIS caller may revoke it: its creator, or an owner/admin. Null from an
    // older server, which let any member revoke.
    val can_revoke: Boolean? = null,
)

data class ReportLinkCreate(
    // null = omitted = the server's safe defaults; [] is refused. Hub links send [].
    val sections: List<String>? = null,
    // Optional: scope the report to specific condition record ids (only those conditions
    // + their linked documents). Empty = whole profile.
    val condition_ids: List<String> = emptyList(),
    val expires_in_days: Int = 14,
    val password_protect: Boolean = true,
    val recipient_email: String? = null,
    // Lookback window (days) for the diary-style sections (nutrition/exercise/sleep);
    // null = each section's server-side default.
    val window_days: Int? = null,
    val hub_ref: String? = null,
    // The receipt from previewReport for exactly this scope; without a current one
    // the server answers 409 report_review_required / report_changed. Never queued or vaulted.
    val review_token: String? = null,
    val label: String? = null,
)

// What a review previews and a mint repeats. TWIN: iOS ReportPreviewRequest.
data class ReportPreviewRequest(
    val sections: List<String>? = null,
    val condition_ids: List<String> = emptyList(),
    val expires_in_days: Int = 14,
    val window_days: Int? = null,
    val hub_ref: String? = null,
)

// The public-shaped report plus a ten-minute receipt (never a session, link or URL).
data class ReportPreviewOut(
    val report: ReportOut = ReportOut(),
    val review_token: String = "",
    val review_expires_at: String = "",
)

// --- reports builder (saved templates + email schedules) --------------------
// A ReportTemplate is a saved report definition (person + sections + window) for
// one-click reprinting; a ReportSchedule re-sends a template's report LINK by email
// on a cadence (weekly | fortnightly | monthly). The Android reports UI is still a
// follow-up (tracked as an issue) — DTOs kept in
// lockstep with the contract meanwhile.

data class ReportTemplateOut(
    val id: String,
    val member_id: String,
    val name: String,
    val sections: List<String> = emptyList(),
    val window_days: Int? = null,
    val created_at: String,
    // "doctor-v1", "legacy-safe-v1" or null; absent from older servers.
    val selection_policy_version: String? = null,
)

data class ReportTemplateCreate(
    val member_id: String,
    val name: String,
    // null = omitted = the server's safe defaults (stored explicitly); [] is refused.
    val sections: List<String>? = null,
    val window_days: Int? = null,
    // A receipt for exactly this person/sections/window marks it reviewed.
    val review_token: String? = null,
)

data class ReportTemplateUpdate(
    val name: String? = null,
    val sections: List<String>? = null,
    val window_days: Int? = null,
    val member_id: String? = null,
    val review_token: String? = null,
)

data class ReportScheduleOut(
    val id: String,
    val template_id: String,
    val member_id: String,
    val template_name: String,
    val recipient_email: String,
    val cadence: String,
    val password_set: Boolean? = null, // Older servers omit this metadata.
    val active: Boolean = true,
    val next_run_at: String,
    val last_run_at: String? = null,
    val last_status: String? = null,
    val created_at: String,
    // ADR-0061: a sealed schedule (device password) and its prepared run's build time.
    val sealed: Boolean = false,
    val prepared_as_of: String? = null,
)

// TWIN: iOS Data/ApiModelsSharing.swift ReportScheduleCreated.
// The flat wire object reuses the schedule decoder so new fields cannot drift.
@com.google.gson.annotations.JsonAdapter(ReportScheduleCreatedAdapter::class)
data class ReportScheduleCreated(
    @Transient val schedule: ReportScheduleOut,
    val password: String?,
)

class ReportScheduleCreatedAdapter : com.google.gson.JsonDeserializer<ReportScheduleCreated>,
    com.google.gson.JsonSerializer<ReportScheduleCreated> {
    override fun deserialize(json: com.google.gson.JsonElement, type: java.lang.reflect.Type,
        context: com.google.gson.JsonDeserializationContext): ReportScheduleCreated =
        ReportScheduleCreated(context.deserialize(json, ReportScheduleOut::class.java),
            json.asJsonObject.get("password")?.takeUnless { it.isJsonNull }?.asString)

    override fun serialize(src: ReportScheduleCreated, type: java.lang.reflect.Type,
        context: com.google.gson.JsonSerializationContext): com.google.gson.JsonElement =
        context.serialize(src.schedule).asJsonObject.apply { add("password", context.serialize(src.password)) }
}

data class ReportSchedulePasswordOut(val password: String)

data class ReportScheduleCreate(
    val template_id: String,
    val recipient_email: String,
    val cadence: String,
    val shows_password: Boolean = false,
    // ADR-0061: no `sealed_keys` here — a sealed schedule's keys are bound to its id, so they
    // are sent by the update after the create (the server refuses them on create).
)

data class ReportScheduleUpdate(
    val recipient_email: String? = null,
    val cadence: String? = null,
    val active: Boolean? = null,
    val sealed_keys: SealedScheduleKeys? = null,
)

// --- AI assistant (local RAG over the family's records) ---
data class AssistantMessage(val role: String, val content: String)
data class AssistantChatRequest(
    val question: String,
    val history: List<AssistantMessage> = emptyList(),
    val thread_id: String? = null,
    val member_id: String? = null,
)
data class AssistantCitation(val source: String, val kind: String, val source_id: String)
data class AssistantResponse(
    val answer: String,
    val citations: List<AssistantCitation> = emptyList(),
    val used_context: Boolean = false,
    val thread_id: String = "",
)

// GET /families/{id}/assistant/status — which answer mode is live (for the AI disclosure).
data class AssistantStatus(
    val configured: Boolean = false,
    val reachable: Boolean = false,
    val chat_provider: String = "extractive",
    val embed_model: String? = null,
)

// Persisted conversations (Tier-B) — history syncs across devices.
data class AssistantThreadSummary(
    val id: String,
    val title: String,
    val member_id: String? = null,
    val member_name: String? = null,
    val message_count: Int = 0,
    val updated_at: String = "",
)
data class AssistantThreadMessage(
    val id: String,
    val role: String,
    val content: String,
    val citations: List<AssistantCitation> = emptyList(),
    val sent_at: String = "",
)
data class AssistantThreadDetail(
    val id: String,
    val title: String,
    val member_id: String? = null,
    val member_name: String? = null,
    val messages: List<AssistantThreadMessage> = emptyList(),
)
data class AssistantThreadCreate(val title: String? = null, val member_id: String? = null)
data class AssistantThreadRename(val title: String)

// One SSE frame from POST /assistant/chat/stream: type ∈ token|done|error.
data class AssistantStreamEvent(
    val type: String? = null,
    val text: String? = null,
    val thread_id: String? = null,
    val citations: List<AssistantCitation>? = null,
    val message: String? = null,
    val code: String? = null,
)

// TWIN: iOS ApiModelsMeasurements.swift MeasurementUpdate. Omitted = unchanged;
// only an intentional diastolic clear writes JSON null.
@com.google.gson.annotations.JsonAdapter(MeasurementUpdateAdapter::class)
data class MeasurementUpdate(
    val value: Double? = null,
    val value2: Double? = null,
    val unit: String? = null,
    val measured_at: String? = null,
    val notes: String? = null,
    @Transient val clearValue2: Boolean = false,
)

class MeasurementUpdateAdapter : com.google.gson.TypeAdapterFactory {
    override fun <T> create(gson: com.google.gson.Gson, type: com.google.gson.reflect.TypeToken<T>): com.google.gson.TypeAdapter<T>? {
        if (type.rawType != MeasurementUpdate::class.java) return null
        val delegate = gson.getDelegateAdapter(this, type)
        val jsonAdapter = gson.getAdapter(com.google.gson.JsonElement::class.java)
        return object : com.google.gson.TypeAdapter<T>() {
            override fun read(input: com.google.gson.stream.JsonReader): T = delegate.read(input)
            override fun write(output: com.google.gson.stream.JsonWriter, value: T) {
                val json = delegate.toJsonTree(value).asJsonObject
                json.entrySet().removeAll { it.value.isJsonNull }
                val patch = value as MeasurementUpdate
                if (patch.clearValue2 && patch.value2 == null) {
                    json.add("value2", com.google.gson.JsonNull.INSTANCE)
                }
                val serializeNulls = output.serializeNulls
                output.serializeNulls = true
                try { jsonAdapter.write(output, json) }
                finally { output.serializeNulls = serializeNulls }
            }
        }.nullSafe()
    }
}

// --- health-history intake (guided questionnaire) -------------------------
// The clients render the wizard GENERICALLY from this catalog (never hardcode questions).
// A group's `kind` decides how it renders: "fields" (a small form → the answers sub-object
// named by the group key), "conditions" (a body-system checklist → conditions[]), "list" (a
// repeatable entry built from `entry_fields` → the answers list named by the group key).
//
// NOTE: the public unauthenticated fill flow (IntakeShareMeta / the /capabilities/intake endpoints)
// is a browser-only surface — Android mints + shares the link instead, so those DTOs
// (IntakeShareMeta, IntakePublicSubmitResult) are intentionally omitted here.

data class IntakeConcept(
    val label: String,
    val icd10: String? = null,
    val snomed: String? = null,
)

data class IntakeConditionSystem(
    val key: String,
    val label: String,
    val items: List<IntakeConcept>? = null,
)

data class IntakeOption(val value: String, val label: String)

data class IntakeField(
    val id: String,
    val group: String,
    val kind: String, // choice | multi | text | date | number | bool | concept
    val label: String,
    val options: List<IntakeOption>? = null,
    val concept_category: String? = null,
    val optional: Boolean? = null,
)

data class IntakeGroup(
    val key: String,
    val label: String,
    val description: String? = null,
    val kind: String, // fields | conditions | list
    val questions: List<IntakeField>? = null, // kind="fields"
    val by_system: List<IntakeConditionSystem>? = null, // kind="conditions"
    val entry_fields: List<IntakeField>? = null, // kind="list"
    val screeners: List<String>? = null, // questionnaire keys rendered inline (optional)
)

data class IntakeCatalogOut(
    val version: Int,
    val groups: List<IntakeGroup>,
)

// --- the answer payload the wizard assembles + submits (one shot) ---
data class IntakeDemographics(
    val sex: String? = null,
    val birth_date: String? = null,
    val birth_year: Int? = null,
    val blood_type: String? = null,
)

data class IntakeConditionAnswer(
    val label: String,
    val display: String? = null,
    val code_system: String? = null,
    val code: String? = null,
)

data class IntakeMedicationAnswer(
    val name: String,
    val dose: Double? = null,
    val dose_unit: String? = null,
    val frequency: String? = null,
    val route: String? = null,
)

data class IntakeAllergyAnswer(
    val substance: String,
    val type: String? = null, // allergy | intolerance
    val reaction: String? = null,
    val severity: String? = null,
    val code_system: String? = null,
    val code: String? = null,
)

data class IntakeProcedureAnswer(
    val name: String,
    val year: Int? = null,
    val facility: String? = null,
)

data class IntakeFamilyHistoryAnswer(
    val condition: String,
    val relative: String? = null,
    val hereditary: Boolean? = null,
    val inheritance_pattern: String? = null,
    val code_system: String? = null,
    val code: String? = null,
)

data class IntakeImmunizationAnswer(
    val vaccine: String,
    val date: String? = null,
)

data class IntakeLifestyle(
    val smoking: String? = null,
    val alcohol: String? = null,
    val exercise: String? = null,
)

data class IntakeScreenerAnswer(
    val key: String,
    val answers: Map<String, Int> = emptyMap(),
)

// Gson omits null fields, so an empty domain is simply absent from the submitted JSON.
data class IntakeAnswers(
    val demographics: IntakeDemographics? = null,
    val conditions: List<IntakeConditionAnswer> = emptyList(),
    val medications: List<IntakeMedicationAnswer> = emptyList(),
    val allergies: List<IntakeAllergyAnswer> = emptyList(),
    val procedures: List<IntakeProcedureAnswer> = emptyList(),
    val family_history: List<IntakeFamilyHistoryAnswer> = emptyList(),
    val immunizations: List<IntakeImmunizationAnswer> = emptyList(),
    val lifestyle: IntakeLifestyle? = null,
    val screeners: List<IntakeScreenerAnswer> = emptyList(),
)

data class IntakeSubmissionCreate(val answers: IntakeAnswers)

// One submission (GET .../intake-submissions/{id}, and the submit/apply/reject answers).
data class IntakeSubmissionOut(
    val id: String,
    val member_id: String,
    val status: String, // pending | applied | rejected
    val source: String, // local | link | invite
    val created_at: String,
    val applied_at: String? = null,
    // Non-decrypting per-domain counts for the review UI (how many of each domain).
    val summary: Map<String, Int>? = null,
    // The decrypted answers exactly as SAVED: a raw dictionary, not [IntakeAnswers] —
    // a legacy row can carry a number, an object or an unknown string as `code_system`, and the
    // typed request model must not fail the read. Read through ui/IntakeWizard.kt intakeDetailLines.
    val answers: Map<String, Any?>? = null,
)

// A row of the review list: metadata only, read as D2 keyset pages through
// data/HistoryPage.kt intakeSubmissionHistory; the answers come from the detail read.
data class IntakeSubmissionSummaryOut(
    val id: String,
    val member_id: String,
    val status: String,
    val source: String,
    val created_at: String,
    val applied_at: String? = null,
)

data class IntakeLinkCreate(
    val expires_in_days: Int = 14,
    val password_protect: Boolean = true,
    val recipient_email: String? = null,
    // How many submissions the link accepts (server: 1..100). ui/IntakeMessages.kt INTAKE_MAX_USES_DEFAULT.
    val max_uses: Int = 10,
)

data class IntakeLinkOut(
    val id: String,
    val member_id: String,
    // token/url/password are returned ONCE in the create response; the list endpoint
    // omits them (token hashed at rest, password never persisted in the clear).
    val token: String? = null,
    val url: String? = null,
    val password: String? = null,
    val password_protected: Boolean = false,
    val emailed: Boolean = false,
    val expires_at: String,
    val created_at: String,
    val revoked_at: String? = null,
    val last_used_at: String? = null,
    val use_count: Int = 0,
    // Exhausted once use_count >= max_uses; a legacy link can carry a limit above 100.
    val max_uses: Int,
)


// --- daily journal (private diary — one entry per person per day; never in reports) ---

data class JournalEntryOut(
    val id: String,
    val member_id: String,
    val entry_date: String,
    val text: String,
    val mood: Int? = null, // 1 rough – 5 great
    val tags: List<String> = emptyList(),
    // Linked condition/record ids — kept inside the encrypted payload, never a cleartext join.
    val record_ids: List<String> = emptyList(),
    val encrypted_text: String? = null,
    val author_user_id: String? = null,
    // The entry's revision, sent back as [JournalEntryUpsert.expected_updated_at]. Opaque: never parsed.
    val updated_at: String? = null,
    // "damaged" | "locked": the saved entry can't be opened, so everything it says is missing here.
    val unreadable: String? = null,
)

// Author-only: open this person's journal to the family, or close it again. Sharing
// grants READ only.
data class JournalVisibilityUpdate(
    val journal_visibility: String, // "private" | "family"
)

data class JournalVisibilityOut(
    val member_id: String,
    val journal_visibility: String,
)

// One own entry's words in their other form: exactly one of the two is sent (ui/JournalShare.kt).
data class JournalWordsItem(
    val id: String,
    val expected_updated_at: String,
    val text: String? = null,
    val encrypted_text: String? = null,
)

data class JournalWordsUpdate(val entries: List<JournalWordsItem>)

data class JournalWordsOut(val skipped_ids: List<String> = emptyList())

data class JournalEntryUpsert(
    val member_id: String,
    val entry_date: String,
    val text: String,
    val mood: Int? = null,
    val tags: List<String> = emptyList(),
    val record_ids: List<String> = emptyList(),
    val encrypted_text: String? = null,
    // The revision this save replaces; null = no entry was saved. A stale one is refused (409).
    val expected_updated_at: String? = null,
    // The person agreed to replace a saved entry that can't be opened.
    val replace_unreadable: Boolean = false,
)

// --- lifestyle: social history + weight goals -------------------------------------
// One row per person each. drug_use_notes is encrypted like everything AND never
// included in any report/share egress. Android UI is a follow-up (tracked as an
// issue); DTOs kept in lockstep with the contract.

data class SocialHistoryOut(
    val member_id: String,
    val smoking_status: String? = null, // never | former | current
    val smoking_quit_date: String? = null,
    val cigarettes_per_day: Double? = null,
    val smoking_years: Double? = null,
    val alcohol_units_per_week: Double? = null,
    val alcohol_notes: String? = null,
    val drug_use_notes: String? = null,
    val updated_at: String? = null,
)

data class SocialHistoryUpdate(
    val smoking_status: String? = null,
    val smoking_quit_date: String? = null,
    val cigarettes_per_day: Double? = null,
    val smoking_years: Double? = null,
    val alcohol_units_per_week: Double? = null,
    val alcohol_notes: String? = null,
    val drug_use_notes: String? = null,
)

data class WeightGoalOut(
    val member_id: String,
    val target_value: Double,
    val unit: String = "kg", // kg | lb
    val start_value: Double? = null,
    val start_date: String? = null,
    val target_date: String? = null,
    val active: Boolean = true,
    val updated_at: String? = null,
)

data class WeightGoalUpdate(
    val target_value: Double,
    val unit: String = "kg",
    val start_value: Double? = null,
    val start_date: String? = null,
    val target_date: String? = null,
    val active: Boolean = true,
)

// --- async (worker-offloaded) export jobs — the "large families" background export ---
data class ExportJobOut(
    val id: String,
    val kind: String, // archive | backup | import
    val status: String, // pending | running | ready | failed | expired
    val filename: String? = null,
    val byte_size: Long? = null,
    val result: Map<String, Int>? = null, // import counts, when kind == import
    // The imported person who looks like the caller's own self, and everyone the import
    // created — only set when kind == import. See ArchiveImportResult below.
    val suggested_self_member_id: String? = null,
    val created_member_ids: List<String>? = null,
    val error: String? = null,
    val created_at: String,
    val expires_at: String? = null,
)

data class ExportRequest(val kind: String) // "archive" | "backup"

/** What a portable-archive import produced. `suggested_self_member_id` is the imported
 *  person the archive marked as its exporter's own "self" (when exactly one) — the client
 *  offers it as "is this you?" via ClaimSelfDialog (POST .../members/{id}/claim-self).
 *  Everyone is imported as a managed person; nothing is claimed automatically. */
data class ArchiveImportResult(
    val counts: Map<String, Int> = emptyMap(),
    val created_member_ids: List<String> = emptyList(),
    val suggested_self_member_id: String? = null,
)

/** A structured vaccine dose in the report's Immunisations block (the register,
 *  not record_type=immunization records). */
data class ReportImmunizationItem(
    val vaccine_code: String,
    val dose_number: Int? = null,
    val given_on: String? = null,
    val provider: String? = null,
    val lot: String? = null,
)

/** Report "lifestyle" section — smoking + alcohol status ONLY (drug fields and
 *  free-text notes never leave through a report, by design). */
data class ReportLifestyle(
    val smoking_status: String? = null,
    val smoking_quit_date: String? = null,
    val smoke_free_days: Int? = null,
    val cigarettes_per_day: Double? = null,
    val smoking_years: Double? = null,
    val alcohol_units_per_week: Double? = null,
)

// ── Physician report bundle (GET .../members/{id}/report) ────────────────────────────
// The assembled, decrypted, read-only report. Rendered by ui/ReportView.kt. Sub-DTOs mirror
// app/schemas ReportOut + friends field-by-field; ReportImmunizationItem/ReportLifestyle above.

data class ReportProfile(
    val name: String,
    val sex: String? = null,
    val birth_year: Int? = null,
    val is_deceased: Boolean = false,
    val deceased_on: String? = null,
    val deceased_on_approximate: Boolean = false,
    val blood_type: String? = null,
)

data class ReportRecordItem(
    val record_type: String,
    val title: String,
    val body: String? = null,
    val occurred_on: String? = null,
    val ended_on: String? = null,
    val occurred_on_approximate: Boolean = false,
    val is_hereditary: Boolean = false,
    val details: Map<String, Any?>? = null, // type-specific (allergy reaction/severity, med dose…)
    // Optional on old payloads (read as day when occurred_on is set, else unknown).
    val date_precision: String? = null,
    val occurred_year: Int? = null,
)

data class ReportMeasurementItem(
    val original_unit: String? = null,
    val canonical_value: Double? = null,
    val canonical_value2: Double? = null,
    val canonical_unit: String? = null,
    val canonical_status: String? = null,
    val canonical_version: Int? = null,
    val metric_type: String,
    val custom_metric: String? = null,
    val unit: String? = null,
    val measured_at: String,
    val value: Double? = null,
    val value2: Double? = null,
    // False: another source supplies that day's total (ADR-0076). Null on an older server.
    val counted_in_day_total: Boolean? = null,
)

data class ReportLabResultItem(
    val analyte: String,
    val value: Double? = null,
    val value_text: String? = null,
    val unit: String? = null,
    val ref_low: Double? = null,
    val ref_high: Double? = null,
    val flag: String? = null,
    val ref_source: String? = null,
)

data class ReportLabPanelItem(
    val panel_type: String,
    val panel_name: String,
    val collected_on: String,
    val fasting: Boolean = false,
    val results: List<ReportLabResultItem> = emptyList(),
)

data class HereditaryRiskItem(
    val title: String,
    val relative_id: String,
    val relative_name: String? = null,
    val relation: String? = null,
    val degree: Int? = null,
    val inheritance_pattern: String? = null,
    val occurred_on: String? = null,
    // Optional on old payloads (read as day when occurred_on is set, else unknown).
    val occurred_on_approximate: Boolean = false,
    val date_precision: String? = null,
    val occurred_year: Int? = null,
    // Typed age at onset (years | approximate | unknown). Optional on old payloads, which
    // read as unknown (ui/RecordOnset.kt onsetAgeLabel); never derived from a date or a birth date.
    val onset_age_years: Int? = null,
    val onset_age_precision: String? = null,
)

data class ReportSupplementItem(
    val name: String,
    val brand: String? = null,
    val dose: String? = null,
    val dose_unit: String? = null,
    val form: String? = null,
    val frequency: String? = null,
    val intake_timing: String? = null,
    val kind: String = "supplement",
    val route: String? = null,
    val prescriber: String? = null,
)

data class ReportFoodItem(
    val meal: String,
    val name: String,
    val calories: Double? = null,
    val protein_g: Double? = null,
    val carbs_g: Double? = null,
    val fat_g: Double? = null,
    // Provenance travels with the row: someone OTHER than the patient reads this report.
    val source: String = "manual",
    val estimated: Boolean = false,
)

data class ReportNutritionDay(
    val day: String,
    val entries: List<ReportFoodItem> = emptyList(),
    val estimated_share: Double = 0.0,
    val total_calories: Double? = null,
    val total_protein_g: Double? = null,
    val total_carbs_g: Double? = null,
    val total_fat_g: Double? = null,
    // This day's FOOD-only nutrient totals + reference metadata; null on old reports.
    val nutrient_interpretation: FoodNutrientInterpretationOut? = null,
)

// --- Food-only nutrient reference metadata (report + hub) ----------------------------
// The server's population is always unknown; clients compare day totals locally only after an
// explicit general-adult choice (ui/NutrientsCard.kt FoodNutrientReference).

data class NutrientUpperReferenceOut(
    val key: String,
    val amount: Double? = null,
    val unit: String,
    val min_age: Int,
    val max_age: Int? = null,
    val population: String,
    val source: String,
    val source_url: String,
    val scope: String,
    val form: String? = null,
    val availability: String,
    val version: String,
)

data class UpperLimitAssessmentOut(
    val status: String,
    val amount: Double? = null,
    val reference: NutrientUpperReferenceOut? = null,
    val basis: String,
    val reason: String,
)

data class FoodNutrientDayOut(
    val day: String,
    val nutrients: Map<String, Double> = emptyMap(),
    val assessments: Map<String, UpperLimitAssessmentOut> = emptyMap(),
)

data class FoodNutrientInterpretationOut(
    val basis: String = "food_only",
    val reference_version: String,
    val references: List<NutrientUpperReferenceOut> = emptyList(),
    val days: List<FoodNutrientDayOut> = emptyList(),
    val complete: Boolean = true,
)

data class ReportWorkoutExerciseItem(
    val name: String,
    val sets: List<String> = emptyList(),
)

data class ReportWorkoutItem(
    val performed_on: String,
    val activity_type: String,
    val title: String? = null,
    val duration_minutes: Int? = null,
    val duration_seconds: Double? = null,
    val distance_km: Double? = null,
    val exercises: List<ReportWorkoutExerciseItem> = emptyList(),
)

data class ReportSleepNight(
    val night_of: String,
    val duration_min: Double? = null,
    val quality: Int? = null,
    val awakenings: Int? = null,
    val duration_basis: String? = null,
    val in_bed_min: Double? = null,
    val legacy_duration_min: Double? = null,
)

data class ReportSleepSummary(
    val nights_logged: Int,
    val avg_duration_min: Double? = null,
    val avg_quality: Double? = null,
    val nights: List<ReportSleepNight> = emptyList(),
    val eligible_nights: Int? = null,
    val avg_in_bed_min: Double? = null,
    val in_bed_nights: Int? = null,
)

data class ReportAssessmentItem(
    val questionnaire_key: String,
    val label: String,
    val taken_on: String,
    val score: Int,
    val max_score: Int,
    val severity: String? = null,
    val interpretation: String? = null,
)

data class ReportDocumentItem(
    val filename: String,
    val document_type: String,
    val document_date: String? = null,
    val size_bytes: Long = 0,
    val display_name: String? = null,
)

data class ReportCycleSummary(
    val logged_days: Int,
    val last_period_start: String? = null,
    val avg_cycle_length: Int? = null,
    val avg_period_length: Int? = null,
    val regularity: String? = null,
    val recent_period_starts: List<String> = emptyList(),
    val recent_symptoms: List<String> = emptyList(),
)

data class ReportTriggerFinding(
    val feature: String,
    val label: String,
    val tier: String,
    val odds_ratio: Double? = null,
    val ci_low: Double? = null,
    val ci_high: Double? = null,
    val direction: String,
    val before: Double? = null,
    val after: Double? = null,
    val delta: Double? = null,
)

data class ReportTriggerPack(
    val pack: String,
    val label: String,
    val status: String,
    val mode: String = "case_crossover",
    val attacks_logged: Int = 0,
    val attacks_needed: Int = 0,
    val window_days: Int = 0,
    val disclaimer: String = "",
    val findings: List<ReportTriggerFinding> = emptyList(),
    val change_label: String? = null,
)

/** Shared measurement window contract; timestamps are aware UTC instants. */
data class MeasurementWindowOut(
    val start: String?, val end_exclusive: String?, val tz: String, val assumed_utc: Boolean,
)
data class MeasurementWindowErrorOut(
    val code: String = "measurement_window_invalid",
    val message: String = "Choose valid measurement dates and a time zone.",
)
data class MeasurementWindowErrorResponse(val detail: MeasurementWindowErrorOut)

data class ReportTreatmentItem(
    val regimen: String = "",
    val status: String = "",
    val started_on: String = "",
    val cycle_length_days: Int = 0,
    val cycles_planned: Int? = null,
    val current_cycle: Int? = null,
    val notes: String? = null,
)

data class ReportOut(
    val measurement_excluded_unconvertible: Int = 0,
    val measurement_unavailable_reason: String? = null,
    val member_name: String,
    val generated_at: String,
    val expires_at: String,
    val sections: List<String> = emptyList(),
    val window_days: Int? = null,
    val profile: ReportProfile? = null,
    val records: List<ReportRecordItem> = emptyList(),
    val measurements: List<ReportMeasurementItem> = emptyList(),
    val labs: List<ReportLabPanelItem> = emptyList(),
    val immunizations: List<ReportImmunizationItem> = emptyList(),
    val hereditary: List<HereditaryRiskItem> = emptyList(),
    val supplements: List<ReportSupplementItem> = emptyList(),
    // The reviewed scope arrives whole; absent from older servers.
    val treatments: List<ReportTreatmentItem> = emptyList(),
    val lifestyle: ReportLifestyle? = null,
    val nutrition: List<ReportNutritionDay> = emptyList(),
    val exercise: List<ReportWorkoutItem> = emptyList(),
    val sleep: ReportSleepSummary? = null,
    val assessments: List<ReportAssessmentItem> = emptyList(),
    val documents: List<ReportDocumentItem> = emptyList(),
    val cycle: ReportCycleSummary? = null,
    val triggers: List<ReportTriggerPack> = emptyList(),
    // Art. 50 disclosure shown above the food diary; empty when nothing was estimated.
    val nutrition_note: String = "",
    val measurement_window: MeasurementWindowOut? = null,
    // TWIN: iOS ApiModelsReport.swift; absent on older servers/vault snapshots.
    val measurement_summaries: List<SeriesSummaryOut> = emptyList(),
    // False for a report with BMI readings of someone under 18. The phones show no BMI category.
    val adult_bmi_bands: Boolean = true,
) {
    // Gson must run defaults when older payloads omit measurement_summaries.
    constructor() : this(member_name = "", generated_at = "", expires_at = "")
}

// ── Voice assistant ──────────────────────────────────────────────────────────
// Android transcribes speech STRICTLY ON-DEVICE (SpeechRecognizer.createOnDeviceSpeechRecognizer,
// API 31+ — never the network recognizer) and sends only the TEXT (+ the recogniser's other
// hypotheses) here for parsing → a multi-action confirm card → apply-batch. The user-scoped
// /voice/transcribe endpoint is NOT used by Android. See ui/VoiceAssistant.kt + ui/VoiceCard.kt.
// `metric_type` is String (enum-as-String, like everywhere here). Twin: iOS ApiModelsMisc.swift.

data class VoiceIntentRequest(
    val text: String,
    val member_id: String? = null,
    // The recogniser's other hypotheses, best first after `text` (the server caps it at 5).
    val alternatives: List<String> = emptyList(),
    // IANA zone "yesterday"/"this morning" mean in: the account zone, else the device's.
    val tz: String? = null,
)

data class VoiceIntentCandidate(
    val supplement_id: String,
    val name: String,
    val intake_dose: String? = null,
)

/** One food the utterance named. `nutrients` null = NOT FOUND in the catalog. */
data class VoiceFoodItem(
    val name: String,
    val raw_text: String = "",
    val quantity: Double = 1.0,
    val serving_unit: String? = null,
    val nutrients: Map<String, Double?>? = null,
    val confidence: Double? = null,
    val matched_catalog_id: String? = null,
)

/** One PROPOSED action. `kind` ∈ supplement | measurement | water | sleep | dose | journal |
 *  symptom | food | exercise | unknown. The server always sends every list (never null). */
data class VoiceAction(
    val kind: String,
    val confidence: Double,
    val summary: String,
    val member_id: String,
    val member_name: String,
    // Set only on kind = unknown: negated | question | generic | unavailable.
    val reason: String? = null,
    // When it happened (ISO, aware). Null = now. Sleep uses night_of instead.
    val occurred_at: String? = null,
    val supplement_id: String? = null,
    val supplement_name: String? = null,
    val intake_dose: String? = null,
    val spoken_count: Int? = null,
    // Ambiguous supplement match → the user picks.
    val candidates: List<VoiceIntentCandidate> = emptyList(),
    val metric_type: String? = null,
    val custom_metric: String? = null,
    val value: Double? = null,
    val value2: Double? = null,
    val unit: String? = null,
    val duration_min: Int? = null,
    val night_of: String? = null, // YYYY-MM-DD (sleep)
    val dose_kind: String? = null,
    val dose_name: String? = null,
    val dose_amount: Double? = null,
    val dose_unit: String? = null,
    val mood: Int? = null, // 1–5, the journal's scale
    val journal_tags: List<String> = emptyList(),
    val journal_text: String? = null,
    val symptom_kind: String? = null, // the episode vocabulary (EPISODE_KINDS)
    val severity: Int? = null, // 0–10
    val ongoing: Boolean? = null,
    val meal: String? = null, // breakfast | lunch | dinner | snack
    val food_items: List<VoiceFoodItem> = emptyList(),
    val activity_type: String? = null, // the workout vocabulary (activityLabelW)
    val distance_m: Double? = null,
)

/** A parsed (not yet applied) utterance: every proposed action in [actions], in spoken order.
 *  The top-level action fields mirror `actions[0]` (for older app builds). */
data class VoiceIntentOut(
    val kind: String,
    val confidence: Double,
    // The hypothesis the actions were parsed from — may be one of the alternatives.
    val transcript: String,
    val member_id: String,
    val member_name: String,
    val summary: String,
    val tier: String? = null,
    val reason: String? = null,
    val occurred_at: String? = null,
    val supplement_id: String? = null,
    val supplement_name: String? = null,
    val intake_dose: String? = null,
    val spoken_count: Int? = null,
    val candidates: List<VoiceIntentCandidate> = emptyList(),
    val metric_type: String? = null,
    val custom_metric: String? = null,
    val value: Double? = null,
    val value2: Double? = null,
    val unit: String? = null,
    val duration_min: Int? = null,
    val night_of: String? = null, // YYYY-MM-DD (sleep)
    val dose_kind: String? = null,
    val dose_name: String? = null,
    val dose_amount: Double? = null,
    val dose_unit: String? = null,
    val mood: Int? = null,
    val journal_tags: List<String>? = null, // null from a pre-overhaul server
    val journal_text: String? = null,
    val symptom_kind: String? = null,
    val severity: Int? = null,
    val ongoing: Boolean? = null,
    val meal: String? = null,
    val food_items: List<VoiceFoodItem>? = null, // null from a pre-overhaul server
    val activity_type: String? = null,
    val distance_m: Double? = null,
    // Null from a pre-overhaul server: `voiceDrafts` then falls back to the top-level action.
    val actions: List<VoiceAction>? = null,
)

/** A confirmed food line. `nutrients` is REQUIRED and carries only known values — the server
 *  re-validates it through `Nutrients`, whose fields reject null. */
data class VoiceFoodItemIn(
    val name: String,
    val quantity: Double = 1.0,
    val serving_unit: String? = null,
    val nutrients: Map<String, Double>,
    val confidence: Double? = null,
)

data class VoiceApplyRequest(
    val kind: String,
    val member_id: String,
    val supplement_id: String? = null,
    val supplement_name: String? = null,
    val intake_dose: String? = null,
    val metric_type: String? = null,
    val custom_metric: String? = null,
    val value: Double? = null,
    val value2: Double? = null,
    val unit: String? = null,
    val duration_min: Int? = null,
    val night_of: String? = null,
    val dose_kind: String? = null,
    val dose_name: String? = null,
    val dose_amount: Double? = null,
    val dose_unit: String? = null,
    val taken_on: String? = null,
    val notes: String? = null,
    // When it happened (ISO instant). Null = now; the server 422s the future and > 30 days back.
    val occurred_at: String? = null,
    // The zone a food/journal/workout's calendar day is taken in — the same zone as the parse.
    val tz: String? = null,
    val mood: Int? = null,
    val journal_tags: List<String>? = null,
    val journal_text: String? = null,
    // A sealed dictated note (the author's private journal): the `0x04` ciphertext a typed entry
    // carries, with `journal_text` left out. TWIN: web api.ts `sealVoiceJournalAction`.
    val encrypted_text: String? = null,
    // The sealed text replaces the day's prose, so this names the entry it was built on.
    val journal_expected_updated_at: String? = null,
    val symptom_kind: String? = null,
    val severity: Int? = null,
    val ongoing: Boolean? = null,
    val meal: String? = null,
    val food_items: List<VoiceFoodItemIn>? = null,
    val activity_type: String? = null,
    val distance_m: Double? = null,
)

data class VoiceApplyOut(
    val kind: String,
    val summary: String,
    // The realtime resource the write changed — also which DELETE undoes it.
    val resource: String,
    val created_id: String? = null,
    // Every row this action created; EMPTY for a journal merge (not undoable).
    val created_ids: List<String> = emptyList(),
)

/** Several confirmed actions, written in ONE transaction (all or nothing). */
data class VoiceApplyBatch(
    val actions: List<VoiceApplyRequest>,
)

data class VoiceApplyBatchOut(
    val results: List<VoiceApplyOut> = emptyList(),
    // True when this Idempotency-Key was already applied: nothing was written again and
    // `results` is empty — the client treats it as the success it already was.
    val idempotent_replay: Boolean = false,
)


// Record explanations: public OpenAPI v1. Twin: iOS ApiModelsClinical.swift.
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class SourceKind { record, document, lab_panel, supplement }
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class ExplanationReason { excluded_from_processing, no_readable_text, selection_required, source_changed, provider_unavailable, invalid_model_output, model_context_limit, cancelled }
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class ExplanationRecordType { condition, medication, allergy, intolerance, procedure, visit, incident, lab_result, immunization, family_history, note }
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class SourceCoverageCompleteness { complete, partial, unknown }
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class SourceCoverageScope { structured_record, extracted_text, selected_passages }
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class ExplanationStatementSection { summary, uncertainty, next_steps, questions, connections }
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class ExplanationCreateMode { auto, basic }
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class ReferenceDefinitionReviewStatus { clinical_reviewed, product_semantics }
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class ExplanationResultMode { explanation, basic }
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class ExplanationOutState { queued, working, ready, basic, historical, stale, failed }
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class CacheStatusOutStatus { usable, discard }

data class SourceRef(
    val id: String,
    val kind: SourceKind,
)

data class EvidenceBlock(
    val field_path: String? = null,
    val id: String,
    val label: String,
    val source: SourceRef,
    val text: String,
)

data class SourceCoverage(
    val completeness: SourceCoverageCompleteness,
    val method: String? = null,
    val pages_read: Int? = null,
    val pages_total: Int? = null,
    val scope: SourceCoverageScope,
    val text_truncated: Boolean = false,
    val warnings: List<String> = emptyList(),
)

data class SourceSnapshot(
    val blocks: List<EvidenceBlock>,
    val canonical: Map<String, Any?>,
    val coverage: SourceCoverage,
    val family_id: String,
    val member_id: String,
    val occurred_on: String? = null,
    val record_type: ExplanationRecordType? = null,
    val revision: String,
    val source: SourceRef,
    val title: String,
)

data class ExplanationStatement(
    val evidence_ids: List<String>,
    val section: ExplanationStatementSection,
    val text: String,
)

data class ExplainedTerm(
    val evidence_ids: List<String>,
    val reference_id: String,
    val term: String,
)

@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class ComparisonReason { chronology_unknown, chronology_equal, chronology_reversed, incompatible_sources, identity_not_established, ambiguous_match, incompatible_units, partial_coverage, unsupported_numeric_precision, not_recorded_in_selection, text_only }
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class ComparisonItemStatus { changed, same, cannot_compare }
@com.google.gson.annotations.JsonAdapter(StrictExplanationEnumAdapterFactory::class)
enum class RecordComparisonMethod { literal_fields_v1 }

data class ComparisonItem(
    val label: String,
    val status: ComparisonItemStatus,
    val reason: ComparisonReason? = null,
    val left_evidence_ids: List<String>,
    val right_evidence_ids: List<String>,
)

data class RecordComparison(
    val method: RecordComparisonMethod = RecordComparisonMethod.literal_fields_v1,
    val items: List<ComparisonItem>,
)

data class SavedQuestionsUpdate(val indices: List<Int>)
data class SavedQuestionsPage(val items: List<ExplanationOut>, val next_cursor: String? = null)

data class ExplanationCreate(
    val comparison: Boolean = false,
    val block_ids: List<String>? = null,
    val mode: ExplanationCreateMode = ExplanationCreateMode.auto,
    val refresh: Boolean = false,
    val related_sources: List<SourceRef> = emptyList(),
    val source: SourceRef,
)

data class ReferenceDefinition(
    val definition: String,
    val id: String,
    val review_status: ReferenceDefinitionReviewStatus,
    val reviewed_on: String,
    val source_title: String,
    val source_url: String?,
    val version: String,
)

data class GenerationProvenance(
    val evidence_builder_version: String,
    val model: String,
    val model_revision: String? = null,
    val profile_version: String,
    val prompt_version: String,
    val reference_versions: Map<String, String> = emptyMap(),
    val tokenizer_revision: String,
)

@com.google.gson.annotations.JsonAdapter(ExplanationResultAdapterFactory::class)
data class ExplanationResult(
    val comparison: RecordComparison? = null,
    val saved_question_indices: List<Int> = emptyList(),
    val generated_at: String,
    val historical: Boolean = false,
    val mode: ExplanationResultMode,
    val provenance: GenerationProvenance? = null,
    val references: List<ReferenceDefinition>,
    val schema_version: Int = 1,
    val sources: List<SourceSnapshot>,
    val statements: List<ExplanationStatement>,
    val terms: List<ExplainedTerm>,
)

data class ExplanationOut(
    val id: String,
    val reason: ExplanationReason? = null,
    val result: ExplanationResult? = null,
    val state: ExplanationOutState,
)

data class CapabilityOut(
    val available: Boolean,
    val basic_available: Boolean = true,
    val max_block_ids: Int = 256,
    val max_characters: Int = 24000,
    val max_related_sources: Int = 5,
    val reason: String? = null,
    val source_kinds: List<SourceKind> = emptyList(),
)

data class SourcePreviewOut(
    val latest_comparison_result_id: String? = null,
    val latest_historical_result_id: String? = null,
    val latest_result_id: String? = null,
    val reason: ExplanationReason? = null,
    val source: SourceSnapshot?,
)

data class CacheStatusOut(
    val id: String,
    val status: CacheStatusOutStatus,
)

// --- Email in (forwarded mail → Inbox). Mirrors app/schemas/inbound_mail.py; iOS twin
// Data/ApiModelsInbox.swift uses the same snake_case names. Ids and timestamps stay strings.

// TWIN: iOS Data/ApiModelsInbox.swift. Policy/fingerprint are server authority, never inferred.
data class InboundProcessorPolicyOut(
    val version: String,
    val processor: String,
    val processing_region: String,
    val retention_days: Int,
    val disclosure: String,
    val privacy_url: String,
    val fingerprint: String? = null,
)

data class InboundProcessorConsent(
    val accepted: Boolean,
    val version: String,
    val fingerprint: String? = null,
)

data class InboundAddressOut(
    val enabled: Boolean = false,
    val address: String? = null,
    val processor_disclosure: String? = null,
    // TWIN: iOS Data/ApiModelsInbox.swift; null on older servers suppresses the scanning note.
    val attachments_scanned: Boolean? = null,
    val processor_policy: InboundProcessorPolicyOut? = null,
    val consent_required: Boolean = true,
    val consent_current: Boolean = false,
    val setup_available: Boolean = false,
    val address_id: String? = null,
)

data class InboundAddressAction(
    val action: String, // enable | rotate | disable
    val processor_consent: InboundProcessorConsent? = null,
    val previous_address_id: String? = null,
)

data class TrustedSenderOut(
    val id: String,
    val address: String,
    val origin: String = "own", // own | accepted
    val confirmed: Boolean = false,
    val created_at: String? = null,
)

data class TrustedSenderCreate(val address: String)

data class InboxItemOut(
    val id: String,
    val status: String, // received | processing | policy_paused | ready | held | failed
    val sender_trust: String? = null, // trusted | unknown | unverified
    val is_private: Boolean = false,
    val received_at: String,
    val expires_at: String,
    val from_address: String? = null,
    val subject: String? = null,
    val attachment_count: Int = 0,
    val proposal_count: Int = 0,
    val lab_hint_count: Int = 0,
    val suggested_member_id: String? = null,
)

data class InboxCountsOut(
    val ready: Int = 0,
    val held: Int = 0,
    val failed: Int = 0,
    val processing: Int = 0, // received + processing
    val paused: Int = 0,
)

data class InboxPartOut(
    val part_id: String, // MIME tree path, e.g. "1" or "2.1"
    val filename: String,
    val content_type: String,
    val size: Long = 0,
    val kind: String, // attachment | ics | dropped
    val drop_reason: String? = null,
    val password_needed: Boolean = false,
    val infected: Boolean = false,
    val suggested_type: String? = null,
    val lab_hint: Int = 0,
)

data class InboxProposalOut(
    val proposal_id: String,
    val kind: String, // new | reschedule | cancel
    val date: String, // YYYY-MM-DD
    val time: String? = null, // HH:MM
    val end_time: String? = null,
    val tz: String? = null,
    val title: String? = null,
    val clinician: String? = null,
    val location: String? = null,
    val confidence: Double = 0.0,
    val source: String = "text", // ics | text
    val match_event_id: String? = null,
)

data class InboxItemDetailOut(
    val id: String,
    val status: String,
    val sender_trust: String? = null,
    val is_private: Boolean = false,
    val received_at: String,
    val expires_at: String,
    val from_address: String? = null,
    val subject: String? = null,
    val attachment_count: Int = 0,
    val proposal_count: Int = 0,
    val lab_hint_count: Int = 0,
    val suggested_member_id: String? = null,
    val original_from: String? = null,
    val sent_at: String? = null,
    val body_text: String = "",
    val parts: List<InboxPartOut> = emptyList(),
    val suggestion_reason: String? = null,
    val proposals: List<InboxProposalOut> = emptyList(),
    // What filing may also add for this caller — "appointment", "claim", "expense",
    // "medication". Null from an older server, which reads as nothing (no "Add to your records").
    val can_add: List<String>? = null,
)

data class InboxAcceptRequest(val always_trust: Boolean = false)

data class InboxFilePart(
    val part_id: String,
    val include: Boolean = true,
    val document_type: String = "letter",
    val password: String? = null,
)

@com.google.gson.annotations.JsonAdapter(InboxFileAppointmentAdapter::class)
data class InboxFileAppointment(
    val proposal_id: String,
    val action: String, // add | update | cancel | skip
    val event_id: String? = null,
    val date: String? = null,
    val time: String? = null,
    val title: String? = null,
    val location: String? = null,
    @Transient val edited: Boolean = false,
)

data class InboxFileRequest(
    val member_id: String,
    val keep_email: Boolean = true,
    // JSON key "private" (Gson uses the field name); back-ticked because it is a Kotlin modifier.
    // Null (left out) = the family's "Private by default" when the email is filed.
    val `private`: Boolean? = null,
    val parts: List<InboxFilePart> = emptyList(),
    val appointments: List<InboxFileAppointment> = emptyList(),
    // Records filed with the email. A private filing sends all four empty.
    val new_appointments: List<InboxFileNewAppointment> = emptyList(),
    val claims: List<InboxFileClaim> = emptyList(),
    val expenses: List<InboxFileExpense> = emptyList(),
    val medications: List<InboxFileMedication> = emptyList(),
)

data class InboxFileResult(
    val collection_id: String? = null,
    val document_ids: List<String> = emptyList(),
    val event_ids: List<String> = emptyList(),
    // Created or updated, in request order. Null from an older server, which ignored the records.
    val claim_ids: List<String>? = null,
    val expense_ids: List<String>? = null,
    val supplement_ids: List<String>? = null,
)

/** An appointment typed in by hand at filing — no proposal behind it. */
data class InboxFileNewAppointment(
    val date: String, // YYYY-MM-DD
    val time: String? = null, // HH:MM
    val title: String,
    val location: String? = null,
)

/** A new claim ([create]) or a change to one ([claim_id] + [update]). [file] links "email", a
 *  filed attachment's part id, or nothing (null — on an update, the link stays as it is). Neither
 *  payload names a person or a document: the server sets both. [update] is the change
 *  set (`changedFields`): only what the person changed, a cleared field as a JsonNull,
 *  which [InboxFileEntryAdapter] writes. */
@com.google.gson.annotations.JsonAdapter(InboxFileEntryAdapter::class)
data class InboxFileClaim(
    val claim_id: String? = null,
    val file: String? = null,
    val create: InsuranceClaimCreate? = null,
    val update: com.google.gson.JsonObject? = null,
)

/** [InboxFileClaim]'s shape for an out-of-pocket expense. */
@com.google.gson.annotations.JsonAdapter(InboxFileEntryAdapter::class)
data class InboxFileExpense(
    val expense_id: String? = null,
    val file: String? = null,
    val create: MedicalExpenseCreate? = null,
    val update: com.google.gson.JsonObject? = null,
)

/** A new medication ([create]) or a change to one ([supplement_id] + [update]). [update] is the
 *  change set of the edit dialog's PATCH tree (`supplementEditPatch`): its JsonNull members clear
 *  fields, so [InboxFileEntryAdapter] writes it with nulls on. */
@com.google.gson.annotations.JsonAdapter(InboxFileEntryAdapter::class)
data class InboxFileMedication(
    val supplement_id: String? = null,
    val create: SupplementCreate? = null,
    val update: com.google.gson.JsonObject? = null,
)

/** Writes an Inbox record entry — [InboxFileClaim], [InboxFileExpense], [InboxFileMedication] — with
 *  its `update` change set's explicit nulls, on the SAME writer through the JsonElement adapter.
 *  `Gson.toJson(element, writer)` would reset the writer to this Gson's serializeNulls=false and
 *  drop them, and so does Retrofit's converter on its own — an emptied field would then silently
 *  keep its old value, unlike the PATCH. Everything else (the ids, `file`, a create body) keeps
 *  Gson's omission of nulls. Scoped to these three: serializeNulls is never turned on globally. */
class InboxFileEntryAdapter : com.google.gson.TypeAdapterFactory {
    /** One entry's parts, in the order they are written. */
    private class Entry(val idKey: String, val id: String?, val file: String?, val create: Any?, val update: com.google.gson.JsonObject?)

    override fun <T> create(gson: com.google.gson.Gson, type: com.google.gson.reflect.TypeToken<T>): com.google.gson.TypeAdapter<T>? {
        val parts: (Any) -> Entry = when (type.rawType) {
            InboxFileClaim::class.java -> { v -> (v as InboxFileClaim).run { Entry("claim_id", claim_id, file, create, update) } }
            InboxFileExpense::class.java -> { v -> (v as InboxFileExpense).run { Entry("expense_id", expense_id, file, create, update) } }
            InboxFileMedication::class.java -> { v -> (v as InboxFileMedication).run { Entry("supplement_id", supplement_id, null, create, update) } }
            else -> return null
        }
        val delegate = gson.getDelegateAdapter(this, type)
        val jsonAdapter = gson.getAdapter(com.google.gson.JsonElement::class.java)
        return object : com.google.gson.TypeAdapter<T>() {
            override fun read(input: com.google.gson.stream.JsonReader): T = delegate.read(input)
            override fun write(output: com.google.gson.stream.JsonWriter, value: T) {
                val entry = parts(value as Any)
                output.beginObject()
                entry.id?.let { output.name(entry.idKey).value(it) }
                entry.file?.let { output.name("file").value(it) }
                entry.create?.let { body ->
                    output.name("create")
                    @Suppress("UNCHECKED_CAST")
                    (gson.getAdapter(body.javaClass) as com.google.gson.TypeAdapter<Any>).write(output, body)
                }
                entry.update?.let {
                    output.name("update")
                    val serializeNulls = output.serializeNulls
                    output.serializeNulls = true
                    try { jsonAdapter.write(output, it) }
                    finally { output.serializeNulls = serializeNulls }
                }
                output.endObject()
            }
        }.nullSafe()
    }
}

/** Only edited appointment fields send explicit nulls; other request DTOs still omit nulls. */
class InboxFileAppointmentAdapter : com.google.gson.TypeAdapter<InboxFileAppointment>() {
    override fun write(out: com.google.gson.stream.JsonWriter, value: InboxFileAppointment?) {
        if (value == null) { out.nullValue(); return }
        val previous = out.serializeNulls
        try {
            out.beginObject()
            out.name("proposal_id").value(value.proposal_id)
            out.name("action").value(value.action)
            value.event_id?.let { out.name("event_id").value(it) }
            // Edited forms carry all four fields, including deliberately cleared time/location.
            out.serializeNulls = value.edited
            if (value.edited || value.date != null) out.name("date").value(value.date)
            if (value.edited || value.time != null) out.name("time").value(value.time)
            if (value.edited || value.title != null) out.name("title").value(value.title)
            if (value.edited || value.location != null) out.name("location").value(value.location)
            out.endObject()
        } finally { out.serializeNulls = previous }
    }

    override fun read(input: com.google.gson.stream.JsonReader): InboxFileAppointment? {
        val json = com.google.gson.JsonParser.parseReader(input)
        if (json.isJsonNull) return null
        val obj = json.asJsonObject
        fun field(key: String): String? = obj.get(key)?.takeUnless { it.isJsonNull }?.asString
        return InboxFileAppointment(
            proposal_id = field("proposal_id").orEmpty(), action = field("action").orEmpty(),
            event_id = field("event_id"), date = field("date"), time = field("time"),
            title = field("title"), location = field("location"),
            edited = obj.has("time") || obj.has("location"),
        )
    }
}

// --- Hubs (app/schemas/hubs.py) -----------------------------------------
// TWIN: ios/DossierMD/Data/ApiModelsHubs.swift — identical names and fields.
// A tile is ONE flat type; Gson omits nulls, so a stat tile never sends overlay fields
// (the server's per-kind extra="forbid" would 422 them).

data class HubWindow(
    val preset: String? = null, // 7d|14d|30d|90d|1y|all
    val start: String? = null, // YYYY-MM-DD
    val end: String? = null,
)

data class SeriesRef(
    val domain: String,
    val key: String,
    val field: String? = null,
)

data class OverlaySeries(
    val ref: SeriesRef,
    val axis: String = "left", // left|right
)

data class HubTile(
    val id: String,
    val kind: String,
    val width: String? = null, // quarter|half|full (server default half)
    val height: String? = null, // short|tall (server default short)
    val title: String? = null,
    val window: HubWindow? = null,
    // stat / chart
    val ref: SeriesRef? = null,
    val stat: String? = null,
    val compare: String? = null, // stat: none|previous_period
    val regimen: Boolean? = null,
    val annotations: Boolean? = null,
    // adherence / medications
    val supplement_ids: List<String>? = null,
    val item_kind: String? = null,
    // lab_trend
    val analyte: String? = null,
    // appointments
    val days_ahead: Int? = null,
    // note
    val text: String? = null,
    // overlay
    val series: List<OverlaySeries>? = null,
    val markers: List<String>? = null,
    // correlation
    val x: SeriesRef? = null,
    val y: SeriesRef? = null,
    val lag_days: Int? = null,
    // compare
    val refs: List<SeriesRef>? = null,
    val mode: String? = null,
    val a: HubWindow? = null,
    val b: HubWindow? = null,
    val supplement_id: String? = null,
    val edge: String? = null,
    val days: Int? = null,
    // rich panels
    val pack: String? = null,
    val kinds: List<String>? = null,
    val questionnaire_key: String? = null,
    val keys: List<String>? = null,
)

data class HubCreate(
    val mode: String, // blank|template|fork
    val title: String? = null,
    val template_key: String? = null,
    val record_id: String? = null,
    val from_hub_id: String? = null,
)

data class HubUpdate(
    val version: Int,
    val title: String,
    val default_window: HubWindow,
    val tiles: List<HubTile>,
    val record_id: String? = null,
    val position: Int? = null,
)

data class HubSummaryOut(
    val id: String,
    val member_id: String,
    val record_id: String? = null,
    val is_virtual: Boolean = false,
    val customized: Boolean = false,
    val hidden: Boolean = false,
    val title: String,
    val tile_count: Int = 0,
    val position: Int = 0,
    val template_key: String? = null,
    val template_restorable: Boolean = false,
    // TWIN: iOS ApiModelsHubs.swift. Unknown saved JSON ancestry is restricted.
    val inherited_private: Boolean = true,
) {
    // Gson calls this constructor so missing primitive fields retain safe defaults.
    constructor() : this(id = "", member_id = "", title = "")
}

data class HubOut(
    val id: String,
    val member_id: String,
    val record_id: String? = null,
    val is_virtual: Boolean = false,
    val customized: Boolean = false,
    val hidden: Boolean = false,
    val title: String,
    val tile_count: Int = 0,
    val position: Int = 0,
    val version: Int = 0,
    val template_key: String? = null,
    val template_restorable: Boolean = false,
    // TWIN: iOS ApiModelsHubs.swift. Unknown saved JSON ancestry is restricted.
    val inherited_private: Boolean = true,
    val default_window: HubWindow,
    val tiles: List<HubTile> = emptyList(),
    val created_at: String? = null,
    val updated_at: String? = null,
) {
    // Gson calls this constructor so missing primitive fields retain safe defaults.
    constructor() : this(id = "", member_id = "", title = "", default_window = HubWindow())
}

data class HubTemplateOut(
    val key: String,
    val label: String,
    val title: String,
    val tiles: List<HubTile> = emptyList(),
)

data class HubSeriesOut(
    val ref: SeriesRef,
    val label: String,
    val unit: String? = null,
    val native_grain: String, // reading|day
    val cumulative: Boolean = false,
    val count: Int = 0,
    val first_at: String? = null,
    val last_at: String? = null,
)

data class HubDataRequest(
    val hub_id: String? = null,
    val tiles: List<HubTile>? = null,
    val window: HubWindow? = null,
    val tz: String? = null,
    val egress: Boolean? = null, // web print only; mobile never sets it
)

data class ResolvedWindow(val start: String, val end: String, val preset: String? = null)

data class Band(
    val low: Double? = null,
    val high: Double? = null,
    val low2: Double? = null,
    val high2: Double? = null,
    val target: Double? = null,
)

data class SeriesPoint(
    val t: String,
    val v: Double? = null,
    val v2: Double? = null,
    val lo: Double? = null,
    val hi: Double? = null,
    val n: Int? = null,
)

data class SeriesPayload(
    val ref: SeriesRef,
    val label: String,
    val unit: String? = null,
    val axis: String = "left",
    val grain: String, // raw|hour|day
    val cumulative: Boolean = false,
    val points: List<SeriesPoint> = emptyList(),
    val total_count: Int? = null,
    val excluded: Int = 0,
    val fallback_reason: String? = null,
    // Nutrition series only (daily FOOD totals before decimation); null otherwise.
    val nutrient_interpretation: FoodNutrientInterpretationOut? = null,
)

data class ChartMarker(val kind: String, val at: String, val label: String? = null)

data class OmittedSeries(val label: String, val reason: String)

data class SeriesData(
    val series: List<SeriesPayload> = emptyList(),
    val markers: List<ChartMarker> = emptyList(),
    val band: Band? = null,
    val omitted: List<OmittedSeries> = emptyList(),
)

data class StatData(
    val stat: String,
    val label: String? = null,
    val value: Double? = null,
    val value2: Double? = null,
    val unit: String? = null,
    val n: Int = 0,
    val previous: Double? = null,
    val previous_value2: Double? = null,
    val previous_n: Int? = null,
    val delta: Double? = null,
    val in_range: String? = null, // low|normal|high
    val band: Band? = null,
    val latest_at: String? = null,
    // Nutrition stats only (daily FOOD totals, never the window mean); null otherwise.
    val nutrient_interpretation: FoodNutrientInterpretationOut? = null,
)

data class CorrelationPoint(val day: String, val x: Double, val y: Double)

data class CorrelationData(
    val x_label: String,
    val y_label: String,
    val x_unit: String? = null,
    val y_unit: String? = null,
    val points: List<CorrelationPoint> = emptyList(),
    val n: Int = 0,
    val r: Double? = null,
    val ci_low: Double? = null,
    val ci_high: Double? = null,
    val likely_chance: Boolean = true,
    val strength: String = "none",
    val direction: String = "none",
    val slope: Double? = null,
    val intercept: Double? = null,
    val day_basis: String, // local|utc
    val lag_days: Int = 0,
)

data class CompareRow(
    val ref: SeriesRef,
    val label: String,
    val unit: String? = null,
    val a: Double? = null,
    val a_n: Int = 0,
    val b: Double? = null,
    val b_n: Int = 0,
    val delta: Double? = null,
    val withheld: Boolean = false,
)

data class CompareData(
    val stat: String,
    val window_a: ResolvedWindow,
    val window_b: ResolvedWindow,
    val rows: List<CompareRow> = emptyList(),
    val omitted: List<OmittedSeries> = emptyList(),
)

data class MoodPoint(val entry_date: String, val mood: Int? = null, val tags: List<String> = emptyList())

data class CarbDay(val day: String, val carbs_g: Double)

data class TileDetail(val have: Int? = null, val need: Int? = null, val excluded: Int? = null)

data class TileResult(
    val tile_id: String,
    val kind: String,
    val status: String, // ok|empty|insufficient|unavailable|forbidden|client
    val reason: String? = null,
    val detail: TileDetail? = null,
    val window: ResolvedWindow,
    val stat: StatData? = null,
    val series: SeriesData? = null,
    val correlation: CorrelationData? = null,
    val compare: CompareData? = null,
    val sleep_entries: List<SleepEntryOut>? = null,
    val mood_points: List<MoodPoint>? = null,
    val supplements: List<SupplementOut>? = null,
    val intakes: List<SupplementIntakeOut>? = null,
    val lab_results: List<LabResultOut>? = null,
    val events: List<EventOut>? = null,
    // TWIN: iOS ApiModelsHubs.swift; complete summaries also arrive in app mode.
    val measurement_summary: SeriesSummaryOut? = null,
    val glucose_summary: SeriesSummaryOut? = null,
    // Other rich-panel payloads remain egress/archive-only and are not modelled here.
)

data class HubDataOut(
    val window: ResolvedWindow,
    val tz: String,
    val generated_at: String,
    val tiles: List<TileResult> = emptyList(),
)

data class DroppedItem(
    val tile_id: String,
    val tile_title: String? = null,
    val series_label: String? = null,
    val reason: String,
)

data class HubSharePreviewOut(
    val blocked: Boolean = false,
    val included: List<String> = emptyList(),
    val dropped: List<DroppedItem> = emptyList(),
    val tiles: List<HubTile> = emptyList(),
)

// Measurement reference ↔ iOS ApiModelsMeasurements.swift; source: measurement_reference.py.
data class AffineUnitOut(val scale: Double, val offset: Double)
data class MeasurementBoundsOut(
    val hard_min: Double, val hard_max: Double, val soft_min: Double, val soft_max: Double,
    val value2_hard_min: Double? = null, val value2_hard_max: Double? = null,
)
data class MetricUnitDefinitionOut(
    val canonical_unit: String, val dimension: String, val allowed_units: List<String>,
    val aliases: Map<String, String>, val scale_offset: Map<String, AffineUnitOut>,
    val bounds: MeasurementBoundsOut?,
)
data class UrgentMedicalResourcesOut(
    val version: Int, val country: String?, val emergency_action: String, val fallback_emergency_action: String,
)
data class MeasurementReferenceOut(
    val registry_version: Int, val metrics: Map<String, MetricUnitDefinitionOut>, val urgent_resources: UrgentMedicalResourcesOut,
)
data class MeasurementRefusalOut(
    val code: String, val metric_type: String, val field: String, val entered_unit: String?,
    val allowed_units: List<String>, val min: Double? = null, val max: Double? = null,
)
// Batch schema errors and policy refusals share this wire union; optional fields preserve both.
data class MeasurementRejectionDetail(
    val code: String, val metric_type: String? = null, val field: String? = null,
    val entered_unit: String? = null, val allowed_units: List<String>? = null,
    val min: Double? = null, val max: Double? = null,
    val loc: List<Any>? = null, val message: String? = null,
)
data class MeasurementBatchRejectionOut(val index: Int, val detail: MeasurementRejectionDetail)

// TWIN: iOS Data/ApiModelsCore.swift. Error DTOs are additive; the network adapter
// still accepts legacy string detail bodies (AuthContractTest / AuthContractTests).
data class RetryDetail(
    val code: String,
    val message: String,
    val retry_after_seconds: Int,
    val next_action: String? = null,
    val email_link_available: Boolean? = null,
)
data class RateLimitError(val detail: RetryDetail)
data class SecurityStoreDetail(val code: String, val message: String)
data class SecurityStoreError(val detail: SecurityStoreDetail)
data class PayloadDetail(val code: String, val message: String)
data class PayloadError(val detail: PayloadDetail)
// Step-up DTOs: web generated StepUp* ↔ iOS Data/ApiModelsCore.swift. Secrets never persist.
class StepUpRequest(val family_id:String,val current_password:String?=null,val totp_code:String?=null,val passkey_handle:String?=null,val credential:com.google.gson.JsonObject?=null,val purpose:String="bulk_egress", val preauth_nonce: String? = null, val attempt_grant: String? = null)
class StepUpOut(val step_up_token:String,val expires_at:String)
class StepUpPasskeyBeginRequest(val family_id:String,val purpose:String="bulk_egress")
/** Cancel a held reset: exactly one of the password or an older passkey's assertion
 *  (ceremony purpose "reauth"), plus the owner admission (`preauth_nonce` + `attempt_grant`) when a
 *  sign-in code was accepted. TWIN: iOS Data/ApiModelsCore.swift ResetHoldCancelRequest. */
class ResetHoldCancelRequest(val current_password:String?=null,val passkey_handle:String?=null,val passkey_assertion:com.google.gson.JsonObject?=null,
    val preauth_nonce:String?=null,val attempt_grant:String?=null) {
    override fun toString()="ResetHoldCancelRequest([redacted])"
}
class StepUpPasskeyBeginOut(val handle:String,val options:com.google.gson.JsonObject)


// TWIN: iOS Data/ApiModelsCore.swift; grant secrets are never queued or vaulted.
data class ClaimGrantCreate(val claimant_user_id: String, val current_password: String, val totp_code: String? = null, val preauth_nonce: String? = null, val attempt_grant: String? = null, val passkey_handle: String? = null, val passkey_assertion: com.google.gson.JsonObject? = null) {
    override fun toString() = "ClaimGrantCreate([redacted])"
}
data class ClaimGrantOut(val id: String, val token: String, val expires_at: String)
data class ClaimSelfRequest(val grant_token: String)

// TWIN: iOS Data/ApiModelsCore.swift; owner grants are process-memory admission only.
data class SigninLinkRequest(val email: String)
data class SigninLinkExchangeRequest(
    val preauth_nonce: String,
    val stage: String,
    val email: String? = null,
    val code: String? = null,
)
data class AttemptGrantOut(val attempt_grant: String, val expires_in: Int = 300)
data class PasskeyRegisterBeginRequest(
    val current_password: String,
    val totp_code: String? = null,
    val preauth_nonce: String? = null,
    val attempt_grant: String? = null,
    val passkey_handle: String? = null,
    val passkey_assertion: com.google.gson.JsonObject? = null,
) {
    override fun toString() = "PasskeyRegisterBeginRequest([redacted])"
}

// --- TNO v3 OPAQUE auth, vault unlock & 72h recovery escrow ---
// TWIN: ios/DossierMD/Data/ApiModelsCore.swift & web/src/lib/api.gen.ts
data class VaultEpochOut(
    val epoch: Map<String, Any?>,
    val pub_recovery: String? = null,
    val recovery_escrow_enabled: Boolean? = null,
    val tno_mode: String? = null,
)

/** `GET /client-policy` (ADR-0062): the operator's minimum supported version per client kind
 *  (`web` / `android` / `ios`, null = no floor). A map, not typed strings, on purpose: Gson would
 *  coerce a number into a String, and [clientBelowFloor] must read a non-string floor as none. */
data class ClientPolicyOut(val minimum_versions: Map<String, Any?>? = null)

/** `GET /auth/account-policy`: what a new account holder is shown, and the versions it carries. */
data class AccountPolicyOut(
    val minimum_age: Int,
    val terms_version: String,
    val privacy_version: String,
    val health_consent_version: String,
    val age_statement: String,
    val terms_statement: String,
    val health_consent_statement: String,
    // Null when the server names no document: a sign-up form then shows no link.
    val terms_url: String? = null,
    val privacy_url: String? = null,
    // Null while anyone may sign up; else the server takes invitations only, and the sign-up
    // form shows this instead of asking for anything.
    val signup_closed_message: String? = null,
)

/**
 * The acceptance sent with a sign-up: exactly the versions of the [AccountPolicyOut] the person
 * was shown, never a constant (the server compares them, and a stale one fails the sign-up). Null
 * unless all three statements were ticked or the policy is unusable (Gson can leave a missing
 * field null). TWIN: web components/AccountAcceptanceFields.tsx `useAccountAcceptance`.
 */
@Suppress("SENSELESS_COMPARISON") // Gson can leave non-null fields null
fun AccountPolicyOut.acceptance(
    ageConfirmed: Boolean,
    termsAccepted: Boolean,
    healthDataConsent: Boolean,
    timezone: String?,
): AccountAcceptanceRequest? {
    if (!ageConfirmed || !termsAccepted || !healthDataConsent) return null
    if (terms_version.isNullOrBlank() || privacy_version.isNullOrBlank() || health_consent_version.isNullOrBlank()) return null
    return AccountAcceptanceRequest(
        age_confirmed = true,
        health_consent_version = health_consent_version,
        health_data_consent = true,
        privacy_version = privacy_version,
        terms_accepted = true,
        terms_version = terms_version,
        timezone = timezone,
    )
}

data class AccountAcceptanceRequest(
    val age_confirmed: Boolean,
    val health_consent_version: String,
    val health_data_consent: Boolean,
    val privacy_version: String,
    val terms_accepted: Boolean,
    val terms_version: String,
    val timezone: String? = null,
)

data class OpaqueRegisterStartIn(
    val email: String,
    val blinded_element: String,
    val display_name: String,
    val family_name: String,
    val country: String,
    val acceptance: AccountAcceptanceRequest,
)

data class OpaqueRegisterStartOut(
    val ceremony_id: String,
    val user_id: String,
    val family_id: String,
    val evaluated_element: String,
    val server_public_key: String,
    val recovery_escrow_enabled: Boolean? = null,
    val pub_recovery: String? = null,
    // True: a code was mailed IF the address can register, and the finish needs it as `email_code`.
    val verification_required: Boolean? = null,
)

data class OpaqueRegisterFinishIn(
    val ceremony_id: String,
    val opaque_record: String,
    val has_secret_key: Boolean? = null,
    val pub_user_kem: String,
    val pub_user_sign: String,
    val wrapped_user_keys: String,
    val wrapped_vk_journal: String? = null,
    val pub_vault: String,
    val pub_vault_owner_sig: String? = null,
    val pub_vault_private: String,
    val pub_vault_private_owner_sig: String? = null,
    val wrapped_vk: String,
    val wrapped_vk_sig: String? = null,
    val recovery_wrapped: String,
    val strict_tno: Boolean? = null,
    val recovery_hsm_wrapped: String? = null,
    val kc_std: String,
    val kc_priv: String,
    // Verify-first sign-up: the code mailed by the start (see OpaqueRegisterStartOut).
    val email_code: String? = null,
) {
    override fun toString() = "OpaqueRegisterFinishIn([redacted])"
}

/** [attempt_grant] + [preauth_nonce]: a mailed code's admission for this one attempt. It replaces
 *  the account's wait, never the password or the second factor. */
data class OpaqueLoginStartIn(
    val email: String,
    val ke1: String,
    val preauth_nonce: String? = null,
    val attempt_grant: String? = null,
)

data class OpaqueLoginStartOut(
    val ceremony_id: String,
    val ke2: String,
)

data class OpaqueLoginFinishIn(
    val ceremony_id: String,
    val ke3: String,
)

data class FamilyMemberKeyOut(
    val family_id: String,
    val key_epoch: Int,
    val strict_tno: Boolean,
    val recovery_escrow_active: Boolean,
    val recovery_escrow_stale: Boolean = false,
    val pub_vault: String? = null,
    val pub_vault_owner_sig: String? = null,
    val pub_vault_private: String? = null,
    val pub_vault_private_owner_sig: String? = null,
    val wrapped_vk: String,
    val signer_user_id: String? = null,
    val signer_pub_user_sign: String? = null,
    val signature: String? = null,
)

data class DemoVaultBundleOut(
    val family_id: String,
    val key_epoch: Int,
    val dk_standard: String,
    val dk_private: String? = null,
    val priv_vault_seed: String? = null,
    val priv_vault_private_seed: String? = null,
)

data class VaultKeysOut(
    val user_id: String,
    val has_secret_key: Boolean,
    val pub_user_kem: String? = null,
    val pub_user_sign: String? = null,
    val wrapped_user_keys: String? = null,
    val wrapped_vk_journal: String? = null,
    val family_keys: List<FamilyMemberKeyOut>? = null,
    val demo_bundles: List<DemoVaultBundleOut>? = null,
    val vault_epoch: Map<String, Any?>,
)

/** Who in the family holds its keys, and the public key a new copy is sealed to. */
data class MemberPublicKeyOut(
    val user_id: String,
    val has_family_key: Boolean = false,
    val pub_user_kem: String? = null,
    val pub_user_sign: String? = null,
    val reset_on: String? = null,
)

/** One member's sealed copy of the new keys; [sealed_to] is the SHA-256 of their public key. */
data class KeyChangeMemberCopy(
    val user_id: String,
    val sealed_to: String,
    val wrapped_vk: String,
    val signature: String,
)

data class FamilyKeyChangeIn(
    val attempt_id: String,
    val new_keys: String,
    val new_pub_vault_sig: String,
    val new_pub_vault_private_sig: String,
    val member_copies: List<KeyChangeMemberCopy>,
    val recovery_wrapped: String,
    val recovery_hsm_wrapped: String? = null,
    val password: String = "",
    val opaque_ceremony_id: String? = null,
    val opaque_ke3: String? = null,
    val totp_code: String? = null,
    val passkey_handle: String? = null,
    val passkey_assertion: com.google.gson.JsonObject? = null,
) {
    override fun toString() = "FamilyKeyChangeIn([redacted])"
}

data class FamilyKeyChangeAttempt(
    val attempt_id: String,
    val status: String,
    val status_at: String,
    val error: String? = null,
)

data class FamilyKeyChangeOut(
    val recommended: Boolean,
    val attempt: FamilyKeyChangeAttempt? = null,
)

data class StrictTnoIn(
    val family_id: String,
    val strict_tno: Boolean? = null,
    val rebind_blinded_element: String? = null,
    val rebind_ke1: String? = null,
    val rebind_ceremony_id: String? = null,
    val rebind_ke3: String? = null,
    val recovery_hsm_wrapped: String? = null,
    val opaque_record: String? = null,
    val cred_version: Int? = null,
    val wrapped_user_keys: String? = null,
    val wrapped_vk_journal: String? = null,
    val has_secret_key: Boolean? = null,
    // The enrolled second factor, on the step that carries the OPAQUE proof.
    val totp_code: String? = null,
    val passkey_handle: String? = null,
    val passkey_assertion: com.google.gson.JsonObject? = null,
    // Only with a rebuilt sign-in record, which replaces the session.
    val change_id: String? = null,
) {
    override fun toString() = "StrictTnoIn([redacted])"
}

data class StrictTnoOut(
    val family_id: String,
    val strict_tno: Boolean,
    val recovery_escrow_active: Boolean,
    val has_secret_key: Boolean,
    val recovery_escrow_stale: Boolean = false,
    val rebind_cred_version: Int? = null,
    val rebind_evaluated_element: String? = null,
    val rebind_server_public_key: String? = null,
    val rebind_ceremony_id: String? = null,
    val rebind_ke2: String? = null,
    val tokens: TokenPair? = null,
)

data class RecoveryEscrowStartIn(
    val email: String,
    val pub_client_rec: String,
    val reset_token: String? = null,
) {
    override fun toString() = "RecoveryEscrowStartIn([redacted])"
}

data class RecoveryEscrowStartOut(
    val hold_id: String,
    val release_at: Long,
    /** The login the hold is for: the released grant is bound to it. */
    val user_id: String,
)

data class RecoveryEscrowReleaseIn(
    val email: String,
    val hold_id: String,
)

data class ReleasedFamilyBundleOut(
    val family_id: String,
    val sealed_bundle: String,
)

data class RecoveryEscrowReleaseOut(
    val hold_id: String,
    val families: List<ReleasedFamilyBundleOut>,
    /** The reset grant, sealed to the `pub_client_rec` this device sent at the start. */
    val sealed_recovery_grant: String,
)

// Password reset for a password-never-sent login (`/auth/opaque/reset/start|finish`). Android
// uses it only to finish a released 72-hour recovery (`recovery_grant`); the mailed-link reset
// itself opens on the web. TWIN: web api.gen.ts `OpaqueResetStartIn` …
data class OpaqueResetStartIn(
    val email: String,
    val blinded_element: String,
    val reset_token: String? = null,
    val recovery_grant: String? = null,
) {
    override fun toString() = "OpaqueResetStartIn([redacted])"
}

data class ResetFamilyOut(
    val family_id: String,
    val key_epoch: Int,
    val role: String,
    val sole_key_holder: Boolean,
    val pub_vault: String? = null,
    val possession_challenge: String? = null,
    val recovery_wrapped: String? = null,
    val recovery_salt: String? = null,
    /** Owners only: this family's key can come back through the 72-hour recovery. */
    val recovery_escrow: Boolean? = null,
)

data class OpaqueResetStartOut(
    val ceremony_id: String,
    val user_id: String,
    val cred_version: Int,
    val evaluated_element: String,
    val server_public_key: String,
    val families: List<ResetFamilyOut>,
)

data class ResetFamilyKeyIn(
    val family_id: String,
    val key_epoch: Int,
    val wrapped_vk: String,
    val signature: String,
    val possession_proof: String,
)

data class OpaqueResetFinishIn(
    val ceremony_id: String,
    val email: String,
    val cred_version: Int,
    val opaque_record: String,
    val has_secret_key: Boolean? = null,
    val pub_user_kem: String,
    val pub_user_sign: String,
    val wrapped_user_keys: String,
    val wrapped_vk_journal: String? = null,
    val family_keys: List<ResetFamilyKeyIn> = emptyList(),
    val reset_token: String? = null,
    val recovery_grant: String? = null,
) {
    override fun toString() = "OpaqueResetFinishIn([redacted])"
}

/** `held`: nothing changed yet, the new credential applies at `release_at`. Not held (a released
 *  72-hour recovery): it applies now. */
data class OpaqueResetOut(
    val held: Boolean,
    val release_at: String? = null,
)
