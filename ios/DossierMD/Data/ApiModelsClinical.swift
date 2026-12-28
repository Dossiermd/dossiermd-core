import Foundation

// Wire models for the DossierMD API — port of android `data/ApiModels.kt` (part 3:
// medical records / condition catalog / documents + collections / lab panels + catalog /
// clinical assessments / genetics / treatment cycles / immunizations + travel health /
// episodes / document measurement + lab extraction).
// Property names are the JSON keys verbatim (snake_case, no CodingKeys).
// Unchosen create privacy is optional/omitted, matching Android ApiModels.kt and web lib/api.ts.
// RecordCreate inherits app/services/private_egress.py creation_private; genetics stays private.

struct RecordOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var record_type: String
    var occurred_on: String?
    @DefaultFalse var occurred_on_approximate: Bool = false
    var ended_on: String?
    var title: String
    var body: String?
    @DefaultFalse var is_hereditary: Bool = false
    var inheritance_pattern: String?
    var code_system: String?
    var code: String?
    var code_display: String?
    var details: [String: String]?
    // "Keep private": exclude from reports, caregiver digest, and the assistant.
    @DefaultFalse var exclude_from_processing: Bool = false
    // Day | year | unknown (required on the wire; optional so an old vault snapshot still
    // decodes — read through UI/Records.swift recordPrecision). occurred_year is set only for "year".
    var date_precision: String?
    var occurred_year: Int?
    // Typed age at onset (years | approximate | unknown). Optional on old payloads, which
    // read as unknown (UI/RecordOnset.swift onsetAgeLabel); never derived from a date or a birth date.
    var onset_age_years: Int?
    var onset_age_precision: String?
}

struct RecordCreate: Codable, Hashable {
    var member_id: String
    var record_type: String
    var title: String
    var body: String?
    var occurred_on: String?
    @DefaultFalse var occurred_on_approximate: Bool = false
    var ended_on: String?
    @DefaultFalse var is_hereditary: Bool = false
    var inheritance_pattern: String?
    var code_system: String? // icd10 | snomed (the unit's preferred taxonomy)
    var code: String?
    var code_display: String?
    var details: [String: String]?
    // "Keep private": exclude from reports, caregiver digest, and the assistant.
    var exclude_from_processing: Bool?
    // Day | year | unknown; omitted, the server derives day/unknown from occurred_on.
    var date_precision: String? = nil
    var occurred_year: Int? = nil
    // Typed onset pair. A create omits a nil pair (unknown); an update sends BOTH keys whenever
    // the precision is set — a deliberate clear is `null` + "unknown" — and omits both otherwise
    // (RecordUpdateBody). Never echo the reserved keys inside `details`.
    var onset_age_years: Int? = nil
    var onset_age_precision: String? = nil
    // Client-only (not in CodingKeys, so never encoded): the full editor's coding decision for a
    // PATCH. Twin: Android RecordCreate.coding (@Transient).
    var coding: RecordCoding? = nil

    private enum CodingKeys: String, CodingKey {
        case member_id, record_type, title, body, occurred_on, occurred_on_approximate, ended_on, is_hereditary,
             inheritance_pattern, code_system, code, code_display, details, exclude_from_processing,
             date_precision, occurred_year, onset_age_years, onset_age_precision
    }

    // A create never sends the reserved onset keys inside details (twin: Android withoutOnsetKeys).
    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(member_id, forKey: .member_id)
        try c.encode(record_type, forKey: .record_type)
        try c.encode(title, forKey: .title)
        try c.encodeIfPresent(body, forKey: .body)
        try c.encodeIfPresent(occurred_on, forKey: .occurred_on)
        try c.encode(occurred_on_approximate, forKey: .occurred_on_approximate)
        try c.encodeIfPresent(ended_on, forKey: .ended_on)
        try c.encode(is_hereditary, forKey: .is_hereditary)
        try c.encodeIfPresent(inheritance_pattern, forKey: .inheritance_pattern)
        try c.encodeIfPresent(code_system, forKey: .code_system)
        try c.encodeIfPresent(code, forKey: .code)
        try c.encodeIfPresent(code_display, forKey: .code_display)
        try c.encodeIfPresent(withoutOnsetKeys(details), forKey: .details)
        try c.encodeIfPresent(exclude_from_processing, forKey: .exclude_from_processing)
        try c.encodeIfPresent(date_precision, forKey: .date_precision)
        try c.encodeIfPresent(occurred_year, forKey: .occurred_year)
        try c.encodeIfPresent(onset_age_years, forKey: .onset_age_years)
        try c.encodeIfPresent(onset_age_precision, forKey: .onset_age_precision)
    }
}

/// The full record editor's PATCH: every date key explicitly (nulls included) and the coding triad
/// per `coding` — preserve omits it, clear sends three nulls, replace sends the chosen term (a
/// replace without a code is a clear). Without a decision a coded body replaces and an uncoded one
/// clears, as before. `.choiceRequired` is not submittable (the editor disables Save).
/// Twin: Android RecordCreate.toUpdateBody / ui/Records.kt recordUpdateBody, web recordUpdateBody.
struct RecordUpdateBody: Encodable {
    let record: RecordCreate
    var coding: RecordCoding?
    init(record: RecordCreate, coding: RecordCoding? = nil) { self.record = record; self.coding = coding ?? record.coding }
    private enum Keys: String, CodingKey {
        case member_id, record_type, title, body, is_hereditary, inheritance_pattern, details, exclude_from_processing
        case date_precision, occurred_on, occurred_year, occurred_on_approximate, ended_on
        case code_system, code, code_display
        case onset_age_years, onset_age_precision
    }
    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: Keys.self)
        try c.encode(record.member_id, forKey: .member_id)
        try c.encode(record.record_type, forKey: .record_type)
        try c.encode(record.title, forKey: .title)
        try c.encodeIfPresent(record.body, forKey: .body)
        try c.encode(record.is_hereditary, forKey: .is_hereditary)
        try c.encodeIfPresent(record.inheritance_pattern, forKey: .inheritance_pattern)
        try c.encodeIfPresent(withoutOnsetKeys(record.details), forKey: .details)
        try c.encodeIfPresent(record.exclude_from_processing, forKey: .exclude_from_processing)
        // A set precision sends BOTH onset keys (a deliberate clear encodes
        // `"onset_age_years": null`); without one both are omitted, so an unrelated edit never
        // touches the stored onset. Twin: Android recordUpdateBody.
        if let onsetPrecision = record.onset_age_precision {
            try c.encode(record.onset_age_years, forKey: .onset_age_years)
            try c.encode(onsetPrecision, forKey: .onset_age_precision)
        }
        let precision = recordPrecision(record.date_precision, day: record.occurred_on)
        try c.encode(precision, forKey: .date_precision)
        try c.encode(record.occurred_on, forKey: .occurred_on)
        try c.encode(record.occurred_year, forKey: .occurred_year)
        try c.encode(precision != "unknown" && record.occurred_on_approximate, forKey: .occurred_on_approximate)
        try c.encode(record.ended_on, forKey: .ended_on)
        let decision = coding ?? ((record.code?.isEmpty ?? true) ? .clear : .replace)
        if decision == .choiceRequired {
            throw EncodingError.invalidValue(record, .init(codingPath: [], debugDescription: "A renamed coded record needs a coding choice"))
        }
        if decision == .preserve { return }
        if decision == .replace, let system = record.code_system, !system.isEmpty, let code = record.code, !code.isEmpty {
            try c.encode(system, forKey: .code_system)
            try c.encode(code, forKey: .code)
            try c.encode((record.code_display?.isEmpty == false ? record.code_display : nil) ?? record.title, forKey: .code_display)
        } else {
            try c.encodeNil(forKey: .code_system)
            try c.encodeNil(forKey: .code)
            try c.encodeNil(forKey: .code_display)
        }
    }
}

// app/schemas ↔ web lib/types.ts ↔ Android data/ApiModels.kt.
// The server emits all five strings; optional coding fields and the empty-list
// default deliberately preserve decoding of older cached/test payloads.
struct ConditionConceptOut: Codable, Hashable {
    var label: String
    var icd10: String?
    var snomed: String?
    var loinc: String?
    var category: String?
}

struct ConditionCatalogOut: Codable, Hashable {
    @DefaultEmptyList var concepts: [ConditionConceptOut] = []
}

typealias ConditionConcept = ConditionConceptOut
typealias ConditionCatalog = ConditionCatalogOut

// --- documents + collections ----------------------------------------------

struct CollectionOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var name: String
    var document_type: String
    var collection_date: String?
    @DefaultZeroInt var document_count: Int = 0
    @DefaultZeroInt var size_bytes: Int = 0
    var created_at: String?
    @DefaultEmptyList var linked_record_ids: [String] = []
}

struct CollectionDetailOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var name: String
    var document_type: String
    var collection_date: String?
    @DefaultZeroInt var document_count: Int = 0
    @DefaultZeroInt var size_bytes: Int = 0
    var created_at: String?
    @DefaultEmptyList var documents: [DocumentOut] = []
    // Records this whole collection is linked to; absent on older servers.
    @DefaultEmptyList var linked_record_ids: [String] = []
}

/// Everything linked to one record (GET /records/{id}/document-links), metadata only.
/// Twin: Android data/ApiModels.kt RecordDocumentsOut.
struct RecordDocumentsOut: Codable, Hashable {
    @DefaultEmptyList var documents: [DocumentOut] = []
    @DefaultEmptyList var collections: [CollectionOut] = []
}

struct DocumentOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var collection_id: String?
    var filename: String
    var content_type: String
    @DefaultZeroInt var size_bytes: Int = 0
    var document_type: String
    var document_date: String?
    @DefaultFalse var exclude_from_processing: Bool = false
    var parse_status: String?
    @DefaultZeroInt var extracted_count: Int = 0 // candidate readings the parser found (review via extract)
    // When those readings were reviewed; nil = still waiting (a re-parse clears it).
    var extraction_reviewed_at: String?
    var created_at: String?
    @DefaultEmptyList var linked_record_ids: [String] = []
    // User-applied folder tags (Tier-0 metadata, like the filename).
    @DefaultEmptyList var tags: [String] = []
    // pending | clean | not_scanned | blocked; nil (older server) counts as servable.
    var scan_status: String?
    var display_name: String? = nil
    var extraction_review_method: String? = nil
    var extraction_review_version: Int? = nil
    // False only for a metadata-only archive import (the original never arrived); absent
    // (older server / vault copy) decodes as true. Twin: Android data/ApiModels.kt.
    @DefaultTrue var file_available: Bool = true
    // Twin: Android data/ApiModels.kt; web lib/documents.ts documentName.
    var displayName: String { display_name ?? filename }
    // Twin: Android data/ApiModels.kt reviewMethod; old vault stamps have unknown intent.
    var reviewMethod: String? {
        extraction_reviewed_at == nil ? nil : (extraction_review_method ?? "legacy_unknown")
    }
}

// Edit a document's own date (letter/collection date) and/or type. Only provided fields change.
struct DocumentUpdate: Codable, Hashable {
    var document_date: String?
    var document_type: String?
    // Replace the folder tags wholesale ([] clears); normalised server-side.
    var tags: [String]?
    // Only the explicit review action sends true with the version opened for review.
    var extraction_reviewed: Bool?
    var display_name: String? = nil
    var review_version: Int? = nil
}

/// Body for linking a document (or collection) to a medical record.
struct DocumentLinkCreate: Codable, Hashable {
    var record_id: String
}

// --- lab panels + results + catalog ----------------------------------------

struct LabResultOut: Codable, Hashable, Identifiable {
    var id: String
    var analyte: String
    var value: Double?
    var value_text: String?
    var unit: String?
    var ref_low: Double?
    var ref_high: Double?
    var ref_text: String?
    @DefaultEmptyString var flag: String = "normal"
    var notes: String?
    /// Where the range came from: "report" | "user" | "suggested", or nil when there is no range or
    /// it was saved before sources were recorded (never inferred).
    var ref_source: String?
    /// The flag recorded from the report (sent as `flag`), else nil; `flag` stays the resolved one.
    var report_flag: String?
}

struct LabPanelOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var document_id: String?
    var panel_type: String
    var panel_name: String
    var collected_on: String
    @DefaultFalse var fasting: Bool = false
    @DefaultEmptyString var source: String = "lab_import"
    var lab_name: String?
    var notes: String?
    /// "Keep private": excluded from reports/share links, /api/v1, the assistant and the
    /// caregiver overview, while staying fully visible in-app. TWIN: web LabPanel.
    @DefaultFalse var exclude_from_processing: Bool = false
    @DefaultEmptyList var results: [LabResultOut] = []
    var created_at: String?
}

// --- lab panel create + catalog (mirrors AddLabPanelDialog / LabResultsCard) ---

/// One analyte's value/unit/range in a new panel. `flag` is the flag the REPORT gives ("Flag on the
/// report"), recorded as the person's choice; nil = not marked, and the server then compares the
/// value with this result's own range. `ref_source` says where that range came from.
struct LabResultIn: Codable, Hashable {
    var analyte: String
    var value: Double?
    var value_text: String?
    var unit: String?
    var ref_low: Double?
    var ref_high: Double?
    var ref_text: String?
    /// The report's own flag ("Flag on the report"); nil = not marked, the server compares the range.
    var flag: String?
    var notes: String?
    /// "report" | "user" | "suggested"; nil when the row has no range.
    var ref_source: String?
}

struct LabPanelCreate: Codable, Hashable {
    var member_id: String
    var panel_type: String
    var panel_name: String
    var collected_on: String
    @DefaultFalse var fasting: Bool = false
    @DefaultEmptyString var source: String = "lab_import"
    var document_id: String?
    var lab_name: String?
    var notes: String?
    var exclude_from_processing: Bool?
    @DefaultEmptyList var results: [LabResultIn] = []
}

/// Edit a recorded panel (PATCH). `member_id` is absent on purpose — a panel can't change
/// person; results are replaced wholesale. TWIN: web `api.updateLabPanel`.
struct LabPanelUpdate: Codable, Hashable {
    var panel_type: String?
    var panel_name: String?
    var collected_on: String?
    var fasting: Bool?
    var source: String?
    var document_id: String?
    var lab_name: String?
    var notes: String?
    var exclude_from_processing: Bool?
    var results: [LabResultIn]?

    // Local editor clear-set. Twins: Android LabPanelUpdate.toBody(clear), web lab edit body.
    // Other nil fields stay omitted; a value wins over a key in clear.
    var clear: Set<String> = []

    private enum CodingKeys: String, CodingKey {
        case panel_type, panel_name, collected_on, fasting, source, document_id, lab_name, notes
        case exclude_from_processing, results
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try put(panel_type, .panel_type, &c)
        try put(panel_name, .panel_name, &c)
        try put(collected_on, .collected_on, &c)
        try put(fasting, .fasting, &c)
        try put(source, .source, &c)
        try put(document_id, .document_id, &c)
        try put(lab_name, .lab_name, &c)
        try put(notes, .notes, &c)
        try put(exclude_from_processing, .exclude_from_processing, &c)
        try put(results, .results, &c)
    }

    private func put<T: Encodable>(
        _ value: T?, _ key: CodingKeys, _ c: inout KeyedEncodingContainer<CodingKeys>
    ) throws {
        if let value { try c.encode(value, forKey: key) }
        else if clear.contains(key.stringValue) { try c.encodeNil(forKey: key) }
    }
}

/// One analyte's value over time (across panels) — feeds the per-analyte trend chart.
struct LabTrendPoint: Codable, Hashable, Identifiable {
    var panel_id: String
    var collected_on: String
    var value: Double?
    var unit: String?
    var ref_low: Double?
    var ref_high: Double?
    /// Where this result's range came from: "report" | "user" | "suggested", or nil (no range, or
    /// saved before sources were recorded — never inferred). A trend draws each result with its own
    /// range and calls a suggested one so.
    var ref_source: String?
    @DefaultEmptyString var flag: String = "indeterminate"
    /// The lab RESULT id: trend pages are deduplicated by it; `panel_id` is the association.
    var id: String
}

/// Catalog entry for a known analyte (canonical unit + typical reference range).
struct AnalyteCatalogEntry: Codable, Hashable {
    var key: String
    var label: String
    var unit: String?
    var ref_low: Double?
    var ref_high: Double?
    var category: String?
    var loinc: String?
}

/// A panel template — the analyte keys it pre-fills.
struct PanelCatalogEntry: Codable, Hashable {
    var key: String
    var label: String
    @DefaultEmptyList var analytes: [String] = []
}

struct LabCatalog: Codable, Hashable {
    @DefaultEmptyList var analytes: [AnalyteCatalogEntry] = []
    @DefaultEmptyList var panels: [PanelCatalogEntry] = []
}

// --- biological age (Levine 2018 PhenoAge, from recent bloodwork) ------------

/// One marker's contribution, so the estimate always shows its inputs. `effect_years` is a
/// one-at-a-time attribution (this marker swapped alone for a healthy reference value), so
/// the contributors deliberately do NOT sum to the total — the model is non-linear.
struct PhenoAgeContributorOut: Codable, Hashable {
    var key: String
    var label: String
    var value: Double
    var unit: String
    var direction: String // older | younger | neutral
    var effect_years: Double
    var detail: String
}

/// Biological age from the member's recent bloodwork. A population mortality-risk model,
/// NOT a diagnostic — the clients must say so. The endpoint **404s** whenever it cannot be
/// computed (any of the nine markers missing or stale, or no birth date); that is a normal
/// "not available" answer, never an error to surface.
struct PhenoAgeOut: Codable, Hashable {
    var phenotypic_age: Double
    var chronological_age: Double
    var age_delta: Double
    var headline: String
    @DefaultEmptyList var contributors: [PhenoAgeContributorOut] = []
}

// --- clinical assessments (standardized questionnaires: PHQ-9, GAD-7, …) ---
// Catalog definitions are Tier-0 reference data the client renders; a completed
// assessment's answers + score are Tier-1. Scoring is authoritative server-side.
struct QuestionnaireOptionOut: Codable, Hashable {
    var label: String
    var value: Int
}

struct QuestionnaireQuestionOut: Codable, Hashable, Identifiable {
    var id: String
    var text: String
    var options: [QuestionnaireOptionOut]
    // "options" (pick one) or "count" (bounded integer answer, value = score).
    @DefaultEmptyString var input: String = "options"
    @DefaultZeroInt var count_min: Int = 0
    @DefaultZeroInt var count_max: Int = 0
}

struct QuestionnaireBandOut: Codable, Hashable {
    var min: Int
    var max: Int
    var label: String
    var severity: String
    var advice: String?
}

struct QuestionnaireDefOut: Codable, Hashable {
    var available_for_new: Bool? = nil
    var key: String
    var name: String
    var short_name: String
    var category: String
    var description: String
    var instructions: String
    var sex: String?
    var min_age: Int?
    var max_age: Int?
    @DefaultTrue var higher_is_worse: Bool = true
    var disclaimer: String
    var citation: String
    var attribution: String? = nil
    var max_score: Int
    var questions: [QuestionnaireQuestionOut]
    // Item-level rules that fire regardless of the total score (PHQ-9 item 9, EPDS item 10).
    @DefaultEmptyList var item_flags: [QuestionnaireItemFlagOut] = []
    var bands: [QuestionnaireBandOut]
}

/// A per-item rule that fires regardless of the total. `crisis` also attaches the region's
/// crisis resources.
struct QuestionnaireItemFlagOut: Codable, Hashable {
    var question_id: String
    var min_value: Int
    var severity: String
    var label: String
    var advice: String
    @DefaultFalse var crisis: Bool = false
}

/// One crisis line, as dialled.
struct CrisisLineOut: Codable, Hashable {
    var name: String
    var number: String
    var hours: String
    var sms: String?
    var url: String?
}

/// Where to actually get help, for this account's country. `lines` may be empty for an
/// unseeded country, but `fallback_url` never is — we never print the instruction without
/// the means.
struct CrisisResourcesOut: Codable, Hashable {
    var country: String?
    @DefaultEmptyList var lines: [CrisisLineOut] = []
    var fallback_url: String
    var emergency_hint: String
}

struct QuestionnaireCatalogOut: Codable, Hashable {
    var questionnaires: [QuestionnaireDefOut]
    var crisis_resources: CrisisResourcesOut
}

struct AssessmentCreate: Codable, Hashable {
    var member_id: String
    var questionnaire_key: String
    var taken_on: String
    var answers: [String: Int]
    var notes: String?
}

struct AssessmentOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var questionnaire_key: String
    var taken_on: String
    var score: Int
    var max_score: Int
    var interpretation: String?
    /// The severity to COLOUR BY: the band's, raised by any fired item flag and never lowered.
    var severity: String?
    /// The un-escalated band severity, for surfaces that want the band on its own.
    var band_severity: String?
    @DefaultEmptyList var flags: [AssessmentFlagOut] = []
    var answers: [String: Int]
    var notes: String?
    var created_at: String
}

/// An item-level rule this take tripped, carried with the stored result.
struct AssessmentFlagOut: Codable, Hashable {
    var question_id: String
    var severity: String
    var label: String
    var advice: String
    @DefaultFalse var crisis: Bool = false
}

// --- structured genetics (variant records) — Tier-2 by default ---
struct GeneticVariantOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var gene: String
    var variant: String?
    var zygosity: String?
    var classification: String?
    var condition: String?
    var lab: String?
    var tested_on: String?
    var notes: String?
    var exclude_from_processing: Bool
    var created_at: String?
}

// PATCH reuses this Create DTO (like CareProvider/Insurance): the server pops empty
// strings on update, so a cleared optional field sends "" (nil is omitted from the JSON).
struct GeneticVariantCreate: Codable, Hashable {
    var member_id: String
    var gene: String
    var variant: String?
    var zygosity: String?
    var classification: String?
    var condition: String?
    var lab: String?
    var tested_on: String?
    var notes: String?
    @DefaultTrue var exclude_from_processing: Bool = true
}

// --- treatment cycles (chemo / biologics / infusions) ---
struct TreatmentCycleOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var started_on: String
    var cycle_length_days: Int
    var cycles_planned: Int?
    var status: String
    var regimen: String
    var notes: String?
    // Tier-2 "Keep private" — kept out of reports and any agent path.
    var exclude_from_processing: Bool?
    // The armed infusion-reminder series, if any. Server-owned; drives the bell toggle so a
    // second tap can't fork a duplicate series.
    var reminders_event_id: String?
    var created_at: String?
}

struct TreatmentCycleCreate: Codable, Hashable {
    var member_id: String
    var regimen: String
    var started_on: String
    var cycle_length_days: Int
    var cycles_planned: Int?
    @DefaultEmptyString var status: String = "active"
    var notes: String?
    var exclude_from_processing: Bool?
}

/// TreatmentCycleUpdate with only its status: the PATCH leaves every field it does not carry alone.
struct TreatmentStatusUpdate: Codable, Hashable {
    var status: String
}

// --- immunizations -------------------------------------------------------

struct ImmunizationOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var vaccine_code: String
    var dose_number: Int?
    var given_on: String? // YYYY-MM-DD
    var brand: String?
    var lot: String?
    var provider: String?
    var site: String?
    var notes: String?
}

// Travel-health catalog (curated Tier-0 reference data; served as a plain dict).
struct TravelCatalogOut: Codable, Hashable {
    @DefaultEmptyString var disclaimer: String = ""
    @DefaultEmptyList var destinations: [TravelDestinationOut] = []
}

struct TravelDestinationOut: Codable, Hashable {
    var key: String
    var name: String
    @DefaultEmptyString var region: String = ""
    @DefaultEmptyList var vaccines: [TravelVaccineOut] = []
    @DefaultEmptyList var medications: [TravelMedicationOut] = []
    @DefaultEmptyList var advice: [String] = []
}

struct TravelVaccineOut: Codable, Hashable {
    var code: String
    var name: String
    var requirement: String // "required" | "recommended" | "routine"
    @DefaultEmptyString var note: String = ""
}

struct TravelMedicationOut: Codable, Hashable {
    var name: String
    var category: String // "malaria" | "travellers_diarrhoea" | "altitude"
    @DefaultEmptyString var note: String = ""
}

struct ImmunizationCreate: Codable, Hashable {
    var member_id: String
    var vaccine_code: String
    var dose_number: Int?
    var given_on: String?
    var brand: String?
    var lot: String?
    var provider: String?
    var site: String?
    var notes: String?
}

// --- episodes ---------------------------------------------------------------

struct EpisodeOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var started_at: String
    var ended_at: String?
    @DefaultEmptyString var kind: String = "other"
    var severity: Int?
    var notes: String?
    var fields: [String: String]?
}

struct EpisodeCreate: Codable, Hashable {
    var member_id: String
    var started_at: String
    var ended_at: String?
    var kind: String
    var severity: Int?
    var notes: String?
    var fields: [String: String]?
}

struct EpisodeUpdate: Codable, Hashable {
    var started_at: String?
    var ended_at: String?
    var kind: String?
    var severity: Int?
    var notes: String?
}

// --- document measurement extraction --------------------------------------

struct ExtractedMeasurement: Codable, Hashable {
    var metric_type: String
    var value: Double
    var value2: Double?
    var unit: String?
    var label: String
    @DefaultEmptyString var context: String = "" // surrounding line, so the reviewer sees where it came from
    var measured_at: String? // ISO datetime detected on the reading's line, if any
    // Aggregate qualifier ("mean"/"min"/"max"/…): a summary statistic, not a point-in-time
    // reading — badge + default-exclude in the review UI.
    var qualifier: String?
    // Two-reader provenance: "regex" (or nil) is the deterministic parser, "llm" the optional AI
    // second reader, "both" when they agreed. `conflict` names the other reading when they didn't.
    var source: String?
    var confidence: Double?
    var conflict: String?
}

struct DocumentExtract: Codable, Hashable {
    var member_id: String
    @DefaultEmptyString var text_preview: String = ""
    @DefaultEmptyList var candidates: [ExtractedMeasurement] = []
    var extraction_review_version: Int? = nil
}

struct ExtractedLabResult: Codable, Hashable {
    var analyte: String
    var analyte_label: String
    /// Nil when the report prints only a limit: `value_text` ("< 0.5") and `ref_text` hold it.
    var value: Double?
    var unit: String?
    var ref_low: Double?
    var ref_high: Double?
    var value_text: String?
    var ref_text: String?
    /// The report's own marker (nil when none could be read).
    var report_flag: String?
    /// The report prints a range or marker the parser couldn't read: suggest no range.
    var range_unread: Bool?
    @DefaultEmptyString var label: String = ""
    @DefaultEmptyString var context: String = ""
    // Same two-reader provenance as ExtractedMeasurement.
    var source: String?
    var confidence: Double?
    var conflict: String?
}

struct DocumentLabExtract: Codable, Hashable {
    var member_id: String
    @DefaultEmptyString var text_preview: String = ""
    @DefaultEmptyString var panel_type_guess: String = "custom"
    var collected_on: String?
    @DefaultEmptyList var candidates: [ExtractedLabResult] = []
    var extraction_review_version: Int? = nil
}


// Record explanations: public OpenAPI v1. Twin: Android ApiModels.kt.
enum SourceKind: String, Codable, Hashable, CaseIterable { case record, document, lab_panel, supplement }
enum ExplanationReason: String, Codable, Hashable, CaseIterable { case excluded_from_processing, no_readable_text, selection_required, source_changed, provider_unavailable, invalid_model_output, model_context_limit, cancelled }
enum ExplanationRecordType: String, Codable, Hashable, CaseIterable { case condition, medication, allergy, intolerance, procedure, visit, incident, lab_result, immunization, family_history, note }
enum SourceCoverageCompleteness: String, Codable, Hashable, CaseIterable { case complete, partial, unknown }
enum SourceCoverageScope: String, Codable, Hashable, CaseIterable { case structured_record, extracted_text, selected_passages }
enum ExplanationStatementSection: String, Codable, Hashable, CaseIterable { case summary, uncertainty, next_steps, questions, connections }
enum ExplanationCreateMode: String, Codable, Hashable, CaseIterable { case `auto`, basic }
enum ReferenceDefinitionReviewStatus: String, Codable, Hashable, CaseIterable { case clinical_reviewed, product_semantics }
enum ExplanationResultMode: String, Codable, Hashable, CaseIterable { case explanation, basic }
enum ExplanationOutState: String, Codable, Hashable, CaseIterable { case queued, working, ready, basic, historical, stale, failed }
enum CacheStatusOutStatus: String, Codable, Hashable, CaseIterable { case usable, discard }

struct SourceRef: Codable, Hashable {
    var id: String
    var kind: SourceKind
}

struct EvidenceBlock: Codable, Hashable {
    var field_path: String?
    var id: String
    var label: String
    var source: SourceRef
    var text: String
}

struct SourceCoverage: Codable, Hashable {
    var completeness: SourceCoverageCompleteness
    var method: String?
    var pages_read: Int?
    var pages_total: Int?
    var scope: SourceCoverageScope
    @DefaultFalse var text_truncated: Bool
    @DefaultEmptyList var warnings: [String]
}

struct SourceSnapshot: Codable, Hashable {
    var blocks: [EvidenceBlock]
    var canonical: ExplanationObject
    var coverage: SourceCoverage
    var family_id: String
    var member_id: String
    var occurred_on: String?
    var record_type: ExplanationRecordType?
    var revision: String
    var source: SourceRef
    var title: String
}

struct ExplanationStatement: Codable, Hashable {
    var evidence_ids: [String]
    var section: ExplanationStatementSection
    var text: String
}

struct ExplainedTerm: Codable, Hashable {
    var evidence_ids: [String]
    var reference_id: String
    var term: String
}

enum ComparisonReason: String, Codable, Hashable, CaseIterable { case chronology_unknown, chronology_equal, chronology_reversed, incompatible_sources, identity_not_established, ambiguous_match, incompatible_units, partial_coverage, unsupported_numeric_precision, not_recorded_in_selection, text_only }
enum ComparisonItemStatus: String, Codable, Hashable, CaseIterable { case changed, same, cannot_compare }
enum RecordComparisonMethod: String, Codable, Hashable, CaseIterable { case literal_fields_v1 }

struct ComparisonItem: Codable, Hashable {
    var label: String
    var status: ComparisonItemStatus
    var reason: ComparisonReason?
    var left_evidence_ids: [String]
    var right_evidence_ids: [String]
}

struct RecordComparison: Codable, Hashable {
    var method: RecordComparisonMethod
    var items: [ComparisonItem]
}

struct SavedQuestionsUpdate: Codable, Hashable { var indices: [Int] }
struct SavedQuestionsPage: Codable, Hashable {
    var items: [ExplanationOut]
    var next_cursor: String?
}

struct ExplanationCreate: Codable, Hashable {
    @ExplanationDefaultFalse var comparison: Bool
    var block_ids: [String]?
    var mode: ExplanationCreateMode
    @DefaultFalse var refresh: Bool
    @DefaultEmptyList var related_sources: [SourceRef]
    var source: SourceRef
}

struct ReferenceDefinition: Codable, Hashable {
    var definition: String
    var id: String
    var review_status: ReferenceDefinitionReviewStatus
    var reviewed_on: String
    var source_title: String
    var source_url: String?
    var version: String
}

struct GenerationProvenance: Codable, Hashable {
    var evidence_builder_version: String
    var model: String
    var model_revision: String?
    var profile_version: String
    var prompt_version: String
    @DefaultEmptyMap var reference_versions: [String: String]
    var tokenizer_revision: String
}

struct ExplanationResult: Codable, Hashable {
    var comparison: RecordComparison?
    var saved_question_indices: [Int] = []
    var generated_at: String
    @DefaultFalse var historical: Bool
    var mode: ExplanationResultMode
    var provenance: GenerationProvenance?
    var references: [ReferenceDefinition]
    var schema_version: Int
    var sources: [SourceSnapshot]
    var statements: [ExplanationStatement]
    var terms: [ExplainedTerm]
}

struct ExplanationOut: Codable, Hashable, Identifiable {
    var id: String
    var reason: ExplanationReason?
    var result: ExplanationResult?
    var state: ExplanationOutState
}

struct CapabilityOut: Codable, Hashable {
    var available: Bool
    @DefaultTrue var basic_available: Bool
    var max_block_ids: Int
    var max_characters: Int
    var max_related_sources: Int
    var reason: String?
    @DefaultEmptyList var source_kinds: [SourceKind]
}

struct SourcePreviewOut: Codable, Hashable {
    var latest_comparison_result_id: String?
    var latest_historical_result_id: String?
    var latest_result_id: String?
    var reason: ExplanationReason?
    var source: SourceSnapshot?
}

struct CacheStatusOut: Codable, Hashable {
    var id: String
    var status: CacheStatusOutStatus
}

extension ExplanationResult {
    private enum CodingKeys: String, CodingKey { case comparison, saved_question_indices, generated_at, historical, mode, provenance, references, schema_version, sources, statements, terms }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        comparison = try c.decodeIfPresent(RecordComparison.self, forKey: .comparison)
        saved_question_indices = try ExplanationJSONCodec.indices(decoder)
        generated_at = try c.decode(String.self, forKey: .generated_at)
        _historical = try c.decode(DefaultFalse.self, forKey: .historical)
        mode = try c.decode(ExplanationResultMode.self, forKey: .mode)
        provenance = try c.decodeIfPresent(GenerationProvenance.self, forKey: .provenance)
        references = try c.decode([ReferenceDefinition].self, forKey: .references)
        schema_version = try c.decode(Int.self, forKey: .schema_version)
        sources = try c.decode([SourceSnapshot].self, forKey: .sources)
        statements = try c.decode([ExplanationStatement].self, forKey: .statements)
        terms = try c.decode([ExplainedTerm].self, forKey: .terms)
        guard validExplanationResult(self) else { throw ExplanationJSONError.invalid }
    }
}
