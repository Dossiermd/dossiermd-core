import Foundation

// Wire models for the DossierMD API — port of android `data/ApiModels.kt` (part 4:
// calendar events / notifications / family history / hereditary risk / care providers /
// caregiver overview / insurance policies + claims / medical expenses / data quality).
// Property names are the JSON keys verbatim (snake_case, no CodingKeys).

struct EventOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var record_id: String?
    var supplement_id: String?
    var treatment_cycle_id: String?
    @DefaultFalse var exclude_from_processing: Bool = false
    var event_type: String
    // A custom reminder (type "other"); the other reminder kinds are known by their type.
    @DefaultFalse var is_reminder: Bool = false
    var scheduled_for: String // YYYY-MM-DD
    var scheduled_time: String?
    // IANA zone scheduled_time is a wall time in; nil on a row that never named one.
    var timezone: String?
    // When its reminder is due, resolved by the server: a UTC instant and its civil day; nil once
    // the event is resolved.
    var reminder_due_at: String?
    var reminder_due_on: String?
    var status: String
    var completed_on: String?
    var recurrence_interval: Int?
    var recurrence_unit: String?
    var recurrence_weekdays: String?
    var recurrence_until: String?
    var recurrence_count: Int?
    @DefaultZeroInt var reminder_days_before: Int = 7
    var title: String
    var notes: String?
    var location: String?
    var metric_type: String?
    var custom_metric: String?
    var questionnaire_key: String? // event_type=="assessment": which questionnaire to re-take
    var screening_key: String? // event_type=="screening": which one, a key of SCREENINGS
    // Email in: source document and hashed .ics UID; absent on older servers.
    var document_id: String?
    var external_uid_hash: String?
    var created_at: String?
    // Server-resolved: this event OR its linked record/document/supplement/treatment is "Keep
    // private". Glanceable surfaces show a neutral title for it. Absent on older servers.
    @DefaultFalse var effective_private: Bool = false
}

struct NotificationOut: Codable, Hashable, Identifiable {
    var id: String
    @DefaultEmptyString var kind: String = "reminder"
    var member_id: String?
    var member_name: String?
    var due_on: String?
    @DefaultFalse var read: Bool = false
    var event_id: String?
    var event_type: String?
    // For supplement reminders (event_type == "supplement"): which supplement to
    // log, so tapping opens a regimen-aware "mark taken" dialog.
    var supplement_id: String?
    // For measurement reminders: which metric to log (drives the deep-link to a
    // pre-filled logging form).
    var metric_type: String?
    var custom_metric: String?
    // For assessment reminders (event_type == "assessment"): which questionnaire to re-take.
    var questionnaire_key: String?
    // For check-in reminders (event_type == "checkin"): the linked condition, so tapping
    // opens that condition hub's daily check-in.
    var record_id: String?
    // For support replies (kind == "support"): the ticket an operator replied to, so
    // tapping opens that thread.
    var ticket_id: String?
    // Inbox notifications carry only the id of the forwarded email to open.
    var inbound_message_id: String?
    // file_blocked: the blocked document to open (nil for a member photo).
    var document_id: String?
    // For supply alerts (kind == "supply_low" | "supply_out"): whether the item is a "medication" or
    // a "supplement", so a tap opens the right page. Nil for every other kind. ↔ Android NotificationOut.
    var regimen_kind: String?
    // security_reset_hold: "reset", "recovery" or "recovery_ready", what is waiting now.
    var reset_hold_kind: String?
    var title: String?
    var scheduled_for: String?
    var scheduled_time: String?
    var connection_id: String?
    var link_id: String?
    @DefaultFalse var shared: Bool = false
}

struct EventCreate: Codable, Hashable {
    var member_id: String
    @DefaultEmptyString var event_type: String = "appointment"
    var is_reminder: Bool? // true makes an "other" event a custom reminder
    var scheduled_for: String // YYYY-MM-DD
    var scheduled_time: String? // HH:MM
    var timezone: String? // IANA zone of scheduled_time
    var title: String
    var notes: String?
    var location: String?
    var recurrence_interval: Int?
    var recurrence_unit: String? // day | week | month | year
    // CSV of weekday indexes (Mon=0..Sun=6), weekly recurrence only.
    var recurrence_weekdays: String?
    var recurrence_until: String?
    var recurrence_count: Int?
    @DefaultZeroInt var reminder_days_before: Int = 7
    var metric_type: String?
    var custom_metric: String?
    var questionnaire_key: String? // event_type=="assessment": which questionnaire to re-take
    var screening_key: String? // event_type=="screening": which one, a key of SCREENINGS
    var record_id: String? // event_type=="checkin": linked condition (for the deep-link)
}

/// An edit's PATCH body: a field in `clear` left empty is sent as null, or the server would keep
/// the old value (a nil is not encoded). TWIN: Android ui/CalendarScreen.kt `toUpdateBody`.
struct EventUpdateBody: Encodable {
    enum Key: String, CodingKey, CaseIterable {
        case scheduled_time, notes, location, metric_type, custom_metric, screening_key
        case recurrence_interval, recurrence_unit, recurrence_weekdays, recurrence_until, recurrence_count
    }

    /// The fields the event form owns, so leaving one empty in an edit clears it.
    static let formClears = Key.allCases

    let event: EventCreate
    var clear: [Key] = []

    func encode(to encoder: Encoder) throws {
        var fields = encoder.container(keyedBy: Key.self)
        for key in clear { try fields.encodeNil(forKey: key) }
        // Written second: a value the form holds replaces the null.
        try event.encode(to: encoder)
    }
}

struct EventResolve: Codable, Hashable {
    var status: String // completed | cancelled | missed
    var scheduled_for: String // the occurrence the person answered for; the row may have moved on
}

// --- family history ---------------------------------------------------------

struct FamilyHistoryEntry: Codable, Hashable, Identifiable {
    var shared_id: String
    var owner_family_id: String?
    var owner_family_name: String?
    var source_member_id: String?
    var source_member_name: String?
    var linked_member_id: String? // the person here this is identity-linked to
    var degree: Int?
    // With no degree: true = not a close blood relative, false or absent = relationship unknown.
    var relatedness_known: Bool?
    var record_type: String
    var title: String
    var body: String?
    var occurred_on: String?
    var inheritance_pattern: String?
    var shared_at: String?
    // Optional on old payloads (read as day when occurred_on is set, else unknown).
    @DefaultFalse var occurred_on_approximate: Bool = false
    var date_precision: String?
    var occurred_year: Int?
    // Typed age at onset (years | approximate | unknown). Optional on old payloads, which
    // read as unknown (UI/RecordOnset.swift onsetAgeLabel); never derived from a date or a birth date.
    var onset_age_years: Int?
    var onset_age_precision: String?

    var id: String { shared_id }
}

struct FamilyHistoryResponse: Codable, Hashable {
    @DefaultEmptyList var entries: [FamilyHistoryEntry] = []
}

// --- hereditary risk (per person) ----------------------------------------

/// One hereditary condition a blood relative of this person carries — surfaced on
/// the person page. relation/degree/inheritance_pattern/occurred_on may be null.
struct HereditaryRiskOut: Codable, Hashable {
    var title: String
    var relative_id: String?
    var relative_name: String?
    var relation: String?
    var degree: Int?
    var inheritance_pattern: String?
    var occurred_on: String?
    // Optional on old payloads (read as day when occurred_on is set, else unknown).
    @DefaultFalse var occurred_on_approximate: Bool = false
    var date_precision: String?
    var occurred_year: Int?
    // Typed age at onset (years | approximate | unknown). Optional on old payloads, which
    // read as unknown (UI/RecordOnset.swift onsetAgeLabel); never derived from a date or a birth date.
    var onset_age_years: Int?
    var onset_age_precision: String?
}

// --- care providers + caregiver overview -----------------------------------

struct CareProviderOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String?
    var name: String
    var specialty: String?
    var phone: String?
    var email: String?
    var address: String?
    var notes: String?
    // Condition records this provider treats (server default []).
    @DefaultEmptyList var record_ids: [String] = []
    var created_at: String?
    var roles: [String]? = nil
    var contact_relationship: String? = nil
    // Twin: Android CareProviderOut.providerRoles (ApiModels.kt). Missing/null defaults; [] stays [].
    var providerRoles: [String] { roles ?? ["care_provider"] }
}

struct CaregiverMemberRow: Codable, Hashable, Identifiable {
    var member_id: String
    var member_name: String
    @DefaultFalse var is_self: Bool = false
    @DefaultZeroInt var overdue_reminders: Int = 0
    @DefaultZeroInt var upcoming_events: Int = 0
    @DefaultZeroInt var abnormal_labs_recent: Int = 0
    @DefaultZeroInt var critical_labs_recent: Int = 0
    @DefaultZeroInt var supplements_tracked: Int = 0
    @DefaultZeroInt var supplements_behind: Int = 0
    var supplement_adherence: Double?
    @DefaultZeroInt var labs_recent: Int = 0
    @DefaultZeroInt var appointments_tracked: Int = 0
    // New servers emit counts; old server/cache payloads have unknown assessment coverage.
    var supplements_assessed: Int? = nil
    var supplements_unassessed: Int? = nil
    // The days supplement_adherence covers; the overview's own window when nil.
    var supplement_adherence_window_days: Int? = nil
    var last_lab_on: String? = nil
    var last_appointment_on: String? = nil

    var id: String { member_id }
}

struct CaregiverOverviewOut: Codable, Hashable {
    var generated_on: String
    @DefaultEmptyList var members: [CaregiverMemberRow] = []
    var adherence_window_days: Int? = nil
}

struct CareProviderCreate: Codable, Hashable {
    var member_id: String?
    var name: String
    var specialty: String?
    var phone: String?
    var email: String?
    var address: String?
    var notes: String?
    // Replace-set on PATCH; JSON encoding drops nil so an absent list leaves links untouched.
    var record_ids: [String]? = nil
    // Omitted on PATCH preserves roles; [] clears. Empty relationship clears (nil omits).
    var roles: [String]? = nil
    var contact_relationship: String? = nil
}

// --- insurance policies ------------------------------------------------------

struct InsurancePolicyOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String?
    var renewal_date: String?
    var insurer: String
    var plan_name: String?
    var group_number: String?
    var coverage_type: String?
    var policy_number: String?
    var member_number: String?
    var premium: Double?
    var deductible: Double?
    var out_of_pocket_max: Double?
    var currency: String?
    var coverage_notes: String?
    var created_at: String?
}

struct InsurancePolicyCreate: Codable, Hashable {
    var member_id: String?
    var renewal_date: String?
    var insurer: String
    var plan_name: String?
    var group_number: String?
    var coverage_type: String?
    var policy_number: String?
    var member_number: String?
    var premium: Double?
    var deductible: Double?
    var out_of_pocket_max: Double?
    var currency: String?
    var coverage_notes: String?
}

// --- insurance claims (a claim from submission to payment) ---
struct InsuranceClaimOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String?
    var policy_id: String?
    var provider: String?
    var status: String
    var service_date: String?
    var claim_number: String?
    var billed_amount: Double?
    var allowed_amount: Double?
    var insurer_paid: Double?
    var patient_owes: Double?
    var currency: String?
    var description: String?
    var notes: String?
    var document_id: String?
    var created_at: String?
}

struct InsuranceClaimCreate: Codable, Hashable {
    var member_id: String?
    var policy_id: String?
    var provider: String?
    var status: String?
    var service_date: String?
    var claim_number: String?
    var billed_amount: Double?
    var allowed_amount: Double?
    var insurer_paid: Double?
    var patient_owes: Double?
    var currency: String?
    var description: String?
    var notes: String?
    var document_id: String?
}

struct InsuranceClaimUpdate: Codable, Hashable {
    var member_id: String?
    var policy_id: String?
    var provider: String?
    var status: String?
    var service_date: String?
    var claim_number: String?
    var billed_amount: Double?
    var allowed_amount: Double?
    var insurer_paid: Double?
    var patient_owes: Double?
    var currency: String?
    var description: String?
    var notes: String?
    var document_id: String?
}

// --- out-of-pocket medical expenses ---
struct MedicalExpenseOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String?
    var policy_id: String?
    var claim_id: String?
    var expense_date: String
    var category: String
    var amount: Double
    var currency: String?
    var paid_to: String?
    var reimbursable: Bool
    var reimbursed_amount: Double?
    var description: String?
    var notes: String?
    var document_id: String?
    var created_at: String?
}

struct MedicalExpenseCreate: Codable, Hashable {
    var member_id: String?
    var policy_id: String?
    var claim_id: String?
    var expense_date: String
    var category: String?
    var amount: Double
    var currency: String?
    var paid_to: String?
    var reimbursable: Bool?
    var reimbursed_amount: Double?
    var description: String?
    var notes: String?
    var document_id: String?
}

struct MedicalExpenseUpdate: Codable, Hashable {
    var member_id: String?
    var policy_id: String?
    var claim_id: String?
    var expense_date: String?
    var category: String?
    var amount: Double?
    var currency: String?
    var paid_to: String?
    var reimbursable: Bool?
    var reimbursed_amount: Double?
    var description: String?
    var notes: String?
    var document_id: String?
}

// --- data quality -----------------------------------------------------------

struct DomainFreshness: Codable, Hashable {
    @DefaultZeroInt var count: Int = 0
    var last: String?
}

struct MemberDataQuality: Codable, Hashable, Identifiable {
    var member_id: String
    @DefaultFalse var is_deceased: Bool = false
    @DefaultEmptyList var missing_demographics: [String] = []
    /// impossible_dates | ancestry_loop
    @DefaultEmptyList var problems: [String] = []
    @DefaultEmptyMap var domains: [String: DomainFreshness] = [:]

    var id: String { member_id }
}

struct DataQualityOut: Codable, Hashable {
    @DefaultEmptyList var members: [MemberDataQuality] = []
    @DefaultZeroInt var documents_pending: Int = 0
    @DefaultZeroInt var documents_failed: Int = 0
    @DefaultZeroInt var documents_skipped: Int = 0
    @DefaultZeroInt var overdue_events: Int = 0
}
