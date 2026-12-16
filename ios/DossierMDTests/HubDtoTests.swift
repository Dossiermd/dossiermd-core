import Foundation
import XCTest
@testable import DossierMD

final class HubDtoTests: XCTestCase {
    // TWIN: Android HubDtoTest.report_and_hub_decode_complete_summaries.
    func testReportAndHubDecodeCompleteSummaries() throws {
        let summary = #"{"metric_type":"blood_glucose","n":5,"policy_version":1,"complete":true,"percentages":{"below":0,"within":100,"above":0,"denominator":5,"denominator_unit":"readings"}}"#
        let report = #"{"member_name":"Test","generated_at":"2026-10-16T10:00:00Z","expires_at":"2026-10-17T10:00:00Z"}"#
        let old = try JSONDecoder().decode(ReportOut.self, from: Data(report.utf8))
        XCTAssertTrue(old.measurement_summaries.isEmpty)
        let out = try JSONDecoder().decode(ReportOut.self, from: Data((String(report.dropLast()) + #", "measurement_summaries":["# + summary + "]}").utf8))
        let tileJson = #"{"tile_id":"g","kind":"glucose","status":"ok","window":{"start":"2026-10-02T00:00:00Z","end":"2026-10-16T10:00:00Z"},"measurement_summary":\#(summary),"glucose_summary":\#(summary)}"#
        let tile = try JSONDecoder().decode(TileResult.self, from: Data(tileJson.utf8))
        XCTAssertEqual(out.measurement_summaries.count, 1)
        for decoded in [try XCTUnwrap(out.measurement_summaries.first), try XCTUnwrap(tile.measurement_summary), try XCTUnwrap(tile.glucose_summary)] {
            XCTAssertEqual(decoded.n, 5)
            XCTAssertEqual(decoded.policy_version, 1)
            XCTAssertTrue(decoded.complete)
            XCTAssertEqual(decoded.percentages?.within, 100)
        }
        for extra in ["", #", "reason":"missing_pair","measurement_summary":null,"glucose_summary":null"#] {
            let json = #"{"tile_id":"bp","kind":"stat","status":"unavailable","window":{"start":"2026-10-02T00:00:00Z","end":"2026-10-16T10:00:00Z"}\#(extra)}"#
            let unavailable = try JSONDecoder().decode(TileResult.self, from: Data(json.utf8))
            XCTAssertEqual(unavailable.reason, extra.isEmpty ? nil : "missing_pair")
            XCTAssertNil(unavailable.measurement_summary)
            XCTAssertNil(unavailable.glucose_summary)
        }
    }

    func testMissingAncestryDefaultsPrivate() throws {
        let old = #"{"id":"h","member_id":"m","title":"Hub","default_window":{}}"#
        XCTAssertTrue(try JSONDecoder().decode(HubOut.self, from: Data(old.utf8)).inherited_private)
        XCTAssertTrue(try JSONDecoder().decode(HubSummaryOut.self, from: Data(old.utf8)).inherited_private)
        let known = old.replacingOccurrences(of: "\"id\"", with: "\"inherited_private\":false,\"id\"")
        XCTAssertFalse(try JSONDecoder().decode(HubOut.self, from: Data(known.utf8)).inherited_private)
    }

    func testOverlayAxisDefaultsSurviveRoundTrip() throws {
        let json = #"{"ref":{"domain":"measurement","key":"weight"}}"#
        let series = try JSONDecoder().decode(OverlaySeries.self, from: Data(json.utf8))
        XCTAssertEqual(series.axis, "left")
        let encoded = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(series)) as? [String: Any])
        XCTAssertEqual(encoded["axis"] as? String, "left")
    }

    func testSeriesPayloadDefaultsWhenAxisIsMissing() throws {
        let json = #"{"ref":{"domain":"measurement","key":"weight"},"label":"Weight","grain":"day","points":[]}"#
        let series = try JSONDecoder().decode(SeriesPayload.self, from: Data(json.utf8))
        XCTAssertEqual(series.axis, "left")
    }

    func testCorrelationDefaultsWhenStrengthAndDirectionAreMissing() throws {
        let json = #"{"x_label":"X","y_label":"Y","points":[],"n":0,"day_basis":"utc"}"#
        let correlation = try JSONDecoder().decode(CorrelationData.self, from: Data(json.utf8))
        XCTAssertEqual(correlation.strength, "none")
        XCTAssertEqual(correlation.direction, "none")
    }

    func testExplicitAxisAndCorrelationEnumsArePreserved() throws {
        let overlayJson = #"{"ref":{"domain":"measurement","key":"weight"},"axis":"right"}"#
        let overlay = try JSONDecoder().decode(OverlaySeries.self, from: Data(overlayJson.utf8))
        XCTAssertEqual(overlay.axis, "right")
        let correlationJson = #"{"x_label":"X","y_label":"Y","points":[],"n":20,"day_basis":"local","strength":"strong","direction":"negative"}"#
        let correlation = try JSONDecoder().decode(CorrelationData.self, from: Data(correlationJson.utf8))
        XCTAssertEqual(correlation.strength, "strong")
        XCTAssertEqual(correlation.direction, "negative")
    }
}
