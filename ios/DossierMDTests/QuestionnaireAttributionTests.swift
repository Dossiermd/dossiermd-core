import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// Renders the actual questionnaire views; requires the iOS XCTest host.
@MainActor final class QuestionnaireAttributionTests: XCTestCase {
    private let mem8 = "Example rights notice. Reproduced with permission of the example rights holder."

    private func definition(_ key: String, _ source: String) throws -> QuestionnaireDefOut {
        let json: [String: Any] = [
            "key": key, "name": key.uppercased(), "short_name": key.uppercased(),
            "category": "lifestyle", "description": "Optional screener.",
            "instructions": "Choose an answer.", "disclaimer": "Screening aid.",
            "citation": "Source paper.", "attribution": source, "max_score": 1,
            "questions": [["id": "q1", "text": "\(key) question", "input": "choice",
                "count_min": 0, "count_max": 1, "options": [["label": "No", "value": 0]]]],
            "bands": [["min": 0, "max": 1, "label": "Low risk", "severity": "none"]],
        ]
        return try JSONDecoder().decode(QuestionnaireDefOut.self,
            from: JSONSerialization.data(withJSONObject: json))
    }

    private func renderedLabels<V: View>(in view: V, awaiting text: String) -> [String] {
        let host = UIHostingController(rootView: view)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1000))
        window.rootViewController = host
        window.makeKeyAndVisible()
        host.view.layoutIfNeeded()
        AccessibilityTree.settle { AccessibilityTree.labels(host.view).contains { $0.contains(text) } }
        let labels = AccessibilityTree.labels(host.view)
        window.isHidden = true
        return labels
    }

    private func assertSource<V: View>(_ source: String, in view: V,
        file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(renderedLabels(in: view, awaiting: "Source: \(source)").contains { $0.contains("Source: \(source)") },
            "Rendered questionnaire must expose its Source line", file: file, line: line)
    }

    func testTakeDialogRendersTheCatalogSource() throws {
        let source = "US Department of Veterans Affairs AUDIT-C; Bush et al. (1998)."
        let def = try definition("auditc", source)
        assertSource(source, in: TakeAssessmentDialog(catalog: [def], defaultKey: def.key,
            onDismiss: {}, onSave: { _, _ in }))
    }

    func testUnavailableMem8CannotStartFromPickerOrDirectKey() throws {
        var retired = try definition("mem8", mem8)
        retired.available_for_new = false
        var use10Def = try definition("use10", "Use screen")
        use10Def.available_for_new = true
        let labels = renderedLabels(in: TakeAssessmentDialog(catalog: [retired, use10Def], defaultKey: "mem8",
            onDismiss: {}, onSave: { _, _ in XCTFail("Unavailable MEM8 must not save") }), awaiting: "USE10")
        XCTAssertFalse(labels.contains { $0.contains("MEM8") || $0.contains("mem8 question") })
        XCTAssertFalse(labels.contains { $0 == "Save" })
        XCTAssertTrue(labels.contains { $0.contains("USE10") })
    }

    func testOlderCatalogDefinitionsRemainAvailable() throws {
        XCTAssertTrue(canStartQuestionnaire(try definition("phq9", "")))
        var retired = try definition("mem8", mem8)
        retired.available_for_new = false
        XCTAssertFalse(canStartQuestionnaire(retired))
    }

    func testBothIntakeScreenersRenderTheirCatalogSources() throws {
        let catalog = try JSONDecoder().decode(IntakeCatalogOut.self,
            from: Data(#"{"version":1,"groups":[]}"#.utf8))
        for (key, source) in [
            ("auditc", "US Department of Veterans Affairs AUDIT-C; Bush et al. (1998)."),
            ("riskscreen", "Example Author; example association."),
        ] {
            let def = try definition(key, source)
            let state = IntakeState(catalog: catalog, screenerKeys: [key])
            assertSource(source, in: ScreenerCard(def: def, state: state))
        }
    }

    /// Twin: Android QuestionnaireAttributionTest.perQuestionTrendEndsOnTheLastRecordedOfOneDay.
    func testPerQuestionTrendEndsOnTheLastRecordedOfOneDay() throws {
        let def = try definition("mem8", mem8)
        // Newest first, as the server lists them.
        let rows = try [7, 5].map { answer in
            let json: [String: Any] = [
                "id": "a\(answer)", "member_id": "mem-1", "questionnaire_key": "mem8",
                "taken_on": "2026-10-10", "score": 0, "max_score": 1, "interpretation": "Low risk",
                "severity": "none", "answers": ["q1": answer], "created_at": "2026-10-10T0\(answer):00:00Z",
            ]
            return try JSONDecoder().decode(AssessmentOut.self,
                from: JSONSerialization.data(withJSONObject: json))
        }
        let labels = renderedLabels(in: PerQuestionTrend(def: def, rows: rows, expanded: true), awaiting: "mem8 question")
        XCTAssertTrue(labels.contains("7"))
        XCTAssertFalse(labels.contains("5"))
    }

    func testExpandedPerQuestionTrendRendersRequiredMem8Notice() throws {
        var def = try definition("mem8", mem8)
        def.available_for_new = false
        let rows = try ["2026-10-10", "2026-10-09"].enumerated().map { index, day in
            let json: [String: Any] = [
                "id": "a\(index)", "member_id": "mem-1", "questionnaire_key": "mem8",
                "taken_on": day, "score": 0, "max_score": 1, "interpretation": "Low risk",
                "severity": "none", "answers": ["q1": 0], "created_at": "\(day)T09:00:00Z",
            ]
            return try JSONDecoder().decode(AssessmentOut.self,
                from: JSONSerialization.data(withJSONObject: json))
        }
        assertSource(mem8, in: PerQuestionTrend(def: def, rows: rows, expanded: true))
        XCTAssertTrue(renderedLabels(in: PerQuestionTrend(def: def, rows: rows, expanded: true), awaiting: "mem8 question")
            .contains { $0.contains("mem8 question") })
    }
}
