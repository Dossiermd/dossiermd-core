import XCTest
@testable import DossierMD

/// The pure half of UI/HubCharts.swift. TWIN: android HubChartsTest.kt — same cases, same names.
final class HubChartsTests: XCTestCase {
    private func decode<T: Decodable>(_ json: String) -> T {
        try! JSONDecoder().decode(T.self, from: Data(json.utf8))
    }

    private func series(_ label: String, _ unit: String?, _ grain: String = "raw", _ axis: String = "left", points: String = "[]") -> SeriesPayload {
        let u = unit.map { #","unit":"\#($0)""# } ?? ""
        return decode(#"{"ref":{"domain":"measurement","key":"\#(label.lowercased())"},"label":"\#(label)""# + u +
            #","axis":"\#(axis)","grain":"\#(grain)","points":\#(points)}"#)
    }

    private func point(_ t: String, _ v: Double?) -> SeriesPoint {
        decode(v.map { #"{"t":"\#(t)","v":\#($0)}"# } ?? #"{"t":"\#(t)"}"#)
    }

    func test_extents_include_bucket_bands_and_pad_a_flat_series() {
        let s = series("Glucose", "mmol/L", "day", points: #"[{"t":"2026-09-01T12:00:00Z","v":6.0,"lo":4.1,"hi":11.2}]"#)
        XCTAssertEqual(AxisExtent(min: 4.1, max: 11.2), overlayExtent([s]))
        // Flat series: pad = max(1, 5 % of |value|) each side.
        XCTAssertEqual(AxisExtent(min: 76.0, max: 84.0), axisExtent([80.0, 80.0]))
        XCTAssertEqual(AxisExtent(min: -1.0, max: 1.0), axisExtent([0.0]))
        XCTAssertNil(axisExtent([]))
    }

    func test_axis_titles_name_one_series_or_a_shared_unit() {
        XCTAssertEqual("Weight (kg)", overlayAxisTitle([series("Weight", "kg")]))
        XCTAssertEqual("mmHg", overlayAxisTitle([series("Systolic", "mmHg"), series("Diastolic", "mmHg")]))
        XCTAssertEqual("Steps · Mood", overlayAxisTitle([series("Steps", "steps"), series("Mood", nil)]))
        XCTAssertEqual("Mood", axisTitle("Mood", nil))
        XCTAssertEqual("Sleep (h)", axisTitle("Sleep", "h"))
    }

    func test_the_legend_says_which_axis_and_grain() {
        XCTAssertEqual("Weight", overlayLegendLabel(series("Weight", "kg")))
        XCTAssertEqual(
            "Glucose (right axis) — hourly mean, shaded hourly range",
            overlayLegendLabel(series("Glucose", "mmol/L", "hour", "right"))
        )
    }

    func test_lines_break_across_gaps_in_bucketed_series_only() {
        let pts = ["2026-09-01", "2026-09-02", "2026-09-05", "2026-09-06"].map { point("\($0)T12:00:00Z", 1.0) } +
            [point("2026-09-07T12:00:00Z", nil)]
        XCTAssertEqual([2, 2], pointRuns(pts, gapThresholdMs("day")).map(\.count))
        XCTAssertEqual([4], pointRuns(pts, gapThresholdMs("raw")).map(\.count))
        XCTAssertEqual(90 * 60_000, gapThresholdMs("hour"))
    }

    func test_correlation_lines_state_r_ci_n_and_day_basis() {
        let c: CorrelationData = decode(
            #"{"x_label":"Sleep","y_label":"Mood","n":38,"r":0.4234,"ci_low":0.1167,"ci_high":0.6561,"likely_chance":false,"strength":"moderate","direction":"positive","slope":0.5,"intercept":1.0,"day_basis":"local","lag_days":1}"#
        )
        XCTAssertEqual("r = 0.42 (95% CI 0.12 to 0.66) · 38 days", correlationStatsLine(c))
        // Half away from zero, as tileDescription rounds.
        let single: CorrelationData = decode(
            #"{"x_label":"Sleep","y_label":"Mood","n":1,"r":-0.425,"ci_high":0.6561,"likely_chance":false,"strength":"moderate","direction":"positive","day_basis":"local"}"#
        )
        XCTAssertEqual("r = -0.43 · 1 day", correlationStatsLine(single))
        XCTAssertEqual("Days are counted in your time zone.", dayBasisLine("local"))
        XCTAssertEqual("Days are counted in UTC.", dayBasisLine("utc"))
        let line = fitLine(c, 2.0, 6.0)
        XCTAssertEqual(2.0, line?.0.0)
        XCTAssertEqual(2.0, line?.0.1)
        XCTAssertEqual(6.0, line?.1.0)
        XCTAssertEqual(4.0, line?.1.1)
        XCTAssertNil(fitLine(single, 2.0, 6.0))
    }

    func test_a_server_series_becomes_the_shared_charts_input() {
        let s: SeriesPayload = decode(
            #"{"ref":{"domain":"measurement","key":"other:energy"},"label":"Energy","grain":"day","points":[{"t":"2026-09-01T12:00:00Z","v":6.0,"lo":4.0,"hi":8.0},{"t":"2026-09-02T12:00:00Z"}]}"#
        )
        let pts = seriesPayloadPoints(s, "m1")
        XCTAssertEqual(1, pts.count)
        XCTAssertEqual("other", pts[0].metric_type)
        XCTAssertEqual("energy", pts[0].custom_metric)
        XCTAssertEqual(6.0, pts[0].value, accuracy: 0)
        XCTAssertEqual([ChartBand(t: hubInstantMs("2026-09-01T12:00:00Z"), min: 4.0, max: 8.0)], seriesPayloadBands(s))
        XCTAssertEqual(.day, grainOf("day"))
        XCTAssertEqual(.raw, grainOf("raw"))
        let bp: SeriesPayload = decode(
            #"{"ref":{"domain":"measurement","key":"blood_pressure"},"label":"BP","unit":"mmHg","grain":"raw","points":[{"t":"2026-09-01T08:00:00Z","v":120.0,"v2":80.0}]}"#
        )
        let one = seriesPayloadPoints(bp, "m1")
        XCTAssertEqual(1, one.count)
        XCTAssertEqual("blood_pressure", one[0].metric_type)
        XCTAssertEqual(80.0, one[0].value2)
    }
    func test_nil_points_break_both_primary_and_secondary_traces() {
        let points: [SeriesPoint] = decode(#"[{"t":"2026-09-01T12:00:00Z","v":120,"v2":80},{"t":"2026-09-02T12:00:00Z"},{"t":"2026-09-03T12:00:00Z","v":125,"v2":85}]"#)
        XCTAssertEqual([1, 1], pointRuns(points, gapThresholdMs("raw")).map(\.count))
        XCTAssertEqual([80, 85], pointRuns(points, gapThresholdMs("raw"), secondary: true).compactMap { $0.first?.v })
        let bp = series("BP", "mmHg", points: #"[{"t":"2026-09-01T12:00:00Z","v":120,"v2":80}]"#)
        XCTAssertTrue(overlayLegendLabel(bp).contains("second value (dashed)"))
    }

    func test_explicit_missing_values_break_a_trace_even_inside_the_grain_gap_limit() {
        let points = (0...2).map { hour in
            SeriesPoint(t: "2026-09-01T0\(hour):00:00Z", v: hour == 1 ? nil : 2.0)
        }
        XCTAssertEqual([1, 1], pointRuns(points, Int64.max).map(\.count))
    }

    func test_the_second_value_has_its_own_trace_gaps_and_named_line_style() {
        let points = (0...2).map { hour in SeriesPoint(t: "2026-09-01T0\(hour):00:00Z", v: 120, v2: hour == 1 ? nil : 80) }
        XCTAssertEqual([1, 1], pointRuns(points, Int64.max, secondary: true).map(\.count))
        XCTAssertEqual([80, 80], pointRuns(points, Int64.max, secondary: true).flatMap { $0 }.compactMap(\.v))
        let bp = SeriesPayload(ref: SeriesRef(domain: "measurement", key: "blood_pressure"), label: "Blood pressure", unit: "mmHg", grain: "raw", points: points)
        XCTAssertEqual("Blood pressure — systolic (solid), diastolic (dashed)", overlayLegendLabel(bp))
        XCTAssertEqual(AxisExtent(min: 80, max: 120), overlayExtent([bp]))
    }

    func test_controlled_glucose_uses_all_rows_already_bounded_in_the_response_zone() {
        // These UTC instants both belong to March 8 in New York, across the DST transition.
        let rows: [MeasurementOut] = decode(#"[{"id":"a","member_id":"m1","metric_type":"blood_glucose","unit":"mmol/L","measured_at":"2026-03-08T05:00:00Z","value":6},{"id":"b","member_id":"m1","metric_type":"blood_glucose","unit":"mmol/L","measured_at":"2026-03-09T03:59:59Z","value":7}]"#)
        let card = GlucoseAnalyticsCard(points: rows, unit: "mmol/L", controlledWindow: TimeRangeSel(preset: "custom", start: "2026-03-08", end: "2026-03-08"))
        XCTAssertEqual(rows, card.windowPoints)
    }

}
