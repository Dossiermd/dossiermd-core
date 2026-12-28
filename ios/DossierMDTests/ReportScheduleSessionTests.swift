import XCTest
@testable import DossierMD

// TWIN: Android ui/ReportsFinalDialogTest.kt heldSchedulePasswordIsDiscardedOnLogoutAndRelogin
// / lateReplacementIsDiscardedAfterLogoutAndRelogin. Real MainViewModel, repository and delayed
// HTTP reply; these require xcodebuild test on a Mac.
final class ReportScheduleSessionTests: XCTestCase {
    private var fixture: VMFixture!
    private var vm: MainViewModel!
    /// Holds a late create's reply until the test lets it go, however slow the simulator is.
    private var lateReply = RecoveryResponseGate()
    private let created = #"{"id":"s1","template_id":"t1","member_id":"member-1","template_name":"Report","recipient_email":"recipient@example.test","cadence":"weekly","active":true,"password_set":true,"next_run_at":"2026-10-11T00:30:00Z","created_at":"2026-10-01"}"#

    @MainActor
    override func setUp() async throws {
        executionTimeAllowance = 600 // several waits of up to `pinWait`
        await MainActor.run {
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
            fixture = VMFixture.make()
            try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
            vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        }
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
    }

    override func tearDown() async throws {
        await MainActor.run {
            lateReply.release()
            vm?.onAppBackgrounded()
            vm?.cancelSignIn()
            fixture?.tearDown()
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
        clearTestFamilyKeys()
    }

    @MainActor private func startCreate(held: Bool) async throws -> ReportScheduleWrites {
        guard case .LoggedIn(let session) = vm.auth else { throw URLError(.userAuthenticationRequired) }
        let state = vm.reportScheduleWrites(session)
        state.open(ReportTemplateOut(id: "t1", member_id: "member-1", name: "Report", created_at: "2026-10-01"))
        state.email = "recipient@example.test"
        let before = RecoveryURLProtocol.count("/report-schedules")
        lateReply = RecoveryResponseGate()
        RecoveryURLProtocol.route("/report-schedules", .init(status: 201, body: created, gate: held ? nil : lateReply))
        // The password is made on this device; its keys go on the update. Each session end cleared them.
        RecoveryURLProtocol.route("/report-schedules/s1", .init(body: created))
        try storeTestFamilyKeys(session.activeFamilyId)
        state.create(fixture.repository, session.activeFamilyId)
        try await waitUntil { RecoveryURLProtocol.count("/report-schedules") > before }
        if held { try await waitUntil { state.password != nil } }
        return state
    }

    @MainActor private func signInAgainAndCheck(_ old: ReportScheduleWrites, late: Task<Void, Never>?) async throws {
        XCTAssertNil(old.password)
        XCTAssertNil(old.template)
        // The session end cleared the pinned server keys with the rest of the vault custody.
        try OpaqueLoginStub.arm()
        vm.loginStubbed()
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
        guard case .LoggedIn(let session) = vm.auth else { return XCTFail("sign-in did not restore the session") }
        let current = vm.reportScheduleWrites(session)
        XCTAssertFalse(vm.pinLockEnabled, "a new sign-in has no app lock, so none may be shown as on")
        XCTAssertEqual(vm.lockTimeoutMinutes, fixture.tokens.lockTimeoutMinutes(), "the auto-lock time shown is not the saved one")
        XCTAssertFalse(current === old)
        XCTAssertNil(current.password)
        if let late {
            let refresh = old.refresh
            lateReply.release()
            await late.value
            XCTAssertNil(old.password, "an old write reopened the password dialog after sign-in")
            XCTAssertEqual(old.refresh, refresh, "an old write affected the new session")
            XCTAssertNil(current.password)
            XCTAssertNil(current.template)
        }
    }

    @MainActor func testHeldSchedulePasswordAndLateWriteDoNotSurviveLogoutAndSignIn() async throws {
        for held in [true, false] {
            vm.setLockTimeout(0)
            let state = try await startCreate(held: held)
            let task = try XCTUnwrap(state.writeTask)
            vm.logout()
            XCTAssertNil(state.password, "logout must discard the held password immediately")
            try await waitUntil { if case .LoggedOut = self.vm.auth { return true }; return false }
            try await signInAgainAndCheck(state, late: held ? nil : task)
        }
    }

    @MainActor func testFamilyRoundtripRetiresReportAndApiKeySecretsAndLateCallbacks() async throws {
        fixture.repository.api.provingPasswords()
        for held in [true, false] {
            guard case .LoggedIn(let session) = vm.auth else { return XCTFail("session missing") }
            let keyState = vm.apiKeyCreateState(session)
            keyState.password = "password"
            let request = try XCTUnwrap(keyState.begin(name: "Dashboard", scopes: ["read"], readOnly: true,
                expiresIn: "90d", familyId: session.activeFamilyId, twofaEnabled: false))
            let keyBefore = RecoveryURLProtocol.count("/me/api-tokens")
            RecoveryURLProtocol.route("/me/api-tokens", .init(status: 201, body:
                #"{"id":"key","name":"Dashboard","family_id":"family-1","scopes":[],"last_four":"1234","token":"one-time-key","created_at":"2026-10-12"}"#, delay: held ? 0 : 5))
            var callbacks = 0
            let keyTask = Task { @MainActor in
                await keyState.create(fixture.repository, request: request,
                    onCreated: { callbacks += 1 }, onUnconfirmed: { callbacks += 1 })
            }
            try await waitUntil { RecoveryURLProtocol.count("/me/api-tokens") > keyBefore }
            if held { try await waitUntil { keyState.token != nil } }
            let reports = try await startCreate(held: held)
            let reportTask = try XCTUnwrap(reports.writeTask)
            ActivePerson.shared.memberId = "selected-person"
            RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Account").replacingOccurrences(of: "family-1", with: "family-2")))
            try await vm.adoptErasedFamilySession()
            XCTAssertNil(reports.password)
            XCTAssertNil(reports.template)
            XCTAssertNil(keyState.token)
            XCTAssertFalse(keyState.busy)
            XCTAssertNil(ActivePerson.shared.memberId)
            XCTAssertEqual(ActivePerson.shared.scope?.familyId, "family-2")
            RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Account")))
            try await vm.adoptErasedFamilySession()
            guard case .LoggedIn(let returned) = vm.auth else { return XCTFail("return session missing") }
            let currentReports = vm.reportScheduleWrites(returned)
            let currentKey = vm.apiKeyCreateState(returned)
            XCTAssertFalse(currentReports === reports)
            XCTAssertFalse(currentKey === keyState)
            let beforeCallbacks = callbacks
            let beforeRefresh = reports.refresh
            lateReply.release()
            await keyTask.value
            await reportTask.value
            XCTAssertEqual(callbacks, beforeCallbacks)
            XCTAssertEqual(reports.refresh, beforeRefresh)
            XCTAssertNil(keyState.token)
            XCTAssertNil(reports.password)
            XCTAssertNil(currentKey.token)
            XCTAssertNil(currentReports.password)
            // A stale confirmation cannot start a fresh replacement in the retired state.
            let schedule = try JSONDecoder().decode(ReportScheduleOut.self, from: Data(created.utf8))
            reports.replace(fixture.repository, returned.activeFamilyId, schedule)
            XCTAssertNil(reports.writeTask)
        }
    }

    @MainActor func testSameFamilyRecreationKeepsTheShownSecretsUntilAcknowledged() async throws {
        guard case .LoggedIn(let session) = vm.auth else { return XCTFail("session missing") }
        let reports = try await startCreate(held: true)
        let key = vm.apiKeyCreateState(session)
        key.succeeded("shown-once-key")
        let shown = try XCTUnwrap(reports.password?.password)
        XCTAssertTrue(vm.reportScheduleWrites(session) === reports)
        XCTAssertTrue(vm.apiKeyCreateState(session) === key)
        XCTAssertEqual(reports.password?.password, shown)
        XCTAssertEqual(key.token, "shown-once-key")
    }

    @MainActor func testSessionEndingClearsApiKeyCredentialsAndBlocksLateSettlement() async throws {
        guard case .LoggedIn(let session) = vm.auth else { return XCTFail("session missing") }
        let state = vm.apiKeyCreateState(session)
        state.password = "password"
        state.code = "recovery-code"
        _ = state.begin(name: "Dashboard", scopes: ["read"], readOnly: true, expiresIn: nil,
                        familyId: session.activeFamilyId, twofaEnabled: true)
        fixture.tokens.onSessionEnding?()
        XCTAssertEqual(state.password, "")
        XCTAssertEqual(state.code, "")
        XCTAssertFalse(state.busy)
        state.succeeded("late-key")
        XCTAssertNil(state.token)
        XCTAssertNil(state.begin(name: "Dashboard", scopes: ["read"], readOnly: true, expiresIn: "90d",
                                 familyId: session.activeFamilyId, twofaEnabled: false))
    }

    @MainActor func testHeldSchedulePasswordAndLateWriteDoNotSurviveDuressAndSignIn() async throws {
        for held in [true, false] {
            vm.enablePinLock(VMFixture.pin, "135790")
            try await waitUntil(timeout: pinWait) { self.vm.pinLockEnabled }
            vm.setLockTimeout(0)
            let state = try await startCreate(held: held)
            let task = try XCTUnwrap(state.writeTask)
            vm.onAppBackgrounded()
            vm.onAppForegrounded()
            XCTAssertTrue(vm.locked)
            vm.unlockWithPin("135790")
            try await waitUntil(timeout: pinWait) { !self.vm.unlocking }
            guard case .LoggedOut = vm.auth else { return XCTFail("duress did not open the decoy") }
            if !held { XCTAssertEqual(state.refresh, 0, "the held HTTP reply must remain late until the duress cut") }
            try await signInAgainAndCheck(state, late: held ? nil : task)
        }
    }
}
