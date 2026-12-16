import XCTest
@testable import DossierMD

// TWIN: web lib/measurementSummary.test.ts ↔ Android ui/MeasurementSummaryTest.kt (same vectors).
final class MeasurementSummaryTests: XCTestCase {
    private struct Wire: Decodable {
        let cases: [String: SeriesSummaryOut]
        let condition_summaries: [String: SeriesSummaryOut]
        let accepted_condition_summaries: [String: SeriesSummaryOut]
    }

    private func resource(_ name: String) throws -> Data {
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: name, withExtension: "json"))
        return try Data(contentsOf: url)
    }

    func summaryCase(_ name: String) throws -> SeriesSummaryOut {
        let wire = try JSONDecoder().decode(Wire.self, from: resource("measurement_summary_contract_v1"))
        // "condition:" = the condition band ACCEPTED as the person's own range; "unaccepted:" = the same
        // band left as a mere suggestion (user-owned ranges).
        let found: SeriesSummaryOut?
        if name.hasPrefix("condition:") {
            found = wire.accepted_condition_summaries[String(name.dropFirst("condition:".count))]
        } else if name.hasPrefix("unaccepted:") {
            found = wire.condition_summaries[String(name.dropFirst("unaccepted:".count))]
        } else {
            found = wire.cases[name]
        }
        return try XCTUnwrap(found, "Unknown summary case: \(name)")
    }

    private func windowFor(_ s: SeriesSummaryOut) throws -> MeasurementWindow {
        let zone = try XCTUnwrap(TimeZone(identifier: s.tz))
        let startMs = try XCTUnwrap(isoMillis(try XCTUnwrap(s.window_start)))
        let endMs = try XCTUnwrap(isoMillis(try XCTUnwrap(s.window_end_exclusive)))
        let start = Date(timeIntervalSince1970: TimeInterval(startMs) / 1000)
        let end = Date(timeIntervalSince1970: TimeInterval(endMs) / 1000)
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.timeZone = zone
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd"
        let last = end.addingTimeInterval(-0.001)
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: start), to: calendar.startOfDay(for: last)).day ?? 0
        return MeasurementWindow(start: s.window_start!, end: s.window_end_exclusive!, tz: s.tz,
                                 startDate: formatter.string(from: start), endDate: formatter.string(from: last),
                                 calendarDays: days + 1, startInstant: start, endExclusiveInstant: end)
    }

    private func scopeFor(_ s: SeriesSummaryOut, histBins: Int = 12, agpSlots: Int? = nil) throws -> SummaryScope {
        SummaryScope(memberId: try XCTUnwrap(s.member_id), metric: s.metric_type, customMetric: s.custom_metric, unit: s.unit,
                     window: try windowFor(s), histBins: histBins, agpSlots: agpSlots ?? (s.metric_type == "blood_glucose" ? 48 : 0))
    }

    private func ready(_ name: String) throws -> SummaryState {
        let s = try summaryCase(name)
        return summaryForScope(s, try scopeFor(s))
    }

    private func clinicalRows(_ memberId: String? = nil) throws -> [MeasurementOut] {
        struct Reading: Decodable { let measured_at: String; let value: Double; let unit: String; let expected_canonical_value: Double }
        struct Fixture: Decodable { let readings: [Reading] }
        let member = try memberId ?? XCTUnwrap(summaryCase("complete").member_id)
        let fixture = try JSONDecoder().decode(Fixture.self, from: resource("clinical_correctness"))
        let iso = ISO8601DateFormatter()
        return try fixture.readings.enumerated().map { i, r in
            let ms = try XCTUnwrap(isoMillis(r.measured_at))
            return MeasurementOut(id: "clinical-\(i + 1)", member_id: member, metric_type: "blood_glucose", unit: r.unit,
                                  measured_at: iso.string(from: Date(timeIntervalSince1970: TimeInterval(ms) / 1000)),
                                  value: r.value, value2: nil, notes: nil, source: "manual", source_id: nil, source_label: nil,
                                  source_app: nil, custom_metric: nil, original_unit: nil,
                                  canonical_value: r.expected_canonical_value, canonical_value2: nil, canonical_unit: "mmol/L",
                                  canonical_status: "ready", canonical_version: 1)
        }
    }

    func testRejectsAnotherWindowAndKeepsPrimaryPolicyUnderADisplaySwitch() throws {
        let s = try summaryCase("complete")
        let scope = try scopeFor(s)
        guard case .ready = summaryForScope(s, scope) else { return XCTFail("complete case must be ready") }
        var incomplete = s; incomplete.complete = false
        XCTAssertEqual(summaryForScope(incomplete, scope), .unavailable(SUMMARY_UNAVAILABLE))
        var other = s; other.member_id = "another-person"
        XCTAssertEqual(summaryForScope(other, scope), .unavailable(SUMMARY_UNAVAILABLE))
        var future = s; future.policy_version = 99
        XCTAssertEqual(summaryForScope(future, scope), .unsupported(SUMMARY_UNSUPPORTED))
        var missing = s; missing.policy_version = nil
        XCTAssertEqual(summaryForScope(missing, scope), .unavailable(SUMMARY_UNAVAILABLE))
        var shifted = s; shifted.window_end_exclusive = "2026-10-16T22:00:00Z"
        XCTAssertEqual(summaryForScope(shifted, scope), .unavailable(SUMMARY_UNAVAILABLE))
        let shown = try XCTUnwrap(summaryForDisplay(s, "mg/dL"))
        XCTAssertEqual(try XCTUnwrap(shown.mean), 136.577956, accuracy: 1e-6)
        XCTAssertEqual(shown.percentages?.within, 75)
        XCTAssertEqual(try XCTUnwrap(shown.glucose_estimates?.gmi_percent), 6.57694470752, accuracy: 1e-10)
        XCTAssertEqual(try XCTUnwrap(shown.resolved_range?.high), 180.182, accuracy: 1e-6)
        XCTAssertEqual(try XCTUnwrap(shown.latest?.value), 216.2184, accuracy: 1e-6)
        XCTAssertEqual(shown.resolved_range?.states, s.resolved_range?.states)
        XCTAssertEqual(s.mean, 7.58)
        XCTAssertEqual(summaryForDisplay(s, "mmol/L"), s)
    }

    func testProjectsBandEdgesUrgencyAndDailyTotalDistributionsIntoTheDisplayUnit() throws {
        let s = try summaryCase("complete")
        let shown = try XCTUnwrap(summaryForDisplay(s, "mg/dL"))
        XCTAssertEqual(shown.bands.map { $0.key }, ["below", "within", "above"])
        XCTAssertEqual(shown.bands.map { $0.unit }, ["mg/dL", "mg/dL", "mg/dL"])
        XCTAssertNil(shown.bands[0].lo)
        XCTAssertEqual(try XCTUnwrap(shown.bands[0].hi), 70.27098, accuracy: 1e-5)
        XCTAssertEqual(try XCTUnwrap(shown.bands[1].lo), 70.27098, accuracy: 1e-5)
        XCTAssertEqual(try XCTUnwrap(shown.bands[1].hi), 180.182, accuracy: 1e-5)
        XCTAssertEqual(try XCTUnwrap(shown.bands[2].lo), 180.182, accuracy: 1e-5)
        XCTAssertNil(shown.bands[2].hi)
        XCTAssertEqual(shown.bands.map { $0.count }, [0, 4, 1])
        XCTAssertEqual(shown.bands.map { $0.seconds }, [0, 2700, 900])
        XCTAssertEqual(shown.bands.map { $0.lo_inclusive }, [false, true, false])
        let urgent = try XCTUnwrap(summaryForDisplay(try summaryCase("sparse_urgent"), "mg/dL"))
        XCTAssertEqual(try XCTUnwrap(urgent.urgency?.value), 2.999 * 18.0182, accuracy: 1e-6)
        XCTAssertEqual(urgent.urgency?.trigger, "glucose_very_low")
        var withTotals = s; withTotals.daily_totals = try summaryCase("cumulative_uneven").daily_totals
        let totals = try XCTUnwrap(summaryForDisplay(withTotals, "mg/dL")?.daily_totals)
        XCTAssertEqual(totals.histogram[0].lo, 90.091, accuracy: 1e-6)
        XCTAssertEqual(totals.histogram[0].hi, 180.182, accuracy: 1e-6)
        XCTAssertEqual(totals.histogram[0].count, 1)
        XCTAssertEqual(totals.by_weekday[3].mean, 540.546, accuracy: 1e-6)
        XCTAssertEqual(s.bands[1].lo, 3.9)
    }

    func testMethodLabelsAndCopy() {
        XCTAssertEqual(summaryMethodLabel("time_weighted_linear_gap_capped_30m"), SUMMARY_TIME_WEIGHTED)
        XCTAssertEqual(summaryMethodLabel("per_reading"), "Share of readings")
        XCTAssertEqual(summaryMethodLabel("per_account_day"), "Share of logged days")
        XCTAssertNil(summaryMethodLabel("unavailable"))
        XCTAssertEqual(SUMMARY_NOT_COMPARABLE, "Not enough data to compare these windows.")
    }

    func testKeepsEachReadingLabelAgainstTheDeliveredConditionTarget() throws {
        let state = try ready("complete")
        XCTAssertEqual(try clinicalRows().map { readingStatus($0, state) }, ["normal", "normal", "normal", "normal", "high"])
        let personal = try ready("reading_policy_personal")
        XCTAssertEqual(try clinicalRows().map { readingStatus($0, personal) }, ["low", "normal", "normal", "high", "high"])
        let daySummary = try summaryCase("reading_policy_day")
        let day = summaryForScope(daySummary, try scopeFor(daySummary, histBins: 12, agpSlots: 0))
        XCTAssertEqual(try clinicalRows().map { readingStatus($0, day) }, ["normal", "normal", "normal", "normal", "high"])
        var older = try clinicalRows()[0]; older.measured_at = "2026-10-15T08:00:00Z"
        XCTAssertNil(readingStatus(older, day))
        var excluded = try clinicalRows()[0]; excluded.canonical_status = "unconvertible"; excluded.canonical_value = nil
        XCTAssertNil(readingStatus(excluded, state))
        XCTAssertNil(readingStatus(try clinicalRows()[0], .unavailable(SUMMARY_UNAVAILABLE)))
        // A cumulative series: the band is a per-day total, never one logged amount.
        let water = try summaryCase("cumulative_uneven")
        let waterRow = MeasurementOut(id: "water-1", member_id: try XCTUnwrap(water.member_id), metric_type: "other", unit: "L",
                                      measured_at: "2026-10-10T12:00:00Z", value: 15, value2: nil, notes: nil, source: "manual",
                                      source_id: nil, source_label: nil, source_app: nil, custom_metric: "Water intake",
                                      original_unit: nil, canonical_value: 15, canonical_value2: nil, canonical_unit: "L",
                                      canonical_status: "ready", canonical_version: 1)
        XCTAssertNil(readingStatus(waterRow, try ready("cumulative_uneven")))
        let complete = try summaryCase("complete")
        var perDay = complete; perDay.daily_totals = water.daily_totals
        XCTAssertNil(readingStatus(try clinicalRows()[0], summaryForScope(perDay, try scopeFor(complete))))
    }

    func testClassifiesBloodPressureLikeThePythonPolicy() throws {
        let bp = try XCTUnwrap(try summaryCase("bp_components").resolved_range)
        XCTAssertEqual(classifyRange(110, 95, bp), "high")
        XCTAssertEqual(classifyRange(85, 95, bp), "high")
        XCTAssertEqual(classifyRange(85, 70, bp), "low")
        XCTAssertEqual(classifyRange(110, 70, bp), "normal")
        XCTAssertNil(classifyRange(110, nil, bp))
        XCTAssertEqual(classifyRange(130, nil, bp), "high")
        XCTAssertEqual(classifyRange(90, 80, bp), "normal")
        var base = try XCTUnwrap(try summaryCase("complete").resolved_range)
        base.low = nil; base.states.low = "unavailable"
        XCTAssertNil(classifyRange(5, nil, base))
        // Forcing a pair (blood pressure) needs BOTH pairs for "normal".
        XCTAssertEqual(classifyRange(110, 70, bp, paired: true), "normal")
        XCTAssertNil(classifyRange(110, nil, bp, paired: true))
        let systolicOnly = testDelivered("mmHg", 90, 120)
        XCTAssertNil(classifyRange(110, 70, systolicOnly, paired: true))
        XCTAssertEqual(classifyRange(130, 70, systolicOnly, paired: true), "high")
        XCTAssertEqual(classifyRange(110, 70, systolicOnly), "normal") // inferred single value
    }

    /// The new shared cases: nothing the person has not set is ever judged against, and a one-sided
    /// range never says "within". Twin: tests/test_measurement_summary_contract.py.
    func testASuggestionJudgesNothingAndAOneSidedRangeNeverSaysWithin() throws {
        for name in ["glucose_suggested_only", "glucose_condition_suggested_only", "bp_suggested_only"] {
            let s = try summaryCase(name)
            XCTAssertEqual(s.resolved_range?.label, "No reference", name)
            XCTAssertNil(s.resolved_range?.low, name)
            XCTAssertNil(s.resolved_range?.high, name)
            XCTAssertEqual(s.resolved_range?.sources.low, "none", name)
            XCTAssertNotNil(s.suggested_range, name)
            XCTAssertNil(s.counts, name)
            XCTAssertNil(s.percentages, name)
            XCTAssertTrue(s.bands.isEmpty, name)
        }
        XCTAssertEqual(try summaryCase("glucose_suggested_only").suggested_range?.label, "General reference")
        let condition = try XCTUnwrap(try summaryCase("glucose_condition_suggested_only").suggested_range)
        XCTAssertEqual(condition.label, "Condition-based target")
        XCTAssertEqual(condition.low, 3.9)
        XCTAssertEqual(condition.high, 10)
        XCTAssertEqual(condition.sources.high, "condition")
        let bpSuggested = try XCTUnwrap(try summaryCase("bp_suggested_only").suggested_range)
        XCTAssertEqual([bpSuggested.low, bpSuggested.high, bpSuggested.value2_low, bpSuggested.value2_high], [90, 120, 60, 80])
        // Nothing accepted: no reading is labelled, and no capture draft is compared.
        let none = SummaryState.ready(try summaryCase("glucose_suggested_only"))
        XCTAssertEqual(try clinicalRows().map { readingStatus($0, none) }, [nil, nil, nil, nil, nil])
        let member = try XCTUnwrap(try summaryCase("complete").member_id)
        func draft(_ value: Double) -> CaptureDraft {
            CaptureDraft(memberId: member, metric: "blood_glucose", customMetric: nil, unit: "mmol/L",
                         measuredAt: "2026-10-16T12:00:00Z", value: value, value2: nil)
        }
        XCTAssertNil(captureStatus(draft(9), none))
        // Only the high edge is the person's: above is reported, "within" never is.
        let oneSided = try summaryCase("glucose_high_only")
        XCTAssertNil(oneSided.resolved_range?.low)
        XCTAssertEqual(oneSided.resolved_range?.high, 10)
        XCTAssertEqual(oneSided.resolved_range?.sources.high, "personal")
        XCTAssertEqual(oneSided.suggested_range?.low, 3.9)
        XCTAssertNil(oneSided.suggested_range?.high) // the suggestion fills only the side they have not set
        XCTAssertNil(oneSided.counts)
        XCTAssertNil(oneSided.percentages)
        XCTAssertFalse(oneSided.verdicts.contains { $0.code == "normal_range" })
        let high = SummaryState.ready(oneSided)
        XCTAssertEqual(try clinicalRows().map { readingStatus($0, high) }, [nil, nil, nil, nil, "high"])
        XCTAssertEqual(captureStatus(draft(12), high), "high")
        XCTAssertNil(captureStatus(draft(5), high))
    }

    /// The condition band left unaccepted is only a suggestion; accepted it is the person's own range.
    func testTheConditionBandIsOnlyASuggestionUntilAccepted() throws {
        for source in ["general", "condition"] {
            let unaccepted = try summaryCase("unaccepted:\(source)")
            XCTAssertEqual(unaccepted.resolved_range?.label, "No reference", source)
            XCTAssertEqual(unaccepted.suggested_range?.sources.high, source, source)
            XCTAssertNil(unaccepted.counts, source)
            XCTAssertNil(unaccepted.percentages, source)
            XCTAssertTrue(unaccepted.verdicts.filter { $0.basis == "latest_reading" || $0.basis == "window_mean" }.isEmpty, source)
            let accepted = try summaryCase("condition:\(source)")
            XCTAssertEqual(accepted.resolved_range?.label, "Personal target", source)
            XCTAssertEqual(accepted.resolved_range?.sources.high, "personal", source)
            XCTAssertNil(accepted.suggested_range, source) // nothing left to suggest
        }
        let state = SummaryState.ready(try summaryCase("unaccepted:general"))
        XCTAssertEqual(try clinicalRows().map { readingStatus($0, state) }, [nil, nil, nil, nil, nil])
    }

    func testCaptureComparesTheDraftWithTheDeliveredPolicyBeforeRounding() throws {
        let member = try XCTUnwrap(try summaryCase("complete").member_id)
        func draft(_ value: Double, _ unit: String = "mmol/L", at: String = "2026-10-16T12:00:00Z") -> CaptureDraft {
            CaptureDraft(memberId: member, metric: "blood_glucose", customMetric: nil, unit: unit, measuredAt: at, value: value, value2: nil)
        }
        let condition = try ready("complete")
        let personal = try ready("reading_policy_personal")
        XCTAssertEqual(captureStatus(draft(9), condition), "normal")
        XCTAssertEqual(captureStatus(draft(9), personal), "high")
        XCTAssertEqual(captureStatus(draft(162.1638, "mg/dL"), condition), "normal")
        XCTAssertEqual(captureStatus(draft(162.1638, "mg/dL"), personal), "high")
        XCTAssertEqual([3.9, 10].map { captureStatus(draft($0), condition) }, ["normal", "normal"])
        XCTAssertEqual([3.8999999, 10.0000001].map { captureStatus(draft($0), condition) }, ["low", "high"])
        XCTAssertEqual([5, 8].map { captureStatus(draft($0), personal) }, ["normal", "normal"])
        XCTAssertEqual(captureStatus(draft(180.182, "mg/dL"), condition), "normal")
        XCTAssertEqual(captureStatus(draft(9), try ready("condition:general")), "high")
        XCTAssertNil(captureStatus(draft(.nan), condition))
        XCTAssertNil(captureStatus(draft(9, "cups"), condition))
        XCTAssertNil(captureStatus(draft(9, at: "2026-10-17T12:00:00Z"), condition))
        XCTAssertNil(captureStatus(draft(9), .unavailable(SUMMARY_UNAVAILABLE)))
        let bpMember = try XCTUnwrap(try summaryCase("bp_components").member_id)
        let bp = try ready("bp_components")
        func pair(_ v: Double, _ v2: Double?) -> CaptureDraft {
            CaptureDraft(memberId: bpMember, metric: "blood_pressure", customMetric: nil, unit: "mmHg", measuredAt: "2026-10-10T12:00:00Z", value: v, value2: v2)
        }
        XCTAssertEqual(captureStatus(pair(110, 95), bp), "high")
        XCTAssertEqual(captureStatus(pair(85, 95), bp), "high")
        XCTAssertNil(captureStatus(pair(110, nil), bp))
        // A per-day total band never judges one logged amount, in any unit.
        let water = try summaryCase("cumulative_uneven")
        let custom = CaptureDraft(memberId: try XCTUnwrap(water.member_id), metric: "other", customMetric: "Water intake",
                                  unit: "L", measuredAt: "2026-10-10T12:00:00Z", value: 15, value2: nil)
        XCTAssertNil(captureStatus(custom, try ready("cumulative_uneven")))
    }

    func testComparesAdjacentEqualAccountDayWindows() throws {
        let s = try summaryCase("complete")
        func prior(_ within: Double) -> SeriesSummaryOut {
            var p = s
            p.window_start = "2026-09-18T23:00:00Z"; p.window_end_exclusive = "2026-10-02T23:00:00Z"
            p.percentages?.within = within; p.mean = 7
            return p
        }
        XCTAssertEqual(compareMeasurementSummaries(s, prior(60), "window_range_share"), .ready(current: 75, previous: 60, delta: 15))
        XCTAssertEqual(compareMeasurementSummaries(s, nil, "window_mean"), .insufficient)
        var sparse = prior(60); sparse.analytics_tier = "sparse"
        XCTAssertEqual(compareMeasurementSummaries(s, sparse, "window_mean"), .insufficient)
        var gap = prior(60); gap.window_end_exclusive = "2026-10-01T23:00:00Z"
        XCTAssertEqual(compareMeasurementSummaries(s, gap, "window_mean"), .insufficient)
    }
}
