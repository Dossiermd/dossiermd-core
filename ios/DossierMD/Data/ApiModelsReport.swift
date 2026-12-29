import Foundation

// Wire models for the DossierMD API — port of android `data/ApiModels.kt` (part 9:
// the assembled physician report bundle, GET .../members/{id}/report).
// Property names are the JSON keys verbatim (snake_case, no CodingKeys).

/// A structured vaccine dose in the report's Immunisations block (the register,
/// not record_type=immunization records).
struct ReportImmunizationItem: Codable, Hashable {
    var vaccine_code: String
    var dose_number: Int?
    var given_on: String?
    var provider: String?
    var lot: String?
}

/// Report "lifestyle" section — smoking + alcohol status ONLY (drug fields and
/// free-text notes never leave through a report, by design).
struct ReportLifestyle: Codable, Hashable {
    var smoking_status: String?
    var smoking_quit_date: String?
    var smoke_free_days: Int?
    var cigarettes_per_day: Double?
    var smoking_years: Double?
    var alcohol_units_per_week: Double?
}

// ── Physician report bundle (GET .../members/{id}/report) ────────────────────────────
// The assembled, decrypted, read-only report. Rendered by the ReportView twin. Sub-DTOs mirror
// app/schemas ReportOut + friends field-by-field; ReportImmunizationItem/ReportLifestyle above.

struct ReportProfile: Codable, Hashable {
    var name: String
    var sex: String?
    var birth_year: Int?
    @DefaultFalse var is_deceased: Bool = false
    var deceased_on: String?
    @DefaultFalse var deceased_on_approximate: Bool = false
    var blood_type: String?
}

struct ReportRecordItem: Codable, Hashable {
    var record_type: String
    var title: String
    var body: String?
    var occurred_on: String?
    var ended_on: String?
    @DefaultFalse var occurred_on_approximate: Bool = false
    @DefaultFalse var is_hereditary: Bool = false
    var details: [String: JSONValue]? // type-specific (allergy reaction/severity, med dose…)
    // Optional on old payloads (read as day when occurred_on is set, else unknown).
    var date_precision: String?
    var occurred_year: Int?
}

struct ReportMeasurementItem: Codable, Hashable {
    var original_unit: String?
    var canonical_value: Double?
    var canonical_value2: Double?
    var canonical_unit: String?
    var canonical_status: String?
    var canonical_version: Int?
    var metric_type: String
    var custom_metric: String?
    var unit: String?
    var measured_at: String
    var value: Double?
    var value2: Double?
    /// False: another source supplies that day's total (ADR-0076). nil on an older server.
    var counted_in_day_total: Bool? = nil
}

struct ReportLabResultItem: Codable, Hashable {
    var analyte: String
    var value: Double?
    var value_text: String?
    var unit: String?
    var ref_low: Double?
    var ref_high: Double?
    var flag: String?
    var ref_source: String?
}

struct ReportLabPanelItem: Codable, Hashable {
    var panel_type: String
    var panel_name: String
    var collected_on: String
    @DefaultFalse var fasting: Bool = false
    @DefaultEmptyList var results: [ReportLabResultItem] = []
}

struct HereditaryRiskItem: Codable, Hashable {
    var title: String
    var relative_id: String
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

struct ReportSupplementItem: Codable, Hashable {
    var name: String
    var brand: String?
    var dose: String?
    var dose_unit: String?
    var form: String?
    var frequency: String?
    var intake_timing: String?
    @DefaultEmptyString var kind: String = "supplement"
    var route: String?
    var prescriber: String?
}

struct ReportFoodItem: Codable, Hashable {
    var meal: String
    var name: String
    var calories: Double?
    var protein_g: Double?
    var carbs_g: Double?
    var fat_g: Double?
    // Provenance travels with the row: someone OTHER than the patient reads this report.
    @DefaultEmptyString var source: String = "manual"
    @DefaultFalse var estimated: Bool = false
}

struct ReportNutritionDay: Codable, Hashable {
    var day: String
    @DefaultZeroDouble var estimated_share: Double = 0.0
    @DefaultEmptyList var entries: [ReportFoodItem] = []
    var total_calories: Double?
    var total_protein_g: Double?
    var total_carbs_g: Double?
    var total_fat_g: Double?
    // This day's FOOD-only nutrient totals + reference metadata; nil on old reports.
    var nutrient_interpretation: FoodNutrientInterpretationOut? = nil
}

// MARK: - Food-only nutrient reference metadata (report + hub)
// The server's population is always unknown; clients compare day totals locally only after an
// explicit general-adult choice (Screens/NutrientsCard.swift FoodNutrientReference).

struct NutrientUpperReferenceOut: Codable, Hashable {
    var key: String
    var amount: Double?
    var unit: String
    var min_age: Int
    var max_age: Int?
    var population: String
    var source: String
    var source_url: String
    var scope: String
    var form: String?
    var availability: String
    var version: String
}

struct UpperLimitAssessmentOut: Codable, Hashable {
    var status: String
    var amount: Double?
    var reference: NutrientUpperReferenceOut?
    var basis: String
    var reason: String
}

struct FoodNutrientDayOut: Codable, Hashable {
    var day: String
    @DefaultEmptyMap var nutrients: [String: Double] = [:]
    var assessments: [String: UpperLimitAssessmentOut]? = nil
}

struct FoodNutrientInterpretationOut: Codable, Hashable {
    var basis: String? = "food_only"
    var reference_version: String
    @DefaultEmptyList var references: [NutrientUpperReferenceOut] = []
    @DefaultEmptyList var days: [FoodNutrientDayOut] = []
    @DefaultTrue var complete: Bool = true
}

struct ReportWorkoutExerciseItem: Codable, Hashable {
    var name: String
    @DefaultEmptyList var sets: [String] = []
}

struct ReportWorkoutItem: Codable, Hashable {
    var performed_on: String
    var activity_type: String
    var title: String?
    var duration_minutes: Int?
    var duration_seconds: Double? = nil
    var distance_km: Double?
    @DefaultEmptyList var exercises: [ReportWorkoutExerciseItem] = []
}

struct ReportSleepNight: Codable, Hashable {
    var night_of: String
    var duration_min: Double?
    var quality: Int?
    var awakenings: Int?
    var duration_basis: String? = nil
    var in_bed_min: Double? = nil
    var legacy_duration_min: Double? = nil
}

struct ReportSleepSummary: Codable, Hashable {
    var nights_logged: Int
    var avg_duration_min: Double?
    var avg_quality: Double?
    @DefaultEmptyList var nights: [ReportSleepNight] = []
    var eligible_nights: Int? = nil
    var avg_in_bed_min: Double? = nil
    var in_bed_nights: Int? = nil
}

struct ReportAssessmentItem: Codable, Hashable {
    var questionnaire_key: String
    var label: String
    var taken_on: String
    var score: Int
    var max_score: Int
    var severity: String?
    var interpretation: String?
}

struct ReportDocumentItem: Codable, Hashable {
    var filename: String
    var document_type: String
    var document_date: String?
    @DefaultZeroInt var size_bytes: Int = 0
    var display_name: String? = nil
}

struct ReportCycleSummary: Codable, Hashable {
    var logged_days: Int
    var last_period_start: String?
    var avg_cycle_length: Int?
    var avg_period_length: Int?
    var regularity: String?
    @DefaultEmptyList var recent_period_starts: [String] = []
    @DefaultEmptyList var recent_symptoms: [String] = []
}

struct ReportTriggerFinding: Codable, Hashable {
    var feature: String
    var label: String
    var tier: String
    var odds_ratio: Double?
    var ci_low: Double?
    var ci_high: Double?
    var direction: String
    var before: Double?
    var after: Double?
    var delta: Double?
}

struct ReportTriggerPack: Codable, Hashable {
    var pack: String
    var label: String
    var status: String
    @DefaultEmptyString var mode: String = "case_crossover"
    @DefaultZeroInt var attacks_logged: Int = 0
    @DefaultZeroInt var attacks_needed: Int = 0
    @DefaultZeroInt var window_days: Int = 0
    @DefaultEmptyString var disclaimer: String = ""
    @DefaultEmptyList var findings: [ReportTriggerFinding] = []
    var change_label: String?
    /// Metrics left out because they had too many readings, by series key ("steps", "other:mood").
    @DefaultEmptyList var features_unavailable: [String] = []
}

struct MeasurementWindowOut: Codable, Hashable {
    var start: String?
    var end_exclusive: String?
    var tz: String
    var assumed_utc: Bool
}
struct MeasurementWindowErrorOut: Codable, Hashable {
    var code: String
    var message: String
}
struct MeasurementWindowErrorResponse: Codable, Hashable {
    var detail: MeasurementWindowErrorOut
}

// TWIN: Android ApiModels.kt ReportTreatmentItem.
struct ReportTreatmentItem: Codable, Hashable {
    var regimen: String
    var status: String
    var started_on: String
    var cycle_length_days: Int
    var cycles_planned: Int?
    var current_cycle: Int?
    var notes: String?
}

struct ReportOut: Codable, Hashable {
    @DefaultZeroInt var measurement_excluded_unconvertible: Int = 0
    var measurement_unavailable_reason: String?
    var measurement_window: MeasurementWindowOut?
    var member_name: String
    var generated_at: String
    var expires_at: String
    @DefaultEmptyList var sections: [String] = []
    var window_days: Int?
    var profile: ReportProfile?
    @DefaultEmptyList var records: [ReportRecordItem] = []
    @DefaultEmptyList var measurements: [ReportMeasurementItem] = []
    @DefaultEmptyList var labs: [ReportLabPanelItem] = []
    @DefaultEmptyList var immunizations: [ReportImmunizationItem] = []
    @DefaultEmptyList var hereditary: [HereditaryRiskItem] = []
    @DefaultEmptyList var supplements: [ReportSupplementItem] = []
    // The reviewed scope arrives whole; absent from older servers.
    @DefaultEmptyList var treatments: [ReportTreatmentItem] = []
    var lifestyle: ReportLifestyle?
    @DefaultEmptyList var nutrition: [ReportNutritionDay] = []
    @DefaultEmptyList var exercise: [ReportWorkoutItem] = []
    var sleep: ReportSleepSummary?
    @DefaultEmptyList var assessments: [ReportAssessmentItem] = []
    @DefaultEmptyList var documents: [ReportDocumentItem] = []
    var cycle: ReportCycleSummary?
    @DefaultEmptyList var triggers: [ReportTriggerPack] = []
    // A hub report's HubShareOut, kept opaque (iOS renders no hub body — the
    // review reads only its title and that it is present, so a hub preview never reads as empty).
    var hub: JSONValue? = nil
    // Art. 50 disclosure shown above the food diary; empty when nothing was estimated.
    @DefaultEmptyString var nutrition_note: String = ""
    // TWIN: Android ApiModels.kt; absent on older servers/vault snapshots.
    @DefaultEmptyList var measurement_summaries: [SeriesSummaryOut] = []
    // False for a report with BMI readings of someone under 18. The phones show no BMI category.
    @DefaultTrue var adult_bmi_bands: Bool = true
}
