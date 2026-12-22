import XCTest
@testable import DossierMD

/// Twins of the Android editor/Tree interaction tests. SwiftUI interaction verification needs Xcode.
final class PeopleOfflineActionGateTests: XCTestCase {
    private func screen(_ name: String) throws -> String {
        let screens = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("DossierMD/Screens")
        return try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
    }

    func testEditPersonKeepsStateAndGatesSaveAndDelete() throws {
        let source = try screen("PeopleDialogs.swift")
        let edit = source.components(separatedBy: "struct EditMemberDialog: View {")[1]
        XCTAssertTrue(edit.contains("@State private var name"))
        XCTAssertTrue(edit.contains("@ObservedObject private var offline = OfflineState.shared"))
        XCTAssertTrue(edit.contains("guard !offline.offline else { return }"))
        XCTAssertTrue(edit.contains("valid: !name.isEmpty && !offline.offline"))
        XCTAssertTrue(edit.contains("Connect to update this person. Your draft is kept."))
        XCTAssertTrue(edit.contains(".disabled(offline.offline || submit.saving)"))
    }

    func testRelationshipFieldsRemainMountedAndOnlySubmitIsBlocked() throws {
        let source = try screen("WriteDialogs.swift")
        let relationship = source.components(separatedBy: "struct AddRelationshipDialog: View {")[1]
        XCTAssertTrue(relationship.contains("@State private var choice"))
        XCTAssertTrue(relationship.contains("guard !offline.offline, valid, let key"))
        XCTAssertTrue(relationship.contains("valid: valid && !offline.offline"))
        XCTAssertTrue(relationship.contains("Connect to save this relationship. Your draft is kept."))
    }

    func testTreeRetryKeepsSavedPersonAndNeedsConnection() throws {
        let tree = try screen("TreeScreen.swift")
        XCTAssertTrue(tree.contains(".disabled(linking || offline.offline)"))
        XCTAssertTrue(tree.contains("Connect to save this relationship. The person is already saved."))
    }
}
