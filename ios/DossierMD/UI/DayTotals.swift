import Foundation

// Which readings make up a day's total of a cumulative metric (steps, calories, …).
//
// A phone and a cloud wearable both report the same walk, so adding every reading counts it twice
// (ADR-0076). For one person, series and day the total takes ONE automatic source: a cloud
// connection that reported the day (several: the first label alphabetically), else the phone's
// merged total (`health_app` with no writer named), else every other automatic reading added up.
// Readings a person entered themselves are always added on top. Only day TOTALS leave readings
// out: counts, latest values and lists still see every one.
//
// TWIN: app/services/day_total_sources.py ↔ web lib/dayTotals.ts ↔ android ui/DayTotals.kt, all on
// tests/fixtures/day_total_sources_v1.json.

/// The label each cloud connector stamps as `source_app`.
let DAY_TOTAL_CLOUD_LABELS = ["Dexcom", "Fitbit", "Oura", "Polar", "Strava", "Withings"]
let DAY_TOTAL_TYPED_SOURCES = ["assistant", "home_test", "manual", "voice"]

/// The automatic source a reading belongs to, best first in string order; nil = typed in.
private func dayTotalRank(_ m: MeasurementOut) -> String? {
    if DAY_TOTAL_TYPED_SOURCES.contains(m.source) { return nil }
    let app = m.source_app ?? ""
    if m.source == "device" && DAY_TOTAL_CLOUD_LABELS.contains(app) { return "0\(app)" }
    if m.source == "health_app" && app.isEmpty { return "1" }
    return "2"
}

/// The civil day a reading was taken on, in `zone`.
func measuredDay(_ m: MeasurementOut, in zone: TimeZone) -> String {
    isoDate(Date(timeIntervalSince1970: Double(measuredMillis(m.measured_at)) / 1000.0), in: zone)
}

/// The day an instant falls on in the zone its time is shown in. Twins: web `accountDay` ↔ Android.
func accountDay(_ iso: String) -> String {
    isoDate(Date(timeIntervalSince1970: Double(measuredMillis(iso)) / 1000.0), in: displayZone())
}

/// The readings that make up each day's total, in their given order. Pass one series' readings,
/// only those with a usable value; `dayOf` names the day.
func countedInDayTotal(_ readings: [MeasurementOut], _ dayOf: (MeasurementOut) -> String) -> [MeasurementOut] {
    let ranked = readings.map { (reading: $0, day: dayOf($0), rank: dayTotalRank($0)) }
    var best: [String: String] = [:]
    for item in ranked {
        guard let rank = item.rank else { continue }
        if let current = best[item.day], current <= rank { continue }
        best[item.day] = rank
    }
    return ranked.filter { $0.rank == nil || $0.rank == best[$0.day] }.map { $0.reading }
}
