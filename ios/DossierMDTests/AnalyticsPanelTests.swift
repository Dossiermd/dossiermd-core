import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// The statistics panel and the glucose card show the server's complete summary and nothing else. The
/// vectors are the server's own answers. TWIN: web MetricAnalyticsPanel.test.tsx, Android ui/AnalyticsPanelTest.kt.
@MainActor final class AnalyticsPanelTests: XCTestCase {
    private struct Wire: Decodable { let cases: [String: SeriesSummaryOut] }

    private func summaryCase(_ name: String) throws -> SeriesSummaryOut {
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "measurement_summary_contract_v1", withExtension: "json"))
        return try XCTUnwrap(JSONDecoder().decode(Wire.self, from: Data(contentsOf: url)).cases[name])
    }

    private func series(_ metric: String, tier: String = "full", n: Int = 5) -> SeriesSummaryOut {
        var s = SeriesSummaryOut(metric_type: metric, custom_metric: nil, n: n)
        s.analytics_tier = tier
        return s
    }

    private func shares(_ within: Double) -> RangePercentagesOut {
        RangePercentagesOut(above: 0, below: 100 - within, denominator: 5, denominator_unit: "readings", within: within)
    }

    private func latest(_ value: Double, _ value2: Double? = nil) throws -> LatestReadingOut {
        let second = value2.map { ",\"value2\":\($0)" } ?? ""
        return try JSONDecoder().decode(LatestReadingOut.self, from: Data("{\"id\":\"r\",\"measured_at\":\"2026-10-16T08:00:00Z\",\"value\":\(value)\(second)}".utf8))
    }

    private func tiles(_ s: SeriesSummaryOut, _ unit: String? = nil, sparse: Bool = false, minor: Bool = false) -> [String] {
        metricInsightTiles(s.metric_type, s, unit, sparse, minor).map { "\($0.0)=\($0.1)" }
    }

    private func bp(_ sys: Double, _ dia: Double?, below: Double? = 100, judged: Bool = true) -> SeriesSummaryOut {
        var s = series("blood_pressure")
        s.mean = sys
        if let dia {
            s.value2 = PairedSummary(first: dia, last: dia, max: dia, mean: dia, min: dia)
            s.bp_below_stage1 = BpBelowStage1Out(denominator: 5, numerator: 5, percentage: below)
        }
        s.verdicts = judged ? [MeasurementVerdictOut(basis: "window_mean", code: "", method: "", severity: "")] : []
        return s
    }

    /// Every accessibility label of the mounted view.
    private func labels<V: View>(_ view: V) -> [String] {
        let host = UIHostingController(rootView: ScrollView { VStack { view } })
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        // The scroll bar has a label of its own.
        var found: [String] = []
        AccessibilityTree.settle {
            host.view.layoutIfNeeded()
            found = AccessibilityTree.labels(host.view).filter { !$0.contains("scroll bar") }
            return !found.isEmpty
        }
        return found
    }

    private func panel(_ state: SummaryState, _ metric: String, _ unit: String?, cumulative: Bool = false) -> [String] {
        labels(MetricAnalyticsPanel(summaryState: state, metric: metric, customMetric: nil, unit: unit, cumulative: cumulative))
    }

    // --- what the panel may show ---------------------------------------------------------------

    func testTheResponseDecidesWhatThePanelShows() throws {
        func content(_ s: SeriesSummaryOut) -> PanelContent { analyticsPanelContent(.ready(s), s.unit) }
        let complete = try summaryCase("complete")
        XCTAssertEqual(content(complete), .figures(complete))
        XCTAssertEqual(content(try summaryCase("sparse_urgent")), .nothing)
        XCTAssertEqual(content(series("weight", tier: "hidden", n: 0)), .nothing)
        XCTAssertEqual(content(try summaryCase("excluded_only")),
                       .message([SUMMARY_UNAVAILABLE, "1 excluded from calculations — Unit needs review."]))
        XCTAssertEqual(analyticsPanelContent(.unavailable(SUMMARY_UNAVAILABLE), "kg"), .message([SUMMARY_UNAVAILABLE]))
        XCTAssertEqual(analyticsPanelContent(.unsupported(SUMMARY_UNSUPPORTED), "kg"), .message([SUMMARY_UNSUPPORTED]))
    }

    func testAnUnreadableSummaryShowsNoFigure() {
        let shown = panel(.unavailable(SUMMARY_UNAVAILABLE), "blood_glucose", "mmol/L")
        XCTAssertTrue(shown.contains(SUMMARY_UNAVAILABLE), "\(shown)")
        XCTAssertFalse(shown.contains("Average"))
    }

    func testThePanelShowsTheServersFigures() throws {
        let shown = panel(.ready(try summaryCase("complete")), "blood_glucose", "mmol/L")
        for text in ["5 readings", "7.6 mmol/L", "3.9–12 mmol/L", SUMMARY_TIME_WEIGHTED, "Below 0% · In range 75% · Above 25%"] {
            XCTAssertTrue(shown.contains { $0.contains(text) }, "\(text) in \(shown)")
        }
    }

    func testAnEdgeTheServerCouldNotReadIsNeverWithinRange() throws {
        for name in ["unavailable_personal_edge", "glucose_high_only"] {
            var s = try summaryCase(name)
            XCTAssertNil(s.percentages, name)
            XCTAssertNil(glucoseTargetLine(s, "mmol/L"), name)
            s.metric_type = "respiratory_rate"
            XCTAssertEqual(tiles(s), [], name)
        }
        let shown = panel(.ready(try summaryCase("unavailable_personal_edge")), "blood_glucose", "mmol/L")
        XCTAssertTrue(shown.contains { $0.contains("5 readings") }, "\(shown)")
        XCTAssertFalse(shown.contains { $0.contains("In range") })
    }

    func testACumulativePanelReadsDayTotals() throws {
        let shown = panel(.ready(try summaryCase("cumulative_uneven")), "other", "L", cumulative: true)
        for text in ["5 days", "16 L", "30 L", "80 L", "Below 20% · In range 60% · Above 20%", SUMMARY_SHARE_OF_LOGGED_DAYS] {
            XCTAssertTrue(shown.contains { $0.contains(text) }, "\(text) in \(shown)")
        }
    }

    func testTheCountIsTheResponses() throws {
        XCTAssertEqual("4,032 readings", analyticsCountLine(series("heart_rate", n: 4032), false))
        XCTAssertEqual("1 reading", analyticsCountLine(series("heart_rate", n: 1), false))
        XCTAssertEqual("5 days", analyticsCountLine(try summaryCase("cumulative_uneven"), true))
        XCTAssertEqual("0 days", analyticsCountLine(series("steps", n: 3), true))
    }

    // --- key figures and insights --------------------------------------------------------------

    func testAnExtremeReadingIsNamedBesideTheAverageItPulls() {
        var s = series("weight")
        s.mean = 118; s.median = 82.6; s.p25 = 82.4; s.p75 = 83; s.min = 82; s.max = 260
        XCTAssertEqual("Extreme readings pull this average up. The median, 82.6 kg, is a steadier guide.", extremeAverageNote(s, "kg"))
        var low = s
        low.mean = 71; low.min = 13; low.max = 83
        XCTAssertEqual("Extreme readings pull this average down. The median, 82.6, is a steadier guide.", extremeAverageNote(low, nil))
        var ordinary = s
        ordinary.mean = 82.6; ordinary.max = 84
        XCTAssertNil(extremeAverageNote(ordinary, "kg"))
        s.median = nil
        XCTAssertNil(extremeAverageNote(s, "kg"))
    }

    func testBloodPressureKeyFiguresArePairs() throws {
        var s = try summaryCase("bp_components")
        XCTAssertEqual(["Latest=110/— mmHg", "Range=85/55–130/95 mmHg"], bpKeyFigureTiles(s, "mmHg").map { "\($0.0)=\($0.1)" })
        s.latest = try latest(118.5, 72)
        XCTAssertEqual("118.5/72 mmHg", bpKeyFigureTiles(s, "mmHg").first?.1)
    }

    func testBloodPressureInsightsNeedAPairAndTheServersOwnVerdict() {
        // A mean of 119.5 is 120, "Elevated", not a truncated 119 "Normal".
        XCTAssertEqual(["Average BP=120/79 mmHg", "Category=Elevated", "Below 130/80=100%"], tiles(bp(119.5, 79), "mmHg"))
        XCTAssertEqual(["Average BP=120/79 mmHg", "Below 130/80=67%"], tiles(bp(119.5, 79, below: 66.7, judged: false), "mmHg"))
        // The stages are adults' cut-points.
        XCTAssertEqual(["Average BP=120/79 mmHg"], tiles(bp(119.5, 79), "mmHg", minor: true))
        // No diastolic at all: no invented "/0", no share and no category.
        XCTAssertEqual(["Average BP=122/— mmHg"], tiles(bp(121.5, nil), "mmHg"))
        XCTAssertEqual(["Average BP=120/79", "Category=Elevated"], tiles(bp(119.5, 79), sparse: true))
    }

    func testAShareIsTheServersAndASparseWindowHasNone() throws {
        var rate = series("respiratory_rate")
        rate.resolved_range = testDelivered("/min", 12, 20)
        rate.percentages = shares(66.7)
        XCTAssertEqual(["Within your range (12–20)=67%"], tiles(rate))
        XCTAssertEqual([], tiles(rate, sparse: true))
        var inr = series("inr")
        inr.resolved_range = testDelivered(nil, 2, 3)
        inr.percentages = shares(80)
        inr.latest = try latest(2.55)
        XCTAssertEqual(["In range (2–3)=80%"], tiles(inr))
        XCTAssertEqual([], tiles(inr, sparse: true))
        var weight = series("weight")
        weight.first = 80; weight.last = 78.9; weight.min = 78.9
        XCTAssertEqual(["Net change=-1.1 kg"], tiles(weight, "kg"))
    }

    func testAFigureStandsOnce() throws {
        func figures(_ s: SeriesSummaryOut, _ unit: String?, cumulative: Bool = false) -> [String] {
            let shown = panelFigures(s.metric_type, s, unit, cumulative: cumulative, sparse: false, minor: false)
            return ([shown.lead].compactMap { $0 } + shown.rows).map { "\($0.0)=\($0.1)" }
        }
        var heart = series("heart_rate")
        heart.mean = 72.4; heart.min = 58; heart.max = 110; heart.latest = try latest(70)
        XCTAssertEqual(["Average=72.4 bpm", "Latest=70 bpm", "Range=58–110 bpm"], figures(heart, "bpm"))
        var inr = series("inr")
        inr.mean = 2.5; inr.min = 2; inr.max = 3; inr.latest = try latest(2.55)
        XCTAssertEqual(["Average=2.5", "Latest=2.55", "Range=2–3"], figures(inr, nil))
        XCTAssertEqual(["Average BP", "Category", "Below 130/80", "Latest", "Range"],
                       figures(bp(119.5, 79), "mmHg").map { String($0.prefix { $0 != "=" }) })
        XCTAssertEqual("Daily average=16 L", figures(try summaryCase("cumulative_uneven"), "L", cumulative: true).first)
    }

    func testTheChartSaysOnlyWhatItLeavesOut() {
        XCTAssertNil(coverageFallbackNote(rebuilding: true, clamped: false, sampled: false))
        XCTAssertEqual("Preparing your full history. Until it's ready, this chart shows the last year.",
                       coverageFallbackNote(rebuilding: true, clamped: true, sampled: true))
        XCTAssertEqual("Your full history can't be shown right now. This chart shows a sample of your readings.",
                       coverageFallbackNote(rebuilding: false, clamped: false, sampled: true))
    }

    func testAChildsBmiHasNoAdultCategory() throws {
        var bmi = series("bmi")
        bmi.latest = try latest(16)
        XCTAssertEqual([], tiles(bmi, minor: true))
        XCTAssertEqual(["Category=Underweight"], tiles(bmi))
    }

    func testPatternsWeightEachHourByItsReadings() {
        let parts = partOfDayFromSummary([HourStat(hour: 6, mean: 5, n: 288), HourStat(hour: 7, mean: 15, n: 2)])
        XCTAssertEqual((288 * 5.0 + 2 * 15.0) / 290, parts[1].mean, accuracy: 1e-9)
        XCTAssertEqual([0, 290, 0, 0], parts.map(\.count))
        let week = weekdayFromSummary([WeekdayStat(mean: 7, n: 3, weekday: 6)])
        XCTAssertEqual("Sun", week.last?.label)
        XCTAssertEqual(7, week.last?.mean)
        XCTAssertEqual(0, week.first?.count)
    }

    // --- glucose -------------------------------------------------------------------------------

    func testEachGlucoseUnitReadsItsOwnConsensusTable() throws {
        var s = try summaryCase("complete")
        let mmol = glucoseBandRows(s, "mmol/L")
        XCTAssertEqual(["Very low (<3)", "Low (3–3.9)", "In range (3.9–10)", "High (10–13.9)", "Very high (>13.9)"], mmol.map(\.label))
        XCTAssertEqual([0, 0, 75, 25, 0], mmol.map(\.percent))
        // Its own table, never the converted other one: 10 mmol/L is above 180 mg/dL.
        let mg = glucoseBandRows(s, "mg/dL")
        XCTAssertEqual(["Very low (<54)", "Low (54–70)", "In range (70–180)", "High (180–250)", "Very high (>250)"], mg.map(\.label))
        XCTAssertEqual(74.916, mg[2].percent, accuracy: 1e-3)
        XCTAssertEqual("Personal target 3.9–10 mmol/L: 75% in target", glucoseTargetLine(s, "mmol/L"))
        s.consensus_distributions = [:]
        XCTAssertEqual([], glucoseBandRows(s, "mmol/L"))
        s.analytics_tier = "sparse"
        XCTAssertNil(glucoseTargetLine(s, "mmol/L"))
    }

    func testTheGlucoseCardShowsTheServersCompleteFigures() throws {
        // The same count, average, GMI, CV and time in range the web card shows for this answer.
        var s = try summaryCase("complete")
        s.n = 25_920
        let shown = labels(GlucoseAnalyticsCard(summaryState: .ready(s), unit: "mmol/L"))
        for text in ["25,920", "7.6 mmol/L", "6.6%", "40.0%", "75.0%", "25.0%"] {
            XCTAssertTrue(shown.contains { $0.contains(text) }, "\(text) in \(shown)")
        }
    }

    func testAGlucoseCardWithoutASummaryHasNoFigures() {
        let failed = labels(GlucoseAnalyticsCard(summaryState: .unavailable(SUMMARY_UNAVAILABLE), unit: "mmol/L", onRetry: {}))
        XCTAssertTrue(failed.contains(SUMMARY_UNAVAILABLE), "\(failed)")
        XCTAssertTrue(failed.contains("Try again"), "\(failed)")
        XCTAssertFalse(failed.contains("Average"))
        let pending = labels(GlucoseAnalyticsCard(summaryState: nil, unit: "mmol/L", onRetry: {}))
        XCTAssertTrue(pending.contains("Loading…"), "\(pending)")
        XCTAssertFalse(pending.contains("Try again"))
    }

    // --- the reads behind them -----------------------------------------------------------------

    func testAnotherWindowsAnswerIsNeverShown() throws {
        let window = measurementFetchBounds(TimeRangeSel(preset: "90d"), zone: try XCTUnwrap(TimeZone(identifier: "Europe/London")))
        let scope = glucoseScope("m", window)
        XCTAssertEqual(SUMMARY_AGP_SLOTS, scope.agpSlots)
        let key = summaryScopeKey("f", scope)
        let state = SummaryState.ready(try summaryCase("complete"))
        XCTAssertEqual(state, scopedSummary(.loaded(ScopedSummaryState(key: key, state: state)), key))
        XCTAssertNil(scopedSummary(.loaded(ScopedSummaryState(key: "other", state: state)), key))
        XCTAssertNil(scopedSummary(.loading, key))
        XCTAssertEqual(.unavailable(SUMMARY_UNAVAILABLE), scopedSummary(.failed("timed out"), key))
    }

    func testTheDashboardTrendIsTheServersInWords() {
        XCTAssertEqual("→ steady", bpTrendText(1.9))
        XCTAssertEqual("↓ improving", bpTrendText(-2))
        XCTAssertEqual("↑ rising", bpTrendText(2))
    }
}
