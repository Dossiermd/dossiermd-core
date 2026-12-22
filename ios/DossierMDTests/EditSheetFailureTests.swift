import SwiftUI
import XCTest
@testable import DossierMD

/// A refused edit keeps its sheet open with the fields and the reason; Save sends it again.
@MainActor final class EditSheetFailureTests: XCTestCase {
    /// An answer with no sentence of its own, so each form says its own line.
    private let refused = ApiError.http(status: 400, body: "", contentType: "text/html", requestId: nil, retryAfterSeconds: nil)

    private func has<V: View>(_ host: DecimalFormHost<V>, _ label: String) -> Bool {
        host.accessibleObjects.contains { $0.accessibilityLabel?.contains(label) == true }
    }

    /// Types over the field without the pasteboard, which a CI simulator can hold behind a permission prompt.
    private func retype<V: View>(_ text: String, in field: UITextField, _ host: DecimalFormHost<V>) async throws {
        XCTAssertTrue(field.becomeFirstResponder())
        field.selectedTextRange = field.textRange(from: field.beginningOfDocument, to: field.endOfDocument)
        field.insertText(text)
        try await host.waitFor { field.text == text }
        field.resignFirstResponder()
    }

    override func setUp() async throws { OfflineState.shared.markOnline() }

    func testARefusedPersonEditKeepsTheTypedName() async throws {
        let member = try JSONDecoder().decode(MemberDto.self, from: Data(#"{"id":"m1","display_name":"Robert","journal_visibility":"private"}"#.utf8))
        var names: [String] = []
        var saved = 0
        let host = DecimalFormHost(EditMemberDialog(member: member, onDismiss: {}, onSave: { update in
            names.append(update.display_name)
            if names.count == 1 { throw self.refused }
        }, onSaved: { saved += 1 }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Name" || $0.accessibilityLabel == "Name" } }
        try await retype("Robert Ellison", in: host.field("Name"), host)
        try await host.activate("Save")
        try await host.waitFor { self.has(host, "Couldn't save this person.") }
        XCTAssertEqual(0, saved)
        XCTAssertEqual("Robert Ellison", try host.field("Name").text)
        try await host.activate("Save")
        try await host.waitFor { saved == 1 }
        XCTAssertEqual(["Robert Ellison", "Robert Ellison"], names)
        XCTAssertFalse(has(host, "Couldn't save this person."))
    }

    func testRefusedNutritionTargetsAndMealsStayOpen() async throws {
        var saved = 0
        let targets = DecimalFormHost(NutritionTargetsDialog(goal: nil, country: "GB", onDismiss: {},
            onSave: { _ in throw self.refused }, onSaved: { saved += 1 }))
        defer { targets.close() }
        try await targets.activate("Save targets")
        try await targets.waitFor { self.has(targets, "Couldn't save nutrition targets.") }
        targets.close()

        let meals = DecimalFormHost(MealsEditorDialog(goal: nil, onDismiss: {},
            onSave: { _ in throw self.refused }, onSaved: { saved += 1 }))
        defer { meals.close() }
        try await meals.activate("Save")
        try await meals.waitFor { self.has(meals, "Couldn't save meal slots.") }
        XCTAssertEqual(0, saved)
    }

    /// No answer: the save may be stored, so the typed fields hold, Save repeats the same edit and
    /// leaving reads the page again.
    func testAnUnansweredEditKeepsItsFieldsAsSentAndReadsAgainOnLeaving() async throws {
        let member = try JSONDecoder().decode(MemberDto.self, from: Data(#"{"id":"m1","display_name":"Robert","journal_visibility":"private"}"#.utf8))
        var names: [String] = []
        var dismissed = 0, readAgain = 0
        let host = DecimalFormHost(EditMemberDialog(member: member, onDismiss: { dismissed += 1 }, onSave: { update in
            names.append(update.display_name)
            throw URLError(.timedOut)
        }, onSaved: { readAgain += 1 }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Name" || $0.accessibilityLabel == "Name" } }
        try await retype("Robert Ellison", in: host.field("Name"), host)
        try await host.activate("Save")
        try await host.waitFor { names.count == 1 && host.accessibleObjects.contains { $0.accessibilityLabel == "Save" } }
        XCTAssertFalse(try host.field("Name").isEnabled)
        try await host.activate("Save")
        try await host.waitFor { names.count == 2 && host.accessibleObjects.contains { $0.accessibilityLabel == "Save" } }
        XCTAssertEqual(["Robert Ellison", "Robert Ellison"], names)
        try await host.activate("Cancel")
        try await host.waitFor { AlertActions.presentedAlert() != nil }
        XCTAssertTrue(AlertActions.choose("Leave form"))
        try await host.waitFor { readAgain == 1 }
        XCTAssertEqual(0, dismissed)
    }

    func testOnlyALandedSaveSettlesAnUnansweredEdit() {
        var submit = CreateSubmit()
        _ = submit.begin()
        XCTAssertTrue(submit.settle(attempt: submit.attempt, error: "No answer", maybeStored: true))
        XCTAssertTrue(submit.maybeStored)
        _ = submit.begin()
        XCTAssertTrue(submit.settle(attempt: submit.attempt, error: "You're offline"))
        XCTAssertTrue(submit.maybeStored)
        _ = submit.begin()
        XCTAssertTrue(submit.settle(attempt: submit.attempt, error: nil))
        XCTAssertFalse(submit.maybeStored)
        _ = submit.begin()
        XCTAssertTrue(submit.settle(attempt: submit.attempt, error: "Refused"))
        XCTAssertFalse(submit.maybeStored)
    }
}
