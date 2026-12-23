import XCTest
@testable import DossierMD

// Same wire fixtures: android/app/src/test/java/com/dossiermd/CaregiverDtoTest.kt.
final class CaregiverDtoTests: XCTestCase {
    private let current = #"{"generated_on":"2026-10-19","adherence_window_days":14,"members":[{"member_id":"m","member_name":"Robin","labs_recent":3,"appointments_tracked":2,"supplements_tracked":7,"supplements_assessed":4,"supplements_unassessed":3,"supplements_behind":2,"supplement_adherence":0.5,"supplement_adherence_window_days":28,"last_lab_on":"2026-08-14","last_appointment_on":"2026-07-02"}]}"#
    private let legacy = #"{"generated_on":"2026-10-19","members":[{"member_id":"m","member_name":"Robin","supplements_tracked":7,"supplements_behind":0}]}"#

    private func decode(_ json: String) throws -> CaregiverOverviewOut {
        try JSONDecoder().decode(CaregiverOverviewOut.self, from: Data(json.utf8))
    }

    private func roundTrip(_ value: CaregiverOverviewOut) throws -> CaregiverOverviewOut {
        try JSONDecoder().decode(CaregiverOverviewOut.self, from: JSONEncoder().encode(value))
    }

    func testCurrentCoverageSurvivesCacheRoundTrip() throws {
        let decoded = try decode(current)
        for value in [decoded, try roundTrip(decoded)] {
            let row = try XCTUnwrap(value.members.first)
            XCTAssertEqual(value.adherence_window_days, 14)
            XCTAssertEqual(row.supplements_assessed, 4)
            XCTAssertEqual(row.supplements_unassessed, 3)
            XCTAssertEqual(row.labs_recent, 3)
            XCTAssertEqual(row.appointments_tracked, 2)
            XCTAssertEqual(row.supplements_tracked, 7)
            XCTAssertEqual(row.supplements_behind, 2)
            XCTAssertEqual(row.supplement_adherence, 0.5)
            XCTAssertEqual(row.supplement_adherence_window_days, 28)
            XCTAssertEqual(row.last_lab_on, "2026-08-14")
            XCTAssertEqual(row.last_appointment_on, "2026-07-02")
        }
    }

    func testLegacyCoverageStaysUnavailableEvenWithAPercentage() throws {
        for json in [legacy, legacy.replacingOccurrences(of: #""supplements_behind":0"#, with: #""supplements_behind":0,"supplement_adherence":0.9"#)] {
            let decoded = try decode(json)
            for value in [decoded, try roundTrip(decoded)] {
                let row = try XCTUnwrap(value.members.first)
                XCTAssertNil(value.adherence_window_days)
                XCTAssertNil(row.supplements_assessed)
                XCTAssertNil(row.supplements_unassessed)
                XCTAssertNil(row.last_lab_on)
                XCTAssertNil(row.last_appointment_on)
                XCTAssertEqual(row.labs_recent, 0)
                XCTAssertEqual(row.appointments_tracked, 0)
            }
        }
    }

    func testUnknownServerFieldsAreIgnored() throws {
        XCTAssertEqual(try decode(current), try decode(current.replacingOccurrences(
            of: #""adherence_window_days":14"#,
            with: #""future_field":true,"adherence_window_days":14"#
        )))
    }
}
