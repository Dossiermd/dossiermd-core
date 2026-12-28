import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

/// TWIN: Android AssessmentWriteRetryTest / web TakeAssessmentDialog.test.tsx.
@MainActor final class AssessmentLauncherTests: XCTestCase {
    private struct Launcher: View {
        let catalog: [QuestionnaireDefOut]
        let onSave: @MainActor (AssessmentCreate, String) async throws -> Void
        @State private var visible = false
        @State private var selected: String?

        var body: some View {
            VStack {
                Button("Take first") { selected = "first"; visible = true }
                Button("Take second") { selected = "second"; visible = true }
            }
            .background {
                TakeAssessmentDialog(memberId: "m", isPresented: $visible, catalog: catalog,
                    defaultKey: selected, onDismiss: { visible = false }, onSave: onSave,
                    onSaved: { _ in visible = false })
            }
        }
    }

    func testFreshOpeningUsesCurrentLauncherSelection() async throws { try await selection(unresolved: false) }
    func testUnresolvedOpeningPreservesOriginalQuestionnaireAndKey() async throws { try await selection(unresolved: true) }

    private func selection(unresolved: Bool) async throws {
        OfflineState.shared.markOnline()
        CreateSubmitStore.shared.clearAll()
        let first = try JSONDecoder().decode(QuestionnaireDefOut.self, from: Data(#"{"key":"first","name":"First questionnaire","short_name":"First","category":"general","description":"Fixture","instructions":"Enter a count","disclaimer":"Fixture","citation":"Fixture","max_score":3,"questions":[{"id":"a","text":"First question","input":"count","count_min":0,"count_max":3,"options":[]}],"bands":[]}"#.utf8))
        var second = first
        second.key = "second"; second.name = "Second questionnaire"
        second.questions[0].id = "b"; second.questions[0].text = "Second question"
        var sent: [(AssessmentCreate, String)] = []
        let host = DecimalFormHost(Launcher(catalog: [first, second], onSave: { body, key in
            sent.append((body, key))
            if unresolved && sent.count == 1 { throw URLError(.networkConnectionLost) }
        }), inScene: true)
        defer { host.close(); OfflineState.shared.markOnline(); CreateSubmitStore.shared.clearAll() }
        try await host.activate("Take first")
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "0–3" || $0.placeholder == "0–3" } }
        try await host.paste("3", into: host.field("0–3"))
        if unresolved {
            try await host.activate("Save")
            try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Retry" } }
        }
        try await host.activate("Cancel")
        if unresolved { try await host.activate("Leave form") }
        try await host.waitFor { host.presentedController == nil }
        try await host.activate("Take second")
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "0–3" || $0.placeholder == "0–3" } }
        if unresolved {
            XCTAssertEqual(try host.field("0–3").text, "3")
            XCTAssertFalse(try host.field("0–3").isEnabled)
            XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "1. Second question" })
            try await host.activate("Retry")
            try await host.waitFor { host.presentedController == nil }
            XCTAssertEqual(sent.count, 2)
            XCTAssertEqual(sent[0].1, sent[1].1)
            XCTAssertEqual(sent[1].0.questionnaire_key, "first")
            XCTAssertEqual(sent[1].0.answers, ["a": 3])
        } else {
            try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "1. Second question" } }
            XCTAssertEqual(try host.field("0–3").text, "")
            try await host.paste("1", into: host.field("0–3"))
            try await host.activate("Save")
            try await host.waitFor { host.presentedController == nil }
            XCTAssertEqual(sent.count, 1)
            XCTAssertEqual(sent[0].0.questionnaire_key, "second")
            XCTAssertEqual(sent[0].0.answers, ["b": 1])
        }
    }

    /// TWIN: web TakeAssessmentDialog.test.tsx "where a warning shows" / Android TrackParityFollowupTest.
    func testWarningShowsRightAfterItsQuestion() async throws {
        OfflineState.shared.markOnline()
        CreateSubmitStore.shared.clearAll()
        let def = try JSONDecoder().decode(QuestionnaireDefOut.self, from: Data(#"{"key":"fixture","name":"Fixture","short_name":"Fixture","category":"general","description":"Fixture","instructions":"Enter a count","disclaimer":"Fixture","citation":"Fixture","max_score":10,"questions":[{"id":"a","text":"First question","input":"count","count_min":0,"count_max":3,"options":[]},{"id":"b","text":"Second question","input":"count","count_min":0,"count_max":7,"options":[]}],"item_flags":[{"question_id":"a","min_value":2,"severity":"severe","label":"Fixture warning","advice":"Fixture advice","crisis":true}],"bands":[]}"#.utf8))
        let host = DecimalFormHost(TakeAssessmentDialog(memberId: "m", isPresented: .constant(true), catalog: [def],
            defaultKey: "fixture", onDismiss: {}, onSave: { _, _ in }, onSaved: { _ in }), inScene: true)
        defer { host.close(); CreateSubmitStore.shared.clearAll() }
        func top(_ label: String) -> CGFloat? {
            host.accessibleObjects.first { $0.accessibilityLabel == label }?.accessibilityFrame.minY
        }
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "0–3" || $0.placeholder == "0–3" } }
        XCTAssertNil(top("Fixture warning"))
        try await host.paste("2", into: host.field("0–3"))
        try await host.waitFor { top("Fixture warning") != nil }
        let warning = try XCTUnwrap(top("Fixture warning"))
        XCTAssertLessThan(try XCTUnwrap(top("1. First question")), warning)
        XCTAssertLessThan(warning, try XCTUnwrap(top("2. Second question")))
    }

    func testRiskAnnouncementSpeaksTheWarningOrWhereToGetHelp() {
        let flag = QuestionnaireItemFlagOut(question_id: "a", min_value: 1, severity: "severe", label: "Fixture warning", advice: "Fixture advice.", crisis: true)
        XCTAssertEqual(riskAnnouncement(fired: [flag], bandSeverity: "severe", category: "mental_health", advice: nil), "Fixture warning. Fixture advice.")
        XCTAssertEqual(riskAnnouncement(fired: [flag], bandSeverity: "severe", category: "mental_health", advice: "Band advice."), "Fixture warning. Fixture advice. Band advice.")
        XCTAssertEqual(riskAnnouncement(fired: [], bandSeverity: "severe", category: "mental_health", advice: nil), "Where to get help.")
        XCTAssertEqual(riskAnnouncement(fired: [], bandSeverity: "severe", category: "respiratory", advice: "See your doctor."), "See your doctor.")
        XCTAssertEqual(riskAnnouncement(fired: [], bandSeverity: "mild", category: "mental_health", advice: nil), "")
        XCTAssertEqual(riskAnnouncement(fired: [], bandSeverity: nil, category: "mental_health", advice: nil), "")
    }
}
