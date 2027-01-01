import XCTest
@testable import DossierMD

/// TWIN: web `measurementPicker.test.ts`, Android `MeasurementPickerTest`.
final class MeasurementPickerTests: XCTestCase {
    private func reading(_ metric: String, _ at: String, source: String = "manual", custom: String? = nil) throws -> MeasurementOut {
        var json: [String: Any] = ["id": "\(metric)-\(at)", "member_id": "mem-1", "metric_type": metric, "unit": "u",
                                   "measured_at": at, "value": 1.0, "source": source]
        json["custom_metric"] = custom
        return try JSONDecoder().decode(MeasurementOut.self, from: JSONSerialization.data(withJSONObject: json))
    }

    func testRecentIsWhatThePersonTypedNewestFirstNeverASync() throws {
        let rows = [
            try reading("steps", "2026-12-30T09:00:00Z", source: "health_app"),
            try reading("weight", "2026-12-28T09:00:00Z"),
            try reading("other", "2026-12-29T09:00:00Z", custom: "Ketones"),
            try reading("heart_rate", "2026-12-27T09:00:00Z", source: "home_test"),
            try reading("other", "2026-12-30T10:00:00Z"),
        ]
        XCTAssertEqual(recentTypedSeries(rows), ["other:Ketones", "weight", "heart_rate"])
    }

    func testTheOpenedSeriesLeadsAndTheUsualThreeFillTheRest() {
        XCTAssertEqual(shortcutSeries(opened: "blood_pressure", picked: "blood_pressure", recent: []), ["blood_pressure", "weight", "blood_glucose"])
        XCTAssertEqual(shortcutSeries(opened: "steps", picked: "steps", recent: ["inr"]), ["steps", "inr", "blood_pressure"])
        XCTAssertEqual(shortcutSeries(opened: "weight", picked: "weight", recent: ["inr", "weight", "hrv", "height"]), ["weight", "inr", "hrv"])
    }

    func testChoosingATileMovesNothingAndChoosingFromTheListTakesTheLastTile() {
        let recent = ["weight", "inr"]
        XCTAssertEqual(shortcutSeries(opened: "blood_pressure", picked: "inr", recent: recent), ["blood_pressure", "weight", "inr"])
        XCTAssertEqual(shortcutSeries(opened: "blood_pressure", picked: "hrv", recent: recent), ["blood_pressure", "weight", "hrv"])
    }

    func testTheListHoldsEveryMetricOnceAndThePersonsOwnSeries() {
        let sections = measurementSections(recent: ["weight"], own: ["Ketones"])
        XCTAssertEqual(sections.first?.title, "Recent")
        let listed = sections.dropFirst().flatMap(\.options).map(\.0)
        XCTAssertEqual(Set(listed), Set(METRIC_OPTIONS.map(\.0)).union(["other:Ketones", "other"]))
        XCTAssertEqual(Set(listed).count, listed.count)
        XCTAssertFalse(measurementSections().contains { $0.title == "Recent" })
    }

    func testAMetricThePhonesDoNotListKeepsItsName() {
        XCTAssertEqual(metricFieldSections("bmi").first?.options.first?.1, "BMI")
        XCTAssertEqual(metricFieldSections("weight").count, measurementSections().count)
    }
}
