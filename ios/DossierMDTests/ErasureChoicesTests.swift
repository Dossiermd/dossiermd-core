import XCTest
@testable import DossierMD

// TWIN: Android ui/ErasureChoicesTest.kt (state/payload assertions without a UI-test harness).
final class ErasureChoicesTests: XCTestCase {
    func testReauth400KeepsLeaveAndCloseAsEditableRefusals() {
        for (detail, message) in [
            ("current password is incorrect", "That password didn't match."),
            ("two-factor code is required", "Enter the 6-digit code from your app or a recovery code."),
            ("invalid two-factor code", "Invalid code. Try again."),
        ] {
            let failure = ApiError.http(status: 400, body: "{\"detail\":\"\(detail)\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
            XCTAssertFalse(OfflinePolicy.isSessionRejected(failure))
            XCTAssertFalse(outcomeUnknown(failure))
            XCTAssertEqual(leaveFamilyFailureMessage(failure), message)
            var state = CloseAccountChoices()
            state.selectMode("keep")
            _ = state.begin(preview(lastOwner: false, sole: true), mode: "keep", password: "secret", totpCode: "123456")
            XCTAssertFalse(state.failed(failure))
            XCTAssertEqual(state.error, message)
            XCTAssertEqual(state.selectedMode, "keep")
            XCTAssertNil(state.submitted)
            XCTAssertEqual(state.begin(preview(lastOwner: false, sole: true), mode: "keep", password: "corrected", totpCode: "654321")?.password, "corrected")
        }
    }

    func testCredential400KeepsLeaveAndClosureRetryable() {
        for (detail, copy) in [("current password is incorrect", "That password didn't match."),
                               ("invalid two-factor code", "Invalid code. Try again.")] {
            let error = ApiError.http(status: 400, body: "{\"detail\":\"\(detail)\"}", contentType: "application/json")
            XCTAssertEqual(leaveFamilyFailureMessage(error), copy)
            var state = CloseAccountChoices()
            XCTAssertFalse(state.failed(error))
            XCTAssertEqual(state.error, copy)
            XCTAssertNil(state.submitted)
        }
    }

    func testLateClosureCannotEndAReplacementSession() throws {
        let path = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("DossierMD/Screens/AccountDialogs.swift")
        let source = try String(contentsOf: path, encoding: .utf8)
        XCTAssertTrue(source.contains("guard active else { return }"))
        XCTAssertTrue(source.contains(#".onDisappear { ownerCode.clear(); active = false; password = ""; totpCode = ""; state = CloseAccountChoices() }"#))
    }

    func testExactPasswordRequiredRevealsClosurePassword() {
        var state = CloseAccountChoices()
        let error = ApiError.http(status: 400, body: #"{"detail":"password_required"}"#, contentType: "application/json")
        XCTAssertTrue(closeAccountNeedsPassword(error))
        XCTAssertFalse(state.failed(error))
        XCTAssertTrue(state.serverNeedsPassword)
    }

    func testMoveOutShowsStructuredDepartureMessage() {
        let message = "This person has their own login. They can leave this family from Settings → Families and choose what stays."
        let error = ApiError.http(status: 409, body: #"{"detail":{"code":"person_has_login","message":"This person has their own login. They can leave this family from Settings → Families and choose what stays."}}"#, contentType: "application/json")
        XCTAssertEqual(moveOutFailureMessage(error), message)
        XCTAssertEqual(moveOutFailureMessage(ApiError.http(status: 409, body: #"{"detail":"Try again."}"#)), "Try again.")
    }

    func testUnverifiedSuccessorRefusalShowsTheServerDetail() {
        let detail = "That person needs to verify their email address before they can become an owner."
        let failure = ApiError.http(status: 422, body: #"{"detail":"That person needs to verify their email address before they can become an owner."}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        var state = CloseAccountChoices()
        XCTAssertTrue(state.failed(failure))
        XCTAssertEqual(state.error, detail)
        XCTAssertEqual(leaveFamilyFailureMessage(failure), detail)
    }
    func testPendingSuccessorsAreDisclosed() throws {
        for (role, label) in [("owner", "Owner"), ("admin", "Admin")] {
            XCTAssertEqual(newOwnerLabel("Successor", role), "Successor (invited as \(label), not confirmed yet)")
        }
        for role: String? in [nil, "member", "viewer"] { XCTAssertEqual(newOwnerLabel("Successor", role), "Successor") }
        let decoder = JSONDecoder()
        let old = Data(#"{"user_id":"user","display_name":"Successor"}"#.utf8)
        XCTAssertNil(try decoder.decode(OwnerCandidate.self, from: old).pending_role)
        let new = Data(#"{"user_id":"user","display_name":"Successor","pending_role":"owner"}"#.utf8)
        XCTAssertEqual(try decoder.decode(OwnerCandidate.self, from: new).pending_role, "owner")
    }

    private func preview(lastOwner: Bool = true, candidate: String = "user-2", sole: Bool = false) -> ClosePreviewOut {
        ClosePreviewOut(
            erase: sole ? [ClosePreviewFamily(family_id: "sole", name: "Personal", members: 1, records: 2, documents: 3)] : [],
            shared: [ClosePreviewShared(family_id: "shared", name: "Family", is_last_owner: lastOwner,
                                       candidates: [OwnerCandidate(user_id: candidate, display_name: "Successor")])]
        )
    }

    func testRemovingSharedDataSendsChoiceOwnerAndCredentials() {
        var state = CloseAccountChoices()
        state.choices["shared"] = SharedFamilyChoice(family_id: "shared", stays: "nothing", new_owner_user_id: "user-2")
        let request = state.begin(preview(), mode: "revoke", password: "secret", totpCode: " 123456 ")
        XCTAssertEqual(request?.shared_families, [state.choices["shared"]!])
        XCTAssertEqual(request?.password, "secret")
        XCTAssertEqual(request?.totp_code, "123456")
        XCTAssertEqual(request?.shared_data, "revoke")
    }

    func testOnlyLoginRequiresPasswordAndFlatCountsAreDisplayed() {
        var state = CloseAccountChoices()
        XCTAssertTrue(state.needsPassword(preview(lastOwner: false, sole: true)))
        XCTAssertEqual(closePreviewCounts(preview(sole: true).erase[0]), "1 person · 2 records · 3 documents")
        XCTAssertNil(state.begin(nil, mode: "keep", password: "", totpCode: ""), "a failed preview cannot submit")
    }

    func testKeepingEverythingStillRequiresPasswordAndIgnoresUnneededSuccessor() {
        var state = CloseAccountChoices()
        XCTAssertNil(state.begin(preview(lastOwner: false), mode: "keep", password: "", totpCode: ""))
        state.choices["shared"] = SharedFamilyChoice(family_id: "shared", stays: "everything", new_owner_user_id: "user-2")
        let request = state.begin(preview(lastOwner: false), mode: "keep", password: "secret", totpCode: "123456")
        XCTAssertTrue(state.needsPassword(preview(lastOwner: false)))
        XCTAssertEqual(request?.password, "secret")
        XCTAssertEqual(request?.totp_code, "123456")
        XCTAssertNil(request?.shared_families?.first?.new_owner_user_id)
    }

    func testUnknownOutcomeRetriesTheExactPayload() throws {
        var state = CloseAccountChoices()
        state.choices["shared"] = SharedFamilyChoice(family_id: "shared", stays: "nothing", new_owner_user_id: "user-2")
        let first = try XCTUnwrap(state.begin(preview(), mode: "revoke", password: "secret", totpCode: "123456"))
        XCTAssertFalse(state.failed(URLError(.timedOut)))
        XCTAssertNotNil(state.submitted, "credentials and choices remain locked for an unknown result")
        state.choices.removeAll()
        let retry = state.begin(preview(), mode: "keep", password: "changed", totpCode: "654321")
        XCTAssertEqual(retry, first, "retry must not rebuild from preview or editor fields")
    }

    func testMembershipChangedAndOwnerRequiredReopenEditableChoices() {
        for (status, code) in [(409, "membership_changed"), (422, "new_owner_required")] {
            var state = CloseAccountChoices()
            _ = state.begin(preview(lastOwner: false), mode: "keep", password: "secret", totpCode: "")
            state.selectedMode = "keep"
            XCTAssertTrue(state.failed(ApiError.http(status: status, body: "{\"detail\":\"\(code)\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)))
            XCTAssertNil(state.submitted)
            XCTAssertNil(state.selectedMode)
            XCTAssertTrue(state.missingOwner(preview()), "updated last-owner preview enables successor selection")
            state.choices["shared"] = SharedFamilyChoice(family_id: "shared", stays: "everything", new_owner_user_id: "user-2")
            XCTAssertFalse(state.missingOwner(preview()))
        }
    }

    func testChangedMembershipRequiresNewConfirmationButNamesAndCountsDoNot() {
        var state = CloseAccountChoices()
        _ = state.begin(preview(lastOwner: false), mode: "keep", password: "secret", totpCode: "")
        _ = state.failed(URLError(.notConnectedToInternet))
        var renamed = preview(lastOwner: false)
        renamed.shared[0].name = "Renamed"
        state.receivePreview(renamed)
        XCTAssertNotNil(state.submitted)
        state.receivePreview(preview(lastOwner: false, candidate: "new-user"))
        XCTAssertNil(state.submitted)
        XCTAssertNil(state.selectedMode)
        XCTAssertEqual(state.error, "Your family memberships changed. Review the updated choices and confirm again.")
    }

    func testPreviewReceivedDuringSubmissionIsRecheckedWhenTheOutcomeIsUnknown() {
        var state = CloseAccountChoices()
        _ = state.begin(preview(lastOwner: false), mode: "keep", password: "secret", totpCode: "")
        let changed = preview(lastOwner: true, candidate: "new-user")
        state.receivePreview(changed)
        XCTAssertNotNil(state.submitted, "the in-flight payload must remain intact")
        _ = state.failed(URLError(.timedOut))
        state.receivePreview(changed)
        XCTAssertNil(state.submitted)
        XCTAssertNil(state.selectedMode)
        XCTAssertTrue(state.missingOwner(changed))
    }

    func testUnclaimedLoginCanLeaveWithoutACopyAndGetsActionableCopyRefusal() {
        let family = preview(lastOwner: false).shared[0]
        XCTAssertTrue(leaveFamilyConfirmEnabled(family: family, newOwner: nil, password: "secret", totpEnabled: false, totpCode: "", busy: false))
        XCTAssertEqual(leaveFamilyFailureMessage(ApiError.http(status: 422, body: #"{"detail":"nothing_to_copy"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)),
                       "You don't have a person record in this family to copy. Turn off the copy option to leave.")
        XCTAssertFalse(leaveFamilyConfirmEnabled(family: preview().shared[0], newOwner: nil, password: "secret", totpEnabled: false, totpCode: "", busy: false))
    }
}

/// XCTest has no SwiftUI interaction harness here. These checks pin entry/presentation/a11y
/// wiring; the state, transport and recovery tests above exercise the behavior they invoke.
final class ErasureChoiceWiringTests: XCTestCase {
    private func source(_ path: String) throws -> String {
        let ios = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        return try String(contentsOf: ios.appendingPathComponent("DossierMD/\(path)"), encoding: .utf8)
    }

    // TWIN: Android PersonShellParityTest delete refusals; SwiftUI has no interaction harness here.
    func testDeleteLoginRefusalShowsDepartureGuidanceWithoutConnections() throws {
        let body = #"{"detail":{"code":"person_has_login","message":"This person has their own login. They can leave this family from Settings → Families and choose what stays."}}"#
        let message = try XCTUnwrap(serverDetail(body))
        XCTAssertEqual(message, "This person has their own login. They can leave this family from Settings → Families and choose what stays.")
        XCTAssertFalse(message.hasPrefix("This person is shared from a connected account."))
        let person = try source("Screens/PersonScreen.swift")
        // The delete dialog hands the 409's departure guidance to the screen's delete alert.
        XCTAssertTrue(person.contains("onDeparture(personDepartureMessage(api.body) ?? \"Couldn't remove this person.\")"))
        XCTAssertTrue(person.contains("onDeparture: { message in editMemberOpen = false; deleteError = message }"))
        XCTAssertTrue(person.contains("if deleteError?.hasPrefix(\"This person is shared from a connected account.\") == true {\n                Button(\"Connections\")"))
        XCTAssertTrue(person.contains("Text(deleteError ?? \"\")"))
    }

    func testDeleteLinkedPersonConflictStillOffersConnections() throws {
        let body = #"{"detail":"This person is shared from a connected account. To remove them, unlink the accounts on the Connections page."}"#
        let message = try XCTUnwrap(serverDetail(body))
        XCTAssertEqual(message, "This person is shared from a connected account. To remove them, unlink the accounts on the Connections page.")
        XCTAssertTrue(message.hasPrefix("This person is shared from a connected account."))
        let person = try source("Screens/PersonScreen.swift")
        XCTAssertTrue(person.contains("if deleteError?.hasPrefix(\"This person is shared from a connected account.\") == true {\n                Button(\"Connections\") {\n                    deleteError = nil\n                    onOpenConnections()"))
        XCTAssertTrue(person.contains("Button(\"OK\", role: .cancel) {}"))
    }

    func testLeaveHostLivesAboveFamilyRoutesAndEntryPointsHaveNoWriteGate() throws {
        XCTAssertTrue(try source("App/AppRoot.swift").contains(".overlay { LeaveFamilyResultHost(vm: vm) }"))
        XCTAssertTrue(try source("Screens/SettingsScreen.swift").contains("FamiliesCard(vm: vm, onOpenData: { vm.settingsDraftGuard.requestLeave(onOpenData) })"))
        let person = try source("Screens/PersonScreen.swift")
        // Leave is offered on the person who IS this login.
        XCTAssertTrue(person.contains("if m?.user_id == session.me.id {"))
        XCTAssertTrue(person.contains("onLeft: onBack"))
        let leave = try source("Screens/LeaveFamilyDialog.swift")
        XCTAssertTrue(leave.contains("copyShareText(phrase, sensitive: true)"))
        XCTAssertFalse(leave.contains("UIPasteboard"))
        XCTAssertTrue(leave.contains("if !presented, !vm.locked, case .LoggedIn = vm.auth {"))
        XCTAssertTrue(leave.contains("if vm.canPresentAcceptedLeave, let accepted = vm.acceptedLeave"))
        XCTAssertTrue(try source("App/MainViewModel.swift").contains("return accepted.userId == session.me.id"))
        XCTAssertFalse(leave.contains("canEdit("))
        XCTAssertFalse(leave.contains("wipeOfflineVault("))
        XCTAssertTrue(leave.contains("ErasureStatusCard(requestId:"))
        XCTAssertTrue(leave.contains(".interactiveDismissDisabled(accepted.result.recovery_code != nil)"))
        XCTAssertTrue(leave.contains("vm.dismissAcceptedLeave()"))
        XCTAssertFalse(leave.contains(".disabled(vm.leaveSessionRefreshing)"))
        XCTAssertTrue(leave.contains("Your data is being deleted according to your choice."))
        XCTAssertTrue(leave.contains("Your data has been deleted according to your choice."))
    }

    func testChooserVoiceOverAndMoveOutUseCanonicalRowsAndValues() throws {
        let chooser = try source("UI/StaysChooser.swift")
        XCTAssertTrue(chooser.contains(".accessibilityLabel(label)"))
        XCTAssertTrue(chooser.contains(".accessibilityAddTraits(selected ? .isSelected : [])"))
        let move = try source("Screens/MoveOutDialog.swift")
        XCTAssertTrue(move.contains("RETENTION_OPTIONS.map"))
        XCTAssertTrue(move.contains("retention: stays"))
        XCTAssertTrue(move.contains("vm.acceptLeave(AcceptedLeave("), "the phrase is shown by the root sheet, not the form")
        XCTAssertTrue(move.contains("Their journal always moves with them and stays private to them"))
    }

    func testRecoveryFencesPublicationAfterReadsAndNeverPostsLeave() throws {
        let vm = try source("App/MainViewModel.swift")
        let start = try XCTUnwrap(vm.range(of: "    func refreshAfterLeave()"))
        let end = try XCTUnwrap(vm.range(of: "    private func clearLeaveRecovery()", range: start.upperBound..<vm.endIndex))
        let recovery = String(vm[start.lowerBound..<end.lowerBound])
        XCTAssertFalse(recovery.contains(".leaveFamily("))
        XCTAssertFalse(recovery.contains("wipeOfflineVault("))
        XCTAssertTrue(recovery.contains("readRecoverySession(callDeadline: self.deadlines.leaveRead, current: current, preferredFamilyId: preferredFamilyId)"))
        XCTAssertTrue(recovery.contains("try Task.checkCancellation()\n                    guard current()"))
        XCTAssertTrue(recovery.contains("try Task.checkCancellation()\n                        guard current()"))
        XCTAssertTrue(recovery.contains("for attempt in 0..<3"))
        XCTAssertTrue(recovery.contains("OfflinePolicy.recoveryRetryMax"))
    }

    func testPreviewArrivingDuringTheCloseWriteIsReviewedOnAnUnknownOutcome() throws {
        let close = try source("Screens/AccountDialogs.swift")
        XCTAssertTrue(close.contains(".onChange(of: ambiguous)"))
        XCTAssertTrue(close.contains("if ambiguous, let value = preview.value { state.receivePreview(value) }"))
    }
}
