import Foundation

// Wire models for the DossierMD API — port of android `data/ApiModels.kt` (part 8:
// connections / member links / break-glass emergency access / sharing policy /
// document share links / sharing overview / global search / physician report links /
// report templates + email schedules / async export jobs).
// Property names are the JSON keys verbatim (snake_case, no CodingKeys).

struct ConnectionOut: Codable, Hashable, Identifiable {
    var id: String
    var status: String // pending | accepted | rejected | revoked
    var direction: String // outgoing (we requested) | incoming (we were asked)
    var other_family_id: String
    var other_family_name: String
    var relationship_label: String?
    var created_at: String?
}

/// A connection just ended. `relationships_not_kept`: family links that keeping their people left out.
struct ConnectionRevokeOut: Codable, Hashable {
    var id: String
    var status: String
    var relationships_not_kept: Int?
}

struct ConnectionCreate: Codable, Hashable {
    var connection_code: String
    var relationship_label: String?
}

struct ConnectionCodeStatus: Codable, Hashable {
    var exists: Bool
    var expires_at: String?
    var revoked_at: String?
}

struct ConnectionCodeIssued: Codable, Hashable, Sendable {
    var code: String
    var expires_at: String
}

struct MemberLinkOut: Codable, Hashable, Identifiable {
    var id: String
    var connection_id: String
    var status: String // pending | confirmed | removed
    var a_family_id: String
    var a_member_id: String
    var a_member_name: String
    var b_family_id: String
    var b_member_id: String?
    var b_member_name: String?
    var suggested_member_id: String?
    var suggested_member_name: String?
}

struct LinkCandidateOut: Codable, Hashable, Identifiable {
    var id: String
    var display_name: String
    var sex: String?
    var birth_year: Int?
    @DefaultFalse var is_deceased: Bool = false
    @DefaultFalse var is_self: Bool = false
}

struct MemberLinkPropose: Codable, Hashable {
    var member_id: String
    var suggested_member_id: String?
}

struct MemberLinkConfirm: Codable, Hashable {
    var member_id: String
}

// --- break-glass emergency access (per accepted connection) ---
// Owner grants a connected family the standing right to request an emergency copy of a
// person's chosen report sections, after a veto window, optionally including private items.
struct BreakGlassGrantOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var member_name: String?
    var connection_id: String
    var other_family_name: String?
    @DefaultEmptyList var sections: [String] = []
    var delay_hours: Int
    var include_private: Bool
    var link_expires_days: Int
    var active: Bool
    var created_at: String?
    // Device-sealed emergency copies (ADR-0061): the open key epoch, whether the device must
    // make new keys, and when the current sealed snapshot was made (nil = none yet).
    @DefaultZeroInt var key_epoch: Int = 0
    @DefaultFalse var rekey_required: Bool = false
    var snapshot_as_of: String?
    /// The settings a person approved, sealed on their device; nil until one is saved.
    var sealed_approval: String? = nil
    /// Read-only: true only for the grant's creator, the one login that may set its keys.
    /// Absent (an older server) reads as false.
    @DefaultFalse var can_set_keys: Bool = false
    /// What the live released link(s) carry (owner view only); nil = none out.
    var live_release: BreakGlassLiveReleaseOut?
}

/// A live released emergency link's scope. Empty `sections` = a scope no longer known.
struct BreakGlassLiveReleaseOut: Codable, Hashable {
    @DefaultEmptyList var sections: [String] = []
    @DefaultFalse var include_private: Bool = false
}

struct BreakGlassGrantCreate: Codable, Hashable {
    var member_id: String
    var connection_id: String
    @DefaultEmptyList var sections: [String] = []
    @DefaultZeroInt var delay_hours: Int = 24
    @DefaultFalse var include_private: Bool = false
    @DefaultZeroInt var link_expires_days: Int = 7
}

struct BreakGlassGrantUpdate: Codable, Hashable {
    var sections: [String]?
    var delay_hours: Int?
    var include_private: Bool?
    var link_expires_days: Int?
    var active: Bool?
    // One new key epoch made on the owner's device (a new grant takes none: keys follow the create).
    var emergency_keys: EmergencyKeys? = nil
}

struct BreakGlassRequestOut: Codable, Hashable, Identifiable {
    var id: String
    var grant_id: String
    var member_id: String
    var member_name: String?
    var requester_family_name: String?
    @DefaultEmptyList var sections: [String] = []
    @DefaultFalse var include_private: Bool = false
    var status: String // pending | released | vetoed | cancelled
    var reason: String?
    var veto_deadline: String
    var released_at: String?
    var created_at: String
    // The contact device unwraps both shares and opens the snapshot with K_emergency in the URL
    // fragment (ADR-0061); it builds that link itself.
    var emergency: EmergencyReleaseOut?
}

struct BreakGlassRequestCreate: Codable, Hashable {
    var member_id: String
    var reason: String?
}

// --- automatic family sharing policy --------------------------------------

struct SharingPolicyOut: Codable, Hashable, Identifiable {
    var id: String
    var family_id: String
    @DefaultFalse var enabled: Bool = false
    @DefaultZeroInt var max_degree: Int = 1
    @DefaultTrue var only_hereditary: Bool = true
    @DefaultTrue var receive_history_alerts: Bool = true
}

/// A partial update: set only what changed. Resending the other fields from a stale read could undo
/// another admin's narrowing. Nil fields stay out of the body (null is refused).
struct SharingPolicyUpdate: Codable, Hashable {
    var enabled: Bool?
    var max_degree: Int?
    var only_hereditary: Bool?
    var receive_history_alerts: Bool?
}

// --- temporary document share links ---------------------------------------

struct ShareLinkOut: Codable, Hashable, Identifiable {
    var id: String
    @DefaultFalse var password_protected: Bool = false
    var expires_at: String
    var created_at: String
    var last_accessed_at: String?
    @DefaultZeroInt var access_count: Int = 0
    // Whether THIS caller may revoke it: its creator, or an owner/admin. nil from an
    // older server, which let any member revoke — read nil as allowed.
    var can_revoke: Bool? = nil
}

/// One active outbound grant for the central "Sharing & access" dashboard. `kind`
/// selects the revoke endpoint (document_link/report_link/connection/record_share).
struct ShareOverviewItem: Codable, Hashable, Identifiable {
    var kind: String
    var id: String
    var title: String
    var subtitle: String?
    @DefaultEmptyString var status: String = "active" // active | expired | revoked
    var created_at: String
    var expires_at: String?
    var access_count: Int?
    var last_accessed_at: String?
    @DefaultFalse var password_protected: Bool = false
    // report_link only: a legacy link whose sections need review.
    @DefaultFalse var review_required: Bool = false
    // document_link/report_link only: whether THIS caller may revoke it — its creator, or an
    // owner/admin. nil from an older server, which let any member revoke.
    var can_revoke: Bool? = nil
    // Client-only (never on the wire): a report_schedule row's state from its `active` —
    // active | paused | unknown (an older server omits `active`). Set by sharingAccessItems.
    var schedule_state: String? = nil
}

/// Active and review-paused report schedules are additive, keeping the share-item kinds stable.
struct ReportScheduleOverviewItem: Codable, Hashable, Identifiable {
    var id: String
    var title: String
    var created_at: String
    @DefaultFalse var password_protected: Bool = false
    var created_by_name: String?
    var member_id: String
    var cadence: String
    var recipient_email: String
    // An older server omits them (active then stays unknown, never guessed paused).
    var template_id: String? = nil
    var active: Bool? = nil
    var last_status: String? = nil
}

struct SharesOverview: Codable, Hashable {
    @DefaultEmptyList var items: [ShareOverviewItem] = []
    @DefaultEmptyList var report_schedules: [ReportScheduleOverviewItem] = []
}

/// One global-search result; `kind` + `member_id` route to the person page.
struct SearchHit: Codable, Hashable, Identifiable {
    var kind: String
    var id: String
    var title: String
    var subtitle: String?
    var member_id: String?
    var regimen_kind: String? = nil
}

struct SearchResults: Codable, Hashable {
    @DefaultEmptyString var query: String = ""
    @DefaultEmptyList var hits: [SearchHit] = []
    @DefaultFalse var truncated: Bool = false
}

// --- physician report share links -----------------------------------------

/// A time-boxed link that opens a read-only report (in the web app) showing the
/// chosen sections of a person's record. Section keys: profile, records,
/// measurements, labs, hereditary, supplements, documents. Empty list = all.
struct ReportLinkOut: Codable, Hashable, Identifiable {
    var id: String
    @DefaultFalse var password_protected: Bool = false
    @DefaultEmptyList var sections: [String] = []
    var member_id: String?
    var expires_at: String
    var created_at: String
    var revoked_at: String?
    var last_accessed_at: String?
    @DefaultZeroInt var access_count: Int = 0
    var hub_ref: String? = nil
    // Server-owned provenance; absent from older servers.
    var selection_policy_version: String? = nil
    var label: String? = nil
    @DefaultFalse var review_required: Bool = false
    // Whether THIS caller may revoke it: its creator, or an owner/admin. nil from an
    // older server, which let any member revoke.
    var can_revoke: Bool? = nil
}

// What a review previews and a mint repeats. TWIN: Android ReportPreviewRequest.
struct ReportPreviewRequest: Codable, Hashable {
    var sections: [String]? = nil
    @DefaultEmptyList var condition_ids: [String] = []
    @DefaultZeroInt var expires_in_days: Int = 14
    var window_days: Int? = nil
    var hub_ref: String? = nil
}

// The public-shaped report plus a ten-minute receipt (never a session, link or URL).
struct ReportPreviewOut: Codable, Hashable {
    var report: ReportOut
    var review_token: String
    var review_expires_at: String
}

// --- reports builder (saved templates + email schedules) --------------------
// A ReportTemplate is a saved report definition (person + sections + window) for
// one-click reprinting; a ReportSchedule re-sends a template's report LINK by email
// on a cadence (weekly | fortnightly | monthly). DTOs kept in lockstep with the contract.

struct ReportTemplateOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var name: String
    @DefaultEmptyList var sections: [String] = []
    var window_days: Int?
    var created_at: String
    // "doctor-v1", "legacy-safe-v1" or nil; absent from older servers.
    var selection_policy_version: String? = nil
}

struct ReportTemplateCreate: Codable, Hashable {
    var member_id: String
    var name: String
    // nil = omitted = the server's safe defaults (stored explicitly); [] is refused.
    var sections: [String]? = nil
    var window_days: Int?
    // A receipt for exactly this person/sections/window marks it reviewed.
    var review_token: String? = nil
}

struct ReportTemplateUpdate: Codable, Hashable {
    var name: String?
    var sections: [String]?
    var window_days: Int?
    var member_id: String? = nil
    var review_token: String? = nil
}

struct ReportScheduleOut: Codable, Hashable, Identifiable {
    var id: String
    var template_id: String
    var member_id: String
    var template_name: String
    var recipient_email: String
    var cadence: String
    @DefaultTrue var active: Bool = true
    var password_set: Bool?
    var next_run_at: String
    var last_run_at: String?
    var last_status: String?
    var created_at: String
    // When the next run's copy was prepared (ADR-0061).
    var prepared_as_of: String?
}

struct ReportScheduleCreate: Codable, Hashable {
    var template_id: String
    var recipient_email: String
    var cadence: String
    // No `sealed_keys`: a schedule's keys are bound to its id, so they go on the update after the
    // create (the server refuses them here).
}

struct ReportScheduleUpdate: Codable, Hashable {
    var recipient_email: String?
    var cadence: String?
    var active: Bool?
    var sealed_keys: SealedScheduleKeys? = nil
}

// --- async (worker-offloaded) export jobs — the "large families" background export ---
struct ExportJobOut: Codable, Hashable, Identifiable {
    var id: String
    var kind: String // archive | backup | import
    var status: String // pending | running | ready | failed | expired
    var filename: String?
    var byte_size: Int?
    var result: [String: Int]? // import counts, when kind == import
    // The imported person who looks like the caller's own self, and everyone the import
    // created — only set when kind == import. See ArchiveImportResult below.
    var suggested_self_member_id: String?
    var created_member_ids: [String]?
    var error: String?
    var created_at: String
    var expires_at: String?
}

struct ExportRequest: Codable, Hashable {
    var kind: String // "archive" | "backup"
}

/// What a portable-archive import produced. `suggested_self_member_id` is the imported
/// person the archive marked as its exporter's own "self" (when exactly one) — the client
/// offers it as "is this you?" via ClaimSelfDialog (POST .../members/{id}/claim-self).
/// Everyone is imported as a managed person; nothing is claimed automatically.
struct ArchiveImportResult: Codable, Hashable {
    @DefaultEmptyMap var counts: [String: Int] = [:]
    @DefaultEmptyList var created_member_ids: [String] = []
    var suggested_self_member_id: String?
}
