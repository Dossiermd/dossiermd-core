import XCTest
@testable import DossierMD

/// Source tripwires for extracted SwiftUI branches, like WriteSiteOutcomeTests. They
/// keep failure and offline gates in their callers.
final class HubPanelReadStateTests: XCTestCase {
    private func source(_ relative: String) throws -> String {
        let ios = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        return try String(contentsOf: ios.appendingPathComponent("DossierMD/" + relative), encoding: .utf8)
    }

    func testExtractedPanelsDistinguishFailureFromEmptyAndRenderOneCarbDay() throws {
        let panels = try source("UI/HubPanels.swift")
        for branch in ["entries.error != nil", "summaryState.error != nil", "analysis.error != nil"] {
            XCTAssertTrue(panels.contains(branch), branch)
        }
        XCTAssertTrue(panels.contains("else if points.isEmpty"))
        XCTAssertFalse(panels.contains("if points.count >= 2"))
        XCTAssertTrue(panels.contains(".rounded(.toNearestOrEven)"), "Kotlin round uses ties to even for carbohydrate totals")
        XCTAssertGreaterThanOrEqual(panels.components(separatedBy: "tileStatusMessage(\"unavailable\", nil, nil)").count - 1, 3)
    }

    func testGoingOfflineDisablesDraftGridAndAlreadyOpenEditorSheets() throws {
        let screen = try source("Screens/HubScreen.swift")
        let editor = try source("UI/HubEditor.swift")
        XCTAssertTrue(screen.contains("draft: !canCustomize || saving || offline ? nil : draft"))
        XCTAssertTrue(screen.contains("guard canCustomize, !saving, !connection.offline else { return }"))
        XCTAssertTrue(editor.contains(".disabled(connection.offline)"))
        XCTAssertTrue(editor.contains("guard !connection.offline else { return }"))
    }
}
