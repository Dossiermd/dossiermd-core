import Foundation

// Wire models for the DossierMD API — port of android `data/ApiModels.kt` (part 1:
// auth / session / me / units / members / tree / relationships / memberships /
// invitations / account / audit / usage / billing).
//
// Mirror the FastAPI schemas in `app/schemas/__init__.py`. Timestamps are ISO-8601
// strings (the API's format); nullable where the server may omit them. Property names
// are the JSON keys verbatim (snake_case, no CodingKeys) — see ios/PORTING.md "DTOs".

// TWIN: Android data/ApiModels.kt PasswordPolicyErrorOut; every OpenAPI 422 alternative.
struct PasswordPolicyDetail: Codable, Hashable {
    var code: String
    var field: String
    var message: String
}

struct AccountPolicyChangedDetail: Codable, Hashable {
    var code: String
    var message: String
}

struct ValidationIssue: Codable, Hashable {
    var loc: [JSONValue]
    var msg: String
    var type: String
    var ctx: [String: JSONValue]?
}

enum PasswordPolicyErrorDetail: Codable, Hashable {
    case policy(PasswordPolicyDetail)
    case accountPolicy(AccountPolicyChangedDetail)
    case message(String)
    case validation([ValidationIssue])

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if let issues = try? container.decode([ValidationIssue].self) {
            self = .validation(issues)
        } else if let message = try? container.decode(String.self) {
            self = .message(message)
        } else {
            let detail = try container.decode(AccountPolicyChangedDetail.self)
            if ["password_too_common", "password_contains_context", "password_length"].contains(detail.code) {
                self = .policy(try container.decode(PasswordPolicyDetail.self))
            } else {
                self = .accountPolicy(detail)
            }
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .policy(let value): try container.encode(value)
        case .accountPolicy(let value): try container.encode(value)
        case .message(let value): try container.encode(value)
        case .validation(let issues): try container.encode(issues)
        }
    }
}

struct PasswordPolicyErrorOut: Codable, Hashable {
    var detail: PasswordPolicyErrorDetail
}

struct LoginRequest: Codable, Hashable {
    var email: String
    var password: String
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
}

// TWIN: Android TokenPair/LoginResult validation in data/NativeCredentials.kt.
// Auth defaults cover absent/null fields only; malformed types must remain decoding errors.
@propertyWrapper
struct DefaultBearerTokenType: Codable, Hashable {
    var wrappedValue: String

    init(wrappedValue: String) { self.wrappedValue = wrappedValue }

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() { wrappedValue = "bearer" }
        else { wrappedValue = try container.decode(String.self) }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(wrappedValue)
    }
}

extension KeyedDecodingContainer {
    func decode(_ type: DefaultBearerTokenType.Type, forKey key: Key) throws -> DefaultBearerTokenType {
        try decodeIfPresent(type, forKey: key) ?? DefaultBearerTokenType(wrappedValue: "bearer")
    }
}

// TWIN: android data/ApiModels.kt.
struct TokenPair: Codable, Hashable {
    var access_token: String
    var refresh_token: String
    @DefaultBearerTokenType var token_type: String = "bearer"
    var session_id: String? = nil
    var refresh_generation: Int64? = nil
    var session_expires_at: String? = nil
    var idle_expires_at: String? = nil
    var transport: String? = nil
}

// TWIN: android data/ApiModels.kt; app/schemas/sessions.py.
struct NativeSessionOut: Codable, Hashable {
    var access_token: String
    var refresh_token: String
    var session_id: String
    var refresh_generation: Int64
    var session_expires_at: String
    var idle_expires_at: String
    var transport: String? = nil
    var token_type: String? = nil
}

struct BrowserSessionOut: Codable, Hashable {
    var access_token: String
    var session_id: String
    var refresh_generation: Int64
    var session_expires_at: String
    var idle_expires_at: String
    var transport: String? = nil
    var token_type: String? = nil
}

struct NativeRefreshRequest: Codable, Hashable {
    var refresh_token: String
    var request_id: String
    var change_id: String? = nil
}

struct BrowserRefreshRequest: Codable, Hashable {
    var request_id: String
    var change_id: String? = nil
}

// Additive browser/flow contracts; optional discriminators tolerate older servers.
struct BrowserContextRead: Codable, Hashable {
    var action: String
}

struct BrowserContextBegin: Codable, Hashable {
    var action: String
    var expected_epoch: Int64
    var operation_id: String
}

struct BrowserContextOut: Codable, Hashable {
    var context_id: String
    var epoch: Int64
}

struct BrowserLogoutRequest: Codable, Hashable {
    var context_id: String
    var operation_id: String
    var target_epoch: Int64
}

struct SessionErrorDetail: Codable, Hashable {
    var code: String
    var message: String
}

struct SessionErrorOut: Codable, Hashable {
    var detail: SessionErrorDetail
}

struct LegacySessionErrorOut: Codable, Hashable {
    var detail: String
}

struct SessionValidationItem: Codable, Hashable {
    var loc: [JSONValue]
    var msg: String
    var type: String
}

struct LegacySessionValidationOut: Codable, Hashable {
    var detail: [SessionValidationItem]
}

struct TwofaChallengeOut: Codable, Hashable {
    var challenge: String
    var totp_required: Bool? = nil
}

struct NativeRegisterResponse: Codable, Hashable {
    var access_token: String
    var idle_expires_at: String
    var recovery_code: String
    var recovery_message: String
    var refresh_generation: Int64
    var refresh_token: String
    var session_expires_at: String
    var session_id: String
    var token_type: String? = nil
    var transport: String? = nil
}

struct BrowserRegisterResponse: Codable, Hashable {
    var access_token: String
    var idle_expires_at: String
    var recovery_code: String
    var recovery_message: String
    var refresh_generation: Int64
    var session_expires_at: String
    var session_id: String
    var token_type: String? = nil
    var transport: String? = nil
}

struct NativeInvitationAcceptedOut: Codable, Hashable {
    var access_token: String
    var idle_expires_at: String
    var kind: String? = nil
    var refresh_generation: Int64
    var refresh_token: String
    var session_expires_at: String
    var session_id: String
    var token_type: String? = nil
    var transport: String? = nil
}

struct BrowserInvitationAcceptedOut: Codable, Hashable {
    var access_token: String
    var idle_expires_at: String
    var kind: String? = nil
    var refresh_generation: Int64
    var session_expires_at: String
    var session_id: String
    var token_type: String? = nil
    var transport: String? = nil
}

struct NativeInvitationGraduatedOut: Codable, Hashable {
    var access_token: String
    var idle_expires_at: String
    var kind: String? = nil
    var recovery_code: String
    var recovery_message: String
    var refresh_generation: Int64
    var refresh_token: String
    var session_expires_at: String
    var session_id: String
    var token_type: String? = nil
    var transport: String? = nil
}

struct BrowserInvitationGraduatedOut: Codable, Hashable {
    var access_token: String
    var idle_expires_at: String
    var kind: String? = nil
    var recovery_code: String
    var recovery_message: String
    var refresh_generation: Int64
    var session_expires_at: String
    var session_id: String
    var token_type: String? = nil
    var transport: String? = nil
}

struct EmailNonIssuingOut: Codable, Hashable {
    var email: String
    var purpose: String
}

struct NativeSignupLinkOut: Codable, Hashable {
    var access_token: String
    var email: String
    var idle_expires_at: String
    var purpose: String? = nil
    var recovery_code: String
    var recovery_message: String
    var refresh_generation: Int64
    var refresh_token: String
    var session_expires_at: String
    var session_id: String
    var token_type: String? = nil
    var transport: String? = nil
}

struct BrowserSignupLinkOut: Codable, Hashable {
    var access_token: String
    var email: String
    var idle_expires_at: String
    var purpose: String? = nil
    var recovery_code: String
    var recovery_message: String
    var refresh_generation: Int64
    var session_expires_at: String
    var session_id: String
    var token_type: String? = nil
    var transport: String? = nil
}

/// Login outcome: tokens when no 2FA, else `totp_required` + a `challenge` for the OTP step.
struct LoginResult: Codable, Hashable {
    var access_token: String?
    var refresh_token: String?
    @DefaultBearerTokenType var token_type: String = "bearer"
    @DefaultFalse var totp_required: Bool = false
    @DefaultFalse var passkey_required: Bool = false
    var challenge: String?
    var session_id: String? = nil
    var refresh_generation: Int64? = nil
    var session_expires_at: String? = nil
    var idle_expires_at: String? = nil
    var transport: String? = nil
}

// The second login step on an account whose only factor is a passkey.
// TWIN: Android data/ApiModels.kt. Memory only: a challenge is a credential.
struct PasskeyFactorBeginRequest: Encodable { let challenge: String }
struct PasskeyFactorOptionsOut: Decodable { let handle: String; let options: [String: JSONValue] }
struct PasskeyFactorCompleteRequest: Encodable {
    let challenge: String
    let handle: String
    let credential: [String: JSONValue]
}

struct TwoFASetupResponse: Codable, Hashable {
    var secret: String
    var uri: String
}

struct TwoFACodeRequest: Codable, Hashable {
    var code: String
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    var current_password: String? = nil
    var change_id: String? = nil
}

struct TwoFAEnableRequest: Codable, Hashable {
    var code: String
    var current_password: String
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    var change_id: String? = nil
}

// TWIN: Android data/ApiModels.kt. Missing additive fields mean unknown on old servers.
struct TwoFAEnableResponse: Codable, Hashable {
    @DefaultEmptyList var recovery_codes: [String] = []
    var recovery_generation: String? = nil
    // The caller's replacement session, published by the credential-change fence.
    var session: TokenPair? = nil
}

// TWIN: Android data/ApiModels.kt.
struct TwoFASetupRequest: Codable, Hashable {
    var current_password: String? = nil
    var totp_code: String? = nil
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
}

// The caller's replacement session.
struct TwoFADisableResponse: Codable, Hashable {
    var session: TokenPair? = nil
}

struct TwoFARecoveryAcknowledgeRequest: Codable, Hashable {
    var recovery_generation: String
    var saved: Bool
}

struct TwoFAVerifyRequest: Codable, Hashable {
    var challenge: String
    var code: String
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
}

struct TwoFAStatus: Codable, Hashable {
    @DefaultFalse var enabled: Bool = false
    var recovery_acknowledged: Bool? = nil
    var recovery_codes_remaining: Int? = nil
    var has_passkey: Bool? = nil
}

/// A signed-in device (session) on the Settings → Security devices list. `current` marks
/// the install the presented token belongs to; `last_ip` is the address seen at the last
/// token issuance (not per-request), shown so an unfamiliar entry is recognisable.
struct DeviceOut: Codable, Hashable, Identifiable {
    var id: String
    var label: String
    var platform: String? // "web" | "android" | "ios"; null for old clients
    var created_at: String
    var last_seen_at: String
    var last_ip: String?
    var ip_source: String?
    var os_name: String? = nil
    var browser_name: String? = nil
    var current: Bool?
}

/// A personal access token for the public /api/v1 developer API.
/// `token` is shown once at creation and is nil on list.
struct ApiScopeOut: Codable, Hashable {
    var key: String
    var description: String
}

struct ApiTokenCreate: Codable, Hashable {
    var name: String
    var current_password: String
    var family_id: String? = nil
    var scopes: [String] = ["read"]
    var read_only: Bool = true
    var expires_in: String? = "90d"
    var totp_code: String? = nil
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    // A passkey-only account sends its passkey with the password (both or neither).
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
    var write_only: Bool? = nil

    // Only expiry needs explicit null: omission means 90 days, null means Never.
    // Keep the other optional fields omitted, including PATCH DTOs elsewhere.
    private enum CodingKeys: String, CodingKey {
        case name, current_password, family_id, scopes, read_only, write_only, expires_in, totp_code, preauth_nonce, attempt_grant, passkey_handle, passkey_assertion
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(name, forKey: .name)
        try container.encode(current_password, forKey: .current_password)
        try container.encodeIfPresent(family_id, forKey: .family_id)
        try container.encode(scopes, forKey: .scopes)
        try container.encode(read_only, forKey: .read_only)
        try container.encodeIfPresent(write_only, forKey: .write_only)
        if let expires_in { try container.encode(expires_in, forKey: .expires_in) }
        else { try container.encodeNil(forKey: .expires_in) }
        try container.encodeIfPresent(totp_code, forKey: .totp_code)
        try container.encodeIfPresent(preauth_nonce, forKey: .preauth_nonce)
        try container.encodeIfPresent(attempt_grant, forKey: .attempt_grant)
        try container.encodeIfPresent(passkey_handle, forKey: .passkey_handle)
        try container.encodeIfPresent(passkey_assertion, forKey: .passkey_assertion)
    }
}

// --- AI assistants (patient MCP connector; Settings → Advanced → AI assistants) ---
// TWIN: Android data/ApiModels.kt; web Schemas["Mcp…"]. GET /me/mcp, POST /me/mcp/tokens,
// DELETE /me/mcp/grants/{id}.

struct McpGrantOut: Codable, Hashable, Identifiable {
    var id: String
    var family_id: String
    var family_name: String
    var name: String
    var client_name: String?
    var redirect_host: String?
    var scope: String // read | write
    var kind: String // oauth | connector
    var created_at: String
    var last_used_at: String?
    var expires_at: String?
}

struct McpOverviewOut: Codable, Hashable {
    var available: Bool
    var endpoint_url: String
    @DefaultEmptyList var grants: [McpGrantOut] = []
}

struct McpTokenCreate: Codable, Hashable {
    var family_id: String
    var name: String
    var scope: String = "read"
    var expires_in: String = "90d" // 30d | 90d | 365d
}

/// The raw `dmc_` token is shown once; it never reaches a log through this DTO's description.
struct McpTokenCreatedOut: Codable, CustomStringConvertible, CustomDebugStringConvertible {
    var grant: McpGrantOut
    var token: String
    var description: String { "McpTokenCreatedOut(grant: \(grant.id), token: [redacted])" }
    var debugDescription: String { description }
}

struct ApiTokenOut: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var family_id: String
    @DefaultEmptyList var scopes: [String] = []
    @DefaultFalse var read_only: Bool = false
    var last_four: String
    var token: String?
    var expires_at: String?
    var revoked_at: String?
    var last_used_at: String?
    var created_at: String
}

/// One day of an API key's request rollup (GET /me/api-tokens/{id}/usage).
struct ApiUsagePoint: Codable, Hashable {
    var day: String
    @DefaultZeroInt var requests: Int = 0
    @DefaultZeroInt var errors: Int = 0
}

struct ApiUsageOut: Codable, Hashable {
    var key_id: String
    @DefaultEmptyList var points: [ApiUsagePoint] = []
}

/// Short-lived, stream-only credential for opening the SSE stream (POST /events/ticket) —
/// keeps the access token out of the query string / proxy logs.
struct SseTicket: Codable, Hashable {
    var ticket: String
}

/// Result of a password login: a ready session, or a 2FA challenge to complete.
/// Not a wire DTO (Kotlin sealed class) — `Session` is the client-side aggregate
/// defined in DossierMDRepository.swift (the `data/DossierMDRepository.kt` twin).
enum LoginOutcome {
    case ok(session: Session)
    case totp(challenge: String)
    case passkey(challenge: String)
}

struct UnitDto: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    @DefaultFalse var is_personal: Bool = false
    // Nullable: Gson instantiates via Unsafe, so a payload missing "role" would leave a
    // non-null default NULL at runtime. Callers default to "member" (fail open, not viewer).
    var role: String?
    var pending_role: String? = nil
}

/// Partial update of a unit (only non-null fields are changed server-side).
struct UnitUpdate: Codable, Hashable {
    var name: String?
    var preferred_taxonomy: String?
    var default_private: Bool?
    var nutrition_units: String?
    var hide_past_reminders: Bool?
    var caregiver_digest_enabled: Bool?
    var digest_email_enabled: Bool? = nil
}

struct SharedFamilyChoice: Codable, Hashable {
    var family_id: String
    var stays: String // "everything" | "placeholder" | "placeholder_hereditary" | "nothing"
    var new_owner_user_id: String?
    @DefaultFalse var accept_no_owner: Bool = false
}

struct OwnerCandidate: Codable, Hashable {
    var user_id: String
    var display_name: String
    var pending_role: String? = nil
}

struct ClosePreviewFamily: Codable, Hashable {
    var family_id: String
    var name: String
    var members: Int
    var records: Int
    var documents: Int
}

struct ClosePreviewShared: Codable, Hashable {
    var family_id: String
    var name: String
    var is_last_owner: Bool
    @DefaultFalse var left_without_owner: Bool = false
    var candidates: [OwnerCandidate]
}

struct ClosePreviewOut: Codable, Hashable {
    var erase: [ClosePreviewFamily]
    var shared: [ClosePreviewShared]
}

/// Close the signed-in account, choosing what happens to data shared with relatives.
struct CloseAccountRequest: Codable, Hashable {
    @DefaultTrue var confirm: Bool = true
    @DefaultEmptyString var shared_data: String = "revoke" // "revoke" | "keep"
    // Required for every account closure (400 password_required if omitted).
    // Missing choices retain everything for older clients; credentials stay nullable for refusal.
    var password: String?
    var totp_code: String?
    var shared_families: [SharedFamilyChoice]? = nil
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    // A passkey-only account sends its passkey with the password (both or neither).
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
}

struct CloseAccountResponse: Codable, Hashable {
    @DefaultFalse var closed: Bool = false
    @DefaultEmptyString var shared_data: String = "revoke"
    @DefaultZeroInt var shares_revoked: Int = 0
    @DefaultZeroInt var families_erased: Int = 0
    var request_id: String?
}

struct ErasureAcceptedOut: Codable, Hashable {
    var request_id: String
}

struct LeaveFamilyRequest: Codable, Hashable {
    var stays: String // "everything" | "placeholder" | "placeholder_hereditary" | "nothing"
    @DefaultFalse var take_copy: Bool = false
    var new_owner_user_id: String?
    @DefaultFalse var accept_no_owner: Bool = false
    var password: String
    var totp_code: String?
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    // A passkey-only account sends its passkey with the password (both or neither).
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
}

struct LeaveFamilyOut: Codable, Hashable {
    var new_family_id: String? = nil
    var request_id: String?
    var copy_family_id: String?
    var recovery_code: String?
}

// Whole-family erasure (crypto-shred) — K20. Distinct from CloseAccountRequest: this
// deletes the FAMILY itself, immediately and irreversibly (not the login).
struct FamilyErasePreviewOut: Codable, Hashable {
    var members: Int
    var logins_affected: Int
    var records: Int
    var documents: Int
    var shares_revoked: Int
}

struct FamilyEraseRequest: Codable, Hashable {
    var password: String
    var totp_code: String?
    var confirm: String // must be the literal string "DELETE"
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    // A passkey-only account sends its passkey with the password (both or neither).
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
}

struct FamilyEraseOut: Codable, Hashable {
    @DefaultTrue var erased: Bool = true
    // Set when the erasing owner had no other family left afterwards: a fresh, empty
    // personal unit was created for them in the same transaction ("no family-less
    // accounts") — switch to it without a re-login. Its recovery phrase is NOT
    // surfaced here; Settings -> Security -> reissue covers it.
    var new_family_id: String?
    var request_id: String?
}

struct ErasureRequestOut: Codable, Hashable, Identifiable {
    var id: String
    var scope: String
    var status: String
    var accepted_at: String
    var completed_at: String?
}

enum UncheckedEmailStatusSource: CodableDefaultSource {
    static var defaultValue: String { "unchecked" }
}

struct Me: Codable, Hashable, Identifiable {
    var id: String
    var email: String
    var display_name: String
    @DefaultFalse var is_superuser: Bool = false
    // Whether this instance really sends email (twin of web `email_configured`); an older server omits it.
    @DefaultTrue var email_configured: Bool = true
    var country: String?
    var timezone: String? // preferred IANA timezone (account default for display)
    var date_style: String? // null/absent = Automatic; twin: Android data/ApiModels.kt
    var time_style: String? // independently selected clock style; null/absent = Automatic
    var temperature_unit: String? // "c" | "f"; null = °C
    var unit_system: String? // "metric" | "imperial"; null = metric (synced across devices)
    // Feature keys the user hid from their own nav (personal preference, synced). Client shows a
    // feature iff its operator flag is on AND its key isn't here; hiding never gates the backend.
    @DefaultEmptyList var hidden_features: [String] = []
    // Starred condition hubs (record ids) — the nav's quick-access list, synced like
    // hidden_features.
    @DefaultEmptyList var favorite_hubs: [String] = []
    // Onboarding progress per step key ("welcome"/"nutrition"/… → "done"|"skipped"; an absent key
    // means not started). Synced across devices via the `profile` realtime event; PATCH /me MERGES
    // it (marking one step never wipes another). The generated reference types this loosely
    // (Map<String, Any?>); we narrow to strings — the server only ever persists "done"/"skipped".
    @DefaultEmptyMap var onboarding: [String: String] = [:]
    // What the user wants from the app (welcome-wizard goal gate): a subset of condition / family /
    // documents / everyday in that fixed order. PATCH /me replaces the whole list.
    @DefaultEmptyList var goals: [String] = []
    // When the user accepted the one-time "not medical advice" notice; null = not yet → gate.
    var disclaimer_acknowledged_at: String?
    // Shared public-demo account (read-only server-side). The field
    // rides along for contract parity with web.
    @DefaultFalse var is_demo: Bool = false
    @DefaultEmptyList var units: [UnitDto] = []
    @CodableDefault<UncheckedEmailStatusSource> var email_status: String = "unchecked"
    var pending_email: String?
    // TOTP on, or any passkey. Nil (an older server, an old snapshot) is unknown: no prompt.
    var mfa_enrolled: Bool? = nil
    // Families this person owns whose recovery phrase nobody holds.
    @DefaultEmptyList var recovery_phrase_needed: [String] = []
    // When a held password reset takes effect; nil = none waiting.
    var reset_hold_release_at: String? = nil
    // What is waiting: "reset" | "recovery" (a 72-hour recovery) | "recovery_ready" (released,
    // not yet finished). Nil from an older server: a release time alone is a reset hold.
    // Rendered by `holdBanner` (UI/RecoveryEscrow.swift). TWIN: web `MeResponse.reset_hold_kind`.
    var reset_hold_kind: String? = nil
}

// One row of GET /me/security-activity; the caller's own account events, newest first.
struct SecurityActivityOut: Codable, Hashable, Identifiable {
    var id: String
    var at: String
    var action: String
    var ip: String? = nil
    var client: String? = nil
}

// Patient self-service profile edit (PATCH /me). Site administration lives in the
// SEPARATE operator console app — not in this patient app.
struct ProfileUpdate: Codable, Hashable {
    var display_name: String?
    var country: String?
    var timezone: String?
    var date_style: String?
    var time_style: String?
    var temperature_unit: String? // "c" | "f"
    var unit_system: String? // "metric" | "imperial"
    var hidden_features: [String]? // replace-whole-list; [] un-hides everything
    var favorite_hubs: [String]? // replace-whole-list; [] unstars everything
    var acknowledge_disclaimer: Bool? // true = record one-time disclaimer acceptance
    var onboarding: [String: String]? // MERGES server-side: {step: "done"|"skipped"}
    var goals: [String]? // replace-whole-list; [] clears; unknown ids dropped server-side
}

struct MemberDto: Codable, Hashable, Identifiable {
    var id: String
    var display_name: String
    var relationship_label: String?
    @DefaultFalse var is_self: Bool = false
    var user_id: String?
    var sex: String?
    var birth_year: Int?
    var birth_date: String? // YYYY-MM-DD
    @DefaultFalse var is_deceased: Bool = false
    var deceased_on: String? // YYYY-MM-DD
    @DefaultFalse var deceased_on_approximate: Bool = false
    var blood_type: String? // "O+", "AB−", …
    var sleep_target_min: Int? // 240-840 minutes; null = the 8-hour default
    @DefaultFalse var has_photo: Bool = false
    var photo_scan_status: String? // same vocabulary as DocumentOut.scan_status
    var linked_unit_name: String?
    // Who may READ this person's journal: "private" (default) or "family". Only the author
    // may change it.
    var journal_visibility: String = "private"
}

struct JournalVisibilityUpdate: Codable {
    var journal_visibility: String // "private" | "family"
}

struct JournalVisibilityOut: Codable {
    var member_id: String
    var journal_visibility: String
}

/// One own entry's words in their other form: exactly one of the two is sent (UI/JournalShare.swift).
struct JournalWordsItem: Codable {
    var id: String
    var expected_updated_at: String
    var text: String? = nil
    var encrypted_text: String? = nil
}

struct JournalWordsUpdate: Codable {
    var entries: [JournalWordsItem]
}

struct JournalWordsOut: Codable {
    var skipped_ids: [String]
}

struct TreeNode: Codable, Hashable, Identifiable {
    var id: String
    var display_name: String
    var relationship_label: String?
    @DefaultFalse var is_self: Bool = false
    var sex: String?
    var birth_year: Int?
    @DefaultFalse var is_deceased: Bool = false
    @DefaultFalse var has_photo: Bool = false
    var photo_scan_status: String? // same vocabulary as DocumentOut.scan_status
    var degree: Int?
    var generation: Int?
    // Kinship label relative to the root ("Father", "Daughter", "Father-in-law"),
    // derived server-side from the edges + sex. Null = no relation derivable.
    var relation: String?
}

struct TreeEdge: Codable, Hashable {
    var from_member_id: String
    var to_member_id: String
    var relation_type: String // parent | sibling | partner
}

struct TreeResponse: Codable, Hashable {
    var root_member_id: String
    @DefaultEmptyList var nodes: [TreeNode] = []
    @DefaultEmptyList var edges: [TreeEdge] = []
}

// --- connected (cross-unit) tree -----------------------------------------
// Merges linked people across accepted connections into one logical graph
// (`GET /families/{id}/tree/connected`). A node may have `degree == null` when it's
// not a blood relative of the root (e.g. a connected relative's spouse); `relation`
// then still carries a kinship label ("Sister-in-law") so the node can be shown
// with a name instead of being dropped under a generic bucket.

struct TreeRepresentation: Codable, Hashable {
    var family_id: String
    var member_id: String
    @DefaultFalse var is_self: Bool = false
    @DefaultFalse var has_photo: Bool = false
}

struct ConnectedTreeNode: Codable, Hashable, Identifiable {
    var logical_id: String
    var display_name: String
    var sex: String?
    var birth_year: Int?
    @DefaultFalse var is_deceased: Bool = false
    var degree: Int?
    // Generation relative to the root (0 = your level; -1 parents; +1 children); drives
    // the connected-tree graph rows. Null = not connected.
    var generation: Int?
    // Kinship relative to the root, derived from the merged edges + sex (e.g.
    // "Sister-in-law" for a connected relative's spouse). Null = not derivable.
    var relation: String?
    @DefaultEmptyList var representations: [TreeRepresentation] = []

    var id: String { logical_id }
}

struct ConnectedTreeEdge: Codable, Hashable {
    var from_logical_id: String
    var to_logical_id: String
    var relation_type: String // parent | sibling | partner
}

struct ConnectedUnitRef: Codable, Hashable {
    var family_id: String
    var name: String
}

struct ConnectedTreeResponse: Codable, Hashable {
    var root_logical_id: String
    @DefaultEmptyList var units: [ConnectedUnitRef] = []
    @DefaultEmptyList var nodes: [ConnectedTreeNode] = []
    @DefaultEmptyList var edges: [ConnectedTreeEdge] = []
}

struct FamilyMemberCreate: Codable, Hashable {
    var display_name: String
    var relationship_label: String?
    var sex: String?
    var birth_year: Int?
    var birth_date: String? // YYYY-MM-DD
    @DefaultFalse var is_deceased: Bool = false
    var deceased_on: String? // YYYY-MM-DD
    @DefaultFalse var deceased_on_approximate: Bool = false
    var blood_type: String?
    // Write-only: on the transition to deceased the server records this as a hereditary
    // condition (not a member column). Only sent when a cause is entered.
    var cause_of_death: String?
    @DefaultTrue var cause_of_death_hereditary: Bool = true
    // Relates the new person to someone already in the unit in the SAME transaction as the create
    // (POST /members): a failure leaves no unlinked person. Omitted when nil. Twin: web
    // `newMemberRelationship` (lib/relationships.ts).
    var relationship: NewMemberRelationship?
}

/// `relationship` of a POST /members body. `new_is_parent` matters for 'parent' edges only
/// (true = the NEW person is `other_member_id`'s parent; false = their child).
struct NewMemberRelationship: Codable, Hashable {
    var other_member_id: String
    var relation_type: String // parent | sibling | partner
    var new_is_parent: Bool = true
    var link_shared_parents: Bool = true
    var half: Bool = false
    var biological: Bool = true
}

struct RelationshipCreate: Codable, Hashable {
    var from_member_id: String
    var to_member_id: String
    var relation_type: String // parent | sibling | partner
    var note: String?
    @DefaultTrue var link_shared_parents: Bool = true
    @DefaultFalse var half: Bool = false
    @DefaultTrue var biological: Bool = true
}

struct RelationshipOut: Codable, Hashable, Identifiable {
    var id: String
    var from_member_id: String
    var to_member_id: String
    var relation_type: String
    var note: String?
    @DefaultFalse var half: Bool = false
    @DefaultTrue var biological: Bool = true
}

// --- family users / memberships + invitations ----------------------------

struct MembershipOut: Codable, Hashable, Identifiable {
    var user_id: String
    var email: String
    var display_name: String
    var role: String
    var pending_role: String? = nil
    var email_status: String? = nil
    @DefaultFalse var is_self: Bool = false
    var member_id: String?

    var id: String { user_id }
}

struct MembershipUpdate: Codable, Hashable {
    var role: String
}

// TWIN: Android data/ApiModels.kt InvitationOut; invitation acceptance opens the web flow.
struct InvitationOut: Codable, Hashable, Identifiable {
    var id: String
    var family_id: String
    var email: String
    var role: String
    var status: String
    var kind: String? = nil
    var member_id: String?
    var created_at: String
    var expires_at: String
    // The RAW token, present only on create/resend (stored hashed at rest → null on list).
    var token: String?
    var email_delivery: String? = nil
}

struct InvitationCreate: Codable, Hashable {
    var email: String
    @DefaultEmptyString var role: String = "member"
    var member_id: String?
    var name: String?
}

struct ChangePasswordRequest: Codable, Hashable {
    var current_password: String
    var new_password: String
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    var totp_code: String? = nil
    var change_id: String? = nil
}

struct ChangeEmailRequest: Codable, Hashable {
    var new_email: String
    var current_password: String
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    var totp_code: String? = nil
    // A passkey-only account sends its passkey with the password (both or neither).
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
    // A password-never-sent account: the proof of the current password (with
    // `current_password` empty) and its login record rebuilt under the new address.
    var opaque_ceremony_id: String? = nil
    var opaque_ke3: String? = nil
    var opaque_rebind: OpaqueRebindRequest? = nil
}

// A password-never-sent account proves its current password without sending it
// (`Security/OpaqueAccount.swift`). TWIN: Android data/ApiModels.kt, web api.gen.ts.
struct OpaqueProofStartIn: Codable, Hashable {
    var ke1: String
    var blinded_element: String? = nil
}

struct OpaqueProofStartOut: Codable, Hashable {
    var ceremony_id: String
    var ke2: String
    var cred_version: Int? = nil
    var evaluated_element: String? = nil
    var server_public_key: String? = nil
}

struct OpaqueRebindRequest: Codable, Hashable {
    var cred_version: Int
    var opaque_record: String
    var wrapped_user_keys: String
    var wrapped_vk_journal: String? = nil
}

struct OpaqueChangePasswordStartIn: Codable, Hashable {
    var ke1: String
    var blinded_element: String
}

struct OpaqueChangePasswordStartOut: Codable, Hashable {
    var ceremony_id: String
    var ke2: String
    var cred_version: Int
    var evaluated_element: String
    var server_public_key: String
}

struct OpaqueChangePasswordFinishIn: Codable, Hashable {
    var ceremony_id: String
    var ke3: String
    var cred_version: Int
    var opaque_record: String
    var wrapped_user_keys: String
    var wrapped_vk_journal: String? = nil
    var totp_code: String? = nil
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
    var change_id: String? = nil
}

struct VerificationSentOut: Codable, Hashable {
    var status: String?
}

/// `POST /auth/register/resend`: email a fresh code for a sign-up waiting on one.
struct ResendSignupRequest: Codable, Hashable {
    var email: String
}

struct ChangeEmailStartOut: Codable, Hashable {
    var pending_email: String
    var status: String?
}

struct ConfirmEmailRequest: Codable, Hashable {
    var code: String
}

struct RequestResetRequest: Codable, Hashable {
    var email: String
    var prior_mail_token: String? = nil
    var prior_signin_code: String? = nil
}

// Reissue a unit's recovery phrase (re-auth with the caller's current password); the fresh
// 24-word phrase is returned ONCE and the previous one is invalidated.
struct RecoveryReissueRequest: Codable, Hashable {
    var password: String
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    var totp_code: String? = nil
    // A passkey-only account sends its passkey with the password (both or neither).
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
}

struct RecoveryReissueOut: Codable, Hashable {
    var recovery_phrase: String
}

struct RecoveryVerifyRequest: Codable, Hashable {
    var phrase: String
}

struct RecoveryVerifyResponse: Codable, Hashable {
    @DefaultFalse var valid: Bool = false
    @DefaultFalse var well_formed: Bool = false
}

struct RecoveryWrapOut: Codable, Hashable {
    var recovery_wrapped: String?
    var pub_vault: String?
}

// Move a login member out to their own personal family (seeded with their slice; their person
// stays here as managed). create_connection auto-links the two families (default true).
struct MoveOutRequest: Codable, Hashable {
    var create_connection: Bool?
    var retention: String? = nil // "full_copy" | "placeholder" | "placeholder_hereditary"
    // The same re-auth fields as leave (the new family's phrase is shown here).
    var password: String? = nil
    var totp_code: String? = nil
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    // A passkey-only account sends its passkey with the password (both or neither).
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
}

// Deleting a person re-authenticates like leave (a JSON body on the DELETE).
// TWIN: Android data/ApiModels.kt MemberDeleteRequest.
struct MemberDeleteRequest: Codable, Hashable {
    var password: String
    var totp_code: String? = nil
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    // A passkey-only account sends its passkey with the password (both or neither).
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
}

// Result of a move-out. recovery_phrase is the NEW family's one-time phrase — shown ONCE.
struct MoveOutResult: Codable, Hashable {
    var new_family_id: String
    var recovery_phrase: String
    var connection_id: String?
    var imported_counts: [String: JSONValue]?
}

struct AuditEntryOut: Codable, Hashable, Identifiable {
    var id: String
    var created_at: String
    var actor_type: String
    var actor_label: String
    var action: String
    var resource: String?
    var reason: String?
}

// Twin: android/app/src/main/java/com/dossiermd/data/ApiModels.kt (server-owned labels/order).
struct PlanFeatureOut: Codable, Hashable {
    @DefaultEmptyString var key: String = ""
    @DefaultEmptyString var label: String = ""
}

struct UsagePlanSummaryOut: Codable, Hashable {
    // Keep unknown/missing modes distinct: consumers must require a recognized mode.
    var mode: String?
    @DefaultEmptyString var display_name: String = ""
    @DefaultEmptyList var included_features: [PlanFeatureOut] = []
    @DefaultEmptyList var excluded_features: [PlanFeatureOut] = []
    @DefaultFalse var upgrade_available: Bool = false
    @DefaultFalse var manage_available: Bool = false
}

struct UsageOut: Codable, Hashable {
    @DefaultZeroInt var members_used: Int = 0
    var member_seats: Int?
    @DefaultZeroInt var users_used: Int = 0
    var user_seats: Int?
    @DefaultZeroInt var storage_used_bytes: Int = 0
    var storage_quota_bytes: Int?
    @DefaultEmptyString var preferred_taxonomy: String = "none"
    @DefaultEmptyString var nutrition_units: String = "metric"
    // When true, new records/medications default their "Keep private" toggle on.
    @DefaultFalse var default_private: Bool = false
    @DefaultTrue var hide_past_reminders: Bool = true
    @DefaultFalse var caregiver_digest_enabled: Bool = false
    @DefaultFalse var digest_email_enabled: Bool = false
    // Off by default at launch — clients hide the "Import an archive" UI when false.
    @DefaultFalse var archive_import_enabled: Bool = false
    var plan_summary: UsagePlanSummaryOut?
    // Read-only plan status (App Store posture: no purchase flow, no external purchase link).
    var billing_enabled: Bool?
    var plan: String? // "free" | "personal" | "family" ("premium" = legacy family tier)
    var plan_status: String? // none|trialing|active|past_due|canceled|unpaid|…
    var trial_ends_at: String?
    var current_period_end: String?
    var cancel_at_period_end: Bool?
}

// --- billing growth surfaces (App Store posture: NO purchase flows, NO subscription
// prices, NO checkout links on iOS — referral sharing + the promo checklist only) ---

struct BillingPriceOut: Codable, Hashable {
    @DefaultZeroInt var amount_cents: Int = 0
    @DefaultEmptyString var currency: String = "usd"
    @DefaultEmptyString var interval: String = "month"
}

struct BillingStatusOut: Codable, Hashable {
    @DefaultEmptyString var plan: String = "free"
    @DefaultEmptyString var status: String = "none"
    var trial_ends_at: String?
    var current_period_end: String?
    var cancel_at_period_end: Bool?
    var trial_available: Bool?
    var trial_days: Int?
    var monthly: BillingPriceOut? // never shown on iOS (App Store posture)
    var annual: BillingPriceOut? // never shown on iOS (App Store posture)
    var referral_enabled: Bool?
    var gift_cards_enabled: Bool? // no gift-card UI on mobile (parity exception)
    var promo_enabled: Bool?
    var gift_card_month_options: [Int]?
    var gift_card_price_cents_per_month: Int?
    var gift_card_currency: String?
    var banked_months: Int?
}

struct ReferralEntryOut: Codable, Hashable {
    @DefaultEmptyString var status: String = "pending" // pending | rewarded | rejected
    @DefaultEmptyString var created_at: String = ""
    var rewarded_at: String?
    var months: Int?
}

struct ReferralInfoOut: Codable, Hashable {
    var code: String?
    var link: String?
    @DefaultZeroInt var months_referrer: Int = 0
    @DefaultZeroInt var months_referee: Int = 0
    @DefaultZeroInt var banked_months: Int = 0
    @DefaultZeroInt var earned_months: Int = 0
    @DefaultEmptyList var referrals: [ReferralEntryOut] = []
}

struct ReferralCodeOut: Codable, Hashable {
    @DefaultEmptyString var code: String = ""
    @DefaultEmptyString var link: String = ""
}

struct PromoChecklistItem: Codable, Hashable {
    @DefaultEmptyString var key: String = "" // web | android | integration
    @DefaultFalse var met: Bool = false
    var met_at: String?
}

struct PromoStatusOut: Codable, Hashable {
    @DefaultFalse var enrolled: Bool = false
    var status: String? // active | qualified | granted | expired
    var deadline: String?
    var checklist: [PromoChecklistItem]?
    var invoices_paid: Int?
    var invoices_required: Int?
    var amount_cents: Int?
    var grant_mode: String? // credit | refund
}

// TWIN: Android data/ApiModels.kt. Error DTOs are additive; ApiError continues to
// accept legacy string detail bodies (AuthContractTests / AuthContractTest).
struct RetryDetail: Codable, Hashable {
    var code: String
    var message: String
    var retry_after_seconds: Int
    var next_action: String?
    var email_link_available: Bool?
}
struct RateLimitError: Codable, Hashable { var detail: RetryDetail }
struct SecurityStoreDetail: Codable, Hashable { var code: String; var message: String }
struct SecurityStoreError: Codable, Hashable { var detail: SecurityStoreDetail }
struct PayloadDetail: Codable, Hashable { var code: String; var message: String }
struct PayloadError: Codable, Hashable { var detail: PayloadDetail }
// Step-up DTOs: web generated StepUp* ↔ Android data/ApiModels.kt. Memory only.
struct StepUpRequest:Encodable {
    var family_id:String
    var current_password:String?=nil
    var totp_code:String?=nil
    var passkey_handle:String?=nil
    var credential:[String:JSONValue]?=nil
    var purpose="bulk_egress"
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
}
struct StepUpOut:Decodable {let step_up_token:String;let expires_at:String}
struct StepUpPasskeyBeginRequest:Encodable {let family_id:String;var purpose="bulk_egress"}
struct StepUpPasskeyBeginOut:Decodable {let handle:String;let options:[String:JSONValue]}
/// Cancel a held reset: exactly one of the password or an older passkey's assertion
/// (ceremony purpose "reauth"), plus the owner admission (`preauth_nonce` + `attempt_grant`) when a
/// sign-in code was accepted. TWIN: Android data/ApiModels.kt ResetHoldCancelRequest.
struct ResetHoldCancelRequest:Encodable {
    var current_password:String?=nil
    var passkey_handle:String?=nil
    var passkey_assertion:[String:JSONValue]?=nil
    var preauth_nonce:String?=nil
    var attempt_grant:String?=nil
}

// Requests carrying a password or a passkey assertion print redacted, never their credentials.
// TWIN: Android data/ApiModels.kt `toString() = "…([redacted])"`.
extension ResetHoldCancelRequest: CustomStringConvertible { var description: String { "ResetHoldCancelRequest([redacted])" } }
extension ApiTokenCreate: CustomStringConvertible { var description: String { "ApiTokenCreate([redacted])" } }
extension CloseAccountRequest: CustomStringConvertible { var description: String { "CloseAccountRequest([redacted])" } }
extension LeaveFamilyRequest: CustomStringConvertible { var description: String { "LeaveFamilyRequest([redacted])" } }
extension FamilyEraseRequest: CustomStringConvertible { var description: String { "FamilyEraseRequest([redacted])" } }
extension RecoveryReissueRequest: CustomStringConvertible { var description: String { "RecoveryReissueRequest([redacted])" } }
extension MoveOutRequest: CustomStringConvertible { var description: String { "MoveOutRequest([redacted])" } }
extension MemberDeleteRequest: CustomStringConvertible { var description: String { "MemberDeleteRequest([redacted])" } }
extension ClaimGrantCreate: CustomStringConvertible { var description: String { "ClaimGrantCreate([redacted])" } }
extension PasskeyRegisterBeginRequest: CustomStringConvertible { var description: String { "PasskeyRegisterBeginRequest([redacted])" } }


// TWIN: Android data/ApiModels.kt; grant secrets are never queued or vaulted.
struct ClaimGrantCreate: Codable, Hashable {
    var claimant_user_id: String
    var current_password: String
    var totp_code: String? = nil
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    // A passkey-only account sends its passkey with the password (both or neither).
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
}
struct ClaimGrantOut: Codable, Hashable {
    var id: String
    var token: String
    var expires_at: String
}
struct ClaimSelfRequest: Codable, Hashable { var grant_token: String }

// TWIN: Android data/ApiModels.kt; owner grants are process-memory admission only.
struct SigninLinkRequest: Codable, Hashable { var email: String }
struct SigninLinkExchangeRequest: Codable, Hashable {
    var preauth_nonce: String
    var stage: String
    var email: String? = nil
    var code: String? = nil
}
struct AttemptGrantOut: Codable, Hashable {
    var attempt_grant: String
    var expires_in: Int
}
// Passkey management. TWIN: Android data/ApiModels.kt.
struct PasskeyOut: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var created_at: String
    var last_used_at: String? = nil
}
struct PasskeyRegisterCompleteRequest: Codable, Hashable, CustomStringConvertible {
    var credential: [String: JSONValue]
    var name: String
    var description: String { "PasskeyRegisterCompleteRequest([redacted])" }
}
struct PasskeyRegisterBeginRequest: Codable, Hashable {
    var current_password: String
    var totp_code: String? = nil
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
    // A passkey-only account sends its passkey with the password (both or neither).
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
}

// MARK: - TNO v3 OPAQUE Password-Never-Sent Auth, Vault Unlock & 72h Recovery Escrow
// TWIN: android/app/src/main/java/com/dossiermd/data/ApiModels.kt & web/src/lib/api.gen.ts

struct VaultEpochOut: Codable, Hashable {
    var epoch: [String: JSONValue]
    var pub_recovery: String? = nil
    var recovery_escrow_enabled: Bool? = nil
    var tno_mode: String? = nil
}

/// `GET /client-policy` (ADR-0062): the operator's minimum supported version per client kind;
/// null = no floor. Decoded leniently, like the floor itself: a floor that is not a string, or a
/// missing object, reads as "no floor" instead of failing the whole read.
/// TWIN: Android data/ApiModels.kt `ClientPolicyOut` & web/src/lib/api.gen.ts.
struct ClientMinimumVersions: Decodable, Hashable, Sendable {
    var web: String? = nil
    var android: String? = nil
    var ios: String? = nil

    private enum CodingKeys: String, CodingKey { case web, android, ios }

    init(web: String? = nil, android: String? = nil, ios: String? = nil) {
        self.web = web
        self.android = android
        self.ios = ios
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        web = try? container.decode(String.self, forKey: .web)
        android = try? container.decode(String.self, forKey: .android)
        ios = try? container.decode(String.self, forKey: .ios)
    }
}

struct ClientPolicyOut: Decodable, Hashable, Sendable {
    var minimum_versions: ClientMinimumVersions? = nil

    private enum CodingKeys: String, CodingKey { case minimum_versions }

    init(minimum_versions: ClientMinimumVersions? = nil) { self.minimum_versions = minimum_versions }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        minimum_versions = try? container.decode(ClientMinimumVersions.self, forKey: .minimum_versions)
    }

    /// The floors as `clientBelowFloor` takes them.
    var floors: [String: Any?] {
        ["web": minimum_versions?.web, "android": minimum_versions?.android, "ios": minimum_versions?.ios]
    }
}

struct AccountAcceptanceRequest: Codable, Hashable {
    var age_confirmed: Bool
    var health_consent_version: String
    var health_data_consent: Bool
    var privacy_version: String
    var terms_accepted: Bool
    var terms_version: String
    var timezone: String? = nil
}

struct OpaqueRegisterStartIn: Codable, Hashable {
    var email: String
    var blinded_element: String
    var display_name: String
    var family_name: String
    var country: String
    var acceptance: AccountAcceptanceRequest
}

struct OpaqueRegisterStartOut: Codable, Hashable {
    var ceremony_id: String
    var user_id: String
    var family_id: String
    var evaluated_element: String
    var server_public_key: String
    var recovery_escrow_enabled: Bool? = nil
    var pub_recovery: String? = nil
    /// True when the finish needs the code DossierMD emailed to the address (`email_code`).
    var verification_required: Bool? = nil
}

struct OpaqueRegisterFinishIn: Codable, Hashable {
    var ceremony_id: String
    var opaque_record: String
    var has_secret_key: Bool? = nil
    var pub_user_kem: String
    var pub_user_sign: String
    var wrapped_user_keys: String
    var wrapped_vk_journal: String? = nil
    var pub_vault: String
    var pub_vault_owner_sig: String? = nil
    var pub_vault_private: String
    var pub_vault_private_owner_sig: String? = nil
    var wrapped_vk: String
    var wrapped_vk_sig: String? = nil
    var kc_std: String
    var kc_priv: String
    var recovery_wrapped: String
    var strict_tno: Bool? = nil
    var recovery_hsm_wrapped: String? = nil
    /// The six-digit code DossierMD emailed when the start said `verification_required`.
    var email_code: String? = nil
}

/// `attempt_grant` + `preauth_nonce`: a mailed code's admission for this one attempt. It replaces
/// the account's wait, never the password or the second factor.
struct OpaqueLoginStartIn: Codable, Hashable {
    var email: String
    var ke1: String
    var preauth_nonce: String? = nil
    var attempt_grant: String? = nil
}

struct OpaqueLoginStartOut: Codable, Hashable {
    var ceremony_id: String
    var ke2: String
}

struct OpaqueLoginFinishIn: Codable, Hashable {
    var ceremony_id: String
    var ke3: String
}

struct FamilyMemberKeyOut: Codable, Hashable {
    var family_id: String
    var key_epoch: Int
    var strict_tno: Bool
    var recovery_escrow_active: Bool
    var recovery_escrow_stale: Bool? = nil
    var pub_vault: String? = nil
    var pub_vault_owner_sig: String? = nil
    var pub_vault_private: String? = nil
    var pub_vault_private_owner_sig: String? = nil
    var wrapped_vk: String
    var signer_user_id: String? = nil
    var signer_pub_user_sign: String? = nil
    var signature: String? = nil
}

struct DemoVaultBundleOut: Codable, Hashable {
    var family_id: String
    var key_epoch: Int
    var dk_standard: String
    var dk_private: String? = nil
    var priv_vault_seed: String? = nil
    var priv_vault_private_seed: String? = nil
}

struct VaultKeysOut: Codable, Hashable {
    var user_id: String
    var has_secret_key: Bool
    var pub_user_kem: String? = nil
    var pub_user_sign: String? = nil
    var wrapped_user_keys: String? = nil
    var wrapped_vk_journal: String? = nil
    var family_keys: [FamilyMemberKeyOut]? = nil
    var demo_bundles: [DemoVaultBundleOut]? = nil
    var vault_epoch: [String: JSONValue]
}

/// `GET /units/{family_id}/member-keys/public`: who holds the family's keys, and their public keys.
struct MemberPublicKeyOut: Codable, Hashable {
    var user_id: String
    var has_family_key: Bool? = nil
    var pub_user_kem: String? = nil
    var pub_user_sign: String? = nil
    var reset_on: String? = nil
}

/// One member's sealed copy of the new keys; `sealed_to` is the SHA-256 of their public key.
struct KeyChangeMemberCopy: Codable, Hashable {
    var user_id: String
    var sealed_to: String
    var wrapped_vk: String
    var signature: String
}

struct FamilyKeyChangeIn: Codable, Hashable, CustomStringConvertible {
    var attempt_id: String
    var new_keys: String
    var new_pub_vault_sig: String
    var new_pub_vault_private_sig: String
    var member_copies: [KeyChangeMemberCopy]
    var recovery_wrapped: String
    var recovery_hsm_wrapped: String? = nil
    /// Always empty: the OPAQUE proof stands for it.
    var password: String = ""
    var opaque_ceremony_id: String? = nil
    var opaque_ke3: String? = nil
    var totp_code: String? = nil
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
    var description: String { "FamilyKeyChangeIn([redacted])" }
}

struct FamilyKeyChangeAttempt: Codable, Hashable {
    var attempt_id: String
    var status: String
    var status_at: String
    var error: String? = nil
}

struct FamilyKeyChangeOut: Codable, Hashable {
    var recommended: Bool
    var attempt: FamilyKeyChangeAttempt? = nil
}

struct StrictTnoIn: Codable, Hashable {
    var family_id: String
    var strict_tno: Bool? = nil
    var rebind_blinded_element: String? = nil
    var rebind_ke1: String? = nil
    var rebind_ceremony_id: String? = nil
    var rebind_ke3: String? = nil
    var recovery_hsm_wrapped: String? = nil
    var opaque_record: String? = nil
    var cred_version: Int? = nil
    var wrapped_user_keys: String? = nil
    var wrapped_vk_journal: String? = nil
    var has_secret_key: Bool? = nil
    // The enrolled second factor, on the step that carries the OPAQUE proof.
    var totp_code: String? = nil
    var passkey_handle: String? = nil
    var passkey_assertion: [String: JSONValue]? = nil
    // Only with a rebuilt sign-in record, which replaces the session.
    var change_id: String? = nil
}

struct StrictTnoOut: Codable, Hashable {
    var family_id: String
    var strict_tno: Bool
    var recovery_escrow_active: Bool
    var recovery_escrow_stale: Bool? = nil
    var has_secret_key: Bool
    var rebind_cred_version: Int? = nil
    var rebind_evaluated_element: String? = nil
    var rebind_server_public_key: String? = nil
    var rebind_ceremony_id: String? = nil
    var rebind_ke2: String? = nil
    var tokens: TokenPair? = nil
}

struct RecoveryEscrowStartIn: Codable, Hashable {
    var email: String
    var pub_client_rec: String
    var reset_token: String? = nil
}

struct RecoveryEscrowStartOut: Codable, Hashable {
    var hold_id: String
    var release_at: Int
    /// The login the hold is for; the released grant is bound to it.
    var user_id: String
}

struct RecoveryEscrowReleaseIn: Codable, Hashable {
    var email: String
    var hold_id: String
}

struct ReleasedFamilyBundleOut: Codable, Hashable {
    var family_id: String
    var sealed_bundle: String
}

struct RecoveryEscrowReleaseOut: Codable, Hashable {
    var hold_id: String
    var families: [ReleasedFamilyBundleOut]
    /// The reset grant, sealed to the `pub_client_rec` this device sent at the start.
    var sealed_recovery_grant: String?
}

/// One family in an OPAQUE password reset (`POST /auth/opaque/reset/start`).
/// TWIN: web `Schemas["ResetFamilyOut"]` ↔ Android data/ApiModels.kt.
struct ResetFamilyOut: Codable, Hashable {
    var family_id: String
    var key_epoch: Int
    var role: String
    var sole_key_holder: Bool
    var possession_challenge: String? = nil
    var pub_vault: String? = nil
    var recovery_wrapped: String? = nil
    var recovery_salt: String? = nil
    /// This family's key can come back through the 72-hour recovery (`recoveryEscrowOffered`).
    @DefaultFalse var recovery_escrow: Bool = false
}

/// The reset's authority: exactly one of the mailed link's token or a released recovery's grant.
struct OpaqueResetStartIn: Codable, Hashable {
    var email: String
    var blinded_element: String
    var reset_token: String? = nil
    var recovery_grant: String? = nil
}

struct OpaqueResetStartOut: Codable, Hashable {
    var ceremony_id: String
    var user_id: String
    var cred_version: Int
    var evaluated_element: String
    var server_public_key: String
    var families: [ResetFamilyOut]
}

struct ResetFamilyKeyIn: Codable, Hashable {
    var family_id: String
    var key_epoch: Int
    var wrapped_vk: String
    var signature: String
    var possession_proof: String
}

struct OpaqueResetFinishIn: Codable, Hashable {
    var ceremony_id: String
    var email: String
    var cred_version: Int
    var opaque_record: String
    var has_secret_key: Bool
    var pub_user_kem: String
    var pub_user_sign: String
    var wrapped_user_keys: String
    var wrapped_vk_journal: String? = nil
    var family_keys: [ResetFamilyKeyIn]
    var reset_token: String? = nil
    var recovery_grant: String? = nil
}

struct OpaqueResetOut: Codable, Hashable {
    var held: Bool
    var release_at: String? = nil
}

// The reset bodies carry a reset token or a recovery grant: never printed.
extension OpaqueResetStartIn: CustomStringConvertible { var description: String { "OpaqueResetStartIn([redacted])" } }
extension OpaqueResetFinishIn: CustomStringConvertible { var description: String { "OpaqueResetFinishIn([redacted])" } }
extension RecoveryEscrowStartIn: CustomStringConvertible { var description: String { "RecoveryEscrowStartIn([redacted])" } }

/// The account-creation policy shown before any new login is created (`GET /auth/account-policy`).
/// The sign-up form shows these statements and sends back exactly these versions.
/// TWIN: web `Schemas["AccountPolicyOut"]` (components/AccountAcceptanceFields.tsx) ↔ Android data/ApiModels.kt.
struct AccountPolicyOut: Codable, Hashable {
    var minimum_age: Int
    var terms_version: String
    var privacy_version: String
    var health_consent_version: String
    var age_statement: String
    var terms_statement: String
    var health_consent_statement: String
    // Nil when the server names no document: a sign-up form then shows no link.
    var terms_url: String?
    var privacy_url: String?
    // Nil while anyone may sign up; else the server takes invitations only, and the sign-up
    // form shows this instead of asking for anything.
    var signup_closed_message: String?
}

// MARK: - Accounts opened by OPAQUE never send the account password

/// A request body that can carry the ACCOUNT password (never a document, share-link or LibreView
/// one). From a password-never-sent session `ApiService.encodeBody` turns that password into its
/// proof on the device (`OpaqueAccount.reauthProof`), so no form sends it.
protocol AccountPasswordBody {
    var accountPassword: String? { get }
    /// The schema refuses an empty password beside a proof: the field is left out instead.
    var omitsPasswordBesideProof: Bool { get }
}

extension AccountPasswordBody {
    var omitsPasswordBesideProof: Bool { false }
}

extension LoginRequest: AccountPasswordBody { var accountPassword: String? { password } }
extension TwoFACodeRequest: AccountPasswordBody { var accountPassword: String? { current_password } }
extension TwoFAEnableRequest: AccountPasswordBody { var accountPassword: String? { current_password } }
extension TwoFASetupRequest: AccountPasswordBody { var accountPassword: String? { current_password } }
extension ApiTokenCreate: AccountPasswordBody { var accountPassword: String? { current_password } }
extension CloseAccountRequest: AccountPasswordBody { var accountPassword: String? { password } }
extension LeaveFamilyRequest: AccountPasswordBody { var accountPassword: String? { password } }
extension FamilyEraseRequest: AccountPasswordBody { var accountPassword: String? { password } }
extension ChangePasswordRequest: AccountPasswordBody { var accountPassword: String? { current_password } }
extension ChangeEmailRequest: AccountPasswordBody { var accountPassword: String? { current_password } }
extension RecoveryReissueRequest: AccountPasswordBody { var accountPassword: String? { password } }
extension MoveOutRequest: AccountPasswordBody { var accountPassword: String? { password } }
extension MemberDeleteRequest: AccountPasswordBody { var accountPassword: String? { password } }
extension StepUpRequest: AccountPasswordBody {
    var accountPassword: String? { current_password }
    var omitsPasswordBesideProof: Bool { true }
}
extension ResetHoldCancelRequest: AccountPasswordBody {
    var accountPassword: String? { current_password }
    var omitsPasswordBesideProof: Bool { true }
}
extension ClaimGrantCreate: AccountPasswordBody { var accountPassword: String? { current_password } }
extension PasskeyRegisterBeginRequest: AccountPasswordBody { var accountPassword: String? { current_password } }
