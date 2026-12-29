import Foundation

// Wire models for the DossierMD API — port of android `data/ApiModels.kt` (part 2:
// measurements / metric ranges / dose log / chart annotations / health sources /
// trigger-finder / stand test / daily check-ins / server-pulled integrations).
// Property names are the JSON keys verbatim (snake_case, no CodingKeys).

struct MeasurementCreate: Codable, Hashable {
    var member_id: String
    var metric_type: String
    var value: Double
    var value2: Double?
    var unit: String?
    var measured_at: String? // ISO-8601; omit -> server uses now
    @DefaultEmptyString var source: String = "health_app"
    // Originating app under the integration (HealthKit writer: Fitbit / Samsung Health / …).
    var source_app: String?
    var custom_metric: String?
    var notes: String? = nil
    // The document this reading was read from (document review only).
    var document_id: String? = nil
    // Replace a same-(member,metric,time) reading instead of duplicating (re-import).
    @DefaultFalse var overwrite: Bool = false
    // The local day a running total counts (batch uploads): `overwrite` replaces that day's total.
    var total_day: String? = nil
}

// TWIN: Android data/ApiModels.kt. A replay never supplies reading values.
// Twin: Android data/ApiModels.kt; queue marker in the generated contract.
struct IdempotentReplayOut: Codable, Hashable {
    var id: String
    var idempotent_replay: Bool
}

struct MeasurementCreateReplayOut: Codable, Hashable {
    var id: String
    var idempotent_replay: Bool
}

// TWIN: Android CreateReceipt. Strict acknowledgement projection, never a read DTO.
struct CreateReceipt: Codable, Hashable {
    let id: String
    let idempotent_replay: Bool
    init(from decoder: Decoder) throws {
        let fields = try [String: JSONValue](from: decoder)
        guard case let .string(value)? = fields["id"], !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "Create response was not confirmed"))
        }
        id = value
        if let flag = fields["idempotent_replay"] {
            guard case let .bool(replay) = flag else {
                throw DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "Create response was not confirmed"))
            }
            idempotent_replay = replay
        } else { idempotent_replay = false }
    }
    func verifiedId() throws -> String { id }
}
typealias MeasurementCreateReceipt = CreateReceipt

struct MeasurementOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var metric_type: String
    var unit: String?
    var measured_at: String
    var value: Double
    var value2: Double?
    var notes: String?
    @DefaultEmptyString var source: String = "manual"
    // The registered source this reading came through, with its friendly label
    // ("iPhone · HealthKit", a CSV's name…); null for manual entry.
    var source_id: String?
    var source_label: String?
    // The originating app under the integration ("Fitbit", "Samsung Health"…); null otherwise.
    var source_app: String?
    // The document this reading was read from; nil for every other reading.
    var document_id: String? = nil
    var custom_metric: String?
    // TWIN: Android ApiModels.kt / web types.ts. GET readers hydrate canonical fields; write receipts may omit them;
    // strings remain forward tolerant for future conversion states.
    var original_unit: String?
    var canonical_value: Double? = nil
    var canonical_value2: Double? = nil
    var canonical_unit: String? = nil
    var canonical_status: String? = nil
    var canonical_version: Int? = nil
}

/// Which series a person has, from the last 90 days. `complete`: every reading of them; else each
/// series' first and newest readings, its newest in each unit, and the body measurements left out
/// of calculations. TWIN: Android ApiModels.kt.
struct MeasurementIndexOut: Codable, Hashable {
    @DefaultFalse var complete: Bool = false
    @DefaultEmptyList var readings: [MeasurementOut] = []
}

/// One rollup bucket (wide-window chart shape). Every figure is EXACT for the bucket, nothing
/// is sampled: `min`/`max` are the bucket's true extremes, so a bucketed chart can show the
/// full range and never hide an excursion behind a mean.
struct MeasurementDailyOut: Codable, Hashable {
    var member_id: String
    var metric_type: String
    var custom_metric: String?
    var day: String
    // "day" (whole-day bucket, hour = -1) or "hour" (hour = 0–23 UTC).
    var grain: String?
    var hour: Int?
    @DefaultZeroInt var count: Int = 0
    @DefaultZeroInt var n_total: Int = 0
    @DefaultZeroInt var excluded_unconvertible: Int = 0
    var canonical_version: Int?
    var unavailable_reason: String?
    var input_units: [String: Int]?
    var original_units: [String: Int]?
    var mean: Double?
    var min: Double?
    var max: Double?
    var first: Double?
    var last: Double?
    var total: Double? // the bucket's SUM (cumulative metrics)
    var sd: Double? // POPULATION sd
    var sd_sample: Double?
    var min_at: String?
    var max_at: String?
    var unit: String? // modal unit of the bucket's readings
    // The bucket mixed units (e.g. lb and kg): do NOT unit-convert it — fall back to raw.
    @DefaultFalse var mixed_units: Bool = false
    @DefaultEmptyList var sources: [String] = []
    var value2_mean: Double?
    var value2_min: Double?
    var value2_max: Double?
    var value2_first: Double?
    var value2_last: Double?
    var value2_count: Int?
    var value2_sd: Double?
}

/// How much of the rollup cache is built for this unit. `complete == false` (missing or being
/// rebuilt after a restore/import/upgrade) means NO aggregate chart may be rendered;
/// `truncated == true` means the oldest buckets were dropped — say so, never imply the history
/// is complete. Gate on it with `canRenderBuckets` (UI/Rollup.swift).
struct RollupCoverage: Codable, Hashable {
    @DefaultZeroInt var version: Int = 0
    @DefaultFalse var complete: Bool = false
    @DefaultFalse var rebuilding: Bool = false
    var built_through: String?
    var built_at: String?
    @DefaultFalse var truncated: Bool = false
}

/// The `/measurements/daily` envelope — buckets plus the coverage they were served from.
struct MeasurementDailyResponse: Codable, Hashable {
    var coverage: RollupCoverage
    @DefaultEmptyList var days: [MeasurementDailyOut] = []
}

/// Full nullable summary contract, with defaults for older three-key vault responses.
// TWIN: Android data/ApiModels.kt; legacy subset and full nullable summary.
struct HistogramBin: Codable, Hashable {
    @DefaultZeroInt var count: Int = 0
    var hi: Double
    var lo: Double
}

struct BandStat: Codable, Hashable {
    @DefaultZeroInt var count: Int = 0
    var hi: Double?
    var lo: Double?
    var seconds: Double
    @DefaultFalse var hi_inclusive: Bool = false
    var key: String?
    @DefaultFalse var lo_inclusive: Bool = false
    var unit: String?
}

struct HourStat: Codable, Hashable {
    @DefaultZeroInt var hour: Int = 0
    var mean: Double
    @DefaultZeroInt var n: Int = 0
}

struct WeekdayStat: Codable, Hashable {
    var mean: Double
    @DefaultZeroInt var n: Int = 0
    @DefaultZeroInt var weekday: Int = 0
}

struct PairedSummary: Codable, Hashable {
    @DefaultEmptyList var by_hour: [HourStat] = []
    @DefaultEmptyList var by_weekday: [WeekdayStat] = []
    var first: Double
    @DefaultEmptyList var histogram: [HistogramBin] = []
    var last: Double
    var max: Double
    var mean: Double
    var median: Double?
    var min: Double
    @DefaultZeroInt var n: Int = 0
    var p25: Double?
    var p75: Double?
    var sd: Double?
    var sd_population: Double?
    var counts: RangeCountsOut?
    var percentages: RangePercentagesOut?
    @CodableDefault<SummaryUnavailableSource> var range_method: String = "unavailable"
    var trend: SummaryTrendOut?
}

struct AgpSlot: Codable, Hashable {
    @DefaultZeroInt var days_observed: Int = 0
    @DefaultZeroInt var from_minute: Int = 0
    @DefaultZeroInt var n: Int = 0
    var p25: Double?
    var p5: Double?
    var p50: Double?
    var p75: Double?
    var p95: Double?
    @DefaultZeroInt var slot: Int = 0
    @DefaultZeroInt var to_minute: Int = 0
}

struct SeriesSummaryOut: Codable, Hashable {
    var metric_type: String
    var custom_metric: String?
    @DefaultZeroInt var n: Int = 0
    @DefaultEmptyList var bands: [BandStat] = []
    @DefaultEmptyList var by_hour: [HourStat] = []
    @DefaultEmptyList var by_weekday: [WeekdayStat] = []
    var canonical_version: Int?
    var end: String?
    @DefaultZeroInt var excluded_unconvertible: Int = 0
    var first: Double?
    @DefaultEmptyList var histogram: [HistogramBin] = []
    var last: Double?
    var max: Double?
    var mean: Double?
    var median: Double?
    var min: Double?
    @DefaultFalse var mixed_units: Bool = false
    @DefaultZeroInt var n_total: Int = 0
    var p25: Double?
    var p75: Double?
    @DefaultEmptyList var profile: [AgpSlot] = []
    var sd: Double?
    var sd_population: Double?
    var start: String?
    var unavailable_reason: String?
    var unit: String?
    var value2: PairedSummary?
    @DefaultZeroInt var analytics_count: Int = 0
    @CodableDefault<SummaryHiddenSource> var analytics_tier: String = "hidden"
    @DefaultFalse var assumed_utc: Bool = false
    var bp_below_stage1: BpBelowStage1Out?
    @DefaultFalse var complete: Bool = false
    @DefaultEmptyMap var consensus_distributions: [String: ConsensusDistributionOut] = [:]
    var counts: RangeCountsOut?
    @DefaultZeroDouble var covered_seconds: Double = 0
    var daily_totals: DailyTotalsSummaryOut?
    var generated_at: String?
    var glucose_estimates: GlucoseEstimatesOut?
    @CodableDefault<SummaryPerReadingSource> var histogram_basis: String = "per_reading"
    var latest: LatestReadingOut?
    @DefaultFalse var latest_observation_excluded: Bool = false
    var member_id: String?
    @CodableDefault<SummaryPerReadingSource> var patterns_basis: String = "per_reading"
    var percentages: RangePercentagesOut?
    var policy_version: Int?
    var primary_counts: RangeCountsOut?
    var primary_percentages: RangePercentagesOut?
    @DefaultEmptyList var prompts: [TargetPromptOut] = []
    @CodableDefault<SummaryUnavailableSource> var range_method: String = "unavailable"
    var resolved_range: ResolvedRangeOut?
    // What the server SUGGESTS where the person has set no range of their own (label `General reference`
    // / `Condition-based target`); nil in egress modes and from an older server. Never judged against.
    var suggested_range: ResolvedRangeOut?
    @DefaultEmptyList var suppressed: [SuppressionOut] = []
    var trend: SummaryTrendOut?
    @CodableDefault<SummaryUTCSource> var tz: String = "UTC"
    var urgency: MeasurementUrgencyOut?
    @DefaultEmptyList var verdicts: [MeasurementVerdictOut] = []
    var window_end_exclusive: String?
    var window_start: String?
}

// TWIN: Android data/ApiModels.kt. String keys tolerate future policy values.
// CodableDefault uses decodeIfPresent: absent fields keep the server default.
enum SummaryConsensusLabelSource: CodableDefaultSource { static var defaultValue: String { "Consensus bands" } }
enum SummaryDailyTotalSource: CodableDefaultSource { static var defaultValue: String { "daily_total" } }
enum SummaryEstimateNoteSource: CodableDefaultSource { static var defaultValue: String { "Estimate from logged readings" } }
enum SummaryGuidanceVersionSource: CodableDefaultSource { static var defaultValue: Int { 1 } }
enum SummaryHiddenSource: CodableDefaultSource { static var defaultValue: String { "hidden" } }
enum SummaryLatestReadingSource: CodableDefaultSource { static var defaultValue: String { "latest_reading" } }
enum SummaryNoneSource: CodableDefaultSource { static var defaultValue: String { "none" } }
enum SummaryPerReadingSource: CodableDefaultSource { static var defaultValue: String { "per_reading" } }
enum SummaryTargetActionSource: CodableDefaultSource { static var defaultValue: String { "edit_metric_range" } }
enum SummaryTargetCodeSource: CodableDefaultSource { static var defaultValue: String { "set_personal_bp_target" } }
enum SummaryTargetTextSource: CodableDefaultSource { static var defaultValue: String { "Set a personal blood pressure target with your clinician." } }
enum SummaryUTCSource: CodableDefaultSource { static var defaultValue: String { "UTC" } }
enum SummaryUnavailableSource: CodableDefaultSource { static var defaultValue: String { "unavailable" } }
enum SummaryUrgentResultSource: CodableDefaultSource { static var defaultValue: String { "urgent_result" } }

struct BpBelowStage1Out: Codable, Hashable {
    var denominator: Int
    var numerator: Int
    var percentage: Double?
}

struct ConsensusDistributionOut: Codable, Hashable {
    var bands: [BandStat]
    var covered_seconds: Double
    var denominator: Double
    var denominator_unit: String
    @CodableDefault<SummaryConsensusLabelSource> var label: String = "Consensus bands"
    var percentages: [Double]?
    var range_method: String
    var unit: String
}

struct DailyTotalsSummaryOut: Codable, Hashable {
    @CodableDefault<SummaryDailyTotalSource> var basis: String = "daily_total"
    @DefaultEmptyList var by_weekday: [WeekdayStat] = []
    var days_logged: Int
    var first: Double
    @DefaultEmptyList var histogram: [HistogramBin] = []
    var last: Double
    var max: Double
    var mean: Double
    var median: Double?
    var min: Double
    var p25: Double?
    var p75: Double?
    var sd: Double?
    var sd_population: Double?
    var total: Double
}

struct GlucoseEstimatesOut: Codable, Hashable {
    @CodableDefault<SummaryEstimateNoteSource> var coverage_note: String = "Estimate from logged readings"
    var cv_population_percent: Double?
    var gmi_percent: Double?
    var observed_days: Int
}

struct LatestReadingOut: Codable, Hashable {
    var id: String
    var measured_at: String
    var value: Double
    var value2: Double?
}

struct MeasurementUrgencyOut: Codable, Hashable {
    @CodableDefault<SummaryLatestReadingSource> var basis: String = "latest_reading"
    @CodableDefault<SummaryUrgentResultSource> var guidance_key: String = "urgent_result"
    @CodableDefault<SummaryGuidanceVersionSource> var guidance_version: Int = 1
    var observation_id: String
    var observed_at: String
    var trigger: String
    var value: Double?
    var value2: Double?
}

struct MeasurementVerdictOut: Codable, Hashable {
    var basis: String
    var code: String
    var method: String
    var observation_id: String?
    var observed_at: String?
    var severity: String
    var value: Double?
    var value2: Double?
    var window_end_exclusive: String?
    var window_start: String?
}

struct RangeCountsOut: Codable, Hashable {
    var above: Int
    var basis: String
    var below: Int
    var denominator: Int
    var within: Int
}

struct RangePercentagesOut: Codable, Hashable {
    var above: Double
    var below: Double
    var denominator: Double
    var denominator_unit: String
    var within: Double
}

struct RangeSourcesOut: Codable, Hashable {
    @CodableDefault<SummaryNoneSource> var high: String = "none"
    @CodableDefault<SummaryNoneSource> var low: String = "none"
    @CodableDefault<SummaryNoneSource> var target: String = "none"
    @CodableDefault<SummaryNoneSource> var value2_high: String = "none"
    @CodableDefault<SummaryNoneSource> var value2_low: String = "none"
}

// ↔ Python/Android RangeStatesOut: missing metadata must not imply open bounds.
struct RangeStatesOut: Codable, Hashable {
    @CodableDefault<SummaryUnavailableSource> var high: String = "unavailable"
    @CodableDefault<SummaryUnavailableSource> var low: String = "unavailable"
    @CodableDefault<SummaryUnavailableSource> var target: String = "unavailable"
    @CodableDefault<SummaryUnavailableSource> var value2_high: String = "unavailable"
    @CodableDefault<SummaryUnavailableSource> var value2_low: String = "unavailable"
}

enum SummaryRangeStatesSource: CodableDefaultSource { static var defaultValue: RangeStatesOut { RangeStatesOut() } }

struct ResolvedRangeOut: Codable, Hashable {
    @DefaultFalse var hi2_inclusive: Bool = false
    @DefaultFalse var hi_inclusive: Bool = false
    var high: Double?
    var label: String
    @DefaultFalse var lo2_inclusive: Bool = false
    @DefaultFalse var lo_inclusive: Bool = false
    var low: Double?
    var sources: RangeSourcesOut
    @CodableDefault<SummaryRangeStatesSource> var states: RangeStatesOut = RangeStatesOut()
    var target: Double?
    var unit: String?
    var value2_high: Double?
    var value2_low: Double?
}

struct SummaryTrendOut: Codable, Hashable {
    var basis: String
    var delta: Double
    var newer_count: Int
    var older_count: Int
}

struct SuppressionOut: Codable, Hashable {
    var component: String?
    var feature: String
    var message: String?
    var reason: String
}

struct TargetPromptOut: Codable, Hashable {
    @CodableDefault<SummaryTargetActionSource> var action: String = "edit_metric_range"
    @CodableDefault<SummaryTargetCodeSource> var code: String = "set_personal_bp_target"
    @CodableDefault<SummaryTargetTextSource> var text: String = "Set a personal blood pressure target with your clinician."
}

// Per-person reference range for a metric (Tier-0). Unset metrics fall back to the
// client's built-in defaults (metricNormalRange). Mirrors backend MetricRangeOut.
struct MetricRangeOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var metric_type: String
    var custom_metric: String?
    var unit: String?
    var low: Double?
    var high: Double?
    var target: Double?
    // The band for a paired metric's SECOND value (BP diastolic). Mirrors backend
    // MetricRangeOut.value2_low / Android MetricRangeOut.
    var value2_low: Double?
    var value2_high: Double?
    @DefaultFalse var favorite: Bool = false // pinned into the person's sparklines
}

// Toggle whether a metric series is pinned into the sparklines (separate from the band upsert).
struct MetricRangeFavorite: Codable, Hashable {
    var member_id: String
    var metric_type: String
    var custom_metric: String?
    var favorite: Bool
}

struct MetricRangeUpsert: Codable, Hashable {
    var member_id: String
    var metric_type: String
    var custom_metric: String?
    var unit: String?
    var low: Double?
    var high: Double?
    var target: Double?
    // Paired metrics (BP) carry a second band for the diastolic series. Omitting it CLEARS the
    // stored band (the PUT replaces).
    var value2_low: Double?
    var value2_high: Double?
}

// Ad-hoc dose log (insulin units, one-off meds). Tier-1 name/amount/unit/notes.
struct DoseLogOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var taken_at: String
    var kind: String
    @DefaultEmptyString var source: String = "manual"
    var name: String
    var amount: Double?
    var unit: String?
    var notes: String?
}

struct DoseLogCreate: Codable, Hashable {
    var member_id: String
    var name: String
    var amount: Double?
    var unit: String?
    @DefaultEmptyString var kind: String = "other"
    var notes: String?
    var taken_at: String?
    @DefaultEmptyString var source: String = "manual"
}

// --- trigger / pattern-finder (care hub) ---
// The analysis + check-in DTOs mirror the OpenAPI schemas; the condition-pack CATALOG is a
// plain-dict endpoint (no generated schema) so it's hand-declared here to mirror
// app/services/condition_pack_catalog.py. The engine (odds ratios, FDR, tiers) is
// authoritative server-side. TWIN: web `web/src/lib/triggers.ts`.
struct TriggerFindingOut: Codable, Hashable {
    var feature: String
    var label: String
    var direction: String
    var tier: String
    var odds_ratio: Double?
    var ci_low: Double?
    var ci_high: Double?
    var p_value: Double?
    @DefaultZeroInt var n_case_exposed: Int = 0
    @DefaultZeroInt var n_attacks_with_data: Int = 0
    // Interrupted-time-series (analysis_mode="interrupted_time_series"): mean before vs after.
    var before: Double?
    var after: Double?
    var delta: Double?
}

struct TriggerAnalysisOut: Codable, Hashable {
    @DefaultZeroInt var measurement_excluded_unconvertible: Int = 0
    var pack: String
    var status: String
    // "case_crossover" (odds ratios) | "interrupted_time_series" (before/after).
    @DefaultEmptyString var mode: String = "case_crossover"
    var attacks_logged: Int
    var attacks_needed: Int
    var window_days: Int
    @DefaultEmptyList var findings: [TriggerFindingOut] = []
    // ITS only: the change point analysed + a short label.
    var change_at: String?
    var change_label: String?
    /// Metrics left out because they had too many readings, by series key ("steps", "other:mood").
    @DefaultEmptyList var features_unavailable: [String] = []
}

struct DailyCheckinOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var logged_on: String
    var stress: Int?
    @DefaultEmptyMap var toggles: [String: Bool] = [:]
    var notes: String?
}

struct DailyCheckinCreate: Codable, Hashable {
    var member_id: String
    var logged_on: String
    var stress: Int?
    @DefaultEmptyMap var toggles: [String: Bool] = [:]
    var notes: String?
}

// --- POTS active-stand test (orthostatic HR-rise evidence pack) ---
// Mirrors the OpenAPI StandTest* / Orthostatic* schemas. Deltas/summary are computed
// authoritatively server-side. TWIN: web `components/StandTestPanel.tsx`.
struct StandTestReading: Codable, Hashable {
    var minute: Int
    var hr: Int
}

struct StandTestCreate: Codable, Hashable {
    var member_id: String
    var taken_at: String
    var supine_hr: Int
    @DefaultEmptyList var readings: [StandTestReading] = []
    @DefaultEmptyList var symptoms: [String] = []
    @DefaultFalse var salt: Bool = false
    @DefaultFalse var fluids: Bool = false
    var notes: String?
}

struct StandTestOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var taken_at: String
    var supine_hr: Int?
    @DefaultEmptyList var readings: [StandTestReading] = []
    @DefaultEmptyList var symptoms: [String] = []
    @DefaultFalse var salt: Bool = false
    @DefaultFalse var fluids: Bool = false
    var notes: String?
    var peak_delta: Int?
    var sustained_delta: Int?
}

struct OrthostaticTrendPoint: Codable, Hashable {
    var date: String
    var peak_delta: Double
}

struct OrthostaticSummaryOut: Codable, Hashable {
    @DefaultZeroInt var count: Int = 0
    @DefaultZeroInt var threshold: Int = 30
    var avg_peak_delta: Double?
    var max_peak_delta: Double?
    var latest_peak_delta: Double?
    var pct_meeting_threshold: Double?
    @DefaultEmptyList var trend: [OrthostaticTrendPoint] = []
}

// The condition-pack catalog (Tier-0 reference; a plain-dict endpoint, hand-written like the
// food/condition catalogs). Mirrors app/services/condition_pack_catalog.py.
struct PackCheckinField: Codable, Hashable {
    var key: String
    var label: String
    var kind: String // "scale" | "toggle"
}

struct PackFeatureDef: Codable, Hashable {
    var key: String
    var label: String
    var source: String
    var kind: String // "continuous" | "binary"
    var direction: String // "low" | "high" | "present"
    var metric: String?
    var percentile: Double?
}

struct ConditionPackDef: Codable, Hashable {
    var key: String
    var label: String
    @DefaultEmptyList var symptom_kinds: [String] = []
    @DefaultEmptyList var checkin_fields: [PackCheckinField] = []
    @DefaultEmptyList var features: [PackFeatureDef] = []
    @DefaultEmptyList var lag_days: [Int] = []
    @DefaultZeroInt var min_attacks: Int = 0
    @DefaultEmptyString var analysis_mode: String = ""
    @DefaultEmptyString var disclaimer: String = ""
}

struct ConditionPackCatalog: Codable, Hashable {
    @DefaultEmptyList var packs: [ConditionPackDef] = []
}

// --- measurement annotations + health sources + import/batch --------------

// Timeline note on a metric's chart.
struct MeasurementAnnotationOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var metric_type: String
    var custom_metric: String?
    var at: String
    var note: String
}

struct MeasurementAnnotationCreate: Codable, Hashable {
    var member_id: String
    var metric_type: String
    var custom_metric: String?
    var at: String
    var note: String
}

struct HealthSourceCreate: Codable, Hashable {
    var member_id: String
    @DefaultEmptyString var kind: String = "google_health"
    var label: String
    var external_id: String?
}

struct HealthSourceOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var kind: String
    var label: String
    var external_id: String?
    var last_synced_at: String?
    @DefaultZeroInt var reading_count: Int = 0
}

struct MeasurementImportResult: Codable, Hashable {
    @DefaultZeroInt var created: Int = 0
    @DefaultZeroInt var skipped: Int = 0
    @DefaultEmptyList var errors: [String] = []
    var issues: [ImportIssue]?
    @DefaultZeroInt var duplicates: Int = 0
    @DefaultEmptyList var rejected: [ImportRejection] = []
    @DefaultEmptyMap var normalised_units: [String: String] = [:]
}

/// Twin: Android data/ApiModels.kt; generated web Schemas["ImportIssue"].
struct ImportIssue: Codable, Hashable {
    var row: Int?
    var column: String?
    var code: String
    var value: String?
    var message: String
}

/// One reading the import declined, and why — so "N imported" stops being the whole story.
/// Twin: android `data/ApiModels.kt` `ImportRejection`.
struct ImportRejection: Codable, Hashable {
    var metric: String?
    var value: Double?
    var unit: String?
    var measured_at: String?
    var reason: String
}

/// Server-owned ceilings, echoed to the client so no client hardcodes a promise. Both row
/// caps and the body cap travel in the payload rather than into three copies of a string.
struct ImportLimits: Codable, Hashable {
    @DefaultZeroInt var max_import_rows: Int = 0
    @DefaultZeroInt var max_parse_rows: Int = 0
    @DefaultZeroInt var max_upload_mb: Int = 0
}

/// One metric series inside a staged import: how many, over what range, in what unit. The
/// unit is the CANONICAL one, so a lb/kg mis-parse is visible BEFORE commit.
struct ImportSeriesSummary: Codable, Hashable {
    var metric_type: String
    var custom_metric: String?
    var label: String
    var unit: String?
    @DefaultZeroInt var count: Int = 0
    @DefaultZeroDouble var min_value: Double = 0
    @DefaultZeroDouble var max_value: Double = 0
    var first_at: String
    var last_at: String
    var min_value2: Double?
    var max_value2: Double?
    var value2_count: Int?
}

/// A dry run: what committing this file WOULD do. Nothing has been written yet — the samples
/// sit on a `pending` ImportRun until the commit call. `staged` is "would be written";
/// `created` (on `ImportRunOut`) is "was written" — deliberately different names.
struct ImportPreviewOut: Codable, Hashable, Identifiable {
    /// iOS-local conformance for `.sheet(item:)` — NOT a wire field. The Android twin has no
    /// such requirement (Compose keys the sheet by hand).
    var id: String { run_id }
    var run_id: String
    var member_id: String
    var format: String
    var detection: String
    var filename: String
    @DefaultZeroInt var rows: Int = 0
    @DefaultZeroInt var staged: Int = 0
    @DefaultZeroInt var duplicates: Int = 0
    @DefaultZeroInt var skipped: Int = 0
    @DefaultZeroInt var truncated: Int = 0
    @DefaultEmptyList var rejected: [ImportRejection] = []
    @DefaultEmptyMap var normalised_units: [String: String] = [:]
    var span_start: String?
    var span_end: String?
    @DefaultEmptyList var series: [ImportSeriesSummary] = []
    @DefaultEmptyList var warnings: [String] = []
    @DefaultEmptyList var errors: [String] = []
    var limits: ImportLimits
    var expires_at: String
    var issues: [ImportIssue]?
}

/// One row of import history — Tier-0 only, listable without opening the crypto boundary.
struct ImportRunOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var format: String
    var filename: String
    var status: String
    @DefaultZeroInt var rows: Int = 0
    @DefaultZeroInt var created: Int = 0
    @DefaultZeroInt var duplicates: Int = 0
    @DefaultZeroInt var skipped: Int = 0
    @DefaultZeroInt var truncated: Int = 0
    @DefaultZeroInt var rejected_count: Int = 0
    var source_id: String?
    var created_at: String
    var completed_at: String?
}

/// The history list plus the ceilings, so the Import data screen can state "up to 25 MB"
/// before any file exists without a second round trip.
struct ImportRunListOut: Codable, Hashable {
    @DefaultEmptyList var runs: [ImportRunOut] = []
    var limits: ImportLimits
}

struct MeasurementBatch: Codable, Hashable {
    @DefaultEmptyString var source: String = "health_app"
    var source_id: String?
    /// Leave out what is already stored, whoever sent it, instead of adding it again. Needs the family's keys.
    @DefaultFalse var keep_stored: Bool = false
    var measurements: [MeasurementCreate]
}

/// The counted batch receipt (`?report_skipped_cloud=true`). An older server ignores the query
/// and answers the plain array; that decodes as the list with skipped_cloud = 0. Twin: Android
/// MeasurementBatchOutAdapter.
struct MeasurementBatchOut: Decodable, Hashable {
    var measurements: [MeasurementOut]
    var skipped_cloud: Int = 0
    var skipped_invalid: Int = 0
    var skipped_stored: Int = 0
    var rejected: [MeasurementBatchRejectionOut] = []

    private enum CodingKeys: String, CodingKey { case measurements, skipped_cloud, skipped_invalid, skipped_stored, rejected }

    init(measurements: [MeasurementOut], skipped_cloud: Int = 0, skipped_invalid: Int = 0, skipped_stored: Int = 0, rejected: [MeasurementBatchRejectionOut] = []) {
        self.measurements = measurements
        self.skipped_cloud = skipped_cloud
        self.skipped_invalid = skipped_invalid
        self.skipped_stored = skipped_stored
        self.rejected = rejected
    }

    init(from decoder: Decoder) throws {
        // Not a keyed object: the legacy array. Its own decode errors still surface.
        guard let body = try? decoder.container(keyedBy: CodingKeys.self) else {
            self.init(measurements: try decoder.singleValueContainer().decode([MeasurementOut].self))
            return
        }
        self.init(
            measurements: try body.decode([MeasurementOut].self, forKey: .measurements),
            skipped_cloud: try body.decodeIfPresent(Int.self, forKey: .skipped_cloud) ?? 0,
            skipped_invalid: try body.decodeIfPresent(Int.self, forKey: .skipped_invalid) ?? 0,
            skipped_stored: try body.decodeIfPresent(Int.self, forKey: .skipped_stored) ?? 0,
            rejected: try body.decodeIfPresent([MeasurementBatchRejectionOut].self, forKey: .rejected) ?? []
        )
    }
}

// TWIN: Android ApiModels.kt MeasurementUpdate. Omitted = unchanged;
// only an intentional diastolic clear writes JSON null.
struct MeasurementUpdate: Codable, Hashable {
    var value: Double?
    var value2: Double?
    var unit: String?
    var measured_at: String?
    var notes: String?
    var clearValue2: Bool = false

    private enum CodingKeys: String, CodingKey { case value, value2, unit, measured_at, notes }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(value, forKey: .value)
        if let value2 { try c.encode(value2, forKey: .value2) }
        else if clearValue2 { try c.encodeNil(forKey: .value2) }
        try c.encodeIfPresent(unit, forKey: .unit)
        try c.encodeIfPresent(measured_at, forKey: .measured_at)
        try c.encodeIfPresent(notes, forKey: .notes)
    }
}

// --- integrations (server-pulled sources, e.g. Withings) ------------

struct IntegrationOut: Codable, Hashable, Identifiable {
    var id: String
    var provider: String
    var member_id: String
    var member_name: String?
    @DefaultEmptyString var status: String = "active"
    var region: String?
    var last_synced_at: String?
    var last_error: String?
    @DefaultZeroInt var reading_count: Int = 0
    @DefaultFalse var beta: Bool = false
    var unavailable: [String]? = nil
}

struct OAuthAuthorizeOut: Codable, Hashable {
    var provider: String
    var authorize_url: String
}

struct OAuthComplete: Codable, Hashable {
    var member_id: String
    var code: String
    var state: String
}

// Measurement reference ↔ Android data/ApiModels.kt; source: measurement_reference.py.
struct AffineUnitOut: Codable, Hashable { var scale: Double; var offset: Double }
struct MeasurementBoundsOut: Codable, Hashable {
    var hard_min: Double; var hard_max: Double; var soft_min: Double; var soft_max: Double
    var value2_hard_min: Double?; var value2_hard_max: Double?
}
struct MetricUnitDefinitionOut: Codable, Hashable {
    var canonical_unit: String; var dimension: String; var allowed_units: [String]
    var aliases: [String: String]; var scale_offset: [String: AffineUnitOut]
    var bounds: MeasurementBoundsOut?
}
struct UrgentMedicalResourcesOut: Codable, Hashable {
    var version: Int; var country: String?; var emergency_action: String; var fallback_emergency_action: String
}
struct MeasurementReferenceOut: Codable, Hashable {
    var registry_version: Int; var metrics: [String: MetricUnitDefinitionOut]; var urgent_resources: UrgentMedicalResourcesOut
}
struct MeasurementRefusalOut: Codable, Hashable {
    var code: String; var metric_type: String; var field: String; var entered_unit: String?
    var allowed_units: [String]; var min: Double?; var max: Double?
}
enum MeasurementFieldLocation: Codable, Hashable {
    case name(String), index(Int)
    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let i = try? c.decode(Int.self) { self = .index(i) } else { self = .name(try c.decode(String.self)) }
    }
    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self { case .name(let n): try c.encode(n); case .index(let i): try c.encode(i) }
    }
}
struct MeasurementRejectionDetail: Decodable, Hashable {
    var code: String; var metric_type: String?; var field: String?; var entered_unit: String?
    var allowed_units: [String]?; var min: Double?; var max: Double?
    var loc: [MeasurementFieldLocation]?; var message: String?
}
struct MeasurementBatchRejectionOut: Decodable, Hashable { var index: Int; var detail: MeasurementRejectionDetail }
