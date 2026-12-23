import XCTest
@testable import DossierMD

/// iOS half of the account-takeover client tests. TWIN: android AccountTakeoverClientTest.kt.
final class AccountTakeoverClientTests: XCTestCase {
    private var fixture: VMFixture!
    private var vm: MainViewModel!
    private let assertion: [String: Any] = ["id": "credential", "type": "public-key"]

    override func setUp() async throws {
        await MainActor.run {
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
    }

    override func tearDown() async throws {
        await MainActor.run {
            vm?.cancelSignIn()
            fixture?.tearDown()
            OfflineState.shared.markOnline()
            RecoveryURLProtocol.reset()
        }
    }

    @MainActor private func onThePasskeyStep() async throws {
        fixture = VMFixture.make()
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil {
            if case .LoggedOut = self.vm.auth { return true }
            return false
        }
        RecoveryURLProtocol.route("/auth/opaque/login/finish", .init(body: #"{"passkey_required":true,"challenge":"factor-challenge"}"#))
        RecoveryURLProtocol.route("/auth/passkey-factor/begin", .init(body: #"{"handle":"handle-1","options":{"challenge":"c"}}"#))
        RecoveryURLProtocol.route("/auth/passkey-factor/complete", .init(body: #"{"access_token":"factor-access","refresh_token":"factor-refresh","token_type":"bearer"}"#))
        vm.loginStubbed()
        try await waitUntil(timeout: 30) { self.vm.passkeyChallenge == "factor-challenge" && !self.vm.loggingIn }
    }

    func testTheLoginUnionDecodesEachBranch() throws {
        let passkey = try JSONDecoder().decode(LoginResult.self, from: Data(#"{"passkey_required":true,"challenge":"c"}"#.utf8))
        XCTAssertTrue(passkey.passkey_required)
        XCTAssertEqual(passkey.challenge, "c")
        XCTAssertFalse(passkey.totp_required)
        let totp = try JSONDecoder().decode(LoginResult.self, from: Data(#"{"totp_required":true,"challenge":"c"}"#.utf8))
        XCTAssertTrue(totp.totp_required)
        XCTAssertFalse(totp.passkey_required)
        let session = try JSONDecoder().decode(LoginResult.self, from: Data(#"{"access_token":"a","refresh_token":"r"}"#.utf8))
        XCTAssertFalse(session.passkey_required)
        XCTAssertNil(session.challenge)
    }

    @MainActor func testACorrectPasswordOnAPasskeyAccountSignsInThroughTheFactor() async throws {
        try await onThePasskeyStep()
        let assertion = assertion
        RecoveryURLProtocol.route("/me", .init())
        vm.completePasskeyFactor(StepUpPasskeys(provider: { _ in assertion }))
        try await waitUntil {
            if case .LoggedIn = self.vm.auth { return true }
            return false
        }
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/passkey-factor/begin"), 1)
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/passkey-factor/complete"), 1)
        XCTAssertNil(vm.passkeyChallenge)
    }

    @MainActor func testACancelledCeremonyStaysOnTheStepAndCreatesNoSession() async throws {
        try await onThePasskeyStep()
        vm.completePasskeyFactor(StepUpPasskeys(provider: { _ in nil }))
        try await waitUntil { self.vm.loginError == PASSKEY_FACTOR_CANCELLED }
        XCTAssertEqual(vm.passkeyChallenge, "factor-challenge")
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/passkey-factor/complete"), 0)
        XCTAssertFalse(fixture.repository.hasSession())
    }

    @MainActor func testAnAdapterThatRefusesShowsTheUnavailableCopyAndCreatesNoSession() async throws {
        try await onThePasskeyStep()
        vm.completePasskeyFactor(StepUpPasskeys(provider: { _ in throw StepUpPasskeysUnavailable() }))
        try await waitUntil { self.vm.loginError == PASSKEY_FACTOR_UNAVAILABLE }
        XCTAssertFalse(fixture.repository.hasSession())
        vm.cancelTwofa()
        XCTAssertNil(vm.passkeyChallenge)
    }

    func testADeadChallengeRestartsAndOthersStayOnTheStep() {
        func http(_ status: Int, _ detail: String) -> Error {
            ApiError.http(status: status, body: #"{"detail":"\#(detail)"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        }
        XCTAssertTrue(passkeyFactorFailure(http(400, "challenge expired, sign in again")).restart)
        XCTAssertTrue(passkeyFactorFailure(http(400, "invalid challenge")).restart)
        let refused = passkeyFactorFailure(http(400, "Could not verify that passkey. Try again."))
        XCTAssertFalse(refused.restart)
        XCTAssertEqual(refused.message, "Could not verify that passkey. Try again.")
        XCTAssertEqual(passkeyFactorFailure(StepUpPasskeysUnavailable()).message, PASSKEY_FACTOR_UNAVAILABLE)
    }

    private struct ActivityFixture: Decodable { let fallback: String; let labels: [String: String] }

    func testActivityLabelsMatchTheFixtureByteForByte() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "security_activity_v1", withExtension: "json"))
        let fixture = try JSONDecoder().decode(ActivityFixture.self, from: Data(contentsOf: url))
        XCTAssertEqual(SECURITY_ACTIVITY_FALLBACK, fixture.fallback)
        XCTAssertEqual(SECURITY_ACTIVITY_LABELS, fixture.labels)
        for (action, label) in fixture.labels { XCTAssertEqual(securityActivityLabel(action), label) }
        XCTAssertEqual(securityActivityLabel("something_new"), fixture.fallback)
    }

    func testAnActivityPageShorterThanTheLimitEndsTheHistory() {
        func row(_ id: Int) -> SecurityActivityOut {
            SecurityActivityOut(id: String(id), at: "2026-11-06T10:00:00Z", action: "login", ip: "198.51.100.7", client: "Firefox on Linux")
        }
        XCTAssertEqual(securityActivityCursor((0..<SECURITY_ACTIVITY_PAGE).map(row)), "49")
        XCTAssertNil(securityActivityCursor((0..<(SECURITY_ACTIVITY_PAGE - 1)).map(row)))
        XCTAssertNil(securityActivityCursor([]))
        let lines = securityActivityLines(row(1))
        XCTAssertEqual(lines.count, 3)
        XCTAssertEqual(lines[1], "Firefox on Linux")
        XCTAssertEqual(lines[2], "IP 198.51.100.7")
        var bare = row(1)
        bare.ip = nil
        bare.client = nil
        XCTAssertEqual(securityActivityLines(bare).count, 1)
    }

    func testTheBannerSpeaksTheSpecCopy() {
        XCTAssertEqual(resetHoldBanner("9 Nov 2026"), "A password reset is waiting. It takes effect on 9 Nov 2026. If this wasn't you, cancel it.")
    }

    func testCancelReachesTheServerWithItsProof() async throws {
        // The cancel carries the password, or an older passkey's assertion, never both.
        await MainActor.run { fixture = VMFixture.make() }
        try fixture.tokens.save(TokenPair(access_token: "access-1", refresh_token: "refresh-1", token_type: "bearer"))
        RecoveryURLProtocol.route("/auth/reset-hold", .init(status: 204, body: ""))
        try await fixture.repository.api.cancelResetHold(ResetHoldCancelRequest(current_password: "correct horse"))
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/reset-hold"), 1)
        let request = try XCTUnwrap(RecoveryURLProtocol.requests().last { $0.url?.path.hasSuffix("/auth/reset-hold") == true })
        XCTAssertEqual(request.httpMethod, "DELETE")
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: bodyData(request)) as? [String: Any])
        XCTAssertEqual(body["current_password"] as? String, "correct horse")
        XCTAssertNil(body["passkey_handle"])
    }

    func testCancelCopyMapsByCode() {
        func refusal(_ code: String) -> ApiError {
            .http(status: 400, body: #"{"detail":{"code":"\#(code)","message":"Server copy is not trusted"}}"#, contentType: "application/json")
        }
        XCTAssertEqual(reauthRefusalMessage(refusal("reauth_required")), RESET_HOLD_PROOF_REQUIRED)
        XCTAssertEqual(reauthRefusalMessage(refusal("passkey_too_new")), RESET_HOLD_PASSKEY_TOO_NEW)
        XCTAssertEqual(reauthRefusalMessage(refusal("reauth_failed")), RECENT_AUTH_FAILED)
        XCTAssertEqual(reauthRefusalMessage(ApiError.http(status: 400, body: #"{"detail":"current password is incorrect"}"#, contentType: "application/json")),
                       "That password didn't match.")
    }

    private func bodyData(_ request: URLRequest) throws -> Data {
        if let body = request.httpBody { return body }
        let stream = try XCTUnwrap(request.httpBodyStream)
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            guard count > 0 else { break }
            data.append(contentsOf: buffer.prefix(count))
        }
        return data
    }

    func testBellKindsRouteAndSpeakFixedCopy() {
        let share = NotificationOut(id: "n", kind: "share_used", member_name: "Alex")
        XCTAssertEqual(notificationActionRoute(share), "sharing")
        XCTAssertEqual(Reminders.title(for: share), SHARE_USED_TITLE)
        XCTAssertEqual(Reminders.body(for: share), SHARE_USED_NOTICE)
        let hold = NotificationOut(id: "n", kind: "security_reset_hold", member_name: "Alex")
        XCTAssertEqual(notificationActionRoute(hold), "security")
        XCTAssertEqual(Reminders.title(for: hold), RESET_HOLD_TITLE)
        XCTAssertEqual(Reminders.body(for: hold), RESET_HOLD_NOTICE)
        // The same row stands for a 72-hour recovery, and the system notification must say so.
        for kind in ["recovery", "recovery_ready"] {
            var recovery = hold
            recovery.reset_hold_kind = kind
            XCTAssertEqual(Reminders.title(for: recovery), "An account recovery is waiting")
            XCTAssertEqual(Reminders.body(for: recovery), RESET_HOLD_NOTICE)
        }
        XCTAssertTrue(isAllowedPendingRoute("security"))
        // Fixed copy keeps its words behind an armed app lock, like every account notice.
        XCTAssertEqual(reminderDeliveryText(lockArmed: true, kind: "share_used", title: SHARE_USED_TITLE, body: SHARE_USED_NOTICE).body, SHARE_USED_NOTICE)
        // A kind this build has never heard of still renders and goes nowhere.
        // A widening of automatic family sharing opens the Sharing screen, fixed copy.
        let policy = NotificationOut(id: "n", kind: "sharing_policy", member_name: "Alex")
        XCTAssertEqual(notificationActionRoute(policy), "sharing")
        XCTAssertEqual(Reminders.title(for: policy), "Automatic family sharing changed")
        XCTAssertEqual(Reminders.body(for: policy), "Someone in your family let automatic sharing reach further. Check it in Settings.")
        XCTAssertEqual(reminderDeliveryText(lockArmed: true, kind: "sharing_policy", title: SHARING_POLICY_TITLE, body: SHARING_POLICY_NOTICE).body, SHARING_POLICY_NOTICE)
        // A full export tells every owner. Fixed copy, never the member name.
        let export = NotificationOut(id: "n", kind: "security_export", member_name: "Alex")
        XCTAssertEqual(notificationActionRoute(export), "security")
        XCTAssertEqual(Reminders.title(for: export), "A copy of your family's data was requested")
        XCTAssertEqual(Reminders.body(for: export), "If you didn't expect this, change your password and review your devices in Settings → Security.")
        XCTAssertEqual(notificationTitle(export), EXPORT_ORDERED_TITLE)
        XCTAssertEqual(reminderDeliveryText(lockArmed: true, kind: "security_export", title: EXPORT_ORDERED_TITLE, body: EXPORT_ORDERED_NOTICE).body, EXPORT_ORDERED_NOTICE)
        let unknown = NotificationOut(id: "n", kind: "from_the_future")
        XCTAssertNil(notificationActionRoute(unknown))
        XCTAssertEqual(Reminders.title(for: unknown), "Reminder")
    }

    func testTheMfaCardShowsHidesAndSkips() throws {
        var me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u","email":"a@b.test","display_name":"A"}"#.utf8))
        XCTAssertFalse(showsMfaPrompt(me), "an older server says nothing")
        me.mfa_enrolled = false
        XCTAssertTrue(showsMfaPrompt(me))
        var enrolled = me
        enrolled.mfa_enrolled = true
        XCTAssertFalse(showsMfaPrompt(enrolled))
        var demo = me
        demo.is_demo = true
        XCTAssertFalse(showsMfaPrompt(demo))
        var skipped = me
        skipped.onboarding = [MFA_PROMPT_ONBOARDING_KEY: "skipped"]
        XCTAssertFalse(showsMfaPrompt(skipped))
        XCTAssertEqual(MFA_PROMPT_ONBOARDING_KEY, "mfa_prompt")
    }

    func testAHeldChangeSaysTheServersSentenceEverywhere() {
        let sentence = "For your safety, this change is available 7 minutes after signing in on a new device."
        let hold = ApiError.http(status: 403,
            body: #"{"detail":{"code":"security_hold","message":"\#(sentence)","retry_after_seconds":420}}"#,
            contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertFalse(OfflinePolicy.isSessionRejected(hold))
        XCTAssertEqual(friendlyWriteError(hold, "fallback"), sentence)
        XCTAssertEqual(twofaDisableError(hold), sentence)
        XCTAssertEqual(changeEmailFailureMessage(hold), sentence)
        XCTAssertEqual(reissueFailureMessage(hold), sentence)
    }
}
