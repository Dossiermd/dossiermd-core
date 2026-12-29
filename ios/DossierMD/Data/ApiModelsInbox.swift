import Foundation

// Wire models for "email in" — port of android `data/ApiModels.kt` (the email-in / Inbox
// section), mirroring `app/schemas/inbound_mail.py`. Property names are the JSON keys verbatim
// (snake_case, no CodingKeys — ios/PORTING.md). Timestamps stay ISO strings.

// --- forwarding address + trusted senders (user-scoped, /me/…) ------------------------------

// TWIN: Android data/ApiModels.kt. Policy/fingerprint are server authority, never inferred.
struct InboundProcessorPolicyOut: Codable, Hashable {
    var version: String
    var processor: String
    var processing_region: String
    var retention_days: Int
    var disclosure: String
    var privacy_url: String
    var fingerprint: String? = nil
}

struct InboundProcessorConsent: Codable, Hashable {
    var accepted: Bool
    var version: String
    var fingerprint: String? = nil
}

struct InboundAddressOut: Codable, Hashable {
    @DefaultFalse var enabled: Bool = false
    var address: String?
    var processor_disclosure: String?
    // TWIN: Android data/ApiModels.kt; nil on older servers suppresses the scanning note.
    var attachments_scanned: Bool?
    var processor_policy: InboundProcessorPolicyOut? = nil
    @DefaultTrue var consent_required: Bool = true
    @DefaultFalse var consent_current: Bool = false
    @DefaultFalse var setup_available: Bool = false
    var address_id: String? = nil
}

/// `action` is "enable" | "rotate" | "disable".
struct InboundAddressAction: Codable, Hashable {
    var action: String
    var processor_consent: InboundProcessorConsent? = nil
    var previous_address_id: String? = nil
}

struct TrustedSenderOut: Codable, Hashable, Identifiable {
    var id: String
    var address: String
    @DefaultEmptyString var origin: String = "own" // "own" | "accepted"
    @DefaultFalse var confirmed: Bool = false
    var created_at: String?
}

struct TrustedSenderCreate: Codable, Hashable {
    var address: String
}

// --- the Inbox (family-scoped, the caller's own items only) --------------------------------

struct InboxItemOut: Codable, Hashable, Identifiable {
    var id: String
    var status: String // received | processing | policy_paused | ready | held | failed
    var sender_trust: String? // trusted | unknown | unverified
    @DefaultFalse var is_private: Bool = false
    var received_at: String
    var expires_at: String
    var from_address: String?
    var subject: String?
    @DefaultZeroInt var attachment_count: Int = 0
    @DefaultZeroInt var proposal_count: Int = 0
    @DefaultZeroInt var lab_hint_count: Int = 0
    var suggested_member_id: String?
}

struct InboxCountsOut: Codable, Hashable {
    @DefaultZeroInt var ready: Int = 0
    @DefaultZeroInt var held: Int = 0
    @DefaultZeroInt var failed: Int = 0
    @DefaultZeroInt var processing: Int = 0 // received + processing
    @DefaultZeroInt var paused: Int = 0
}

struct InboxPartOut: Codable, Hashable, Identifiable {
    var part_id: String
    var filename: String
    var content_type: String
    @DefaultZeroInt var size: Int = 0
    var kind: String // attachment | ics | dropped
    var drop_reason: String?
    @DefaultFalse var password_needed: Bool = false
    @DefaultFalse var infected: Bool = false
    var suggested_type: String?
    @DefaultZeroInt var lab_hint: Int = 0

    var id: String { part_id }
}

struct InboxProposalOut: Codable, Hashable, Identifiable {
    var proposal_id: String
    var kind: String // new | reschedule | cancel | cancel_series
    var date: String // YYYY-MM-DD
    var time: String? // HH:MM
    var end_time: String?
    var tz: String?
    var title: String?
    var clinician: String?
    var location: String?
    @DefaultZeroDouble var confidence: Double = 0
    @DefaultEmptyString var source: String = "text" // ics | text
    var match_event_id: String?

    var id: String { proposal_id }
}

/// `InboxItemDetailOut(InboxItemOut)` on the server — Swift structs don't inherit, so the list
/// fields are repeated verbatim (same order) ahead of the detail fields.
struct InboxItemDetailOut: Codable, Hashable, Identifiable {
    var id: String
    var status: String
    var sender_trust: String?
    @DefaultFalse var is_private: Bool = false
    var received_at: String
    var expires_at: String
    var from_address: String?
    var subject: String?
    @DefaultZeroInt var attachment_count: Int = 0
    @DefaultZeroInt var proposal_count: Int = 0
    @DefaultZeroInt var lab_hint_count: Int = 0
    var suggested_member_id: String?
    var original_from: String?
    var sent_at: String?
    @DefaultEmptyString var body_text: String = ""
    @DefaultEmptyList var parts: [InboxPartOut] = []
    var suggestion_reason: String?
    @DefaultEmptyList var proposals: [InboxProposalOut] = []
    // The record kinds this server will add for this caller — appointment | claim | expense |
    // medication, [] for a private or non-ready item. nil from an older server, which would drop
    // the records and still file: no "Add to your records" section then. TWIN: Android ApiModels.kt.
    var can_add: [String]?
}

struct InboxAcceptRequest: Codable, Hashable {
    var always_trust: Bool = false
}

struct InboxFilePart: Codable, Hashable {
    var part_id: String
    var include: Bool = true
    var document_type: String = "letter"
    // Used transiently to unlock a password_needed part at filing; never stored.
    var password: String?
}

/// `action` is "add" | "update" | "cancel" | "cancel_series" | "skip". The optional fields are
/// the user's edits from the event form. Omitted fields inherit the proposal; keys in `clear` encode explicit
/// null instead. Twin: Android filing builder; web buildFileRequest in lib/inbox.ts.
struct InboxFileAppointment: Codable, Hashable {
    var proposal_id: String
    var action: String
    var event_id: String?
    var date: String?
    var time: String?
    var title: String?
    var location: String?
    // Same editor convention as SleepEntryUpdate.clear / SupplementUpdate.clear. Local only;
    // a supplied value wins if an editor has refilled a previously cleared field.
    var clear: Set<String> = []
}

extension InboxFileAppointment {
    // A string-keyed dictionary keeps wire names verbatim without a CodingKeys map.
    init(from decoder: Decoder) throws {
        let fields = try [String: String?](from: decoder)
        guard let proposal = fields["proposal_id"] ?? nil, let action = fields["action"] ?? nil else {
            throw DecodingError.dataCorrupted(.init(
                codingPath: decoder.codingPath, debugDescription: "Missing proposal_id or action"
            ))
        }
        self.init(
            proposal_id: proposal, action: action, event_id: fields["event_id"] ?? nil,
            date: fields["date"] ?? nil, time: fields["time"] ?? nil,
            title: fields["title"] ?? nil, location: fields["location"] ?? nil
        )
        clear = Set(["date", "time", "title", "location"].filter {
            fields.keys.contains($0) && (fields[$0] ?? nil) == nil
        })
    }

    func encode(to encoder: Encoder) throws {
        var fields: [String: String?] = ["proposal_id": proposal_id, "action": action]
        if let event_id { fields["event_id"] = event_id }
        for (key, value) in [("date", date), ("time", time), ("title", title), ("location", location)] {
            if let value {
                fields[key] = value
            } else if clear.contains(key) {
                fields.updateValue(nil, forKey: key)
            }
        }
        try fields.encode(to: encoder)
    }
}

// --- records added at filing ---------------------------------------
// Each entry nests the canonical create/update body its editor builds. A claim or expense names
// the file it links with `file` ("email", a filed attachment's part_id, or nil = no file / keep
// the current link), never `document_id`; the server sets the filing person on a claim/expense.

/// An appointment typed in by hand at filing — no proposal behind it.
struct InboxFileNewAppointment: Codable, Hashable {
    var date: String // YYYY-MM-DD
    var time: String? // HH:MM
    var title: String
    var location: String?
}

/// A new claim (`create`) or a change to one (`claim_id` + `update`). `update` is the change
/// set (`changedFields`): only what the person changed, each cleared field an explicit
/// `.null`, which JSONValue encodes as a JSON null — so a cleared field clears.
struct InboxFileClaim: Codable, Hashable {
    var claim_id: String?
    var file: String?
    var create: InsuranceClaimCreate?
    var update: [String: JSONValue]?
}

/// A new expense (`create`) or a change to one (`expense_id` + `update`, a change set as above).
struct InboxFileExpense: Codable, Hashable {
    var expense_id: String?
    var file: String?
    var create: MedicalExpenseCreate?
    var update: [String: JSONValue]?
}

/// A new medication (`create`) or a change to one (`supplement_id` + `update`). `update` is the
/// change set of the edit dialog's PATCH (`medicationChanges`), its explicit-null clears included.
struct InboxFileMedication: Codable, Hashable {
    var supplement_id: String?
    var create: SupplementCreate?
    var update: [String: JSONValue]?
}

struct InboxFileRequest: Codable, Hashable {
    var member_id: String
    var keep_email: Bool = true
    // `private` is a Swift keyword — backticked here only; the JSON key stays "private".
    // Nil (left out) = the family's "Private by default" when the email is filed.
    var `private`: Bool?
    var parts: [InboxFilePart] = []
    var appointments: [InboxFileAppointment] = []
    var new_appointments: [InboxFileNewAppointment] = []
    var claims: [InboxFileClaim] = []
    var expenses: [InboxFileExpense] = []
    var medications: [InboxFileMedication] = []
}

struct InboxFileResult: Codable, Hashable {
    var collection_id: String?
    @DefaultEmptyList var document_ids: [String] = []
    @DefaultEmptyList var event_ids: [String] = []
    // Created or updated, in request order; nil from an older server.
    var claim_ids: [String]?
    var expense_ids: [String]?
    var supplement_ids: [String]?
}
