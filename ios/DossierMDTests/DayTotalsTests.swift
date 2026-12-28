import XCTest
@testable import DossierMD

/// One source per day for steps, calories and the other per-day totals: `UI/DayTotals.swift`
/// ↔ app/services/day_total_sources.py ↔ web `lib/dayTotals.test.ts` ↔ Android `DayTotalsTest.kt`,
/// all on `tests/fixtures/day_total_sources_v1.json`.
final class DayTotalsTests: XCTestCase {
    private struct Fixture: Decodable {
        struct Reading: Decodable { let id: String; let at: String; let value: Double; let source: String; let source_app: String? }
        struct Case: Decodable { let id: String; let readings: [Reading]; let counted: [String]; let totals: [String: Double] }
        let cloud_labels: [String]
        let typed_sources: [String]
        let cases: [Case]
    }

    private func fixture() throws -> Fixture {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "day_total_sources_v1", withExtension: "json"))
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
    }

    private func reading(_ r: Fixture.Reading) throws -> MeasurementOut {
        var object: [String: Any] = [
            "id": r.id, "member_id": "m", "metric_type": "steps", "unit": "steps", "measured_at": r.at,
            "value": r.value, "source": r.source, "canonical_value": r.value, "canonical_unit": "steps",
            "canonical_status": "ready", "canonical_version": 1,
        ]
        object["source_app"] = r.source_app
        return try JSONDecoder().decode(MeasurementOut.self, from: JSONSerialization.data(withJSONObject: object))
    }

    func test_knows_the_same_labels_and_typed_sources_as_the_server() throws {
        let shared = try fixture()
        XCTAssertEqual(DAY_TOTAL_CLOUD_LABELS, shared.cloud_labels)
        XCTAssertEqual(DAY_TOTAL_TYPED_SOURCES, shared.typed_sources)
    }

    func test_every_shared_case_counts_one_source_per_day() throws {
        let shared = try fixture()
        XCTAssertFalse(shared.cases.isEmpty)
        let utc = try XCTUnwrap(TimeZone(identifier: "UTC"))
        for one in shared.cases {
            let rows = try one.readings.map(reading)
            XCTAssertEqual(countedInDayTotal(rows) { String($0.measured_at.prefix(10)) }.map(\.id), one.counted, one.id)
            XCTAssertEqual(dailySeriesMap(rows, true, zone: utc), one.totals, one.id)
            XCTAssertEqual(wearableMeasurementTotals(rows, utc).steps ?? -1, one.totals.values.reduce(0, +), accuracy: 1e-9, one.id)
        }
    }
}
