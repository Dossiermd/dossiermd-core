import XCTest
@testable import DossierMD

/// Source-only twin of ExerciseGoalRetryTest's already-open connectivity transition.
/// SwiftUI observes the live OfflineState; execution/VoiceOver checks require Xcode.
final class ExerciseGoalRetryTests: XCTestCase {
    func testOpenGoalEditorPreservesFieldsAndGatesActualSaveWithAnnouncedReason() throws {
        let path = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/ExerciseScreen.swift")
        let source = try String(contentsOf: path, encoding: .utf8)
        let editor = String(source.components(separatedBy: "private struct ExerciseGoalDialog: View {")[1])
        XCTAssertTrue(editor.contains("@ObservedObject private var offline = OfflineState.shared"))
        for field in ["sessions", "minutes", "maxHr", "restingHr"] {
            XCTAssertTrue(editor.contains("@State private var \(field): String"))
        }
        XCTAssertTrue(editor.contains("guard !offline.offline, !saving else { return }"))
        XCTAssertTrue(editor.contains(".disabled(saving || offline.offline)"))
        XCTAssertTrue(editor.contains("FormActionMessage(error: offline.offline ? nil : error, blockedReason: networkFormBlockReason(offline: offline.offline))"))
        let caller = String(source.components(separatedBy: ".sheet(isPresented: $goalsOpen, onDismiss:")[1]
            .components(separatedBy: "// The logger is a FULL-SCREEN")[0])
        XCTAssertTrue(caller.contains("guard !offlineState.offline, !goalSaving else { return }"))
        XCTAssertFalse(caller.contains("try?"))
        XCTAssertTrue(caller.contains("if failure == nil { goalsOpen = false; refresh += 1 }"))
        XCTAssertTrue(caller.contains("goalError = failure"))
    }
}
