import Foundation
@testable import DossierMD

// Test support: server-shaped delivered policies, so a unit test reads what the server
// would deliver — never a local default. TWIN: web `test/measurementSummaryFixtures.ts`
// (`resolvedBand`) ↔ Android `ui/SummaryTestSupport.kt`.

/// A delivered range: every supplied edge available and included, every missing edge absent. Since
/// user-owned ranges the server's `resolved_range` holds ONLY the person's own
/// components, so the default is a "Personal target" with `personal` sources; pass
/// `label: "General reference"` / `"Condition-based target"` (and `source:`) to model a SUGGESTION.
func testDelivered(_ unit: String?, _ low: Double?, _ high: Double?, _ low2: Double? = nil, _ high2: Double? = nil,
                   target: Double? = nil, label: String = "Personal target", source: String = "personal") -> ResolvedRangeOut {
    func state(_ v: Double?) -> String { v == nil ? "absent" : "available" }
    func from(_ v: Double?) -> String { v == nil ? "none" : source }
    return ResolvedRangeOut(
        hi2_inclusive: true, hi_inclusive: true, high: high, label: label,
        lo2_inclusive: true, lo_inclusive: true, low: low,
        sources: RangeSourcesOut(high: from(high), low: from(low), target: from(target),
                                 value2_high: from(high2), value2_low: from(low2)),
        states: RangeStatesOut(high: state(high), low: state(low), target: state(target),
                               value2_high: state(high2), value2_low: state(low2)),
        target: target, unit: unit, value2_high: high2, value2_low: low2
    )
}

/// A canonical reading of `metric`, its stored values already in their canonical unit.
func testReading(_ metric: String, _ unit: String?, _ value: Double, _ value2: Double? = nil,
                 at: String = "2026-10-16T08:00:00Z", member: String = "m1", custom: String? = nil) -> MeasurementOut {
    MeasurementOut(id: "r-\(metric)-\(value)-\(value2 ?? -1)", member_id: member, metric_type: metric, unit: unit,
                   measured_at: at, value: value, value2: value2, notes: nil, source: "manual", source_id: nil,
                   source_label: nil, source_app: nil, custom_metric: custom, original_unit: nil,
                   canonical_value: value, canonical_value2: value2, canonical_unit: unit,
                   canonical_status: metric == "other" ? "custom" : "ready", canonical_version: 1)
}

private final class SummaryTestSupportBundle {}

/// A complete label summary covering `reading`'s UTC day, carrying `range` as its policy. Built
/// from the shared `complete` wire case, so every decoded field is server-shaped.
func testPolicyFor(_ range: ResolvedRangeOut?, _ reading: MeasurementOut, suggested: ResolvedRangeOut? = nil) throws -> SummaryState {
    let utc = TimeZone(identifier: "UTC")!
    guard let window = accountDayWindow(reading.measured_at, utc) else { return .unavailable(SUMMARY_UNAVAILABLE) }
    let url = Bundle(for: SummaryTestSupportBundle.self).url(forResource: "measurement_summary_contract_v1", withExtension: "json")!
    let wire = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as! [String: Any]
    var json = (wire["cases"] as! [String: Any])["complete"] as! [String: Any]
    for key in ["profile", "verdicts", "bands"] { json[key] = [] }
    for key in ["latest", "trend", "daily_totals", "urgency", "custom_metric", "resolved_range", "suggested_range"] { json.removeValue(forKey: key) }
    json["metric_type"] = reading.metric_type
    json["member_id"] = reading.member_id
    json["tz"] = "UTC"
    json["window_start"] = window.start
    json["window_end_exclusive"] = window.end
    if let custom = reading.custom_metric { json["custom_metric"] = custom }
    if let unit = summaryUnitFor(reading.metric_type, reading.unit) { json["unit"] = unit }
    if let range {
        json["resolved_range"] = try JSONSerialization.jsonObject(with: JSONEncoder().encode(range))
    }
    if let suggested {
        json["suggested_range"] = try JSONSerialization.jsonObject(with: JSONEncoder().encode(suggested))
    }
    let summary = try JSONDecoder().decode(SeriesSummaryOut.self, from: JSONSerialization.data(withJSONObject: json))
    return .ready(summary)
}
