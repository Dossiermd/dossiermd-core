import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

// TWIN: web components/AgpChart.test.tsx ↔ Android ui/AgpSummaryTest.kt; vectors in
// tests/fixtures/measurement_summary_policy_v1.json "agp" (pinned to the server). Requires the iOS host.
@MainActor final class AgpChartTests: XCTestCase {
    private struct Wire: Decodable { let cases: [String: SeriesSummaryOut] }
    private struct Clinical: Decodable { let slots: [Int]; let n: [Int]; let p50: [Double] }
    private struct Agp: Decodable { let clinical: Clinical; let coverage: [Coverage] }
    private struct Coverage: Decodable { let name: String; let slots: Int; let runs: [[Int?]]; let drawn: Int? }
    private struct Policy: Decodable { let agp: Agp }

    private func resource(_ name: String) throws -> Data {
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: name, withExtension: "json"))
        return try Data(contentsOf: url)
    }

    private func summaryCase(_ name: String) throws -> SeriesSummaryOut {
        try XCTUnwrap(JSONDecoder().decode(Wire.self, from: resource("measurement_summary_contract_v1")).cases[name])
    }

    /// A run is [first slot, last slot, n, days observed].
    private func profile(_ runs: [[Int?]], slots: Int = 48) -> [AgpSlot] {
        runs.flatMap { run in
            (run[0]!...run[1]!).map { slot in
                AgpSlot(days_observed: run[3] ?? 0, from_minute: slot * 1440 / slots, n: run[2]!, p25: 5, p5: 4, p50: 6,
                        p75: 7, p95: 8, slot: slot, to_minute: (slot + 1) * 1440 / slots)
            }
        }
    }

    func testTheCoverageVectorsDecideWhetherThereIsAPattern() throws {
        for v in try JSONDecoder().decode(Policy.self, from: resource("measurement_summary_policy_v1")).agp.coverage {
            XCTAssertEqual(agpPattern(profile(v.runs, slots: v.slots), slots: v.slots)?.count, v.drawn, v.name)
        }
    }

    func testAGapSplitsTheProfileIntoRuns() throws {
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
        let complete = try summaryCase("complete")
        XCTAssertEqual(complete.profile.map(\.slot), agp.clinical.slots)
        XCTAssertEqual(complete.profile.map(\.n), agp.clinical.n)
        XCTAssertEqual(complete.profile.compactMap(\.p50), agp.clinical.p50)
        // A slot missing a percentile is a gap, never a forced value.
        var holed = profile([[0, 30, 5, 5]])
        holed[10].p95 = nil
        XCTAssertEqual(agpPattern(holed)?.map(\.slot), Array(0...30).filter { $0 != 10 })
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
        let day = profile([[0, 47, 14, 14]])
        for (unit, title) in [("mmol/L", "Glucose (mmol/L)"), ("mg/dL", "Glucose (mg/dL)"), (nil, "Glucose")] as [(String?, String)] {
            let labels = renderedLabels(in: AgpChart(profile: day, unit: unit, low: 3.9, high: 10.0))
            XCTAssertTrue(labels.contains("Time of day"), "\(unit ?? "nil")")
            XCTAssertTrue(labels.contains(title), "\(unit ?? "nil")")
            XCTAssertTrue(labels.contains { $0.contains("overlaid on one 24-hour clock") })
        }
        XCTAssertEqual(agpYAxisTitle("  "), "Glucose")
    }

    func testFiveReadingsOnOneMorningDrawNoPattern() throws {
        let labels = renderedLabels(in: AgpChart(profile: try summaryCase("complete").profile, unit: "mmol/L", low: nil, high: nil))
        XCTAssertTrue(labels.contains(AGP_NOT_ENOUGH))
        XCTAssertFalse(labels.contains { $0.contains("overlaid on one 24-hour clock") })
    }

    /// The glucose card mounts the pattern, in the account's unit.
    func testTheGlucoseCardShowsTheDailyPatternInTheAccountsUnit() throws {
        var summary = try summaryCase("complete")
        summary.profile = profile([[0, 47, 14, 14]])
        let us = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u","email":"a@example.com","display_name":"A","units":[],"country":"US"}"#.utf8))
        let labels = renderedLabels(in: GlucoseAnalyticsCard(summaryState: .ready(summary), unit: accountGlucoseUnit(us)))
        XCTAssertTrue(labels.contains { $0.contains("overlaid on one 24-hour clock") && $0.contains("mg/dL") }, "\(labels)")
        XCTAssertTrue(labels.contains("Glucose (mg/dL)"))
        XCTAssertTrue(labels.contains { $0.contains("In range (70–180)") })
        XCTAssertFalse(labels.contains { $0.contains("mmol/L") })
        XCTAssertEqual(accountGlucoseUnit(nil), "mmol/L")
    }
}
