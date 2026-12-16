import XCTest
@testable import DossierMD

/// TWIN: Android ui/MeasurementReadTest.kt / web measurementRead.test.ts.
final class MeasurementReadTests: XCTestCase {
    func test_reading_without_source_keeps_canonical_values() throws {
        let m = try reading() // The shared JSON vector omits source deliberately.
        XCTAssertEqual(try XCTUnwrap(measurementForComputation(m)).value, 5)
        XCTAssertEqual(try XCTUnwrap(measurementForDisplay(m, "mg/dL")).value, 90.091, accuracy: 1e-10)
        XCTAssertEqual(m.value, 90.091)
        XCTAssertEqual(m.source, "")
        XCTAssertEqual(sourceLabel(m.source, nil), "")
        XCTAssertEqual(sourceLabel(nil, "Meter", "Companion"), "")
        XCTAssertEqual(sourceLabel("", "Meter", "Companion"), "")
        XCTAssertEqual(recentReadingLine(m), fmtInstant(measuredMillis(m.measured_at)))
        let custom = try JSONDecoder().decode(MeasurementOut.self, from: Data(#"{"id":"c","member_id":"p","metric_type":"other","custom_metric":"hydration","measured_at":"2026-10-16T08:15:00Z","value":500,"unit":"ml","canonical_status":"custom","canonical_version":1}"#.utf8))
        XCTAssertEqual(try XCTUnwrap(measurementForComputation(custom)).value, 500)
        XCTAssertEqual(measurementForDisplay(custom, "ml")?.unit, "ml")
    }
    private func reading() throws -> MeasurementOut {
        try JSONDecoder().decode(MeasurementOut.self, from: Data(#"{"id":"r","member_id":"p","metric_type":"blood_glucose","measured_at":"2026-10-16T08:15:00Z","value":90.091,"unit":"mg/dL","canonical_value":5,"canonical_unit":"mmol/L","canonical_status":"ready","canonical_version":1}"#.utf8))
    }
    func test_uses_canonical_fields_once_and_preserves_entered_observation() throws {
        let m=try reading()
        XCTAssertEqual(try XCTUnwrap(measurementForComputation(m)).value,5)
        XCTAssertEqual(try XCTUnwrap(measurementForDisplay(m,"mg/dL")).value,90.091,accuracy:1e-10)
        XCTAssertEqual(m.value,90.091); XCTAssertEqual(m.unit,"mg/dL")
        var bad=m
        for status in ["unconvertible","future",nil] { bad=m; bad.canonical_status=status; XCTAssertNil(measurementForComputation(bad)) }
        bad=m; bad.canonical_version=99; XCTAssertNil(measurementForComputation(bad))
        bad=m; bad.canonical_value=nil; XCTAssertNil(measurementForComputation(bad))
        bad=m; bad.canonical_unit=nil; XCTAssertNil(measurementForComputation(bad))
        bad=m; bad.canonical_value=Double.nan; XCTAssertNil(measurementForComputation(bad))
        XCTAssertEqual(measurementReviewLabel("unconvertible"),"Unit needs review — excluded from calculations")
        XCTAssertNil(measurementReviewLabel("ready"))
    }
    func test_paired_offset_unitless_and_custom_scales() throws {
        var bp=try reading(); bp.metric_type="blood_pressure"; bp.value=16; bp.value2=10; bp.unit="kPa"
        bp.canonical_value=120.00992; bp.canonical_value2=75.0062; bp.canonical_unit="mmHg"
        XCTAssertEqual(measurementForComputation(bp)?.value,120.00992)
        XCTAssertEqual(measurementForComputation(bp)?.value2,75.0062)
        bp.canonical_value2=nil; XCTAssertNil(measurementForComputation(bp))
        bp.value2=nil; XCTAssertNil(measurementForComputation(bp))
        var temp=try reading(); temp.metric_type="temperature"; temp.canonical_value=37; temp.canonical_unit="°C"
        XCTAssertEqual(try XCTUnwrap(measurementForDisplay(temp,"°F")).value,98.6,accuracy:1e-10)
        XCTAssertEqual(try XCTUnwrap(metricValueOrNull("temperature",73,"°C","°F","total",2)),195.4,accuracy:1e-10)
        var custom=try reading(); custom.metric_type="other"; custom.custom_metric="hydration"; custom.value=500; custom.unit="ml"
        custom.canonical_value=nil; custom.canonical_unit=nil; custom.canonical_status="custom"
        XCTAssertEqual(measurementForComputation(custom)?.value,500)
        XCTAssertNil(measurementForDisplay(custom,"l"))
        var other=custom; other.unit="l"; XCTAssertNotEqual(measurementComputationKey(custom),measurementComputationKey(other))
        custom.unit=""; XCTAssertNotNil(measurementForComputation(custom))
        custom.canonical_version=nil; XCTAssertNil(measurementForComputation(custom))
        var inr=try reading(); inr.metric_type="inr"; inr.canonical_value=2; inr.canonical_unit=""
        XCTAssertEqual(measurementForComputation(inr)?.value,2)
    }
    func test_supplied_registry_coefficients_drive_checked_conversion() throws {
        var registry=MEASUREMENT_REGISTRY_V1
        registry["blood_glucose"]!.scale_offset["mg/dL"]=AffineUnitOut(scale:0.05,offset:0)
        XCTAssertEqual(try XCTUnwrap(measurementForDisplay(try reading(),"mg/dL",registry)).value,100,accuracy:1e-10)
        var bad=try reading(); bad.canonical_version=99; XCTAssertNil(measurementForDisplay(bad,"mg/dL",registry))
    }
    func test_missing_or_invalid_snapshot_coefficients_are_rejected() throws {
        let factors:[AffineUnitOut?]=[nil,AffineUnitOut(scale:0,offset:0),AffineUnitOut(scale:-1,offset:0),AffineUnitOut(scale:Double.nan,offset:0),AffineUnitOut(scale:1,offset:Double.infinity)]
        for factor in factors {
            var registry=MEASUREMENT_REGISTRY_V1
            registry["blood_glucose"]!.scale_offset["mg/dL"]=factor
            XCTAssertNil(measurementForDisplay(try reading(),"mg/dL",registry))
        }
    }

}
