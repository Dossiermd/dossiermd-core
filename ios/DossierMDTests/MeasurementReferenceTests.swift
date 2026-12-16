import XCTest
@testable import DossierMD

final class MeasurementReferenceTests: XCTestCase {
    func testEmptyCanonicalUnitAndFutureVersion() throws {
        let json = #"{"registry_version":999,"metrics":{"inr":{"canonical_unit":"","dimension":"ratio","allowed_units":[""],"aliases":{"":""},"scale_offset":{"":{"scale":1,"offset":0}},"bounds":null}},"urgent_resources":{"version":1,"country":"GB","emergency_action":"call 999 or 112","fallback_emergency_action":"call your local emergency number"}}"#
        let out = try JSONDecoder().decode(MeasurementReferenceOut.self, from: Data(json.utf8))
        XCTAssertEqual(out.registry_version, 999)
        XCTAssertEqual(out.metrics["inr"]?.canonical_unit, "")
    }
    func testReceiptDefaultsAndTypedPairBounds() throws {
        let old = try JSONDecoder().decode(MeasurementBatchOut.self, from: Data(#"{"measurements":[]}"#.utf8))
        XCTAssertEqual(old.skipped_invalid, 0)
        XCTAssertTrue(old.rejected.isEmpty)
        let json = #"{"measurements":[],"skipped_invalid":1,"rejected":[{"index":2,"detail":{"code":"measurement_value_out_of_bounds","metric_type":"blood_pressure","field":"value2","entered_unit":"kPa","allowed_units":["mmHg","kPa"],"min":1.3,"max":29.3}}]}"#
        let out = try JSONDecoder().decode(MeasurementBatchOut.self, from: Data(json.utf8))
        XCTAssertEqual(out.rejected.first?.detail.entered_unit, "kPa")
        XCTAssertEqual(out.rejected.first?.detail.field, "value2")
        XCTAssertEqual(out.rejected.first?.detail.max, 29.3)
    }
}
