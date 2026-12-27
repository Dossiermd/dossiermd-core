import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// TWIN: Android BodyCompositionRenderTest / web measurementDomainConsumers.test.tsx.
/// Requires the iOS XCTest host.
@MainActor final class BodyCompositionRenderTests: XCTestCase {
    private func reading(_ metric: String, _ value: Double, excluded: Bool = false) throws -> MeasurementOut {
        var row: [String: Any] = ["id": metric, "member_id": "p", "metric_type": metric,
            "measured_at": "2026-10-16T08:00:00Z", "value": value, "source": "manual",
            "canonical_version": 1, "canonical_status": excluded ? "unconvertible" : "ready"]
        row["unit"] = metricDefinition(metric)?.canonical_unit
        row["canonical_unit"] = metricDefinition(metric)?.canonical_unit
        if !excluded { row["canonical_value"] = value }
        if metric == "blood_pressure" {
            row["value2"] = 82
            if !excluded { row["canonical_value2"] = 82 }
        }
        return try JSONDecoder().decode(MeasurementOut.self, from: JSONSerialization.data(withJSONObject: row))
    }

    private func labels(_ rows: [MeasurementOut], minor: Bool? = false) -> [String] {
        let host = UIHostingController(rootView: BodyCompositionCard(readings: rows, sex: "female", minor: minor))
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

    func testNonBodyReadingsDoNotCreateAnUnavailableCard() throws {
        XCTAssertFalse(labels(try [reading("blood_pressure", 128)]).contains { $0.localizedCaseInsensitiveContains("Body composition") })
    }

    func testWeightWithoutHeightDoesNotCreateAnUnavailableCard() throws {
        XCTAssertFalse(labels(try [reading("weight", 70)]).contains { $0.localizedCaseInsensitiveContains("Body composition") })
    }

    func testExcludedNonBodyReadingsDoNotCreateAnUnavailableCard() throws {
        let text = labels(try [reading("blood_pressure", 999, excluded: true)]).joined(separator: " ")
        XCTAssertFalse(text.contains("Body composition unavailable"))
        XCTAssertFalse(text.contains("excluded from calculations"))
    }

    func testExcludedBodyReadingsKeepTheUnavailableCardAndOnlyTheirCount() throws {
        let text = labels(try [reading("weight", 999, excluded: true), reading("blood_pressure", 999, excluded: true)]).joined(separator: " ")
        XCTAssertTrue(text.contains("Body composition unavailable"))
        XCTAssertTrue(text.contains("1 excluded from calculations — Unit needs review."))
        XCTAssertFalse(text.contains("2 excluded from calculations"))
    }

    func testEligibleBodyTilesDoNotCountUnrelatedExclusions() throws {
        let text = labels(try [reading("weight", 70), reading("height", 175), reading("blood_pressure", 999, excluded: true)]).joined(separator: " ")
        XCTAssertTrue(text.contains("BMI"))
        XCTAssertTrue(text.contains("22.9"))
        XCTAssertFalse(text.contains("Body composition unavailable"))
        XCTAssertFalse(text.contains("excluded from calculations"))
    }

    // A known child's BMI (30 kg / 120 cm = 20.8) gets the Growth note, never an adult band.
    func testAKnownChildGetsTheGrowthNoteInsteadOfAnAdultCategory() throws {
        let rows = try [reading("weight", 30), reading("height", 120)]
        let child = labels(rows, minor: true).joined(separator: " ")
        XCTAssertTrue(child.contains(BMI_CHILD_NOTE))
        XCTAssertFalse(child.contains("Healthy"))
        let adult = labels(rows, minor: false).joined(separator: " ")
        XCTAssertTrue(adult.contains("Healthy weight"))
        XCTAssertFalse(adult.contains(BMI_CHILD_NOTE))
    }

    // 60 cm waist and hip at 120 cm: on adult bands "Increased risk", "High risk" and "Very lean".
    func testAKnownChildsShapeFiguresHaveNoAdultCategoryAndOneNote() throws {
        let rows = try [reading("height", 120), reading("waist", 60), reading("hip", 60)]
        let child = labels(rows, minor: true).joined(separator: "\n")
        XCTAssertTrue(child.contains("Waist-to-height"))
        XCTAssertEqual(2, child.components(separatedBy: SHAPE_CHILD_NOTE).count)
        for word in ["Healthy", "Increased risk", "Abdominal obesity", "High risk", "Very lean", "Elevated"] {
            XCTAssertFalse(child.contains(word), word)
        }
        // While the person's row is unread nothing is judged, and nobody is told they are under 18.
        let unread = labels(try rows + [reading("weight", 30)], minor: nil).joined(separator: "\n")
        XCTAssertTrue(unread.contains("Waist-to-height"))
        for word in ["Healthy", "Increased risk", "High risk", "Very lean", SHAPE_CHILD_NOTE, BMI_CHILD_NOTE] {
            XCTAssertFalse(unread.contains(word), word)
        }
        let unknown = labels(rows).joined(separator: "\n")
        XCTAssertTrue(unknown.contains("Increased risk"))
        XCTAssertFalse(unknown.contains(SHAPE_CHILD_NOTE))
    }
}
