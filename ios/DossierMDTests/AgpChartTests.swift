import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

// TWIN: web components/AgpChart.test.tsx ↔ Android ui/AgpSummaryTest.kt; vectors in
// tests/fixtures/measurement_summary_policy_v1.json "agp" (pinned to the server). Requires the iOS host.
@MainActor final class AgpChartTests: XCTestCase {
    private struct Wire: Decodable { let cases: [String: SeriesSummaryOut] }
    private struct QuantileVector: Decodable { let values: [Double]; let q: [Double]; let expected: [Double?] }
    private struct SlotVector: Decodable { let at: String; let tz: String; let slots: Int; let slot: Int }
    private struct Clinical: Decodable { let slots: [Int]; let n: [Int]; let p50: [Double] }
    private struct Agp: Decodable { let quantiles: [QuantileVector]; let slots: [SlotVector]; let clinical: Clinical }
    private struct Policy: Decodable { let agp: Agp }

    private func resource(_ name: String) throws -> Data {
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: name, withExtension: "json"))
        return try Data(contentsOf: url)
    }

    private func summaryCase(_ name: String) throws -> SeriesSummaryOut {
        try XCTUnwrap(JSONDecoder().decode(Wire.self, from: resource("measurement_summary_contract_v1")).cases[name])
    }

    private func reading(_ at: String, _ value: Double) -> MeasurementOut {
        MeasurementOut(id: at, member_id: "m", metric_type: "blood_glucose", unit: "mmol/L", measured_at: at,
                       value: value, value2: nil, notes: nil, source: "manual", source_id: nil, source_label: nil,
                       source_app: nil, custom_metric: nil, original_unit: nil, canonical_value: value,
                       canonical_value2: nil, canonical_unit: "mmol/L", canonical_status: "ready", canonical_version: 1)
    }

    func testQuantilesAndGaps() throws {
        XCTAssertEqual(agpQuantile([0, 10], 0.05), 0.5)
        XCTAssertEqual(agpQuantile([0, 10], 0.95), 9.5)
        XCTAssertNil(agpQuantile([], 0.5))
        let summary = try summaryCase("complete")
        XCTAssertEqual(summary.profile.map(\.slot), [18, 19, 20])
        XCTAssertEqual(agpRuns(summary.profile.filter { $0.slot != 19 }).count, 2)
    }

    func testASlotWithNoNeighboursSpansItsOwnWidth() throws {
        let profile = try summaryCase("complete").profile
        // Slot 18 is 09:00-09:30. Alone it is drawn edge to edge; in a run, at each midpoint.
        XCTAssertEqual(agpRunPoints([profile[0]]).map(\.minute), [540, 570])
        XCTAssertEqual(agpRunPoints(Array(profile.prefix(2))).map(\.minute), [555, 585])
    }

    func testSharedVectorsMatchTheServer() throws {
        let agp = try JSONDecoder().decode(Policy.self, from: resource("measurement_summary_policy_v1")).agp
        for v in agp.quantiles {
            let sorted = v.values.sorted()
            for (q, expected) in zip(v.q, v.expected) {
                if let expected { XCTAssertEqual(try XCTUnwrap(agpQuantile(sorted, q)), expected, accuracy: 1e-9) }
                else { XCTAssertNil(agpQuantile(sorted, q)) }
            }
        }
        for v in agp.slots {
            let profile = agpProfile([reading(v.at, 5)], slots: v.slots, zone: try XCTUnwrap(TimeZone(identifier: v.tz)))
            XCTAssertEqual(profile.map(\.slot), [v.slot])
        }
        let complete = try summaryCase("complete")
        XCTAssertEqual(complete.profile.map(\.slot), agp.clinical.slots)
        XCTAssertEqual(complete.profile.map(\.n), agp.clinical.n)
        XCTAssertEqual(complete.profile.compactMap(\.p50), agp.clinical.p50)
        // An excluded canonical lane never enters a slot.
        var excluded = reading("2026-10-16T09:00:00+01:00", 999)
        excluded.canonical_status = "unconvertible"; excluded.canonical_value = nil
        XCTAssertTrue(agpProfile([excluded], slots: 48, zone: try XCTUnwrap(TimeZone(identifier: "Europe/London"))).isEmpty)
        // A slot missing a percentile is a gap, never a forced value.
        var holed = complete.profile
        holed[1].p95 = nil
        XCTAssertEqual(agpUsable(holed).map(\.slot), [18, 20])
    }

    private func renderedLabels<V: View>(in view: V) -> [String] {
        let host = UIHostingController(rootView: view)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1000))
        window.rootViewController = host
        window.makeKeyAndVisible()
        host.view.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        var labels: [String] = []
        var visited = Set<ObjectIdentifier>()
        func collect(_ object: NSObject) {
            guard visited.insert(ObjectIdentifier(object)).inserted else { return }
            if let label = object.accessibilityLabel { labels.append(label) }
            if let view = object as? UIView { view.subviews.forEach(collect) }
            let count = object.accessibilityElementCount()
            if count > 0 && count != NSNotFound {
                for index in 0..<count {
                    if let element = object.accessibilityElement(at: index) as? NSObject { collect(element) }
                }
            }
        }
        collect(host.view)
        window.isHidden = true
        return labels
    }

    func testHostedAgpHasBothAxisTitlesAndTextAlternative() throws {
        let summary = try summaryCase("complete")
        for (unit, title) in [("mmol/L", "Glucose (mmol/L)"), ("mg/dL", "Glucose (mg/dL)"), (nil, "Glucose")] as [(String?, String)] {
            let labels = renderedLabels(in: AgpChart(profile: summary.profile, unit: unit, low: 3.9, high: 10.0))
            XCTAssertTrue(labels.contains("Time of day"), "\(unit ?? "nil")")
            XCTAssertTrue(labels.contains(title), "\(unit ?? "nil")")
            XCTAssertTrue(labels.contains { $0.contains("overlaid on one 24-hour clock") })
        }
        XCTAssertEqual(agpYAxisTitle("  "), "Glucose")
    }
}
