import XCTest
@testable import DossierMD

// TWIN: Android LeaveFamilyHostTest / MainViewModelOfflineUnlockTest / PendingLeaveCancellationTest.
// Real repository, HTTP boundary and encrypted vault; authored here, requires macOS to execute.
final class PendingLeaveRecoveryTests: XCTestCase {
    private var fixture: VMFixture!
    private var vm: MainViewModel!
    private let receipt = LeaveFamilyOut(request_id: "request-1", copy_family_id: "family-2", recovery_code: "SYNTHETIC TEST PHRASE")
    private let movedMe = #"{"id":"user-1","email":"test@example.com","display_name":"Live account","units":[{"id":"family-2","name":"Personal","is_personal":true,"role":"owner"}]}"#

    override func setUp() async throws {
        executionTimeAllowance = 600 // several waits of up to `pinWait`
        await MainActor.run {
            RecoveryURLProtocol.reset()
            RecoveryURLProtocol.configure(status: 503)
            OfflineState.shared.markOnline()
            fixture = VMFixture.make()
            fixture.seedVault()
            try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
            vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        }
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
        await MainActor.run {
            RecoveryURLProtocol.configure(status: 200)
            OfflineState.shared.markOnline()
        }
    }

    override func tearDown() async throws {
        await MainActor.run { vm?.signInWithPassword() }
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true }; return false }
        await MainActor.run {
            vm = nil
            fixture.tearDown()
            RecoveryURLProtocol.reset()
            OfflineState.shared.now = { Date() }
            OfflineState.shared.markOnline()
        }
    }

    @MainActor private func accept(familyId: String = "family-1") async throws {
        RecoveryURLProtocol.route("/leave", .init(status: 202, body: #"{"request_id":"request-1","copy_family_id":"family-2","recovery_code":"SYNTHETIC TEST PHRASE"}"#))
        let result = try await fixture.repository.api.provingPasswords().leaveFamily(familyId, LeaveFamilyRequest(
            stays: "nothing", take_copy: true, new_owner_user_id: "user-2", password: "secret", totp_code: nil
        ))
        vm.acceptedLeave = AcceptedLeave(userId: "user-1", familyId: familyId, familyName: "Family", result: result, onDismiss: {})
        vm.refreshAfterLeave()
    }

    @MainActor func testALostAnswerIsHeldAndTheAccountIsReadOnDismissal() async throws {
        RecoveryURLProtocol.route("/me", .init(body: movedMe))
        vm.leavingFamily = LeaveFamilyDraft(familyId: "family-1", familyName: "Family", family: nil)
        do {
            try await vm.sendDeparture(userId: "user-1", familyId: "family-1", familyName: "Family") { throw URLError(.timedOut) }
            XCTFail("the failure reaches the form too")
        } catch {}
        XCTAssertEqual(vm.acceptedLeave?.unconfirmed, true)
        XCTAssertNil(vm.leavingFamily, "the form does not come back after the notice")
        XCTAssertFalse(vm.leaveSessionRefreshing)
        vm.dismissAcceptedLeave()
        XCTAssertNil(vm.acceptedLeave)
        try await waitUntil { !self.vm.leaveSessionRefreshing }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.activeFamilyId, "family-2")
    }

    @MainActor func testAcceptedReceiptAndPhraseSurviveFamilyAdoption() async throws {
        RecoveryURLProtocol.route("/me", .init(body: movedMe))
        try await accept()
        try await waitUntil { !self.vm.leaveSessionRefreshing }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.activeFamilyId, "family-2")
        XCTAssertEqual(vm.acceptedLeave?.result, receipt)
        XCTAssertFalse(vm.leaveSessionRefreshFailed)
        XCTAssertEqual(RecoveryURLProtocol.count("/leave"), 1)
        vm.dismissAcceptedLeave()
        XCTAssertNil(vm.acceptedLeave, "acknowledgement clears the in-memory phrase")
    }

    @MainActor func testReprovisionedFamilyIsAdoptedThroughTheCopyReceiptPath() async throws {
        RecoveryURLProtocol.route("/me", .init(body: #"{"id":"user-1","email":"test@example.com","display_name":"Live account","units":[{"id":"old-personal","name":"Existing","is_personal":true,"role":"owner"},{"id":"family-2","name":"Fresh","is_personal":true,"role":"owner"}]}"#))
        let result = LeaveFamilyOut(new_family_id: "family-2", request_id: nil, copy_family_id: nil, recovery_code: nil)
        vm.acceptLeave(AcceptedLeave(userId: "user-1", familyId: "family-1", familyName: "Family", result: result, onDismiss: {}))
        try await waitUntil { !self.vm.leaveSessionRefreshing }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.activeFamilyId, "family-2")
    }

    /// The person page is gone by the time the move answers: the root sheet still shows the phrase.
    @MainActor func testAMovedOutPhraseSurvivesTheAdoptionOfTheNewFamily() async throws {
        RecoveryURLProtocol.route("/me", .init(body: movedMe))
        vm.movingOut = MoveOutDraft(familyId: "family-1", memberId: "member-1", memberName: "Test")
        vm.acceptLeave(AcceptedLeave(userId: "user-1", familyId: "family-1", familyName: "Family",
                                     result: LeaveFamilyOut(copy_family_id: "family-2", recovery_code: "SYNTHETIC TEST PHRASE"),
                                     onDismiss: {}, movedOut: MovedOut(requestSent: true)))
        vm.movingOut = nil
        try await waitUntil { !self.vm.leaveSessionRefreshing }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.activeFamilyId, "family-2")
        XCTAssertTrue(vm.canPresentAcceptedLeave)
        XCTAssertEqual(vm.acceptedLeave?.result.recovery_code, "SYNTHETIC TEST PHRASE")
    }

    @MainActor func testRetainedFamilyQueueSurvivesLeavingAnotherFamily() async throws {
        let queue = fixture.vault.queue("user-1")
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: "pending", kind: "measurement", familyId: "family-1",
                                                         pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1))
        try await accept(familyId: "shared-family")
        try await waitUntil { !self.vm.leaveSessionRefreshing }
        XCTAssertEqual(fixture.vault.activeScope()?.family, "family-1")
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        let pending = await queue.snapshot()
        XCTAssertEqual(pending.map(\.idempotencyKey), ["pending"])
        XCTAssertEqual(RecoveryURLProtocol.count("/leave"), 1)
    }

    @MainActor func testFailureRetriesWithoutRepostingAndDismissalKeepsRetryReachable() async throws {
        RecoveryURLProtocol.route("/me", .init(status: 503))
        try await accept()
        vm.dismissAcceptedLeave() // never traps the user while adoption is still running
        XCTAssertNil(vm.acceptedLeave)
        try await waitUntil(timeout: 30) { self.vm.leaveSessionRefreshFailed && !self.vm.leaveSessionRefreshing }
        RecoveryURLProtocol.route("/me", .init(body: movedMe))
        vm.retryOffline() // the same retry used by the banner, after the result was dismissed
        try await waitUntil { !self.vm.leaveSessionRefreshing && !self.vm.leaveSessionRefreshFailed }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.activeFamilyId, "family-2")
        XCTAssertEqual(RecoveryURLProtocol.count("/leave"), 1)
    }

    // TWIN: Android PendingLeaveCancellationTest.anotherSessionReadCannotEndThePendingLeaveRefresh.
    @MainActor func testAnotherSessionReadCannotEndTheRefresh() async throws {
        RecoveryURLProtocol.route("/me", .init(body: movedMe, delay: 0.5))
        let before = RecoveryURLProtocol.count("/me")
        try await accept()
        try await waitUntil { RecoveryURLProtocol.count("/me") > before }
        fixture.repository.invalidateFeatureFlags() // what a newer session read does first
        try await waitUntil { !self.vm.leaveSessionRefreshing }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.activeFamilyId, "family-2")
        XCTAssertFalse(vm.leaveSessionRefreshFailed)
        XCTAssertEqual(RecoveryURLProtocol.count("/leave"), 1)
    }

    // TWIN: Android PendingLeaveCancellationTest.thePendingLeaveRefreshCannotEndTheReadAfterAFamilyIsDeleted.
    @MainActor func testTheRefreshCannotEndTheReadAfterAFamilyIsDeleted() async throws {
        RecoveryURLProtocol.route("/me", .init(body: movedMe, delay: 0.5))
        let before = RecoveryURLProtocol.count("/me")
        try await accept()
        try await waitUntil { RecoveryURLProtocol.count("/me") > before }
        // Outlasts the refresh's 2 s retry delay, so a retry would land on this newer read.
        RecoveryURLProtocol.route("/me", .init(body: movedMe, delay: 5))
        try await vm.adoptErasedFamilySession()
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.activeFamilyId, "family-2")
        XCTAssertFalse(vm.leaveSessionRefreshing)
        XCTAssertFalse(vm.leaveSessionRefreshFailed)
        XCTAssertEqual(vm.acceptedLeave?.result, receipt, "the receipt keeps its phrase")
        XCTAssertEqual(RecoveryURLProtocol.count("/leave"), 1)
    }

    // TWIN: Android PendingLeaveCancellationTest.anotherSessionReadCannotEndTheReadAfterAFamilyIsDeleted.
    @MainActor func testAnotherSessionReadCannotEndTheReadAfterAFamilyIsDeleted() async throws {
        RecoveryURLProtocol.route("/me", .init(body: movedMe, delay: 0.5))
        let before = RecoveryURLProtocol.count("/me")
        let adoption = Task { try await self.vm.adoptErasedFamilySession() }
        try await waitUntil { RecoveryURLProtocol.count("/me") > before }
        fixture.repository.invalidateFeatureFlags() // what a newer session read does first
        try await adoption.value
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.activeFamilyId, "family-2")
    }

    // TWIN: Android PendingLeaveCancellationTest.aLeaveThatStartsDuringTheReadAfterAFamilyIsDeletedTakesOver.
    @MainActor func testALeaveThatStartsDuringTheReadAfterAFamilyIsDeletedTakesOver() async throws {
        RecoveryURLProtocol.route("/me", .init(body: movedMe, delay: 0.5))
        let before = RecoveryURLProtocol.count("/me")
        let adoption = Task { try await self.vm.adoptErasedFamilySession() }
        try await waitUntil { RecoveryURLProtocol.count("/me") > before }
        try await accept()
        try await adoption.value
        try await waitUntil { !self.vm.leaveSessionRefreshing }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.activeFamilyId, "family-2")
        XCTAssertFalse(vm.leaveSessionRefreshFailed)
    }

    @MainActor func testResponsiveSequentialReadsHaveSeparateDeadlines() async throws {
        vm.deadlines.leaveRead = 0.5
        RecoveryURLProtocol.route("/me", .init(body: movedMe, delay: 0.3))
        for suffix in ["/members", "/feature-flags", "/usage"] { RecoveryURLProtocol.route(suffix, .init(delay: 0.3)) }
        try await accept()
        try await waitUntil { !self.vm.leaveSessionRefreshing }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.activeFamilyId, "family-2", "total read time may exceed an individual deadline")
        XCTAssertFalse(vm.leaveSessionRefreshFailed)
        XCTAssertEqual(RecoveryURLProtocol.count("/leave"), 1)
    }

    @MainActor func testRefreshOnlyRecoveryMintsBeforeReadingSession() async throws {
        try NativeRefreshFixtures.armPinSession(fixture.tokens, pair: TokenPair(access_token: "access", refresh_token: "refresh"))
        try await NativeRefreshFixtures.unlockPinSession(fixture.tokens)
        RecoveryURLProtocol.route("/me", .init(body: movedMe))
        let before = RecoveryURLProtocol.requests().count
        vm.acceptedLeave = AcceptedLeave(userId: "user-1", familyId: "family-1", familyName: "Family", result: receipt, onDismiss: {})
        vm.refreshAfterLeave()
        try await waitUntil { !self.vm.leaveSessionRefreshing }
        let requests = Array(RecoveryURLProtocol.requests().dropFirst(before))
        XCTAssertTrue(requests.first?.url?.path.hasSuffix("/auth/refresh") == true)
        let me = try XCTUnwrap(requests.first { $0.url?.path.hasSuffix("/me") == true })
        XCTAssertEqual(me.value(forHTTPHeaderField: "Authorization"), "Bearer new-access")
        XCTAssertEqual(vm.acceptedLeave?.result.recovery_code, receipt.recovery_code)
    }

    @MainActor func testPendingLeaveAfterOfflinePinUnlockMintsBeforeAdoption() async throws {
        RecoveryURLProtocol.route("/me", .init(status: 503))
        try await accept()
        try await waitUntil(timeout: 30) { self.vm.leaveSessionRefreshFailed }
        fixture.tokens.setMemoryTokens("access", VMFixture.sealedRefresh)
        vm.enablePinLock(VMFixture.pin, nil)
        try await waitUntil(timeout: pinWait) { self.vm.pinLockEnabled }
        vm.setLockTimeout(0)
        vm.onAppBackgrounded()
        vm.onAppForegrounded()
        XCTAssertTrue(vm.locked)
        RecoveryURLProtocol.route("/auth/refresh", .init(status: 503))
        vm.unlockWithPin(VMFixture.pin)
        try await waitUntil(timeout: pinWait) { !self.vm.unlocking && !self.vm.locked }
        try await waitUntil(timeout: pinWait) { self.vm.leaveSessionRefreshFailed && !self.vm.leaveSessionRefreshing }
        XCTAssertNil(fixture.tokens.accessToken())
        XCTAssertNotNil(fixture.tokens.refreshToken())
        XCTAssertEqual(vm.acceptedLeave?.result, receipt)
        RecoveryURLProtocol.route("/auth/refresh", .init())
        RecoveryURLProtocol.route("/me", .init(body: movedMe))
        let before = RecoveryURLProtocol.requests().count
        vm.retryOffline()
        try await waitUntil(timeout: pinWait) { !self.vm.leaveSessionRefreshing && !self.vm.leaveSessionRefreshFailed }
        let reads = RecoveryURLProtocol.requests().dropFirst(before).filter {
            $0.url?.path.hasSuffix("/auth/refresh") == true || $0.url?.path.hasSuffix("/me") == true
        }
        XCTAssertTrue(reads.first?.url?.path.hasSuffix("/auth/refresh") == true)
        let me = try XCTUnwrap(reads.first { $0.url?.path.hasSuffix("/me") == true })
        XCTAssertEqual(me.value(forHTTPHeaderField: "Authorization"), "Bearer new-access")
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.activeFamilyId, "family-2")
        XCTAssertEqual(vm.acceptedLeave?.result, receipt)
        XCTAssertEqual(RecoveryURLProtocol.count("/leave"), 1)
    }

    @MainActor func testPortalRejectionKeepsSessionButApiRejectionEndsIt() async throws {
        RecoveryURLProtocol.route("/me", .init(status: 403, contentType: "text/html", body: "<html>Hotel Wi-Fi</html>"))
        try await accept()
        try await waitUntil(timeout: 30) { self.vm.leaveSessionRefreshFailed }
        guard case .LoggedIn = vm.auth else { return XCTFail("portal signed out the user") }
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        RecoveryURLProtocol.route("/me", .init(status: 403, body: #"{"detail":"account disabled"}"#))
        vm.refreshAfterLeave()
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true }; return false }
        XCTAssertNil(vm.acceptedLeave)
    }

    @MainActor func testCancelledSessionReadCannotPublishOrScheduleVaultWork() async throws {
        RecoveryURLProtocol.route("/me", .init(body: movedMe, delay: 60))
        let before = RecoveryURLProtocol.count("/me")
        try await accept()
        try await waitUntil { RecoveryURLProtocol.count("/me") > before }
        let members = RecoveryURLProtocol.count("/members")
        vm.signInWithPassword() // tears down the recovery owner and cancels its task
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true }; return false }
        try await Task.sleep(nanoseconds: 200_000_000)
        XCTAssertEqual(RecoveryURLProtocol.count("/members"), members)
        XCTAssertNil(vm.acceptedLeave)
        XCTAssertNil(fixture.vault.activeScope())
        XCTAssertFalse(vm.leaveSessionRefreshing)
    }

    @MainActor func testDepartedFamilyUsesDurableExportCleanupEvenIfLaterReadsFail() async throws {
        let exports = FileManager.default.temporaryDirectory.appendingPathComponent("exports", isDirectory: true)
        let file = exports.appendingPathComponent("task20-synthetic.zip")
        try FileManager.default.createDirectory(at: exports, withIntermediateDirectories: true)
        try Data("synthetic archive".utf8).write(to: file)
        defer { try? FileManager.default.removeItem(at: file) }
        let cleaned = expectation(description: "guarded cleanup acknowledged")
        fixture.repository.beforeExportCleanupAcknowledged = {
            XCTAssertGreaterThan(UserDefaults.standard.integer(forKey: "pending_export_cleanup_generation"), 0)
            XCTAssertFalse(FileManager.default.fileExists(atPath: file.path))
            cleaned.fulfill()
        }
        RecoveryURLProtocol.route("/me", .init(body: movedMe))
        RecoveryURLProtocol.route("/members", .init(status: 503))
        try await accept()
        await fulfillment(of: [cleaned], timeout: 30)
        fixture.repository.beforeExportCleanupAcknowledged = nil
        try await waitUntil(timeout: 30) { self.vm.leaveSessionRefreshFailed }
        XCTAssertNil(fixture.vault.activeScope(), "cleanup is before the later session read")
        XCTAssertNil(UserDefaults.standard.object(forKey: "pending_export_cleanup_generation"))
        XCTAssertEqual(vm.acceptedLeave?.result, receipt)
        XCTAssertEqual(RecoveryURLProtocol.count("/leave"), 1)
    }

    @MainActor func testProfileCallbackWaitsForAcknowledgementAndSurvivesAdoption() async throws {
        var navigatedBack = false
        RecoveryURLProtocol.route("/me", .init(body: movedMe))
        vm.acceptedLeave = AcceptedLeave(userId: "user-1", familyId: "family-1", familyName: "Family", result: receipt, onDismiss: { navigatedBack = true })
        vm.refreshAfterLeave()
        try await waitUntil { !self.vm.leaveSessionRefreshing }
        XCTAssertFalse(navigatedBack)
        XCTAssertEqual(vm.acceptedLeave?.result.recovery_code, receipt.recovery_code)
        vm.dismissAcceptedLeave()
        XCTAssertTrue(navigatedBack)
        vm.dismissAcceptedLeave()
        XCTAssertNil(vm.acceptedLeave)
    }

    @MainActor func testCancelledAccessMintCannotStartASessionReadOrPublishTokens() async throws {
        RecoveryURLProtocol.route("/me", .init(status: 503))
        try await accept()
        try await waitUntil(timeout: 30) { self.vm.leaveSessionRefreshFailed }
        try NativeRefreshFixtures.armPinSession(fixture.tokens, pair: TokenPair(access_token: "access", refresh_token: "refresh"))
        try await NativeRefreshFixtures.unlockPinSession(fixture.tokens)
        RecoveryURLProtocol.route("/auth/refresh", .init(delay: 60))
        let before = RecoveryURLProtocol.count("/auth/refresh")
        let me = RecoveryURLProtocol.count("/me")
        vm.refreshAfterLeave()
        try await waitUntil { RecoveryURLProtocol.count("/auth/refresh") > before }
        vm.signInWithPassword()
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true }; return false }
        try await Task.sleep(nanoseconds: 200_000_000)
        XCTAssertEqual(RecoveryURLProtocol.count("/me"), me)
        XCTAssertNil(fixture.tokens.accessToken())
        XCTAssertNil(vm.acceptedLeave)
        XCTAssertNil(fixture.vault.activeScope())
        XCTAssertFalse(vm.leaveSessionRefreshing)
        XCTAssertEqual(RecoveryURLProtocol.count("/leave"), 1)
    }

    // TWIN: MainViewModelOfflineUnlockTest pending-leave lifecycle regressions.
    @MainActor private func armLeaveLock() async throws {
        fixture.tokens.setMemoryTokens("access", VMFixture.sealedRefresh)
        vm.enablePinLock(VMFixture.pin, "135790")
        try await waitUntil(timeout: pinWait) { self.vm.pinLockEnabled }
        vm.setLockTimeout(0)
    }

    @MainActor private func lockLeave() {
        vm.onAppBackgrounded()
        vm.onAppForegrounded()
        XCTAssertTrue(vm.locked)
        XCTAssertFalse(vm.canPresentAcceptedLeave)
    }

    @MainActor func testLeaveCopyThenLockAndDuressClearsReceiptAndCannotPresentSheet() async throws {
        try await armLeaveLock()
        RecoveryURLProtocol.route("/me", .init(body: movedMe, delay: 60))
        let before = RecoveryURLProtocol.count("/me")
        try await accept()
        try await waitUntil { RecoveryURLProtocol.count("/me") > before }
        XCTAssertTrue(vm.canPresentAcceptedLeave)
        lockLeave()
        vm.unlockWithPin("135790")
        try await waitUntil(timeout: pinWait) { !self.vm.unlocking }
        guard case .LoggedOut = vm.auth else { return XCTFail("duress did not open the decoy") }
        XCTAssertNil(vm.acceptedLeave)
        XCTAssertFalse(vm.canPresentAcceptedLeave)
        XCTAssertFalse(vm.leaveSessionRefreshing)
        XCTAssertFalse(vm.leaveSessionRefreshFailed)
        let reads = RecoveryURLProtocol.count("/me")
        vm.refreshAfterLeave()
        XCTAssertEqual(RecoveryURLProtocol.count("/me"), reads)
        XCTAssertEqual(RecoveryURLProtocol.count("/leave"), 1)
    }

    @MainActor func testLogoutImmediatelyClearsLeaveReceiptAndCancelsAdoption() async throws {
        RecoveryURLProtocol.route("/me", .init(body: movedMe, delay: 60))
        let before = RecoveryURLProtocol.count("/me")
        try await accept()
        try await waitUntil { RecoveryURLProtocol.count("/me") > before }
        vm.logout()
        XCTAssertNil(vm.acceptedLeave)
        XCTAssertFalse(vm.canPresentAcceptedLeave)
        XCTAssertFalse(vm.leaveSessionRefreshing)
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true }; return false }
        XCTAssertEqual(RecoveryURLProtocol.count("/leave"), 1)
    }

    @MainActor func testOnlineWarmUnlockResumesAdoptionInterruptedByLockWithoutReposting() async throws {
        try await armLeaveLock()
        RecoveryURLProtocol.route("/me", .init(body: movedMe, delay: 60))
        let before = RecoveryURLProtocol.count("/me")
        try await accept()
        try await waitUntil { RecoveryURLProtocol.count("/me") > before }
        lockLeave()
        try await waitUntil { !self.vm.leaveSessionRefreshing }
        RecoveryURLProtocol.route("/me", .init(body: movedMe))
        OfflineState.shared.markOnline()
        vm.unlockWithPin(VMFixture.pin)
        try await waitUntil(timeout: pinWait) {
            guard case .LoggedIn(let live) = self.vm.auth else { return false }
            return !self.vm.locked && !self.vm.leaveSessionRefreshing && live.activeFamilyId == "family-2"
        }
        XCTAssertFalse(vm.leaveSessionRefreshFailed)
        XCTAssertEqual(vm.acceptedLeave?.result, receipt)
        XCTAssertTrue(vm.canPresentAcceptedLeave)
        XCTAssertEqual(RecoveryURLProtocol.count("/leave"), 1)
    }

    @MainActor func testAnotherUsersReceiptCannotPresentOrStartAdoption() {
        let other = AcceptedLeave(userId: "other-user", familyId: "family-1", familyName: "Family", result: receipt, onDismiss: {})
        vm.acceptedLeave = other
        XCTAssertFalse(vm.canPresentAcceptedLeave)
        vm.refreshAfterLeave()
        XCTAssertNil(vm.acceptedLeave)
        XCTAssertFalse(vm.leaveSessionRefreshing)
        vm.acceptLeave(other)
        XCTAssertNil(vm.acceptedLeave)
    }

    @MainActor func testLateAcceptedResponseCannotRepopulateReceiptAfterLogoutStarts() async throws {
        vm.logout()
        vm.acceptLeave(AcceptedLeave(userId: "user-1", familyId: "family-1", familyName: "Family", result: receipt, onDismiss: {}))
        XCTAssertNil(vm.acceptedLeave)
        XCTAssertFalse(vm.canPresentAcceptedLeave)
        XCTAssertFalse(vm.leaveSessionRefreshing)
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true }; return false }
    }

    // TWIN: Android ui/PendingLeaveSessionEndingTest.
    @MainActor private func assertLeaveClearedBeforeCleanup(refusal: RefreshRefusal?) async throws {
        RecoveryURLProtocol.route("/me", .init(delay: 60))
        let before = RecoveryURLProtocol.count("/me")
        try await accept()
        try await waitUntil { RecoveryURLProtocol.count("/me") > before }
        XCTAssertTrue(vm.canPresentAcceptedLeave)
        let tokens = fixture.tokens
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let hook = try XCTUnwrap(tokens.onSessionEnding)
        let ordering = SessionEndingOrdering()
        tokens.onSessionEnding = { [weak self] in
            XCTAssertNil(tokens.accessToken())
            XCTAssertNil(tokens.refreshToken())
            hook()
            XCTAssertNil(self?.vm.acceptedLeave)
            XCTAssertFalse(self?.vm.canPresentAcceptedLeave ?? true)
            XCTAssertFalse(self?.vm.leaveSessionRefreshing ?? true)
            XCTAssertNil(tokens.accessToken())
            XCTAssertNil(tokens.refreshToken())
            ordering.events.append("ending")
        }
        defer { tokens.onSessionEnding = hook }
        let cleaned = expectation(description: "receipt cleared before repository cleanup")
        let factory = try XCTUnwrap(tokens.rejectionCleanupFactory)
        tokens.rejectionCleanupFactory = { [weak self] reservation, reason in
            let cleanup = factory(reservation, reason)
            return {
                DispatchQueue.main.sync {
                    MainActor.assumeIsolated {
                        XCTAssertEqual(ordering.events, ["ending"])
                        XCTAssertNil(self?.vm.acceptedLeave)
                        XCTAssertFalse(self?.vm.canPresentAcceptedLeave ?? true)
                        XCTAssertFalse(self?.vm.leaveSessionRefreshing ?? true)
                        XCTAssertNil(tokens.accessToken())
                        XCTAssertNil(tokens.refreshToken())
                        XCTAssertNotNil(KeychainStore.data("native_credentials_v1"))
                    }
                }
                let applied = cleanup()
                DispatchQueue.main.sync { MainActor.assumeIsolated { ordering.events.append("cleanup") } }
                cleaned.fulfill()
                return applied
            }
        }
        let ended = await Task.detached {
            if let refusal { return tokens.rejectRefresh(owner, refusal) }
            tokens.clearBlocking()
            return tokens.isCurrentRejection()
        }.value
        XCTAssertTrue(ended)
        await fulfillment(of: [cleaned], timeout: 30)
        XCTAssertEqual(ordering.events, ["ending", "cleanup"])
        XCTAssertNil(vm.acceptedLeave)
    }

    @MainActor func testAutomaticRevocationClearsReceiptBeforeRepositoryCleanup() async throws {
        try await assertLeaveClearedBeforeCleanup(refusal: nil)
    }

    @MainActor func testRefreshRefusalClearsReceiptBeforeRepositoryCleanup() async throws {
        try await assertLeaveClearedBeforeCleanup(refusal: .deviceRevoked)
    }

    @MainActor private final class SessionEndingOrdering { var events: [String] = [] }
}
