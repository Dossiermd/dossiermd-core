import Foundation

// TWIN: android/app/src/main/java/com/dossiermd/data/ApiModels.kt "Hubs" section.
// Identical names and fields; ISO strings and snake_case keys (no CodingKeys).
// A tile is ONE flat type. Codable omits nil fields so each kind only sends its
// own fields, matching the server's extra="forbid" contract.
// HubShareOut/HubVersionConflict and rich-panel result data are web/viewer-only:
// mobile shares the web link, re-reads on a 409, and renders rich panels itself.

enum HubLeftAxisSource: CodableDefaultSource {
    static var defaultValue: String { "left" }
}

enum HubNoneSource: CodableDefaultSource {
    static var defaultValue: String { "none" }
}

struct HubWindow: Codable, Hashable {
    var preset: String? = nil
    var start: String? = nil
    var end: String? = nil
}

struct SeriesRef: Codable, Hashable {
    var domain: String
    var key: String
    var field: String? = nil
}

struct OverlaySeries: Codable, Hashable {
    var ref: SeriesRef
    @CodableDefault<HubLeftAxisSource> var axis: String = "left"
}

struct HubTile: Codable, Hashable, Identifiable {
    var id: String
    var kind: String
    var width: String? = nil
    var height: String? = nil
    var title: String? = nil
    var window: HubWindow? = nil
    var ref: SeriesRef? = nil
    var stat: String? = nil
    var compare: String? = nil
    var regimen: Bool? = nil
    var annotations: Bool? = nil
    var supplement_ids: [String]? = nil
    var item_kind: String? = nil
    var analyte: String? = nil
    var days_ahead: Int? = nil
    var text: String? = nil
    var series: [OverlaySeries]? = nil
    var markers: [String]? = nil
    var x: SeriesRef? = nil
    var y: SeriesRef? = nil
    var lag_days: Int? = nil
    var refs: [SeriesRef]? = nil
    var mode: String? = nil
    var a: HubWindow? = nil
    var b: HubWindow? = nil
    var supplement_id: String? = nil
    var edge: String? = nil
    var days: Int? = nil
    var pack: String? = nil
    var kinds: [String]? = nil
    var questionnaire_key: String? = nil
    var keys: [String]? = nil
}

struct HubCreate: Codable, Hashable {
    var mode: String
    var title: String? = nil
    var template_key: String? = nil
    var record_id: String? = nil
    var from_hub_id: String? = nil
}

struct HubUpdate: Codable, Hashable {
    var version: Int
    var title: String
    var default_window: HubWindow
    var tiles: [HubTile]
    var record_id: String? = nil
    var position: Int? = nil
}

struct HubSummaryOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var record_id: String? = nil
    @DefaultFalse var is_virtual: Bool = false
    @DefaultFalse var customized: Bool = false
    @DefaultFalse var hidden: Bool = false
    var title: String
    @DefaultZeroInt var tile_count: Int = 0
    @DefaultZeroInt var position: Int = 0
    var template_key: String? = nil
    @DefaultFalse var template_restorable: Bool = false
    // TWIN: Android ApiModels.kt — unknown saved ancestry is restricted.
    @DefaultTrue var inherited_private: Bool = true
}

struct HubOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var record_id: String? = nil
    @DefaultFalse var is_virtual: Bool = false
    @DefaultFalse var customized: Bool = false
    @DefaultFalse var hidden: Bool = false
    var title: String
    @DefaultZeroInt var tile_count: Int = 0
    @DefaultZeroInt var position: Int = 0
    @DefaultZeroInt var version: Int = 0
    var template_key: String? = nil
    @DefaultFalse var template_restorable: Bool = false
    // TWIN: Android ApiModels.kt — unknown saved ancestry is restricted.
    @DefaultTrue var inherited_private: Bool = true
    var default_window: HubWindow
    @DefaultEmptyList var tiles: [HubTile] = []
    var created_at: String? = nil
    var updated_at: String? = nil
}

struct HubTemplateOut: Codable, Hashable {
    var key: String
    var label: String
    var title: String
    @DefaultEmptyList var tiles: [HubTile] = []
}

struct HubSeriesOut: Codable, Hashable {
    var ref: SeriesRef
    var label: String
    var unit: String? = nil
    var native_grain: String
    @DefaultFalse var cumulative: Bool = false
    @DefaultZeroInt var count: Int = 0
    var first_at: String? = nil
    var last_at: String? = nil
}

struct HubDataRequest: Codable, Hashable {
    var hub_id: String? = nil
    var tiles: [HubTile]? = nil
    var window: HubWindow? = nil
    var tz: String? = nil
    var egress: Bool? = nil
}

struct ResolvedWindow: Codable, Hashable {
    var start: String
    var end: String
    var preset: String? = nil
}

struct Band: Codable, Hashable {
    var low: Double? = nil
    var high: Double? = nil
    var low2: Double? = nil
    var high2: Double? = nil
    var target: Double? = nil
}

struct SeriesPoint: Codable, Hashable {
    var t: String
    var v: Double? = nil
    var v2: Double? = nil
    var lo: Double? = nil
    var hi: Double? = nil
    var n: Int? = nil
}

struct SeriesPayload: Codable, Hashable {
    var ref: SeriesRef
    var label: String
    var unit: String? = nil
    @CodableDefault<HubLeftAxisSource> var axis: String = "left"
    var grain: String
    @DefaultFalse var cumulative: Bool = false
    @DefaultEmptyList var points: [SeriesPoint] = []
    var total_count: Int? = nil
    @DefaultZeroInt var excluded: Int = 0
    var fallback_reason: String? = nil
    // Nutrition series only (daily FOOD totals before decimation); nil otherwise.
    var nutrient_interpretation: FoodNutrientInterpretationOut? = nil
}

struct ChartMarker: Codable, Hashable {
    var kind: String
    var at: String
    var label: String? = nil
}

struct OmittedSeries: Codable, Hashable {
    var label: String
    var reason: String
}

struct SeriesData: Codable, Hashable {
    @DefaultEmptyList var series: [SeriesPayload] = []
    @DefaultEmptyList var markers: [ChartMarker] = []
    var band: Band? = nil
    @DefaultEmptyList var omitted: [OmittedSeries] = []
}

struct StatData: Codable, Hashable {
    var stat: String
    var label: String? = nil
    var value: Double? = nil
    var value2: Double? = nil
    var unit: String? = nil
    @DefaultZeroInt var n: Int = 0
    var previous: Double? = nil
    var previous_value2: Double? = nil
    var previous_n: Int? = nil
    var delta: Double? = nil
    var in_range: String? = nil
    var band: Band? = nil
    var latest_at: String? = nil
    // Nutrition stats only (daily FOOD totals, never the window mean); nil otherwise.
    var nutrient_interpretation: FoodNutrientInterpretationOut? = nil
}

struct CorrelationPoint: Codable, Hashable {
    var day: String
    var x: Double
    var y: Double
}

struct CorrelationData: Codable, Hashable {
    var x_label: String
    var y_label: String
    var x_unit: String? = nil
    var y_unit: String? = nil
    @DefaultEmptyList var points: [CorrelationPoint] = []
    @DefaultZeroInt var n: Int = 0
    var r: Double? = nil
    var ci_low: Double? = nil
    var ci_high: Double? = nil
    @DefaultTrue var likely_chance: Bool = true
    @CodableDefault<HubNoneSource> var strength: String = "none"
    @CodableDefault<HubNoneSource> var direction: String = "none"
    var slope: Double? = nil
    var intercept: Double? = nil
    var day_basis: String
    @DefaultZeroInt var lag_days: Int = 0
}

struct CompareRow: Codable, Hashable {
    var ref: SeriesRef
    var label: String
    var unit: String? = nil
    var a: Double? = nil
    @DefaultZeroInt var a_n: Int = 0
    var b: Double? = nil
    @DefaultZeroInt var b_n: Int = 0
    var delta: Double? = nil
    @DefaultFalse var withheld: Bool = false
}

struct CompareData: Codable, Hashable {
    var stat: String
    var window_a: ResolvedWindow
    var window_b: ResolvedWindow
    @DefaultEmptyList var rows: [CompareRow] = []
    @DefaultEmptyList var omitted: [OmittedSeries] = []
}

struct MoodPoint: Codable, Hashable {
    var entry_date: String
    var mood: Int? = nil
    @DefaultEmptyList var tags: [String] = []
}

struct CarbDay: Codable, Hashable {
    var day: String
    var carbs_g: Double
}

struct TileDetail: Codable, Hashable {
    var have: Int? = nil
    var need: Int? = nil
    var excluded: Int? = nil
}

struct TileResult: Codable, Hashable {
    var tile_id: String
    var kind: String
    var status: String
    var reason: String? = nil
    var detail: TileDetail? = nil
    var window: ResolvedWindow
    var stat: StatData? = nil
    var series: SeriesData? = nil
    var correlation: CorrelationData? = nil
    var compare: CompareData? = nil
    var sleep_entries: [SleepEntryOut]? = nil
    var mood_points: [MoodPoint]? = nil
    var supplements: [SupplementOut]? = nil
    var intakes: [SupplementIntakeOut]? = nil
    var lab_results: [LabResultOut]? = nil
    var events: [EventOut]? = nil
    // TWIN: Android ApiModels.kt; complete summaries also arrive in app mode.
    var measurement_summary: SeriesSummaryOut? = nil
    var glucose_summary: SeriesSummaryOut? = nil
}

struct HubDataOut: Codable, Hashable {
    var window: ResolvedWindow
    var tz: String
    var generated_at: String
    @DefaultEmptyList var tiles: [TileResult] = []
}

struct DroppedItem: Codable, Hashable {
    var tile_id: String
    var tile_title: String? = nil
    var series_label: String? = nil
    var reason: String
}

struct HubSharePreviewOut: Codable, Hashable {
    @DefaultFalse var blocked: Bool = false
    @DefaultEmptyList var included: [String] = []
    @DefaultEmptyList var dropped: [DroppedItem] = []
    @DefaultEmptyList var tiles: [HubTile] = []
}
