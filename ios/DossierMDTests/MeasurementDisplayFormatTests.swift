import XCTest
@testable import DossierMD

/// A converted reading prints as web `formatReading` does ("154.3 lb"), never
/// at full Double precision ("154.3235835294143 lb"), on every surface that shows one. TWIN: web
/// schedule.test.ts "prints the shared reading-format vectors" ↔ Android MeasurementDisplayFormatTest.
final class MeasurementDisplayFormatTests: XCTestCase {
    private func reading(_ metric: String, _ value: Double, _ value2: Double? = nil, _ unit: String? = nil,
                         _ i: Int = 0, canonicalUnitWhenMissing: Bool = true) throws -> MeasurementOut {
        let canonical = metricDefinition(metric)?.canonical_unit
        var object: [String: Any] = ["id": "r\(i)", "member_id": "p", "metric_type": metric, "value": value,
                                     "measured_at": "2026-10-16T08:\(15 + i):00Z", "canonical_status": "ready",
                                     "canonical_version": 1, "canonical_value": value]
        if let unit { object["unit"] = unit } else if canonicalUnitWhenMissing, let canonical { object["unit"] = canonical }
        if let value2 { object["value2"] = value2; object["canonical_value2"] = value2 }
        if let canonical { object["canonical_unit"] = canonical }
        return try JSONDecoder().decode(MeasurementOut.self, from: JSONSerialization.data(withJSONObject: object))
    }

    func test_display_prints_the_shared_reading_format_vectors() throws {
        struct Vector: Decodable { let metric_type: String; let value: Double; let value2: Double?; let unit: String?; let text: String }
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "measurement_reading_format_v1", withExtension: "json"))
        let vectors = try JSONDecoder().decode([Vector].self, from: Data(contentsOf: url))
        XCTAssertGreaterThan(vectors.count, 20)
        for v in vectors {
            let m = try reading(v.metric_type, v.value, v.value2, v.unit, canonicalUnitWhenMissing: false)
            XCTAssertEqual(m.display(), v.text, "\(v)")
        }
    }

    func test_converted_values_round_on_the_widget_and_chart() throws {
        var us = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u","email":"a@example.com","display_name":"A","units":[],"country":"US"}"#.utf8))
        us.unit_system = "imperial"
        let weights = try [reading("weight", 70, nil, nil, 0), reading("weight", 72, nil, nil, 1)]
        // The full-precision text once shown, and what web prints for it.
        XCTAssertEqual(measurementForAccount(weights[0], us)?.display(), "154.3 lb")
        let vital = try XCTUnwrap(WidgetRefresh.vitalsFrom([weights[1]], bySeries: ["weight": weights], policies: [:], me: us).first)
        XCTAssertEqual(vital.value, "158.7"); XCTAssertEqual(vital.unit, "lb")
        XCTAssertEqual(
            chartDescription(.day, false, 2, nil, false, 70 / 0.45359237, 72 / 0.45359237, nil),
            "Measurement chart, 2 days — daily mean, shaded daily range, range 154.3–158.7"
        )
        // The person card's points keep full precision; only their text rounds.
        XCTAssertEqual(try XCTUnwrap(personCardSeries(weights, "weight", us).points.first).value, 70 / 0.45359237, accuracy: 1e-9)
    }

    func test_stored_values_and_edit_prefills_keep_full_precision() throws {
        let entered = try reading("weight", 79.55, nil, "kg")
        XCTAssertEqual(entered.display(), "79.5 kg") // the binary 79.55 is just below …55
        XCTAssertEqual(entered.storedDisplay(), "79.55 kg") // the data table, like web's raw cell
        XCTAssertEqual(try reading("blood_pressure", 120.46, 79.95, "mmHg").storedDisplay(), "120.46/79.95 mmHg")
        XCTAssertEqual(try reading("other", 70, nil, "").storedDisplay(), "70")
        // An edit dialog prefills the stored original through formatDecimalInput, never display().
        XCTAssertEqual(formatDecimalInput(154.3235835294143), "154.3235835294143")
    }

    // A reference band or target prints through the reading formatter, so a
    // converted US glucose band reads "70.3–140.5" and canonical bands read exactly as before.
    // TWIN: web schedule.test.ts "prints the shared band-format vectors" ↔ Android MeasurementDisplayFormatTest.
    func test_band_text_prints_the_shared_band_format_vectors() throws {
        struct Vector: Decodable {
            let label: String; let metric_type: String; let unit: String?
            let override: MetricRangeOut?; let band: String?; let target: String?
            enum CodingKeys: String, CodingKey { case label = "case", metric_type, unit, override, band, target }
        }
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: "measurement_band_format_v1", withExtension: "json"))
        let vectors = try JSONDecoder().decode([Vector].self, from: Data(contentsOf: url))
        XCTAssertGreaterThan(vectors.count, 10)
        for v in vectors {
            // The band as the server would deliver it (an override's own unit, missing
            // components from the general reference), then the client's display projection.
            let unit = v.override?.unit ?? v.unit
            let general = metricNormalRange(v.metric_type, unit)
            let general2 = metricNormalRange2(v.metric_type, unit)
            let delivered = testDelivered(unit, v.override?.low ?? general?.0, v.override?.high ?? general?.1,
                                          v.override?.value2_low ?? general2?.0, v.override?.value2_high ?? general2?.1,
                                          target: v.override?.target)
            let eff = drawableBand(effectiveRange(delivered, v.metric_type, v.unit))
            var band: String?
            if let lo = eff.low, let hi = eff.high { band = fmtBand(lo, hi, eff.value2Low, eff.value2High) }
            XCTAssertEqual(band, v.band, v.label)
            XCTAssertEqual(eff.target.map { fmtReadingValue($0) }, v.target, v.label)
        }
    }

    func test_converted_bands_round_on_the_tile_chart_and_analytics_captions() throws {
        let usGlucose = try XCTUnwrap(metricNormalRange("blood_glucose", "mg/dL"))
        let generalGlucose = testDelivered("mmol/L", 3.9, 7.8)
        let g = testReading("blood_glucose", "mmol/L", 5.5)
        XCTAssertEqual(sparkStatus("blood_glucose", nil, "mg/dL", 99.1, nil, g, try testPolicyFor(generalGlucose, g)).0, "Within your range · 70.3–140.5")
        XCTAssertEqual(bandCaptions("typical range", usGlucose, nil, false, " mg/dL"), ["typical range 70.3–140.5 mg/dL"])
        let bpOwn = testDelivered("mmHg", 90.25, 120, 60, 80.5, label: "Personal target")
        let bp = testReading("blood_pressure", "mmHg", 118, 76)
        XCTAssertEqual(sparkStatus("blood_pressure", nil, "mmHg", 118, 76, bp, try testPolicyFor(bpOwn, bp)).0, "Within your range · 90.3–120/60–80.5")
        XCTAssertEqual(bpRangeCaption(90.25, 120, 60, 80.5, "mmHg"),
                       "Systolic 90.3–120 · diastolic 60–80.5 mmHg. A reading counts as above or below if either value is.")
        // Canonical bands read exactly as before.
        XCTAssertEqual(sparkStatus("blood_pressure", nil, "mmHg", 118, 76, bp, try testPolicyFor(testDelivered("mmHg", 90, 120, 60, 80), bp)).0, "Within your range · 90–120/60–80")
        XCTAssertEqual(bandCaptions("typical range", metricNormalRange("blood_glucose", "mmol/L"), nil, false, " mmol/L"),
                       ["typical range 3.9–7.8 mmol/L"])
        // Text only: the verdict still compares the full-precision band, so 70.29 is inside 70.27…
        // although the printed band starts at 70.3.
        XCTAssertLessThan(usGlucose.0, 70.29)
        let edge = testReading("blood_glucose", "mmol/L", 70.29 / 18.0182)
        XCTAssertEqual(sparkStatus("blood_glucose", nil, "mg/dL", 70.29, nil, edge, try testPolicyFor(generalGlucose, edge)).0, "Within your range · 70.3–140.5")
    }

    func test_reading_value_matches_javascript_to_fixed_on_the_exact_binary_value() {
        XCTAssertEqual(fmtReadingValue(8123.45), "8,123.4") // the binary value is below …45
        XCTAssertEqual(fmtReadingValue(1.25), "1.3") // String(format:) would say 1.2 (ties to even)
        XCTAssertEqual(fmtReadingValue(0.25), "0.3")
        XCTAssertEqual(fmtReadingValue(-2.25), "-2.3")
        XCTAssertEqual(fmtReadingValue(99.96), "100.0")
        XCTAssertEqual(fmtReadingValue(0.15), "0.1")
        XCTAssertEqual(fmtReadingValue(-0.0), "0")
        XCTAssertEqual(fmtReadingValue(120000), "120,000")
    }
}
