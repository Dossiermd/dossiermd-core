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
        XCTAssertTrue(edit.contains("valid: !name.isEmpty && datesProblem == nil && !offline.offline"))
        XCTAssertTrue(edit.contains("Connect to update this person. Your draft is kept."))
        XCTAssertTrue(edit.contains(".disabled(offline.offline || submit.saving)"))
    }

    func testRelationshipFieldsRemainMountedAndOnlySubmitIsBlocked() throws {
        let source = try screen("WriteDialogs.swift")
        let relationship = source.components(separatedBy: "struct AddRelationshipDialog: View {")[1]
        XCTAssertTrue(relationship.contains("@State private var choice"))
        XCTAssertTrue(relationship.contains("guard !offline.offline, valid, !submit.editsLocked else { return }"))
        XCTAssertTrue(relationship.contains("valid: valid && !offline.offline"))
        XCTAssertTrue(relationship.contains("Connect to save this relationship. Your draft is kept."))
    }

    func testTreeRetryKeepsSavedPersonAndNeedsConnection() throws {
        let tree = try screen("TreeScreen.swift")
        // The relationship rides in the person's own create, so no second write can be left undone.
        XCTAssertFalse(tree.contains("createRelationship("))
        let create = try XCTUnwrap(tree.range(of: "try await repo.api.createMember(fid, idempotencyKey: memberKey, bodyJson: try formWriteBody(member))"))
        let form = String(tree[create.upperBound...])
        XCTAssertFalse(form.contains("repo.api.createMember("), "One keyed create, so a retry replays the same person")
        XCTAssertTrue(form.contains("addFinished = true\n                    addOpen = false"), "The form closes only once the person is saved")
        let add = try screen("PeopleDialogs.swift").components(separatedBy: "struct AddMemberDialog: View {")[1]
            .components(separatedBy: "struct EditMemberDialog: View {")[0]
        XCTAssertTrue(add.contains("valid: valid && !offline.offline"))
        XCTAssertTrue(add.contains("Connect to add this person. Your draft is kept."))
    }
}
