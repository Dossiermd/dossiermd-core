import Foundation

// Port of android ui/Metrics.kt — keep in lockstep (see ios/PORTING.md).

/// Canonical metric + source metadata, shared by every screen that logs or shows a
/// reading (Vitals, person measurements, the reminder logging form). One source of
/// truth so the web and Android stay in lockstep and pages never drift.

// metric -> default unit; manual-entry options (subset with first-class types).
let METRIC_OPTIONS: [(String, String)] = [
    ("weight", "kg"),
    ("height", "cm"),
    ("blood_pressure", "mmHg"),
    ("heart_rate", "bpm"),
    ("blood_glucose", "mmol/L"),
    ("temperature", "°C"),
    ("oxygen_saturation", "%"),
    ("respiratory_rate", "/min"),
    ("steps", "steps"),
    // Wearable-derived, but manually loggable (a chest-strap reading, a lab VO2 test) — and
    // being here is what gives defaultUnit() a unit for them. Twin: Android METRIC_OPTIONS.
    ("hrv", "ms"),
    ("hrv_sdnn", "ms"),
    ("resting_heart_rate", "bpm"),
    ("vo2max", "mL/kg/min"),
    ("calories_burned", "kcal"),
    ("active_calories", "kcal"),
    ("cigarettes", "/day"),
    ("alcohol_units", "units"),
    ("screen_time", "min"),
    ("waist", "cm"),
    ("hip", "cm"),
    ("peak_flow", "L/min"),
    ("inr", ""),
]

/// The default (canonical) unit for a metric. Temperature defaults to the user's preferred
/// °C/°F (mirrors the web `defaultUnit`).
func defaultUnit(_ metric: String) -> String {
    if metric == "temperature" { return tempUnitLabel() }
    return MEASUREMENT_REGISTRY_V1[metric]?.canonical_unit ?? ""
}

/// Built-in physiological/count metrics cannot be negative; custom series may be signed.
/// Built-in physiological/count metrics cannot be negative; custom series may be signed.
///
/// Twin: web `web/src/lib/measurementBounds.ts` ↔ Android `ui/AddMeasurementDialog.kt`.
///
/// This one carries more weight than its twins: on iOS it is the ONLY sign check in the Save
/// gate (`Screens/PersonScreen.swift` `valid`), whereas Android has an independent
/// `allowNegativeValues || v >= 0.0` behind it.
///
/// The sign comes from the shared strict decimal parser. Unparsed drafts keep the minus
/// fallback, so the field stays clearable but cannot settle on a lone minus. Exponents are
/// not decimals; the complete save validation also refuses invalid drafts without a minus.
func measurementValueAllowed(_ metric: String, _ value: String) -> Bool {
    if metric == "other" { return true }
    if let parsed = parseNumber(value) { return parsed >= 0 }
    return !value.contains("-") && !value.contains("−")
}

// metric -> display label (mirrors the web METRICS labels in lib/schedule.ts).
// Kotlin `linkedMapOf` (insertion-ordered) → an ordered pair list; look up via `metricLabel`.
let METRIC_LABELS: [(String, String)] = [
    ("weight", "Weight"),
    ("height", "Height"),
    ("bmi", "BMI"),
    ("blood_pressure", "Blood pressure"),
    ("heart_rate", "Heart rate"),
    ("blood_glucose", "Blood glucose"),
    ("temperature", "Temperature"),
    ("oxygen_saturation", "Oxygen saturation"),
    ("respiratory_rate", "Respiratory rate"),
    ("waist", "Waist"),
    ("hip", "Hip"),
    ("head_circumference", "Head circumference"),
    ("peak_flow", "Peak flow"),
    ("inr", "INR"),
    ("steps", "Steps"),
    // Wearable-derived. HRV is split by method (RMSSD vs SDNN) because the two are
    // numerically different — see the MetricType comment in app/models/measurement.py.
    ("hrv", "HRV (RMSSD)"),
    ("hrv_sdnn", "HRV (SDNN)"),
    ("resting_heart_rate", "Resting heart rate"),
    ("vo2max", "VO₂ max"),
    ("calories_burned", "Calories burned"),
    ("active_calories", "Active calories"),
    ("cigarettes", "Cigarettes"),
    ("alcohol_units", "Alcohol"),
    ("screen_time", "Screen time"),
]

/// Custom-metric names that are now first-class metric types. Connectors and importers wrote
/// these as `other:<name>` before the promotion, so a person's history spans both spellings
/// until an earlier migration relabels the rows. Normalising the SERIES KEY folds them into one
/// chart immediately, so correctness never depends on the migration having run.
///
/// Twin: web `lib/schedule.ts PROMOTED_CUSTOM_METRICS` ↔ Android `ui/Metrics.kt`.
let PROMOTED_CUSTOM_METRICS: [String: String] = [
    "hrv": "hrv",
    "hrv_rmssd": "hrv",
    "hrv_sdnn": "hrv_sdnn",
    "resting_heart_rate": "resting_heart_rate",
    "vo2max": "vo2max",
    "vo2_max": "vo2max",
    "calories_burned": "calories_burned",
    "active_calories": "active_calories",
]

/// The first-class metric a legacy `other:<name>` series now belongs to, or nil if it stays
/// custom. Twin: web `promotedMetricFor` ↔ Android `ui/Metrics.kt promotedMetricFor`.
func promotedMetricFor(_ customMetric: String?) -> String? {
    guard let customMetric else { return nil }
    return PROMOTED_CUSTOM_METRICS[customMetric.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()]
}

/// Friendly label for a metric type.
func metricLabel(_ metric: String) -> String {
    METRIC_LABELS.first(where: { $0.0 == metric })?.1
        ?? metric.replacingOccurrences(of: "_", with: " ").replaceFirstCharUppercase()
}

/// Tokens in a custom metric name that must keep their canonical casing when the name is
/// humanised ("hrv" → "HRV", "spo2" → "SpO2"). Keyed by the UPPERCASED token. Deliberately
/// short and obvious — anything unlisted is simply lower-cased.
/// Twin: web `lib/schedule.ts METRIC_ACRONYMS` ↔ Android `ui/Metrics.kt METRIC_ACRONYMS`.
let METRIC_ACRONYMS: [String: String] = [
    "HRV": "HRV",
    "SDNN": "SDNN",
    "RMSSD": "RMSSD",
    "BBT": "BBT",
    "SPO2": "SpO2",
    "BMI": "BMI",
    "BMR": "BMR",
    "BP": "BP",
    "VO2": "VO2",
    "VO2MAX": "VO2 max",
    "LDL": "LDL",
    "HDL": "HDL",
]

/// Human label for a *custom* ("other") metric name. Connectors, importers and the demo
/// seeder write machine keys into `custom_metric` ("resting_heart_rate", "hrv", "hydration")
/// and every surface used to render them verbatim.
///
/// A name that LOOKS machine-generated — it contains an underscore/hyphen, or it is a single
/// all-lowercase token — is humanised: separators → spaces, whitespace collapsed, sentence
/// case, with the acronyms above kept in their canonical casing. Anything else (a name the
/// user typed: "Morning mood", "BBT", "Orthostatic ΔHR") is returned unchanged, so we never
/// destroy casing someone chose deliberately.
/// Twin: web `lib/schedule.ts customMetricLabel` ↔ Android `ui/Metrics.kt customMetricLabel`.
func customMetricLabel(_ name: String) -> String {
    let raw = name.trimmingCharacters(in: .whitespaces)
    if raw.isEmpty { return name }
    let machineish = raw.contains("_") || raw.contains("-")
        || (!raw.contains(where: { $0.isWhitespace }) && raw == raw.lowercased())
    if !machineish { return raw }
    let words = raw
        .split(whereSeparator: { $0.isWhitespace || $0 == "_" || $0 == "-" })
        .map(String.init)
    if words.isEmpty { return raw }
    var out = words.map { METRIC_ACRONYMS[$0.uppercased()] ?? $0.lowercased() }
    out[0] = out[0].replaceFirstCharUppercase()
    return out.joined(separator: " ")
}

/// Human label for a series key (handles the `other:<name>` form). Twin: web `seriesLabel`.
func seriesLabel(_ key: String) -> String {
    key.hasPrefix("other:")
        ? customMetricLabel(String(key.dropFirst("other:".count)))
        : metricLabel(key)
}

/// A series chart's Y-axis title: "Glucose (mmol/L)", or the bare label for a unitless custom
/// metric — which used to get NO axis title at all (the chart fell back to the unit). An empty
/// unit is no unit, so it never renders "Mood ()". Twin: android `ui/Metrics.kt` seriesAxisTitle
/// (web builds the same string inline in MeasurementsPage/MeasurementsCard).
func seriesAxisTitle(_ key: String, _ unit: String?) -> String {
    guard let unit, !unit.isEmpty else { return seriesLabel(key) }
    return "\(seriesLabel(key)) (\(unit))"
}

/// A *typical* adult reference band for a metric, for the chart's shaded "normal" band.
/// General guidance (not personalised), unit-aware where it matters. Returns nil when
/// there's no broadly-applicable range. Mirror of the web `metricNormalRange`
/// (web/src/lib/schedule.ts) — keep both in sync.
// TWIN: general reference conversions ↔ app/services/measurement_policy.py; web schedule.ts; Android/iOS Metrics.
func metricNormalRange(_ metric: String, _ unit: String?) -> (Double, Double)? {
    let bands: [String: (Double, Double)] = ["blood_pressure":(90,120),"heart_rate":(60,100),"oxygen_saturation":(95,100),"respiratory_rate":(12,20),"bmi":(18.5,24.9),"blood_glucose":(3.9,7.8),"temperature":(36.1,37.2),"inr":(2,3),"resting_heart_rate":(50,90)]
    guard let b = bands[metric], let canonical = MEASUREMENT_REGISTRY_V1[metric]?.canonical_unit,
          let low = metricValueOrNull(metric,b.0,canonical,unit), let high = metricValueOrNull(metric,b.1,canonical,unit) else { return nil }
    return (low, high)
}

// Custom ("other") metric names whose value is a tally where MORE is better / less is better.
private let HIGHER_BETTER_NAME_RE =
    "\\b(step|distance|calorie|kcal|energy|active|move|floor|flight|sleep|water|hydration|fluid|exercise)"
private let LOWER_BETTER_NAME_RE = "\\b(resting|sedentary|stress)"

private func containsMatchIn(_ s: String, _ pattern: String) -> Bool {
    s.range(of: pattern, options: [.regularExpression, .caseInsensitive]) != nil
}

/// Which way is "good" for a metric — so a trend pill colours by SEMANTICS, not just direction
/// (more steps/calories is good; a lower resting HR is good). Context-dependent / band-judged
/// metrics are "neutral" (blue). Twin: web `schedule.ts` `metricGoodDirection` — keep identical.
func metricGoodDirection(_ metric: String, _ customMetric: String?) -> String {
    switch metric {
    // hrv/vo2max: higher is better recovery/fitness. Calorie tallies follow steps.
    case "steps", "oxygen_saturation", "peak_flow", "hrv", "hrv_sdnn", "vo2max",
         "calories_burned", "active_calories": return "higher"
    // A falling resting HR is the classic fitness adaptation.
    case "resting_heart_rate",
         "heart_rate", "blood_pressure", "waist", "hip", "cigarettes", "alcohol_units": return "lower"
    case "other":
        if let customMetric, containsMatchIn(customMetric, HIGHER_BETTER_NAME_RE) { return "higher" }
        if let customMetric, containsMatchIn(customMetric, LOWER_BETTER_NAME_RE) { return "lower" }
        return "neutral"
    default: return "neutral"
    }
}

/// Tone for a trend pill: good direction → "good"; opposite → "bad"; steady/neutral → "neutral".
/// Twin: web `schedule.ts` `trendTone`.
func trendTone(_ dir: String, _ trend: String) -> String {
    if trend == "steady" || dir == "neutral" { return "neutral" }
    return (trend == "up") == (dir == "higher") ? "good" : "bad"
}

// Count/cumulative metrics — steps, plus custom metrics whose name is a daily tally
// (calories burned, active energy/minutes, distance, flights/floors). Shown as per-day
// totals (bars), not a line with a "normal range". Twin: web lib/schedule.ts
// isCumulativeMetric ↔ android ui/Metrics.kt isCumulativeMetric — keep the pattern identical.
//
// "energy" alone is NOT a tally: a self-rated energy level (the check-in card's 0–10 scale,
// logged beside mood and stress) is a continuous score — the condition pack reads
// `other:energy` exactly that way — and summing it into daily-total bars charted "energy 7" for
// a day rated 3 and 4. Only a qualified name is kilocalories: active/total/basal/resting energy,
// or energy burned/expended.
private let CUMULATIVE_NAME_RE =
    "\\b(calorie|kcal|(?:active|total|basal|resting)[\\s_-]*energy|energy[\\s_-]*(?:burn|expend)|" +
    "active\\s*min|move|distance|flight|floor|step|water|hydration|fluid)\\w*"

func isCumulativeMetric(_ metric: String, _ customMetric: String?) -> Bool {
    if metric == "steps" || metric == "calories_burned" || metric == "active_calories" { return true }
    if metric == "other", let customMetric { return containsMatchIn(customMetric, CUMULATIVE_NAME_RE) }
    return false
}

/// The numbers a chart may shade — only AVAILABLE edges of a delivered policy, never an
/// unavailable or absent one. Twin: web `schedule.ts drawableBand` ↔ Android `DrawableBand`.
struct DrawableBand: Equatable {
    var low: Double? = nil
    var high: Double? = nil
    var target: Double? = nil
    var value2Low: Double? = nil
    var value2High: Double? = nil
}

func drawableBand(_ range: ResolvedRangeOut?) -> DrawableBand {
    guard let range else { return DrawableBand() }
    func pick(_ v: Double?, _ state: String) -> Double? { state == "available" ? v : nil }
    return DrawableBand(
        low: pick(range.low, range.states.low), high: pick(range.high, range.states.high),
        target: pick(range.target, range.states.target),
        value2Low: pick(range.value2_low, range.states.value2_low), value2High: pick(range.value2_high, range.states.value2_high)
    )
}

/// The built-in reference band for a paired metric's SECOND value (BP diastolic), or nil.
/// Twin: web `metricNormalRange2` ↔ Android `metricNormalRange2`.
func metricNormalRange2(_ metric: String, _ unit: String?) -> (Double, Double)? {
    guard metric == "blood_pressure", let low = metricValueOrNull(metric,60,"mmHg",unit), let high = metricValueOrNull(metric,80,"mmHg",unit) else { return nil }
    return (low,high)
}

/// The ONE classifier over SERVER-RESOLVED canonical bands, states and inclusivity behind
/// every BP tile/table/recent/person/data/report/widget status and every capture comparison. High
/// wins a split; an absent BP partner never means Normal; an unavailable or inverted edge gives no
/// verdict. A missing policy gives nil (unavailable), never a general fallback. Values must already
/// be in `band.unit`. B3 (user-owned ranges): a paired verdict (`paired: true`) needs BOTH pairs for
/// "normal"; one edge on a pair reports only the outside direction.
/// Twin: web `lib/schedule.ts bpBandStatus` ↔ Android `ui/Metrics.kt bpBandStatus`; Python authority
/// app/services/measurement_policy.py classify_range.
func bpBandStatus(_ sys: Double, _ dia: Double?, _ band: ResolvedRangeOut?) -> String? {
    guard let band else { return nil }
    return classifyRange(sys, dia, band, paired: true)
}

/// A blood pressure with the diastolic at or above the systolic — almost always the fields
/// swapped. A SOFT confirmation, never a rejection. Twin: web/Android `looksSwapped`.
func looksSwapped(_ sys: Double, _ dia: Double) -> Bool { sys > 0 && dia >= sys }

/// Largest plausible per-day change per metric (fraction of previous + absolute floor).
/// Twin: web/Android `MAX_JUMP`.
private let MAX_JUMP: [String: (perDay: Double, floor: Double)] = [
    "weight": (0.02, 3.0),
    "height": (0.01, 5.0),
    "head_circumference": (0.02, 3.0),
]

/// Is the move from `prev` to `next` (canonical unit, `days` apart) larger than that metric's
/// plausible change? Drives a SOFT confirmation, never a rejection. Metrics with no
/// table entry never flag. Twin: web/Android `bigJump`.
func bigJump(_ metric: String, _ prev: Double, _ next: Double, _ days: Int) -> Bool {
    guard let rule = MAX_JUMP[metric] else { return false }
    let allowed = max(rule.floor, abs(prev) * rule.perDay * Double(max(days, 1)))
    return abs(next - prev) > allowed
}

private let ALT_UNITS: [String: (canonical: String, units: [String])] = [
    "weight": ("kg", ["kg", "lb", "st"]),
    "height": ("cm", ["cm", "in", "ft", "m"]),
    "waist": ("cm", ["cm", "in"]),
    "hip": ("cm", ["cm", "in"]),
    "head_circumference": ("cm", ["cm", "in"]),
]

/// "Did you mean <value> <other unit>?" — when the number typed would be a big jump in the current
/// unit but reads normally in an alternate unit (181-lb-typed-as-kg). Twin: web/Android.
func altUnitHint(_ metric: String, _ value: Double, _ unit: String?, _ prevCanonical: Double) -> (value: Double, unit: String)? {
    guard let alt = ALT_UNITS[metric], value.isFinite, prevCanonical.isFinite else { return nil }
    let cur = unit ?? alt.canonical
    guard let asEntered = metricValueOrNull(metric,value,cur,alt.canonical) else { return nil }
    if !bigJump(metric, prevCanonical, asEntered, 0) { return nil }
    for u in alt.units {
        if u == cur { continue }
        guard let asAlt = metricValueOrNull(metric,value,u,alt.canonical) else { continue }
        if !bigJump(metric, prevCanonical, asAlt, 0) { return (value, u) }
    }
    return nil
}

/// Whether `metric` has a big-jump rule at all — gates the log dialog's previous-reading fetch, so
/// BP, glucose and the rest cost no request. Twin: web `hasJumpRule` (lib/measurementBounds.ts) ↔
/// Android `ui/Metrics.kt hasJumpRule`.
func hasJumpRule(_ metric: String) -> Bool { MAX_JUMP[metric] != nil }

/// The log dialog's soft confirm against the series' OWN previous reading, or nil.
/// A unit slip ("Did you mean 181 lb?") is offered whatever the elapsed time — a number that lands
/// by the previous reading in another unit is a slip however old that reading is; otherwise the
/// plain confirm fires only when the move exceeds what `bigJump` allows over the days between them.
/// Values compare in the metric's canonical unit (kg / cm). Twin: web `bigJumpNote`
/// (lib/measurementBounds.ts) ↔ Android `ui/Metrics.kt bigJumpNote` — keep the copy byte-identical.
func bigJumpNote(
    _ metric: String,
    _ value: Double,
    _ unit: String?,
    _ prevValue: Double,
    _ prevUnit: String?,
    _ prevAtMs: Int64,
    _ atMs: Int64
) -> String? {
    guard hasJumpRule(metric), let alt = ALT_UNITS[metric], value.isFinite, prevValue.isFinite else {
        return nil
    }
    guard let prevC = metricValueOrNull(metric,prevValue,prevUnit,alt.canonical) else { return nil }
    guard let nextC = metricValueOrNull(metric,value,unit,alt.canonical) else { return nil }
    if let hint = altUnitHint(metric, value, unit, prevC) {
        return "That's a big change from your last reading. Did you mean \(trim(hint.value)) \(hint.unit)?"
    }
    let days = Int(abs(atMs - prevAtMs) / 86_400_000)
    return bigJump(metric, prevC, nextC, days)
        ? "That's a big change from your last reading. Save it if it's right."
        : nil
}

/// Optional range drafts may be blank; invalid text must never clear a stored bound.
/// Twin: web lib/measurementBounds.ts ↔ Android ui/Metrics.kt rangeFieldError/rangeBandError.
func rangeFieldError(_ value: String) -> String? {
    !value.trimmingCharacters(in: DECIMAL_WHITESPACE).isEmpty && parseNumber(value) == nil ? DECIMAL_HINT : nil
}

/// Reject invalid drafts before inverted bands; equal ends are allowed. Keep twin copy identical.
func rangeBandError(_ paired: Bool, _ low: String, _ high: String, _ v2Low: String, _ v2High: String, _ target: String = "") -> String? {
    let fields = paired ? [low, high, target, v2Low, v2High] : [low, high, target]
    if fields.contains(where: { rangeFieldError($0) != nil }) { return DECIMAL_HINT }
    func inverted(_ a: String, _ b: String) -> Bool {
        guard let lo = parseNumber(a), let hi = parseNumber(b) else { return false }
        return lo > hi
    }
    if inverted(low, high) {
        return paired
            ? "Systolic low must be less than systolic high."
            : "The low value must be less than the high value."
    }
    if paired && inverted(v2Low, v2High) { return "Diastolic low must be less than diastolic high." }
    return nil
}

/// The person's override for a series (metric + custom name), if one is set.
func findRangeOverride(
    _ overrides: [MetricRangeOut]?,
    _ metric: String,
    _ customMetric: String?
) -> MetricRangeOut? {
    overrides?.first {
        $0.metric_type == metric &&
            (metric != "other" || ($0.custom_metric ?? "") == (customMetric ?? ""))
    }
}

/// A DISPLAY-ONLY projection of the server-resolved range delivered with a complete summary
/// (`resolved_range`) into `displayUnit`. Keeps states, sources, label and inclusivity; never
/// reads overrides, metric defaults or condition records; nil when there is no delivered range or a
/// supplied edge cannot be shown. Resolution happens only on the server.
/// TWIN: web `schedule.ts effectiveRange` ↔ Android `ui/Metrics.kt effectiveRange`.
func effectiveRange(_ range: ResolvedRangeOut?, _ metric: String, _ displayUnit: String?) -> ResolvedRangeOut? {
    guard let range else { return nil }
    guard let to = displayUnit ?? range.unit, metric != "other", to != range.unit else { return range }
    var failed = false
    func edge(_ v: Double?) -> Double? {
        guard let v else { return nil }
        guard let out = metricValueOrNull(metric, v, range.unit, to) else { failed = true; return nil }
        return out
    }
    var out = range
    out.unit = to
    out.low = edge(range.low); out.high = edge(range.high); out.target = edge(range.target)
    out.value2_low = edge(range.value2_low); out.value2_high = edge(range.value2_high)
    return failed ? nil : out
}

// MARK: - User-owned reference ranges
//
// A reading is only ever compared with a range the person set or accepted. What the product
// proposes itself arrives as `SeriesSummaryOut.suggested_range` and is applied only when a writer
// taps "Use suggested range".
// TWIN: web / Android `RangeCopy` — every string below is byte-identical on all three clients.

/// The ONE copy object for user-owned ranges (editor, entry point, verdict wording).
enum RangeCopy {
    static let CHOOSE_RANGE = "Choose a range"
    /// iOS-only key (web/Android spell the plain entry button inline): the entry button's text when the
    /// server has nothing to suggest. Not part of the byte-identical twin set.
    static let EDIT_RANGE = "Edit range"
    static let USE_SUGGESTED = "Use suggested range"
    static let REMOVE_RANGE = "Remove my range"
    static let REMOVE_CONFIRM_TITLE = "Remove your range?"
    static let REMOVE_CONFIRM_BODY = "Readings will no longer be compared with a range until you choose one again."
    static let KEEP_RANGE = "Keep it"
    static let REMOVE_FAILED = "Could not remove the range. Try again."
    static let SOURCE_GENERAL = "General adult reference"
    static let SOURCE_CONDITION = "Based on a condition in this person's record"
    static let FIELD_BLANK_NOTE = "Leave a field blank for no limit on that side."
    static let WITHIN = "Within your range"
    static let ABOVE = "Above your range"
    static let BELOW = "Below your range"
    /// The log dialog's capture line when the series has no range of the person's own
    /// (`copy.no_range_yet` in tests/fixtures/lab_reference_ranges_v1.json).
    static let NO_RANGE_YET = "No range set yet"

    /// `Suggested: {band} {unit} — {source}. …` — the unit is omitted (with its space) when there is none.
    static func suggestionNote(_ band: String, _ unit: String?, _ source: String) -> String {
        let shown = (unit ?? "").isEmpty ? band : "\(band) \(unit ?? "")"
        return "Suggested: \(shown) — \(source). This is general information, not medical advice. " +
            "Use the range your clinician gave you if you have one."
    }
}

/// The ONE verdict wording: "low" / "high" / anything else (normal) → Below / Above / Within
/// your range. Never "Normal" / "In band". Twin: web / Android `rangeVerdictText`.
func rangeVerdictText(_ verdict: String) -> String {
    switch verdict {
    case "low": return RangeCopy.BELOW
    case "high": return RangeCopy.ABOVE
    default: return RangeCopy.WITHIN
    }
}

/// The source line of a suggestion: a condition-based label names the record; ANY other label of a
/// delivered suggestion (including one this build does not know) reads as the general adult reference.
/// Nil only when there is no suggestion. Twin: web `suggestionSource`.
func suggestionSourceLabel(_ suggestion: ResolvedRangeOut?) -> String? {
    guard let suggestion else { return nil }
    return suggestion.label == "Condition-based target" ? RangeCopy.SOURCE_CONDITION : RangeCopy.SOURCE_GENERAL
}

/// Whether a delivered suggestion offers at least one bound the person has not set (the server
/// leaves a component they set `absent`). Judged in the shown unit, so an edge that cannot be
/// converted offers nothing. Twin: Android `hasRangeSuggestion`.
func hasRangeSuggestion(_ suggestion: ResolvedRangeOut?, _ metric: String, _ unit: String?) -> Bool {
    let band = drawableBand(effectiveRange(suggestion, metric, unit))
    return band.low != nil || band.high != nil || band.value2Low != nil || band.value2High != nil
}

/// One component of a suggested band as text: both edges through the band formatter ("90–120"), one
/// edge as "≥ X" / "≤ X", nil with none. Twin: web `suggestionBandText`, Android `suggestionEdges`.
private func suggestionEdgesText(_ low: Double?, _ high: Double?) -> String? {
    if let low, let high { return fmtBand(low, high) }
    if let low { return "≥ \(fmtReadingValue(low))" }
    if let high { return "≤ \(fmtReadingValue(high))" }
    return nil
}

/// The suggested band as text whenever it has AT LEAST ONE available edge (the server leaves a side the
/// person already set `absent`, so a one-sided suggestion is normal). The diastolic pair follows a slash
/// ("90–120/60–80"); "—" stands for a systolic side with no suggestion ("—/60–80"); nil with no edge.
/// Byte-identical on web (`suggestionBandText` in lib/ranges.ts) and Android (`ui/Ranges.kt`).
func suggestionBandText(_ band: DrawableBand) -> String? {
    let primary = suggestionEdgesText(band.low, band.high)
    let secondary = suggestionEdgesText(band.value2Low, band.value2High)
    if primary == nil && secondary == nil { return nil }
    guard let secondary else { return primary }
    return "\(primary ?? "—")/\(secondary)"
}

/// The caption under a series title for the person's own resolved band: "Range 90–120/60–80 mmHg · your
/// range" whenever AT LEAST ONE edge is available (a one-sided range reads "Range ≤ 10 mmol/L · your
/// range"), nil with none so the caller says "No reference range". The " · your range" suffix is only
/// ever attached to a shown band. Twin: web MeasurementsCard figcaption (`bandText`).
func rangeCaptionText(_ band: DrawableBand, unit: String?) -> String? {
    guard let text = suggestionBandText(band) else { return nil }
    return "Range \(text)\(unit.map { " \($0)" } ?? "") · your range"
}

/// The `SUGGESTION_NOTE` line for a DELIVERED suggestion, in the shown unit; nil without one or
/// without an available edge. Twin: Android `suggestionNoteText`.
func suggestionNoteText(_ suggestion: ResolvedRangeOut?, _ metric: String, _ unit: String?) -> String? {
    guard let source = suggestionSourceLabel(suggestion),
          let shown = effectiveRange(suggestion, metric, unit),
          let text = suggestionBandText(drawableBand(shown)) else { return nil }
    return RangeCopy.suggestionNote(text, unit ?? shown.unit, source)
}

/// Whether a single-entry log dialog offers "Choose a range": the policy was
/// `delivered` AND its resolved range — which holds ONLY the person's own bounds — has no bound or
/// target on either component. A favourite-only row has none, so it is offered too.
/// TWIN: web `lib/ranges.ts offersRangeChoice` ↔ Android `ui/Ranges.kt offersRangeChoice`; vectors
/// `offers_range_choice` in tests/fixtures/lab_reference_ranges_v1.json.
func offersRangeChoice(delivered: Bool, resolved: ResolvedRangeOut?) -> Bool {
    guard delivered else { return false }
    guard let r = resolved else { return true }
    return r.low == nil && r.high == nil && r.target == nil && r.value2_low == nil && r.value2_high == nil
}

/// The weight range a saved weight goal writes: the goal's target beside the person's own low and
/// high, which stay in the unit they were set in. Nil when the target has no value in that unit:
/// then nothing is written, because the save replaces the whole range.
/// TWIN: web `lib/ranges.ts` ↔ Android `ui/Ranges.kt`.
func weightTargetRange(_ memberId: String, _ mine: MetricRangeOut?, target: Double, unit: String) -> MetricRangeUpsert? {
    guard let mine, mine.low != nil || mine.high != nil else {
        return MetricRangeUpsert(member_id: memberId, metric_type: "weight", unit: unit, target: target)
    }
    guard let kept = mine.unit, let converted = metricValueOrNull("weight", target, unit, kept) else { return nil }
    return MetricRangeUpsert(member_id: memberId, metric_type: "weight", unit: kept, low: mine.low, high: mine.high, target: converted)
}

/// True when the person has stored at least one bound or target (a favourite-only row has none).
/// Twin: web `hasPersonalBounds` (lib/ranges.ts).
func hasPersonalBounds(_ range: MetricRangeOut?) -> Bool {
    guard let o = range else { return false }
    return o.low != nil || o.high != nil || o.target != nil || o.value2_low != nil || o.value2_high != nil
}

/// The editor's suggestion note: the delivered suggestion's (whenever it offers an edge), else — only
/// when NO summary was delivered and the person has no bounds, so the fields really opened on it — the
/// built-in band, sourced as the general adult reference. Twin: web EditRangeDialog `noteText`.
func rangeEditorNoteText(
    _ suggestion: ResolvedRangeOut?,
    summaryDelivered: Bool,
    hasPersonalBounds hasBounds: Bool,
    _ metric: String,
    _ unit: String?
) -> String? {
    if suggestion != nil { return suggestionNoteText(suggestion, metric, unit) }
    guard !summaryDelivered, !hasBounds else { return nil }
    let def = metricNormalRange(metric, unit)
    let def2 = metricNormalRange2(metric, unit)
    let band = DrawableBand(low: def?.0, high: def?.1, value2Low: def2?.0, value2High: def2?.1)
    guard let text = suggestionBandText(band) else { return nil }
    return RangeCopy.suggestionNote(text, unit, RangeCopy.SOURCE_GENERAL)
}

/// The entry-point button's text next to a "No reference range" caption: "Choose a range" when
/// the server has a suggestion to offer, else the plain "Edit range". One label for every screen.
/// Twin: Android `rangeActionLabel`.
func rangeActionLabel(_ suggestion: ResolvedRangeOut?, _ metric: String, _ unit: String?) -> String {
    hasRangeSuggestion(suggestion, metric, unit) ? RangeCopy.CHOOSE_RANGE : RangeCopy.EDIT_RANGE
}

/// The entry button's accessible name: its visible text plus the metric it acts on.
func rangeActionAccessibilityLabel(_ label: String, _ metricName: String) -> String { "\(label) for \(metricName)" }

/// Whether a metric series is pinned into the sparklines. Twin: web `isMetricFavorite`.
func isMetricFavorite(_ overrides: [MetricRangeOut]?, _ metric: String, _ customMetric: String?) -> Bool {
    findRangeOverride(overrides, metric, customMetric)?.favorite == true
}

// Checked measurement conversion: unsupported pairs never become numeric identities.
// Registry/evaluator ↔ Python measurement_units.py ↔ web units.ts ↔ Android/iOS Metrics.
// Fixtures: tests/fixtures/measurement_registry_v1.json, clinical_correctness.json.
// MEASUREMENT_REGISTRY_V1_JSON_BEGIN
let MEASUREMENT_REGISTRY_V1_JSON = #"""
{
  "registry_version": 1,
  "metrics": {
    "weight": {
      "canonical_unit": "kg",
      "dimension": "mass",
      "allowed_units": [
        "kg",
        "lb",
        "st",
        "g"
      ],
      "aliases": {
        "kg": "kg",
        "kgs": "kg",
        "kilo": "kg",
        "kilos": "kg",
        "kilogram": "kg",
        "kilograms": "kg",
        "kilogramme": "kg",
        "kilogrammes": "kg",
        "lb": "lb",
        "lbs": "lb",
        "pound": "lb",
        "pounds": "lb",
        "st": "st",
        "stone": "st",
        "stones": "st",
        "g": "g",
        "gram": "g",
        "grams": "g"
      },
      "scale_offset": {
        "kg": {
          "scale": 1.0,
          "offset": 0.0
        },
        "lb": {
          "scale": 0.45359237,
          "offset": 0.0
        },
        "st": {
          "scale": 6.35029318,
          "offset": 0.0
        },
        "g": {
          "scale": 0.001,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.2,
        "hard_max": 650.0,
        "soft_min": 2.0,
        "soft_max": 300.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "height": {
      "canonical_unit": "cm",
      "dimension": "length",
      "allowed_units": [
        "cm",
        "m",
        "mm",
        "in",
        "ft"
      ],
      "aliases": {
        "cm": "cm",
        "centimeter": "cm",
        "centimeters": "cm",
        "centimetre": "cm",
        "centimetres": "cm",
        "m": "m",
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "in": "in",
        "inch": "in",
        "inches": "in",
        "\"": "in",
        "ft": "ft",
        "foot": "ft",
        "feet": "ft",
        "'": "ft",
        "mm": "mm",
        "millimetre": "mm",
        "millimeter": "mm"
      },
      "scale_offset": {
        "cm": {
          "scale": 1.0,
          "offset": 0.0
        },
        "m": {
          "scale": 100,
          "offset": 0.0
        },
        "mm": {
          "scale": 0.1,
          "offset": 0.0
        },
        "in": {
          "scale": 2.54,
          "offset": 0.0
        },
        "ft": {
          "scale": 30.48,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 10.0,
        "hard_max": 280.0,
        "soft_min": 40.0,
        "soft_max": 230.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "waist": {
      "canonical_unit": "cm",
      "dimension": "length",
      "allowed_units": [
        "cm",
        "m",
        "mm",
        "in",
        "ft"
      ],
      "aliases": {
        "cm": "cm",
        "centimeter": "cm",
        "centimeters": "cm",
        "centimetre": "cm",
        "centimetres": "cm",
        "m": "m",
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "in": "in",
        "inch": "in",
        "inches": "in",
        "\"": "in",
        "ft": "ft",
        "foot": "ft",
        "feet": "ft",
        "'": "ft",
        "mm": "mm",
        "millimetre": "mm",
        "millimeter": "mm"
      },
      "scale_offset": {
        "cm": {
          "scale": 1.0,
          "offset": 0.0
        },
        "m": {
          "scale": 100,
          "offset": 0.0
        },
        "mm": {
          "scale": 0.1,
          "offset": 0.0
        },
        "in": {
          "scale": 2.54,
          "offset": 0.0
        },
        "ft": {
          "scale": 30.48,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 300.0,
        "soft_min": 40.0,
        "soft_max": 200.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "hip": {
      "canonical_unit": "cm",
      "dimension": "length",
      "allowed_units": [
        "cm",
        "m",
        "mm",
        "in",
        "ft"
      ],
      "aliases": {
        "cm": "cm",
        "centimeter": "cm",
        "centimeters": "cm",
        "centimetre": "cm",
        "centimetres": "cm",
        "m": "m",
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "in": "in",
        "inch": "in",
        "inches": "in",
        "\"": "in",
        "ft": "ft",
        "foot": "ft",
        "feet": "ft",
        "'": "ft",
        "mm": "mm",
        "millimetre": "mm",
        "millimeter": "mm"
      },
      "scale_offset": {
        "cm": {
          "scale": 1.0,
          "offset": 0.0
        },
        "m": {
          "scale": 100,
          "offset": 0.0
        },
        "mm": {
          "scale": 0.1,
          "offset": 0.0
        },
        "in": {
          "scale": 2.54,
          "offset": 0.0
        },
        "ft": {
          "scale": 30.48,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 300.0,
        "soft_min": 40.0,
        "soft_max": 200.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "head_circumference": {
      "canonical_unit": "cm",
      "dimension": "length",
      "allowed_units": [
        "cm",
        "m",
        "mm",
        "in",
        "ft"
      ],
      "aliases": {
        "cm": "cm",
        "centimeter": "cm",
        "centimeters": "cm",
        "centimetre": "cm",
        "centimetres": "cm",
        "m": "m",
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "in": "in",
        "inch": "in",
        "inches": "in",
        "\"": "in",
        "ft": "ft",
        "foot": "ft",
        "feet": "ft",
        "'": "ft",
        "mm": "mm",
        "millimetre": "mm",
        "millimeter": "mm"
      },
      "scale_offset": {
        "cm": {
          "scale": 1.0,
          "offset": 0.0
        },
        "m": {
          "scale": 100,
          "offset": 0.0
        },
        "mm": {
          "scale": 0.1,
          "offset": 0.0
        },
        "in": {
          "scale": 2.54,
          "offset": 0.0
        },
        "ft": {
          "scale": 30.48,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 80.0,
        "soft_min": 30.0,
        "soft_max": 65.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "bmi": {
      "canonical_unit": "kg/m²",
      "dimension": "bmi",
      "allowed_units": [
        "kg/m²"
      ],
      "aliases": {
        "kg/m²": "kg/m²",
        "kg/m2": "kg/m²",
        "kg/m^2": "kg/m²"
      },
      "scale_offset": {
        "kg/m²": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 5.0,
        "hard_max": 200.0,
        "soft_min": 12.0,
        "soft_max": 70.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "blood_pressure": {
      "canonical_unit": "mmHg",
      "dimension": "pressure",
      "allowed_units": [
        "mmHg",
        "kPa"
      ],
      "aliases": {
        "mmhg": "mmHg",
        "mm hg": "mmHg",
        "kpa": "kPa"
      },
      "scale_offset": {
        "mmHg": {
          "scale": 1.0,
          "offset": 0.0
        },
        "kPa": {
          "scale": 7.50062,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 30.0,
        "hard_max": 320.0,
        "soft_min": 80.0,
        "soft_max": 200.0,
        "value2_hard_min": 10.0,
        "value2_hard_max": 220.0
      }
    },
    "heart_rate": {
      "canonical_unit": "bpm",
      "dimension": "heart_rate",
      "allowed_units": [
        "bpm"
      ],
      "aliases": {
        "bpm": "bpm",
        "beats/min": "bpm",
        "beats per minute": "bpm"
      },
      "scale_offset": {
        "bpm": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 10.0,
        "hard_max": 300.0,
        "soft_min": 35.0,
        "soft_max": 200.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "resting_heart_rate": {
      "canonical_unit": "bpm",
      "dimension": "heart_rate",
      "allowed_units": [
        "bpm"
      ],
      "aliases": {
        "bpm": "bpm",
        "beats/min": "bpm",
        "beats per minute": "bpm"
      },
      "scale_offset": {
        "bpm": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 10.0,
        "hard_max": 250.0,
        "soft_min": 35.0,
        "soft_max": 120.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "blood_glucose": {
      "canonical_unit": "mmol/L",
      "dimension": "glucose",
      "allowed_units": [
        "mmol/L",
        "mg/dL"
      ],
      "aliases": {
        "mmol/l": "mmol/L",
        "mmoll": "mmol/L",
        "mmol per l": "mmol/L",
        "mmol/litre": "mmol/L",
        "mg/dl": "mg/dL",
        "mgdl": "mg/dL",
        "mg/dl.": "mg/dL",
        "mg per dl": "mg/dL"
      },
      "scale_offset": {
        "mmol/L": {
          "scale": 1.0,
          "offset": 0.0
        },
        "mg/dL": {
          "scale": 0.0554994394556615,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.3,
        "hard_max": 60.0,
        "soft_min": 3.0,
        "soft_max": 20.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "temperature": {
      "canonical_unit": "°C",
      "dimension": "temperature",
      "allowed_units": [
        "°C",
        "°F"
      ],
      "aliases": {
        "°c": "°C",
        "c": "°C",
        "celsius": "°C",
        "centigrade": "°C",
        "degc": "°C",
        "deg c": "°C",
        "°celsius": "°C",
        "°f": "°F",
        "f": "°F",
        "fahrenheit": "°F",
        "degf": "°F",
        "deg f": "°F"
      },
      "scale_offset": {
        "°C": {
          "scale": 1.0,
          "offset": 0.0
        },
        "°F": {
          "scale": 0.5555555555555556,
          "offset": -17.77777777777778
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 46.0,
        "soft_min": 35.0,
        "soft_max": 40.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "oxygen_saturation": {
      "canonical_unit": "%",
      "dimension": "percentage",
      "allowed_units": [
        "%"
      ],
      "aliases": {
        "%": "%",
        "percent": "%",
        "pct": "%"
      },
      "scale_offset": {
        "%": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 30.0,
        "hard_max": 100.0,
        "soft_min": 90.0,
        "soft_max": 100.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "respiratory_rate": {
      "canonical_unit": "/min",
      "dimension": "respiratory_rate",
      "allowed_units": [
        "/min"
      ],
      "aliases": {
        "/min": "/min"
      },
      "scale_offset": {
        "/min": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 2.0,
        "hard_max": 90.0,
        "soft_min": 8.0,
        "soft_max": 40.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "peak_flow": {
      "canonical_unit": "L/min",
      "dimension": "peak_flow",
      "allowed_units": [
        "L/min"
      ],
      "aliases": {
        "l/min": "L/min"
      },
      "scale_offset": {
        "L/min": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 1200.0,
        "soft_min": 100.0,
        "soft_max": 800.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "inr": {
      "canonical_unit": "",
      "dimension": "ratio",
      "allowed_units": [
        ""
      ],
      "aliases": {
        "": ""
      },
      "scale_offset": {
        "": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.3,
        "hard_max": 30.0,
        "soft_min": 0.8,
        "soft_max": 8.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "steps": {
      "canonical_unit": "steps",
      "dimension": "steps",
      "allowed_units": [
        "steps"
      ],
      "aliases": {
        "steps": "steps"
      },
      "scale_offset": {
        "steps": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 300000.0,
        "soft_min": 0.0,
        "soft_max": 60000.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "hrv": {
      "canonical_unit": "ms",
      "dimension": "rmssd",
      "allowed_units": [
        "ms"
      ],
      "aliases": {
        "ms": "ms",
        "millisecond": "ms",
        "milliseconds": "ms"
      },
      "scale_offset": {
        "ms": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.5,
        "hard_max": 600.0,
        "soft_min": 5.0,
        "soft_max": 250.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "hrv_sdnn": {
      "canonical_unit": "ms",
      "dimension": "sdnn",
      "allowed_units": [
        "ms"
      ],
      "aliases": {
        "ms": "ms",
        "millisecond": "ms",
        "milliseconds": "ms"
      },
      "scale_offset": {
        "ms": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.5,
        "hard_max": 600.0,
        "soft_min": 5.0,
        "soft_max": 250.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "vo2max": {
      "canonical_unit": "mL/kg/min",
      "dimension": "vo2max",
      "allowed_units": [
        "mL/kg/min"
      ],
      "aliases": {
        "ml/kg/min": "mL/kg/min"
      },
      "scale_offset": {
        "mL/kg/min": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 5.0,
        "hard_max": 100.0,
        "soft_min": 15.0,
        "soft_max": 85.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "calories_burned": {
      "canonical_unit": "kcal",
      "dimension": "energy",
      "allowed_units": [
        "kcal",
        "kJ"
      ],
      "aliases": {
        "kcal": "kcal",
        "cal": "kcal",
        "calories": "kcal",
        "kj": "kJ"
      },
      "scale_offset": {
        "kcal": {
          "scale": 1.0,
          "offset": 0.0
        },
        "kJ": {
          "scale": 0.2390057361376673,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 30000.0,
        "soft_min": 0.0,
        "soft_max": 8000.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "active_calories": {
      "canonical_unit": "kcal",
      "dimension": "energy",
      "allowed_units": [
        "kcal",
        "kJ"
      ],
      "aliases": {
        "kcal": "kcal",
        "cal": "kcal",
        "calories": "kcal",
        "kj": "kJ"
      },
      "scale_offset": {
        "kcal": {
          "scale": 1.0,
          "offset": 0.0
        },
        "kJ": {
          "scale": 0.2390057361376673,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 30000.0,
        "soft_min": 0.0,
        "soft_max": 6000.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "cigarettes": {
      "canonical_unit": "/day",
      "dimension": "cigarettes",
      "allowed_units": [
        "/day"
      ],
      "aliases": {
        "/day": "/day"
      },
      "scale_offset": {
        "/day": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 200.0,
        "soft_min": 0.0,
        "soft_max": 60.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "alcohol_units": {
      "canonical_unit": "units",
      "dimension": "alcohol_units",
      "allowed_units": [
        "units"
      ],
      "aliases": {
        "units": "units"
      },
      "scale_offset": {
        "units": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 200.0,
        "soft_min": 0.0,
        "soft_max": 30.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "screen_time": {
      "canonical_unit": "min",
      "dimension": "duration",
      "allowed_units": [
        "min",
        "h"
      ],
      "aliases": {
        "min": "min",
        "mins": "min",
        "minute": "min",
        "minutes": "min",
        "h": "h",
        "hr": "h",
        "hour": "h",
        "hours": "h"
      },
      "scale_offset": {
        "min": {
          "scale": 1.0,
          "offset": 0.0
        },
        "h": {
          "scale": 60,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 1440.0,
        "soft_min": 0.0,
        "soft_max": 960.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    }
  }
}
"""#
// MEASUREMENT_REGISTRY_V1_JSON_END
private struct MeasurementRegistryDescriptor: Decodable { var registry_version: Int; var metrics: [String: MetricUnitDefinitionOut] }
private let MEASUREMENT_REGISTRY_DESCRIPTOR = try! JSONDecoder().decode(MeasurementRegistryDescriptor.self, from: Data(MEASUREMENT_REGISTRY_V1_JSON.utf8))
let MEASUREMENT_REGISTRY_VERSION = MEASUREMENT_REGISTRY_DESCRIPTOR.registry_version
let MEASUREMENT_REGISTRY_V1 = MEASUREMENT_REGISTRY_DESCRIPTOR.metrics
enum ConversionResult { case ok(Double), unsupported(String) }
private func measurementUnitKey(_ raw: String) -> String {
    raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        .replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression)
        .replacingOccurrences(of: #"\s*/\s*"#, with: "/", options: .regularExpression)
}
func metricDefinition(_ metric: String, _ registry: [String: MetricUnitDefinitionOut] = MEASUREMENT_REGISTRY_V1) -> MetricUnitDefinitionOut? { registry[metric] }
/// True for a scale whose zero is arbitrary: temperature, and a custom series kept in °C or °F. A CV or a
/// percentage change divides by the value, so the same readings would give another answer in the other unit.
/// TWIN: web lib/units.ts ↔ Android ui/Metrics.kt `isIntervalScale`.
func isIntervalScale(_ metric: String, _ unit: String?) -> Bool {
    if metric == "other" {
        guard let unit, !unit.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
        return normaliseMeasurementUnit("temperature", unit) != nil
    }
    return metricDefinition(metric)?.dimension == "temperature"
}
func normaliseMeasurementUnit(_ metric: String, _ raw: String?, _ registry: [String: MetricUnitDefinitionOut] = MEASUREMENT_REGISTRY_V1) -> String? {
    guard let d = metricDefinition(metric,registry) else { return metric == "other" ? (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines) : nil }
    guard let raw, !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return d.canonical_unit }
    return d.aliases[measurementUnitKey(raw)]
}
func convertMetricValueChecked(_ metric: String, _ value: Double, _ from: String?, _ to: String?, _ kind: String = "value", _ count: Double? = nil, _ registry: [String: MetricUnitDefinitionOut] = MEASUREMENT_REGISTRY_V1) -> ConversionResult {
    let d = metricDefinition(metric,registry)
    guard let src = normaliseMeasurementUnit(metric, from,registry), let dst = normaliseMeasurementUnit(metric, to,registry) else { return .unsupported("unit") }
    if d == nil && (metric != "other" || src != dst) { return .unsupported("unit") }
    let a: AffineUnitOut, c: AffineUnitOut
    if let d {
        guard let source=d.scale_offset[src], let destination=d.scale_offset[dst] else { return .unsupported("unit") }
        a=source; c=destination
    } else { a=AffineUnitOut(scale:1,offset:0); c=a }
    guard a.scale.isFinite, a.scale > 0, a.offset.isFinite, c.scale.isFinite, c.scale > 0, c.offset.isFinite else { return .unsupported("unit") }
    guard value.isFinite else { return .unsupported("non_finite") }
    if kind == "total" { guard let count, count.isFinite, count >= 0, count == floor(count) else { return .unsupported("count") } }
    let scale = a.scale / c.scale, offset = (a.offset - c.offset) / c.scale
    let converted = kind == "spread" ? abs(scale)*value : scale*value + offset*(kind == "total" ? count! : 1)
    return converted.isFinite ? .ok(converted) : .unsupported("non_finite")
}
func metricValueOrNull(_ metric: String, _ value: Double, _ from: String?, _ to: String?, _ kind: String = "value", _ count: Double? = nil, _ registry: [String: MetricUnitDefinitionOut] = MEASUREMENT_REGISTRY_V1) -> Double? {
    if case .ok(let value) = convertMetricValueChecked(metric, value, from, to, kind, count,registry) { return value }
    return nil
}
struct MeasurementRegistrySelection { var registry: [String: MetricUnitDefinitionOut]; var source: String; var unsupportedVersion: Bool }
func selectMeasurementRegistry(_ fetched: MeasurementReferenceOut?) -> MeasurementRegistrySelection {
    let compatible = fetched?.registry_version == MEASUREMENT_REGISTRY_VERSION && fetched?.metrics == MEASUREMENT_REGISTRY_V1
    return MeasurementRegistrySelection(registry: MEASUREMENT_REGISTRY_V1, source: compatible ? "server" : "bundled", unsupportedVersion: fetched != nil && !compatible)
}
func entryBoundNumber(_ value: Double) -> String {
    String(format: "%.8f", locale: Locale(identifier: "en_US_POSIX"), value).replacingOccurrences(of: #"\.?0+$"#, with: "", options: .regularExpression)
}
func inputLimits(_ metric: String, _ unit: String?, _ field: String = "value") -> (Double?, Double?) {
    guard let d = MEASUREMENT_REGISTRY_V1[metric], let b = d.bounds else { return (nil, nil) }
    let lo = field == "value2" ? b.value2_hard_min : b.hard_min
    let hi = field == "value2" ? b.value2_hard_max : b.hard_max
    return (lo.flatMap { metricValueOrNull(metric, $0, d.canonical_unit, unit) }, hi.flatMap { metricValueOrNull(metric, $0, d.canonical_unit, unit) })
}
func measurementEntryRefusal(_ metric: String, _ value: Double, _ value2: Double?, _ unit: String?) -> MeasurementRefusalOut? {
    let d = MEASUREMENT_REGISTRY_V1[metric]
    if let d, normaliseMeasurementUnit(metric, unit) == nil { return MeasurementRefusalOut(code: "measurement_unit_unsupported", metric_type: metric, field: "unit", entered_unit: unit, allowed_units: d.allowed_units, min: nil, max: nil) }
    for (field, v) in [("value", Optional(value)), ("value2", value2)] {
        guard let v else { continue }
        let (low, high) = inputLimits(metric, unit, field)
        if !v.isFinite || low.map({ v < $0 }) == true || high.map({ v > $0 }) == true { return MeasurementRefusalOut(code: "measurement_value_out_of_bounds", metric_type: metric, field: field, entered_unit: unit, allowed_units: d?.allowed_units ?? [], min: low, max: high) }
    }
    return nil
}
func measurementRefusalMessage(_ detail: MeasurementRefusalOut) -> String {
    let label = prettyMetric(detail.metric_type, nil)
    if detail.code == "measurement_unit_unsupported" { return "Choose a supported unit for \(label): \(detail.allowed_units.joined(separator: ", ")). Your entry is still here." }
    let entered = detail.entered_unit?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    let u = entered.isEmpty ? (MEASUREMENT_REGISTRY_V1[detail.metric_type]?.canonical_unit ?? "") : entered
    guard let low = detail.min, let high = detail.max else { return "Enter a finite value for \(label)." }
    return "Enter \(label) between \(entryBoundNumber(low)) and \(entryBoundNumber(high))\(u.isEmpty ? "" : " " + u)."
}
func unusualNote(_ metric: String, _ value: Double, _ unit: String?, _ enteredText: String? = nil) -> String? {
    guard let d = MEASUREMENT_REGISTRY_V1[metric], let b = d.bounds, measurementEntryRefusal(metric, value, nil, unit) == nil,
          let low = metricValueOrNull(metric, b.soft_min, d.canonical_unit, unit), let high = metricValueOrNull(metric, b.soft_max, d.canonical_unit, unit) else { return nil }
    if value >= low && value <= high { return nil }
    let entered = unit?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    let u = entered.isEmpty ? d.canonical_unit : entered
    let suffix = u.isEmpty ? "" : " " + u
    return "\(enteredText ?? entryBoundNumber(value))\(suffix) is outside the usual entry range of \(entryBoundNumber(low))–\(entryBoundNumber(high))\(suffix). Check the value and unit before saving."
}

/// Twins: web measurementBounds.ts ↔ Android Metrics.kt. parseNumber owns decimal parsing.
struct MeasurementEntryError { var field: String; var message: String }
func measurementDraftError(_ metric: String, _ value: String, _ value2: String?, _ unit: String) -> MeasurementEntryError? {
    guard let v = parseNumber(value) else { return MeasurementEntryError(field: "value", message: DECIMAL_HINT) }
    let second = value2?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    let v2 = second.isEmpty ? nil : parseNumber(second)
    if !second.isEmpty && v2 == nil { return MeasurementEntryError(field: "value2", message: DECIMAL_HINT) }
    return measurementEntryRefusal(metric, v, v2, unit).map { MeasurementEntryError(field: $0.field, message: measurementRefusalMessage($0)) }
}
func measurementRefusalFromBody(_ body: String) -> MeasurementRefusalOut? {
    struct Envelope: Decodable { var detail: MeasurementRefusalOut }
    guard let data = body.data(using: .utf8), let d = try? JSONDecoder().decode(Envelope.self, from: data).detail,
          ["measurement_unit_unsupported", "measurement_value_out_of_bounds"].contains(d.code) else { return nil }
    return d
}
enum MeasurementSubmitDecision: Equatable { case refused, confirm, save }
func measurementSubmitDecision(_ error: MeasurementEntryError?, _ prompt: String?, _ confirmed: Bool) -> MeasurementSubmitDecision {
    if error != nil { return .refused }
    return prompt != nil && !confirmed ? .confirm : .save
}

/// Round to ≤2 decimals (tidy converted display values).
func tidyNumber(_ v: Double) -> Double { mathRound(v * 100) / 100.0 }

// Body composition — BMI + its body-shape alternatives, derived from latest readings.
// Twin: web `web/src/lib/schedule.ts` computeBmi/computeWhtr/computeWhr/computeBri —
// keep the formulas byte-identical. Inputs are pre-normalised to cm/kg by the caller
// (via metricValueOrNull). Category bands live beside `bmiCategory` in `Analytics.swift`.

/// Body mass index from weight (kg) and height (cm), 1 dp.
func computeBmi(_ weightKg: Double, _ heightCm: Double) -> Double? {
    if weightKg <= 0 || heightCm <= 0 { return nil }
    let m = heightCm / 100.0
    return mathRound(weightKg / (m * m) * 10) / 10.0
}

/// Waist-to-height ratio (dimensionless). Healthy < 0.5.
func computeWhtr(_ waistCm: Double, _ heightCm: Double) -> Double? {
    if waistCm <= 0 || heightCm <= 0 { return nil }
    return mathRound(waistCm / heightCm * 100) / 100.0
}

/// Waist-to-hip ratio (dimensionless). Risk thresholds are sex-specific.
func computeWhr(_ waistCm: Double, _ hipCm: Double) -> Double? {
    if waistCm <= 0 || hipCm <= 0 { return nil }
    return mathRound(waistCm / hipCm * 100) / 100.0
}

/// Body Roundness Index — a visceral-adiposity estimate from waist & height.
/// BRI = 364.2 − 365.5 × √(1 − [(WC / 2π) / (0.5 × H)]²), WC & H in the same unit.
func computeBri(_ waistCm: Double, _ heightCm: Double) -> Double? {
    if waistCm <= 0 || heightCm <= 0 { return nil }
    let ratio = waistCm / (2 * Double.pi) / (0.5 * heightCm)
    let inner = 1 - ratio * ratio
    if inner <= 0 { return nil }
    return mathRound((364.2 - 365.5 * inner.squareRoot()) * 10) / 10.0
}

/// Selectable units per metric — the first is the default. Weight and height can
/// each use their own system (e.g. 101 kg + 6 ft). Metrics not listed keep a single
/// free-text unit. Mirrors the web `UNIT_OPTIONS`.

// The imperial default unit per metric — only where metric vs imperial differ. Twin: web
// lib/schedule.ts IMPERIAL_DEFAULT_UNIT. (Temperature is driven by the °C/°F setting, not here.)
private let IMPERIAL_DEFAULT_UNIT: [String: String] = [
    "weight": "lb",
    "height": "in",
    "waist": "in",
    "hip": "in",
    "head_circumference": "in",
    // Blood glucose is deliberately NOT here: its unit follows the account COUNTRY, not the
    // metric/imperial toggle. See glucoseDefaultUnit.
]

// Countries that report blood glucose in mg/dL; everyone else uses mmol/L. Twin: web/Android.
private let MGDL_COUNTRIES: Set<String> = ["US", "DE", "FR", "IT", "ES", "JP", "IL", "AT", "BE", "PT"]

/// The blood-glucose unit for an account country — mg/dL in the US and a few others, mmol/L
/// everywhere else (and when unknown). Twin: web/Android `glucoseDefaultUnit`.
func glucoseDefaultUnit(_ country: String?) -> String {
    if let c = country, MGDL_COUNTRIES.contains(c.trimmingCharacters(in: .whitespaces).uppercased()) {
        return "mg/dL"
    }
    return "mmol/L"
}

/// The unit to pre-fill when logging `metric`, honouring the device's metric/imperial default.
/// Twin: web lib/schedule.ts metricDefaultUnit.
func metricDefaultUnit(_ metric: String, _ system: String) -> String {
    if system == "imperial" && metric != "temperature" {
        if let u = IMPERIAL_DEFAULT_UNIT[metric] { return u }
    }
    return defaultUnit(metric)
}

/// Allowed unit suggestions for a metric, preferred-system unit first (custom text still
/// allowed on top — see the add-measurement unit field). Twin: web metricUnitOptions.
func metricUnitOptions(_ metric: String, _ system: String = "metric", _ registry: [String: MetricUnitDefinitionOut] = MEASUREMENT_REGISTRY_V1) -> [String] {
    guard let opts = registry[metric]?.allowed_units else { return [] }
    let pref = system == "imperial" ? IMPERIAL_DEFAULT_UNIT[metric] : nil
    if let pref { return [pref] + opts.filter { $0 != pref } }
    return opts
}

/// Coarse observation-source labels (mirrors the web SOURCE_LABEL).
private let SOURCE_LABEL: [String: String] = [
    "manual": "Manual",
    "home_test": "Home test",
    "device": "Device",
    "lab_import": "Lab",
    "health_app": "Health app",
    // Logged through an AI assistant connector (app/mcp_patient). TWIN: web labs.ts SOURCE_LABEL ↔ Android ui/Metrics.kt.
    "assistant": "Assistant",
]

/// Friendly provenance for a reading: the specific registered source if we have
/// one, else the coarse observation-source label ("Manual", "Health app", …).
/// Missing provenance is unknown and has no label (Codable defaults absent source to "").
func sourceLabel(_ source: String?, _ sourceLabel: String?, _ sourceApp: String? = nil) -> String {
    guard let source, !source.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return "" }
    // Integration · sub-provider (the originating app under Health Connect etc.), so a reading
    // reads e.g. "Health Connect · Fitbit". TWIN: web measurementSourceLabel / Android sourceLabel.
    let base = sourceLabel
        ?? SOURCE_LABEL[source]
        ?? source.replacingOccurrences(of: "_", with: " ").replaceFirstCharUppercase()
    if let sourceApp { return "\(base) · \(sourceApp)" }
    return base
}

// The user's last-used unit per metric becomes their default — so someone who logs
// weight in lb or height in ft only picks it once. Stored locally (display-only).
// iOS substitution: SharedPreferences("mm_unit_prefs") → UserDefaults (no Context param).
private let UNIT_PREFS_KEY_PREFIX = "mm_unit_prefs."

// The default unit falls back to the account's synced metric/imperial preference
// (UnitSystemPrefs, set from `me.unit_system` on load — twin of the web `Me.unit_system`); the
// per-metric last-used unit below stays device-local (a local convenience).
func rememberedUnit(_ metric: String) -> String {
    rememberedUnit(metric, nil)
}

/// As `rememberedUnit`, but blood glucose falls back to the account COUNTRY's convention
/// (mg/dL vs mmol/L) rather than the metric/imperial toggle. A stored per-metric
/// pref still wins. Twin: web/Android `rememberedUnit(..., country)`.
func rememberedUnit(_ metric: String, _ country: String?) -> String {
    // Every custom series shares this one metric: the last one's unit says nothing about the next.
    if metric == "other" { return "" }
    if let stored = UserDefaults.standard.string(forKey: UNIT_PREFS_KEY_PREFIX + metric) {
        if let unit = normaliseMeasurementUnit(metric,stored) { return unit }
    }
    return metric == "blood_glucose"
        ? glucoseDefaultUnit(country)
        : metricDefaultUnit(metric, UnitSystemPrefs.system)
}

func rememberUnit(_ metric: String, _ unit: String) {
    UserDefaults.standard.set(unit, forKey: UNIT_PREFS_KEY_PREFIX + metric)
}

/// Java `Math.round` parity (half-up, incl. negatives) — the Kotlin/web twins both round this way.
private func mathRound(_ v: Double) -> Double { (v + 0.5).rounded(.down) }

private extension String {
    /// Kotlin `replaceFirstChar { it.uppercase() }`.
    func replaceFirstCharUppercase() -> String {
        isEmpty ? self : prefix(1).uppercased() + dropFirst()
    }
}

/// Fetched measurement boundary. TWIN: web units.ts ↔ Android ui/Metrics.kt.
/// Originals stay available to details/edit/capture; arithmetic only receives a copied lane.
func measurementForComputation(_ m: MeasurementOut, _ registry: [String: MetricUnitDefinitionOut] = MEASUREMENT_REGISTRY_V1) -> MeasurementOut? {
    guard m.canonical_version == MEASUREMENT_REGISTRY_VERSION else { return nil }
    if m.metric_type == "other" {
        guard m.canonical_status == "custom", m.value.isFinite, m.value2?.isFinite != false else { return nil }
        var copy=m; copy.unit=m.unit ?? ""; return copy
    }
    guard let d=metricDefinition(m.metric_type,registry), m.canonical_status == "ready",
          let value=m.canonical_value, value.isFinite, m.canonical_unit == d.canonical_unit,
          m.canonical_value2?.isFinite != false, (m.value2 == nil && m.metric_type != "blood_pressure") || m.canonical_value2 != nil else { return nil }
    var copy=m; copy.value=value; copy.value2=m.canonical_value2; copy.unit=d.canonical_unit
    return copy
}
func measurementForDisplay(_ m: MeasurementOut, _ unit: String?, _ registry: [String: MetricUnitDefinitionOut] = MEASUREMENT_REGISTRY_V1) -> MeasurementOut? {
    guard var copy=measurementForComputation(m,registry),
          let value=metricValueOrNull(copy.metric_type,copy.value,copy.unit,unit,"value",nil,registry) else { return nil }
    if let value2=copy.value2 {
        guard let converted=metricValueOrNull(copy.metric_type,value2,copy.unit,unit,"value",nil,registry) else { return nil }
        copy.value2=converted
    }
    copy.value=value; copy.unit=normaliseMeasurementUnit(copy.metric_type,unit,registry)
    return copy
}
func measurementReviewLabel(_ status: String?) -> String? {
    status == "ready" || status == "custom" ? nil : "Unit needs review — excluded from calculations"
}

/// The ONE unit an account reads a known metric in wherever a checked value is SHOWN: °C/°F
/// setting for temperature, account COUNTRY for blood glucose, metric/imperial system for the
/// rest (nil system = metric). Nil for a custom series (its own unit is its scale) or an unknown
/// metric. TWIN: web lib/schedule.ts ↔ Android ui/Metrics.kt `measurementDisplayUnit`; vectors
/// tests/fixtures/measurement_display_unit_v1.json.
func measurementDisplayUnit(_ metric: String, _ system: String?, _ country: String?, _ temperatureUnit: String?) -> String? {
    if metric == "other" || metricDefinition(metric) == nil { return nil }
    if metric == "temperature" { return temperatureUnit == "f" ? "°F" : "°C" }
    if metric == "blood_glucose" { return glucoseDefaultUnit(country) }
    return metricDefaultUnit(metric, system == "imperial" ? "imperial" : "metric")
}

/// `measurementDisplayUnit` for a signed-in account, read from its own /me (never a process
/// global). TWIN: Android ui/Metrics.kt `accountDisplayUnit`.
func accountDisplayUnit(_ metric: String, _ me: Me?) -> String? {
    measurementDisplayUnit(metric, me?.unit_system, me?.country, me?.temperature_unit)
}

/// The unit an account's glucose card reads in. TWIN: Android ui/Metrics.kt `accountGlucoseUnit`.
func accountGlucoseUnit(_ me: Me?) -> String { accountDisplayUnit("blood_glucose", me) ?? GLUCOSE_DISPLAY_UNIT }

/// A fetched observation as the account sees it: a known metric in its display unit, a custom
/// series on its own scale. Nil when it is excluded from calculations.
func measurementForAccount(_ m: MeasurementOut, _ me: Me?) -> MeasurementOut? {
    guard let unit = accountDisplayUnit(m.metric_type, me) else { return measurementForComputation(m) }
    return measurementForDisplay(m, unit)
}

/// A canonical bucket shown in `unit`: extremes and means affine, spreads scale-only, the total
/// `scale * total + offset * count`. A custom or mixed-unit bucket is returned as it is; nil when a
/// present figure cannot be converted. TWIN: web lib/units.ts ↔ Android ui/Metrics.kt.
func measurementDailyForDisplay(_ d: MeasurementDailyOut, _ unit: String, _ registry: [String: MetricUnitDefinitionOut] = MEASUREMENT_REGISTRY_V1) -> MeasurementDailyOut? {
    if d.metric_type == "other" || d.mixed_units { return d }
    guard let to = normaliseMeasurementUnit(d.metric_type, unit, registry) else { return nil }
    var failed = false
    func conv(_ v: Double?, _ kind: String = "value") -> Double? {
        guard let v else { return nil }
        let out = metricValueOrNull(d.metric_type, v, d.unit, to, kind, kind == "total" ? Double(d.count) : nil, registry)
        if out == nil { failed = true }
        return out
    }
    var out = d
    if d.count > 0 { out.unit = to }
    out.mean = conv(d.mean); out.min = conv(d.min); out.max = conv(d.max)
    out.first = conv(d.first); out.last = conv(d.last); out.total = conv(d.total, "total")
    out.sd = conv(d.sd, "spread"); out.sd_sample = conv(d.sd_sample, "spread")
    out.value2_mean = conv(d.value2_mean); out.value2_min = conv(d.value2_min); out.value2_max = conv(d.value2_max)
    out.value2_first = conv(d.value2_first); out.value2_last = conv(d.value2_last); out.value2_sd = conv(d.value2_sd, "spread")
    return failed ? nil : out
}
/// Custom scales remain separate even when they share a metric name.
func measurementComputationKey(_ m: MeasurementOut) -> String {
    seriesKey(m) + (m.metric_type == "other" ? "\u{001f}\(m.unit ?? "")" : "")
}
func measurementExclusionNote(_ rows: [MeasurementOut]) -> String? {
    measurementExclusionNote(excluded: rows.filter { measurementForComputation($0) == nil }.count)
}
func measurementExclusionNote(excluded: Int) -> String? {
    excluded == 0 ? nil : "\(excluded) excluded from calculations — Unit needs review."
}

/// A bucket's last is only the last ELIGIBLE observation. TWIN: Android Metrics.kt;
/// web sparklines check the newest original, and viewer series summaries use this same exclusion rule.
func measurementBucketLatestAvailable(_ bucket: MeasurementDailyOut) -> Bool {
    bucket.excluded_unconvertible == 0 && bucket.unavailable_reason == nil
}

func latestMeasurementForComputation(_ rows: [MeasurementOut]) -> MeasurementOut? {
    rows.max { measuredMillis($0.measured_at) < measuredMillis($1.measured_at) }.flatMap { measurementForComputation($0) }
}

/// Report rows are drawing samples, not complete analytics. TWIN: Android Metrics.kt.
func reportMeasurementForDisplay(_ m: ReportMeasurementItem) -> ReportMeasurementItem? {
    guard let value=m.value else { return nil }
    let original=MeasurementOut(id:"report",member_id:"report",metric_type:m.metric_type,unit:m.unit,measured_at:m.measured_at,value:value,value2:m.value2,custom_metric:m.custom_metric,canonical_value:m.canonical_value,canonical_value2:m.canonical_value2,canonical_unit:m.canonical_unit,canonical_status:m.canonical_status,canonical_version:m.canonical_version)
    guard let checked=measurementForComputation(original) else { return nil }
    var copy=m; copy.value=checked.value; copy.value2=checked.value2; copy.unit=checked.unit
    return copy
}

let REPORT_MEASUREMENT_SUMMARY_UNAVAILABLE = "Measurement summary unavailable — report samples are for drawing only."

/// Discover every custom scale, including buckets outside the raw index's bounded window. A
/// mixed-scale bucket (an older server's one unitless row for a two-unit day) is no "Unitless"
/// scale. TWIN: Android Metrics.kt / web useMeasurementSeries scale selector.
func measurementCustomUnits(_ rows:[MeasurementOut], _ buckets:[MeasurementDailyOut], _ key:String) -> [String] {
    let units=rows.filter { seriesKey($0) == key }.map { $0.unit ?? "" } + buckets.filter { bucket in
        let bucketKey=bucket.metric_type == "other" && !(bucket.custom_metric ?? "").isEmpty ? (promotedMetricFor(bucket.custom_metric) ?? "other:\(bucket.custom_metric!)") : bucket.metric_type
        return bucketKey == key && !bucket.mixed_units
    }.map { $0.unit ?? "" }
    return Array(Set(units)).sorted()
}
