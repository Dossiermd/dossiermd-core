import Combine
import XCTest
@testable import DossierMD

/// The sign-in rounds: the password POST, the 2FA step, and the session
/// read behind them used to run with no deadline, behind a form whose every exit was disabled while
/// `loggingIn`. Twin: Android `ui/MainViewModel.kt` `startSignIn` / `signInTimedOut` /
/// `cancelSignIn`.
final class SignInDeadlineTests: XCTestCase {
    private final class Flag: @unchecked Sendable {
        private let lock = NSLock()
        private var value = false
        func set() { lock.lock(); value = true; lock.unlock() }
        var isSet: Bool { lock.lock(); defer { lock.unlock() }; return value }
    }

    private var fixture: VMFixture!
    private var vm: MainViewModel!

    override func setUp() async throws {
        await MainActor.run {
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
    }

    override func tearDown() async throws {
        await MainActor.run {
            vm?.onAppBackgrounded()
            vm?.cancelSignIn()
            fixture?.tearDown()
        }
        // A round this test gave up may still send its session read, which the next test would count.
        await RecoveryURLProtocol.cancelAll()
        await MainActor.run {
            OfflineState.shared.markOnline()
            RecoveryURLProtocol.reset()
        }
    }

    /// A signed-out app on the sign-in form.
    @MainActor private func signedOut() async throws {
        fixture = VMFixture.make()
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil {
            if case .LoggedOut = self.vm.auth { return true }
            return false
        }
    }

    /// A POST that never answers gives the form back at the deadline, and says why.
    @MainActor func testAStalledSignInReleasesTheScreen() async throws {
        try await signedOut()
        vm.deadlines.signIn = 0.5
        RecoveryURLProtocol.route("/auth/opaque/login/start", .init(delay: 30))
        vm.login("a@example.com", "password")
        XCTAssertTrue(vm.loggingIn)
        try await waitUntil { !self.vm.loggingIn }
        XCTAssertEqual(vm.loginError, MainViewModel.cannotReach)
        XCTAssertFalse(fixture.repository.hasSession())
    }

    @MainActor func testRateLimitedSignInKeepsTheActionWaitAndDoesNotAutoReplay() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/auth/opaque/login/start", .init(status: 429,
            body: #"{"detail":{"code":"rate_limited","message":"wait","retry_after_seconds":120}}"#))
        vm.login("entered@example.test", "entered-password")
        try await waitUntil { !self.vm.loggingIn }
        XCTAssertEqual(vm.loginError, "Too many attempts. Try again in 2 minutes.")
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 1)
        vm.login("edited@example.test", "edited-password")
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 1, "editing never clears an action wait")
        let retry = try XCTUnwrap(vm.authRetries.retry("signin"))
        XCTAssertTrue(vm.authRetries.canRetry("signin", retry.deadlineEpochSeconds))
        XCTAssertEqual(vm.authRetries.label("signin", "Sign in", now: retry.deadlineEpochSeconds), "Retry")
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 1, "expiry never sends credentials")
        vm.cancelSignIn()
        XCTAssertNil(vm.authRetries.retry("signin"))
    }

    @MainActor func testWrongPasswordAfterWaitExpiryShowsInvalidSignin() async throws {
        try await signedOut()
        vm.authRetries.record("signin", ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 120).retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: Date().timeIntervalSince1970 - 1, afterDate: false)))
        let previous = vm.authRetries.retry("signin")
        RecoveryURLProtocol.route("/auth/opaque/login/start", .init(status: 401, body: #"{"detail":"invalid credentials"}"#))

        vm.login("entered@example.test", "wrong-password")
        try await waitUntil { !self.vm.loggingIn }

        XCTAssertEqual(vm.loginError, INVALID_SIGNIN)
        XCTAssertFalse(vm.authRetries.showsRetry("signin"))
        XCTAssertNil(vm.authRetries.message("signin"), "the form must display the genuine 401 copy")
        XCTAssertEqual(vm.authRetries.retry("signin"), previous)
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 1)
    }

    // TWIN: Android SignInDeadlineTest.twofaThrottlesAndExpiredChallengesUseTheRightStepAndCopy.
    @MainActor func testTwofaThrottlesAndExpiredChallengesUseTheRightStepAndCopy() async throws {
        try await signedOut()
        // Two minutes, because the copy counts down: a stalled second turns "1 minute" into "59 seconds".
        let throttle = #"{"code":"rate_limited","message":"wait","retry_after_seconds":120}"#
        for (status, detail) in [(429, throttle), (401, "challenge already used, sign in again"),
                                 (401, "challenge expired, sign in again"), (401, "invalid challenge"), (401, "invalid code")] {
            RecoveryURLProtocol.route("/auth/2fa/verify", .init(status: status, body: status == 429 ? #"{"detail":\#(detail)}"# : #"{"detail":"\#(detail)"}"#))
            VaultCustody.stashPendingTwofaMuk(Data(repeating: 7, count: 32), challenge: "fixture-challenge")
            vm.twofaChallenge = "fixture-challenge"
            vm.verifyTwofa("123456")
            try await waitUntil { !self.vm.loggingIn }
            if detail == "invalid challenge" || detail.hasSuffix("sign in again") {
                XCTAssertNil(vm.twofaChallenge)
                XCTAssertEqual("This sign-in attempt is no longer valid. Sign in again.", vm.loginError)
            } else {
                XCTAssertEqual("fixture-challenge", vm.twofaChallenge)
                XCTAssertEqual(status == 429 ? "Too many attempts. Try again in 2 minutes." : "Invalid code. Try again.", vm.loginError)
            }
            guard case .LoggedOut = vm.auth else { return XCTFail("a refusal changed the session") }
            XCTAssertFalse(fixture.repository.hasSession())
            vm.cancelTwofa() // Each vector is a new, explicitly cancelled sign-in flow.
        }
    }

    // TWIN: Android SignInDeadlineTest.anAppliance401DoesNotDiscardTheTwofaChallenge.
    @MainActor func testAnAppliance401DoesNotDiscardTheTwofaChallenge() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/auth/2fa/verify", .init(status: 401, contentType: "text/html", body: #"{"detail":"invalid challenge"}"#))
        VaultCustody.stashPendingTwofaMuk(Data(repeating: 7, count: 32), challenge: "fixture-challenge")
        vm.twofaChallenge = "fixture-challenge"
        vm.verifyTwofa("123456")
        try await waitUntil { !self.vm.loggingIn }
        XCTAssertEqual("fixture-challenge", vm.twofaChallenge)
        XCTAssertEqual(MainViewModel.cannotReach, vm.loginError)
        guard case .LoggedOut = vm.auth else { return XCTFail("an appliance changed the session") }
        XCTAssertFalse(fixture.repository.hasSession())
    }

    /// The POST answered (the tokens are saved) and only the session read behind it stalled. That
    /// is a cold start's situation — open where one would, never "sign-in failed" for a session the
    /// device already holds. Here there is no snapshot yet, so: "can't reach", with a Retry.
    @MainActor func testAStalledMeAfterLoginDoesNotShowALoginError() async throws {
        try await signedOut()
        // The bound must outlast the OPAQUE exchange (key stretching and curve arithmetic on the
        // device) so that it is the session read behind it that runs out.
        vm.deadlines.signIn = 8
        vm.deadlines.signInSessionRead = 0.5
        RecoveryURLProtocol.route("/me", .init(delay: 30))
        vm.loginStubbed()
        try await waitUntil(timeout: 30) { !self.vm.loggingIn }
        XCTAssertNil(vm.loginError, "a sign-in that saved a session was reported as failed")
        XCTAssertTrue(fixture.repository.hasSession(), "the saved session was dropped")
        XCTAssertEqual(vm.restoreError, MainViewModel.cannotReach)
    }

    /// One read may not take the whole budget of all four.
    @MainActor func testOneStalledReadAfterLoginGetsItsOwnBound() async throws {
        try await signedOut()
        vm.deadlines.signIn = 8
        vm.deadlines.signInSessionRead = 600
        vm.deadlines.recovery = 0.5
        RecoveryURLProtocol.route("/me", .init(delay: 600))
        vm.loginStubbed()
        try await waitUntil(timeout: 60) { !self.vm.loggingIn }
        XCTAssertEqual(vm.restoreError, MainViewModel.cannotReach)
        XCTAssertTrue(fixture.repository.hasSession())
    }

    /// A sign-in that saved its tokens and then failed to read the session: "Can't connect".
    @MainActor private func signedInButUnreachable() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/me", .init(status: 503))
        vm.loginStubbed()
        try await waitUntil(timeout: 60) { !self.vm.loggingIn }
        XCTAssertEqual(vm.restoreError, MainViewModel.cannotReach)
    }

    /// 5 s is past a cold start's 4 s and inside one round trip's 20 s.
    /// Twin: Android tryAgainWaitsForASlowLink.
    @MainActor func testTryAgainWaitsForASlowLink() async throws {
        try await signedInButUnreachable()
        vm.deadlines.recovery = 120
        vm.deadlines.signInSessionRead = 480
        RecoveryURLProtocol.route("/me", .init(delay: 5))
        let reads = RecoveryURLProtocol.count("/me")
        vm.retryRestore()
        vm.retryRestore()
        XCTAssertTrue(vm.restoreRetrying)
        XCTAssertNotNil(vm.restoreError, "the screen and its Sign out stay up")
        try await waitUntil { RecoveryURLProtocol.count("/me") > reads }
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertEqual(RecoveryURLProtocol.count("/me"), reads + 1, "a second tap starts no second read")
        try await waitUntil(timeout: 60) {
            if case .LoggedIn = self.vm.auth { return !self.vm.restoreRetrying }
            return false
        }
        XCTAssertNil(vm.restoreError)
    }

    /// Twin: Android tryAgainWaitsForASlowRefresh.
    @MainActor func testTryAgainWaitsForASlowRefresh() async throws {
        try await signedInButUnreachable()
        vm.deadlines.recovery = 120
        vm.deadlines.signInSessionRead = 480
        RecoveryURLProtocol.route("/me", .init())
        RecoveryURLProtocol.route("/auth/refresh", .init(delay: 5))
        fixture.tokens.setMemoryTokens(nil, RecoveryURLProtocol.loginRefresh)
        vm.retryRestore()
        try await waitUntil(timeout: 60) {
            if case .LoggedIn = self.vm.auth { return true }
            return false
        }
    }

    /// Twin: Android signOutEndsARetryAtOnce.
    @MainActor func testSignOutEndsARetryAtOnce() async throws {
        try await signedInButUnreachable()
        vm.deadlines.recovery = 600
        vm.deadlines.signInSessionRead = 600
        RecoveryURLProtocol.route("/me", .init(delay: 600))
        let reads = RecoveryURLProtocol.count("/me")
        vm.retryRestore()
        try await waitUntil { RecoveryURLProtocol.count("/me") > reads }
        vm.signOutUnreachable()
        try await waitUntil {
            if case .LoggedOut = self.vm.auth { return true }
            return false
        }
        XCTAssertFalse(fixture.repository.hasSession())
        XCTAssertFalse(vm.restoreRetrying)

        RecoveryURLProtocol.route("/me", .init())
        vm.deadlines.signIn = 60
        vm.loginStubbed()
        try await waitUntil(timeout: 60) {
            if case .LoggedIn = self.vm.auth { return true }
            return false
        }
    }

    /// The same after the POST answered, when the read behind it FAILS rather than stalls (a proxy's
    /// 503): the device holds a session, so this is a cold start's situation, not a sign-in error.
    @MainActor func testAFailedMeAfterLoginOpensLikeAColdStart() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/me", .init(status: 503, contentType: "text/html", body: "<h1>503</h1>"))
        vm.loginStubbed()
        try await waitUntil(timeout: 30) { !self.vm.loggingIn }
        XCTAssertNil(vm.loginError, "a sign-in that saved a session was reported as failed")
        XCTAssertTrue(fixture.repository.hasSession())
        XCTAssertEqual(vm.restoreError, MainViewModel.cannotReach)
    }

    // TWIN: SignInDeadlineTest.cancelWithRefreshOnlyCredentialsLeavesNoSession.
    @MainActor func testCancelWithRefreshOnlyCredentialsLeavesNoSession() async throws {
        try await signedOut()
        // Far past the waits below, so only the Cancel can end the round.
        vm.deadlines.signIn = 60
        RecoveryURLProtocol.route("/me", .init(delay: 120))
        vm.loginStubbed()
        try await waitUntil(timeout: 30) { RecoveryURLProtocol.count("/me") > 0 }
        XCTAssertTrue(fixture.repository.hasSession())
        fixture.tokens.setMemoryTokens(nil, "fixture-refresh")
        guard case .refreshOnly = fixture.tokens.credentialState() else { return XCTFail("expected refresh-only session") }
        vm.cancelSignIn()
        try await waitUntil(timeout: 30) { self.fixture.tokens.credentialState() == .absent }
        XCTAssertFalse(vm.loggingIn)
        guard case .LoggedOut = vm.auth else { return XCTFail("cancel opened account") }
    }

    /// Cancel gives the form back at once, without waiting for the POST.
    @MainActor func testCancelLoginClearsLoggingIn() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/auth/opaque/login/start", .init(delay: 30))
        vm.login("a@example.com", "password")
        XCTAssertTrue(vm.loggingIn)
        vm.cancelSignIn()
        XCTAssertFalse(vm.loggingIn)
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertNil(vm.loginError)
        XCTAssertFalse(fixture.repository.hasSession())
    }

    /// A Cancel after the POST answered: the round saved that POST's tokens, and a signed-out form
    /// must not leave them on disk for the next cold start to open.
    @MainActor func testCancelAfterThePostAnsweredLeavesNoSession() async throws {
        try await signedOut()
        // Far past the waits below, so only the Cancel can end the round.
        vm.deadlines.signIn = 60
        RecoveryURLProtocol.route("/me", .init(delay: 120))
        vm.loginStubbed()
        try await waitUntil(timeout: 30) { RecoveryURLProtocol.count("/me") > 0 }
        XCTAssertTrue(fixture.repository.hasSession())
        vm.cancelSignIn()
        XCTAssertFalse(vm.loggingIn)
        try await waitUntil(timeout: 30) { !self.fixture.repository.hasSession() }
        guard case .LoggedOut = vm.auth else { return XCTFail("a cancelled sign-in opened the account") }
    }

    // TWIN: Android SignInDeadlineTest's cancel → new saved sign-in → recovery cases.
    @MainActor func testCancelledSavedSignInCanRetryThroughFailedReadToOfflineSession() async throws {
        try await retryAfterCancelledSavedSignIn(stalled: false, cached: true)
    }

    @MainActor func testCancelledSavedSignInCanRetryThroughTimedOutReadToOfflineSession() async throws {
        try await retryAfterCancelledSavedSignIn(stalled: true, cached: true)
    }

    @MainActor func testCancelledSavedSignInWithoutSnapshotCanRetryALiveRestoreAfterFailedRead() async throws {
        try await retryAfterCancelledSavedSignIn(stalled: false, cached: false)
    }

    @MainActor func testCancelledSavedSignInWithoutSnapshotCanRetryALiveRestoreAfterTimedOutRead() async throws {
        try await retryAfterCancelledSavedSignIn(stalled: true, cached: false)
    }

    @MainActor private func retryAfterCancelledSavedSignIn(stalled: Bool, cached: Bool) async throws {
        try await signedOut()
        vm.deadlines.signIn = 60
        RecoveryURLProtocol.route("/me", .init(delay: 120))
        vm.loginStubbed()
        // Cancel during the session read. Any earlier, the round clears up off the main actor, and its
        // wipe can land after the tokens are gone and take the snapshot seeded below with it.
        try await waitUntil(timeout: 30) { RecoveryURLProtocol.count("/me") > 0 }
        XCTAssertTrue(fixture.repository.hasSession())
        vm.cancelSignIn()
        try await waitUntil { !self.fixture.repository.hasSession() }
        guard case .LoggedOut = vm.auth else { return XCTFail("Cancel opened the abandoned account") }
        XCTAssertNil(fixture.tokens.reminderPublication.capture())

        // Seed only after cleanup, which deliberately removes the abandoned session's vault.
        if cached { fixture.seedVault() }
        vm.deadlines.session = 30 // the live Retry below is not about the deadline
        vm.deadlines.signInSessionRead = 0.5
        RecoveryURLProtocol.route("/me", stalled ? .init(delay: 120) : .init(status: 503))
        // The session read is what must run out, not the OPAQUE exchange before it. That takes about a
        // second, but an overloaded machine has needed more than 8 s: then sign in again with more time.
        // Any other way to end without a session is a failure.
        let reads = RecoveryURLProtocol.count("/me")
        for limit in [8.0, 40] where !fixture.repository.hasSession() {
            vm.deadlines.signIn = limit
            let started = Date()
            vm.loginStubbed()
            try await waitUntil(timeout: 60) { !self.vm.loggingIn }
            if !fixture.repository.hasSession() {
                XCTAssertGreaterThanOrEqual(Date().timeIntervalSince(started), limit - 0.1, "the new login failed before its limit")
                XCTAssertEqual(vm.loginError, MainViewModel.cannotReach)
                XCTAssertEqual(RecoveryURLProtocol.count("/me"), reads, "the new login lost its session")
                // A login that ran out while opening the vault takes the snapshot with it.
                if cached { fixture.seedVault() }
            }
        }
        XCTAssertTrue(fixture.repository.hasSession(), "no login answered in time: \(vm.loginError ?? "no error")")
        XCTAssertNil(vm.loginError)
        if cached {
            guard case .LoggedIn(let saved) = vm.auth else { return XCTFail("the verified new login did not open its snapshot") }
            XCTAssertEqual(saved.me.display_name, "Saved account")
            let lease = try XCTUnwrap(fixture.tokens.reminderPublication.capture())
            XCTAssertEqual(lease.scope, ReminderScope(userId: "user-1", familyId: "family-1"))
        } else {
            guard case .Loading = vm.auth else { return XCTFail("a saved login without a snapshot needs Retry") }
            XCTAssertEqual(vm.restoreError, MainViewModel.cannotReach)
            XCTAssertNil(fixture.tokens.reminderPublication.capture())
        }

        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Live account")))
        if cached {
            vm.onAppForegrounded()
            vm.retryOffline()
        } else {
            vm.deadlines.signInSessionRead = 30 // nor is this Retry
            vm.retryRestore()
        }
        try await waitUntil(timeout: 30) {
            if case .LoggedIn(let live) = self.vm.auth { return live.me.display_name == "Live account" }
            return false
        }
        XCTAssertNotNil(fixture.tokens.reminderPublication.capture(), "live Retry must adopt its notification owner")
        XCTAssertNil(vm.restoreError)
        XCTAssertFalse(vm.loggingIn)
    }

    /// review-I9#3: a round whose session read already FAILED when Cancel lands. The bound answers off
    /// the main actor and the round hops back to report it, so Cancel can run in that hop; the round
    /// then published "can't reach" and `.Loading` over the form the user had just taken back. The
    /// main actor is held from before /me answers until Cancel has run, which puts Cancel exactly in
    /// that hop. Twin: Android's structured cancellation stops the round at its next suspension.
    @MainActor func testACancelDuringAFailedSignInPublishesNoError() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/me", .init(status: 503, contentType: "text/html", body: "<h1>503</h1>", delay: 0.3))
        vm.loginStubbed()
        try await waitUntil(timeout: 30) { self.fixture.repository.hasSession() } // the POST answered and saved its tokens
        let held = Date()
        while RecoveryURLProtocol.count("/me") == 0, Date().timeIntervalSince(held) < 5 { usleep(10_000) }
        usleep(1_000_000) // /me answers its 503 at 0.3 s; the round waits here for the main actor
        vm.cancelSignIn()
        try await waitUntil(timeout: 30) { !self.fixture.repository.hasSession() }
        XCTAssertNil(vm.restoreError, "a cancelled sign-in said it could not reach DossierMD")
        XCTAssertNil(vm.loginError)
        if case .Loading = vm.auth { XCTFail("a cancelled sign-in left the app loading") }
        guard case .LoggedOut = vm.auth else { return XCTFail("a cancelled sign-in opened: \(vm.auth)") }
    }

    /// The same hop before any session was saved: the POST itself failed as Cancel landed. The round
    /// used to put "can't reach DossierMD" under the form the user had just taken back.
    @MainActor func testACancelDuringAFailedPostPublishesNoError() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/auth/opaque/login/start", .init(status: 503, contentType: "text/html", body: "<h1>503</h1>", delay: 0.3))
        vm.login("a@example.com", "password")
        try await waitUntil { RecoveryURLProtocol.count("/auth/opaque/login/start") == 1 } // the round is running
        usleep(1_000_000) // the POST answers its 503 at 0.3 s; the round waits here for the main actor
        vm.cancelSignIn()
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertNil(vm.loginError, "a cancelled sign-in said why it failed")
        XCTAssertNil(vm.restoreError)
        XCTAssertFalse(fixture.repository.hasSession())
    }

    /// Cancel landing while a failed round reads the vault: the round then opened the saved account
    /// the user had just cancelled out of (and the clear-up, finding it open, kept it). The vault
    /// read marks the app offline on the main actor, which is where Cancel is injected.
    @MainActor func testACancelDuringTheVaultReadOpensNothing() async throws {
        try await signedOut()
        fixture.seedVault()
        // Not a 404: that answer opens no saved account, so the vault would not be read.
        RecoveryURLProtocol.route("/me", .init(status: 503))
        var cancelled = false
        let cancelOnVaultRead = OfflineState.shared.$offline.sink { [weak self] offline in
            guard offline, !cancelled else { return }
            cancelled = true
            self?.vm.cancelSignIn()
        }
        defer { cancelOnVaultRead.cancel() }
        vm.loginStubbed()
        try await waitUntil { cancelled }
        try await waitUntil(timeout: 30) { !self.fixture.repository.hasSession() }
        guard case .LoggedOut = vm.auth else { return XCTFail("a cancelled sign-in opened the saved account: \(vm.auth)") }
        XCTAssertNil(vm.restoreError)
    }

    /// The 2FA step's Back abandons a verification in flight — it used to finish signing in behind
    /// the password form it returned to.
    @MainActor func testBackDuringTwofaVerifyDoesNotLogIn() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/auth/opaque/login/finish", .init(body: #"{"totp_required":true,"challenge":"challenge-1"}"#))
        RecoveryURLProtocol.route("/auth/2fa/verify", .init(delay: 1))
        vm.loginStubbed()
        try await waitUntil { self.vm.twofaChallenge == "challenge-1" && !self.vm.loggingIn }
        vm.verifyTwofa("123456")
        XCTAssertTrue(vm.loggingIn)
        vm.cancelTwofa()
        XCTAssertFalse(vm.loggingIn)
        XCTAssertNil(vm.twofaChallenge)
        try await Task.sleep(nanoseconds: 1_500_000_000) // past the verification's answer
        guard case .LoggedOut = vm.auth else { return XCTFail("Back still signed in: \(vm.auth)") }
        XCTAssertFalse(fixture.repository.hasSession())
    }

    /// The sign-in bound WAITS for its work to unwind before answering: a POST that answered as the
    /// deadline hit has saved its tokens by the time the round asks whether it did (and a Cancel's
    /// clear-up runs after that save, not before it). Work that ignores cancellation stands in for
    /// the save already under way.
    func testTheSignInBoundWaitsForItsWorkToUnwind() async throws {
        let finished = Flag()
        let started = Date()
        let value = try await MainViewModel.withUnwoundDeadline(0.1) { () -> Int in
            usleep(400_000) // deaf to cancellation, like a save in progress
            finished.set()
            return 7
        }
        XCTAssertTrue(finished.isSet, "the bound answered while its work was still running")
        XCTAssertGreaterThanOrEqual(Date().timeIntervalSince(started), 0.4)
        XCTAssertEqual(value, 7, "work that answered was discarded")
    }

    /// The bound itself: work that does give way to cancellation ends at the deadline, as nil.
    func testTheSignInBoundGivesUpAtItsDeadline() async throws {
        let started = Date()
        let value = try await MainViewModel.withUnwoundDeadline(0.2) { () -> Int in
            try await Task.sleep(nanoseconds: 30_000_000_000)
            return 7
        }
        XCTAssertNil(value)
        XCTAssertLessThan(Date().timeIntervalSince(started), 15)
    }

    /// DossierMD's own refusal still reads as a refusal — only an unreachable server says "can't
    /// reach" (a portal's HTML 401 is not a wrong password).
    @MainActor func testAWrongPasswordStillSaysWhy() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/auth/opaque/login/start", .init(status: 401, body: #"{"detail":"Invalid email or password"}"#))
        vm.login("a@example.com", "wrong")
        try await waitUntil { !self.vm.loggingIn }
        XCTAssertEqual(vm.loginError, INVALID_SIGNIN)
        RecoveryURLProtocol.route("/auth/opaque/login/start", .init(status: 401, contentType: "text/html", body: "<html>Portal</html>"))
        vm.login("a@example.com", "password")
        try await waitUntil { !self.vm.loggingIn }
        XCTAssertEqual(vm.loginError, MainViewModel.cannotReach)
    }

    // MARK: - Security review: the server-key pin check on sign-in, and a vault that stays locked

    /// An ordinary sign-in to a server with no confirmed pin used to go straight through, and
    /// `VaultCustody` then cached no epoch and sealed no grant: every family request stayed locked.
    /// Sign-in now asks for the same first-use confirmation sign-up does, sends nothing until it is
    /// given, and the vault can be unlocked afterwards. TWIN: Android SignInDeadlineTest.
    @MainActor func testSignInAsksToConfirmAnUnpinnedServerBeforeSendingAnything() async throws {
        try await signedOut()
        VaultCustody.resetPinsForTest()
        vm.loginStubbed()
        try await waitUntil { !self.vm.loggingIn }
        XCTAssertNotNil(vm.pendingServerKeyConfirmation, "an unpinned server was trusted without asking")
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 0, "sign-in was sent before the keys were confirmed")
        XCTAssertFalse(fixture.repository.hasSession())

        vm.confirmPendingServerKeyPin()
        try await waitUntil {
            if case .LoggedIn = self.vm.auth { return true }
            return false
        }
        XCTAssertNil(vm.pendingServerKeyConfirmation)
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 1)
        XCTAssertNotNil(VaultCustody.currentEpochForTest(), "the signed-in vault has no grant epoch, so it stays locked")
    }

    /// A mismatch against an existing pin is a hard refusal: no confirmation to accept, nothing sent.
    @MainActor func testSignInRefusesAServerWhoseKeysDoNotMatchThePin() async throws {
        try await signedOut()
        VaultCustody.resetPinsForTest()
        let otherIssuer = try TnoCrypto.ed25519PublicKeyFromSeed(Data((0..<32).map { UInt8($0 + 7) }))
        try VaultCustody.confirmServerKeyPin(
            origin: VaultCustody.canonicalOrigin(Network.baseURL), issuerPublicKey: otherIssuer, pubRecovery: nil
        )
        vm.loginStubbed()
        try await waitUntil { !self.vm.loggingIn }
        XCTAssertEqual(vm.loginError, VaultCustody.pinMismatchMessage)
        XCTAssertNil(vm.pendingServerKeyConfirmation, "a mismatch must not offer a way to accept it")
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 0)
        XCTAssertFalse(fixture.repository.hasSession())

        // The second factor runs the same check before it sends the code.
        vm.twofaChallenge = "fixture-challenge"
        vm.verifyTwofa("123456")
        try await waitUntil { !self.vm.loggingIn }
        XCTAssertEqual(vm.loginError, VaultCustody.pinMismatchMessage)
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/2fa/verify"), 0)
        vm.cancelTwofa()
    }

    /// ADR-0062: a sign-in mode this build does not know (unknown, blank or missing) refuses the
    /// round before any credential is sent, and raises "Update required".
    @MainActor func testSignInRefusesAServerWhoseSignInModeIsUnknown() async throws {
        try await signedOut()
        defer { ClientUpgradeState.shared.reset() }
        // The stub server's own (verifying) epoch, with only the mode changed.
        let known = #""tno_mode":"enforce""#
        XCTAssertTrue(OpaqueLoginStub.vaultEpochBody.contains("," + known))
        for mode in [#""tno_mode":"compat""#, #""tno_mode":"strict""#, #""tno_mode":"""#, #""tno_mode":null"#, nil] {
            let body = OpaqueLoginStub.vaultEpochBody.replacingOccurrences(
                of: mode == nil ? "," + known : known, with: mode ?? "")
            ClientUpgradeState.shared.reset()
            RecoveryURLProtocol.route("/auth/vault-epoch", .init(body: body))
            vm.loginStubbed()
            try await waitUntil { !self.vm.loggingIn }
            XCTAssertEqual(vm.loginError, SERVER_NEEDS_NEWER_APP, mode ?? "missing")
            try await waitUntil { ClientUpgradeState.shared.required }
            XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 0, mode ?? "missing")
        }
    }

    /// A check that cannot be completed refuses: it never falls through to the sign-in.
    @MainActor func testSignInRefusesWhenTheServerKeyCheckFails() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/auth/vault-epoch", .init(body: #"{"epoch":{}}"#))
        vm.loginStubbed()
        try await waitUntil { !self.vm.loggingIn }
        XCTAssertEqual(vm.loginError, MainViewModel.serverKeysUnverified)
        // Byte-identical with Android `PIN_UNVERIFIED_MESSAGE` and web `SERVER_KEYS_UNVERIFIED_MESSAGE`.
        XCTAssertEqual(MainViewModel.serverKeysUnverified, "Couldn't check that this is the right DossierMD server. Try again.")
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 0)

        RecoveryURLProtocol.route("/auth/vault-epoch", .init(status: 503, contentType: "text/html", body: "<h1>503</h1>"))
        vm.loginStubbed()
        try await waitUntil { !self.vm.loggingIn }
        XCTAssertEqual(vm.loginError, MainViewModel.cannotReach)
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 0)
    }

    /// A properly signed epoch that this device's clock puts outside its window is a wrong device
    /// clock: the form says to check the date and time, and the password is never used.
    /// Twin: Android `SecurityReviewCustodyTest.anEpochOutsideThisDevicesClockSaysToCheckTheDateAndTime`.
    @MainActor func testSignInSaysToCheckTheDeviceClockWhenTheEpochIsOutsideIt() async throws {
        try await signedOut()
        for offset: Int64 in [2 * 3600, -2 * 3600] {
            try OpaqueLoginStub.arm(epochOffsetSec: offset)
            vm.loginStubbed()
            try await waitUntil { !self.vm.loggingIn }
            XCTAssertEqual(vm.loginError, DEVICE_CLOCK_WRONG)
            XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 0)
            XCTAssertFalse(fixture.repository.hasSession())
        }
    }

    /// The key bundle read used to fail silently (`try?`), opening a session whose vault was locked.
    /// It now fails the sign-in on the form, and the session the round saved is given up.
    @MainActor func testAVaultThatCannotBeUnlockedFailsTheSignInOnTheForm() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/auth/vault-keys", .init(status: 400, body: #"{"detail":"no key bundle"}"#))
        vm.loginStubbed()
        try await waitUntil { !self.vm.loggingIn }
        XCTAssertEqual(vm.loginError, MainViewModel.vaultUnlockFailedCopy)
        // Byte-identical with Android `VAULT_UNLOCK_FAILED` and web `VAULT_UNLOCK_FAILED_MESSAGE`.
        XCTAssertEqual(MainViewModel.vaultUnlockFailedCopy, "Couldn't unlock your encryption keys on this device. Sign in again.")
        XCTAssertFalse(fixture.repository.hasSession(), "a session with a locked vault was kept")
        guard case .LoggedOut = vm.auth else { return XCTFail("a locked vault opened the app: \(vm.auth)") }
    }

    /// The sign-in answered, and the read of its keys ran out of time: a session without its keys opens
    /// only locked records, so it is given up and the form says why, as on Android.
    @MainActor func testASignInThatTimesOutFetchingItsKeysGivesTheSessionUp() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/auth/vault-keys", .init(delay: 30))
        vm.deadlines.signIn = 5
        vm.loginStubbed()
        try await waitUntil(timeout: 30) { !self.vm.loggingIn }

        XCTAssertEqual(RecoveryURLProtocol.count("/auth/vault-keys"), 1, "the round never reached its keys")
        XCTAssertEqual(vm.loginError, MainViewModel.cannotReach)
        XCTAssertFalse(fixture.repository.hasSession())
        guard case .LoggedOut = vm.auth else { return XCTFail("a session without its keys opened: \(vm.auth)") }
    }

    /// The same with a code: it is spent, so the round starts again from the password.
    @MainActor func testASecondStepThatTimesOutFetchingItsKeysStartsAgain() async throws {
        try await signedOut()
        RecoveryURLProtocol.route("/auth/2fa/verify", .init(body: #"{"access_token":"a","refresh_token":"r","token_type":"bearer"}"#))
        RecoveryURLProtocol.route("/auth/vault-keys", .init(delay: 30))
        vm.deadlines.signIn = 5
        VaultCustody.stashPendingTwofaMuk(Data(repeating: 7, count: 32), challenge: "fixture-challenge")
        vm.twofaChallenge = "fixture-challenge"
        vm.verifyTwofa("123456")
        try await waitUntil(timeout: 30) { !self.vm.loggingIn }

        XCTAssertEqual(RecoveryURLProtocol.count("/auth/vault-keys"), 1, "the round never reached its keys")
        XCTAssertNil(vm.twofaChallenge)
        XCTAssertEqual(vm.loginError, MainViewModel.cannotReach)
        XCTAssertFalse(fixture.repository.hasSession())
    }

    /// A wrong password is caught on the device (the server's OPAQUE answer does not verify) and
    /// reads as the sign-in refusal, not as a raw error.
    @MainActor func testAWrongPasswordCaughtOnTheDeviceSaysInvalidSignin() async throws {
        try await signedOut()
        vm.login(OpaqueLoginStub.email, "not-the-recorded-password", secretKey: OpaqueLoginStub.secretKey)
        try await waitUntil { !self.vm.loggingIn }
        XCTAssertEqual(vm.loginError, INVALID_SIGNIN)
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/finish"), 0, "an unverified answer was acknowledged")
        XCTAssertFalse(fixture.repository.hasSession())
    }
}
