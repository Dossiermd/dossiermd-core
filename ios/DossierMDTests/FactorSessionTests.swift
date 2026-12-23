import XCTest
@testable import DossierMD

/// A factor change's nested replacement session publishes through the same
/// credential-change fence as a password change. TWIN: Android data/FactorSessionTest.kt; web
/// api.test.ts "factor changes publish the nested session". Xcode-only like the rest of
/// DossierMDTests; uses `RecoveryURLProtocol` (OfflineRecoveryTests) for routed answers.
final class FactorSessionTests: XCTestCase {
    private var tokens: TokenStore!

    override func setUp() {
        tokens = TokenStore(apiBase: { NativeRefreshFixtures.BASE })
        tokens.clear()
        RecoveryURLProtocol.reset()
    }

    override func tearDown() {
        tokens.setSessionRejectionHandler(nil)
        tokens.clear()
        RecoveryURLProtocol.reset()
    }

    private func repository() -> DossierMDRepository {
        DossierMDRepository(api: ApiService(tokens: tokens, session: RecoveryURLProtocol.session()), tokens: tokens)
    }

    private static let replacement = #"{"access_token":"factor-access","refresh_token":"\#(NativeRefreshFixtures.R1)","token_type":"bearer","session_id":"\#(NativeRefreshFixtures.OTHER_SID)","refresh_generation":0,"session_expires_at":"\#(NativeRefreshFixtures.ABSOLUTE)","idle_expires_at":"\#(NativeRefreshFixtures.IDLE)","transport":"native"}"#

    func testEnablePublishesTheNestedSessionBeforeReturningCodesAndGeneration() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let signedIn = try XCTUnwrap(tokens.refreshOwner()).generation
        RecoveryURLProtocol.route("/auth/2fa/enable", .init(
            body: #"{"recovery_codes":["rc-one"],"recovery_generation":"g2","session":\#(Self.replacement)}"#))
        let enabled = try await repository().twofaEnable(TwoFAEnableRequest(code: "123456", current_password: "pw"))
        let out = try XCTUnwrap(enabled)
        XCTAssertEqual(["rc-one"], out.recovery_codes)
        XCTAssertEqual("g2", out.recovery_generation)
        let owner = try XCTUnwrap(tokens.refreshOwner())
        XCTAssertEqual(signedIn, owner.generation, "the same login goes on")
        XCTAssertEqual(NativeRefreshFixtures.OTHER_SID, owner.sessionId)
        XCTAssertEqual(0, owner.refreshGeneration)
        XCTAssertEqual("factor-access", tokens.accessToken())
        XCTAssertEqual(1, RecoveryURLProtocol.count("/auth/2fa/enable"))
    }

    func testAnOpaqueLoginNeverAcceptsASessionlessAnswer() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let before = try XCTUnwrap(tokens.refreshOwner())
        RecoveryURLProtocol.route("/auth/2fa/enable", .init(body: #"{"recovery_codes":["rc-one"],"recovery_generation":"g2"}"#))
        do {
            _ = try await repository().twofaEnable(TwoFAEnableRequest(code: "123456", current_password: "pw"))
            XCTFail("a session-less answer on an opaque login is outcome-unknown")
        } catch is URLError {}
        XCTAssertEqual(before.sessionId, tokens.refreshOwner()?.sessionId)
        XCTAssertEqual(before.refreshGeneration, tokens.refreshOwner()?.refreshGeneration)
        XCTAssertEqual(1, RecoveryURLProtocol.count("/auth/2fa/enable"), "not retried")
    }

    func testALegacyLoginAcceptsAPrepareServersSessionlessAnswers() async throws {
        try tokens.save(NativeRefreshFixtures.legacyPair())
        RecoveryURLProtocol.route("/auth/2fa/enable", .init(body: #"{"recovery_codes":["rc-one"],"recovery_generation":"g2"}"#))
        RecoveryURLProtocol.route("/auth/2fa/disable", .init(status: 204, body: ""))
        let repo = repository()
        let enabled = try await repo.twofaEnable(TwoFAEnableRequest(code: "123456", current_password: "pw"))
        let out = try XCTUnwrap(enabled)
        XCTAssertEqual("g2", out.recovery_generation)
        try await repo.twofaDisable(TwoFACodeRequest(code: "123456", current_password: "pw"))
        XCTAssertEqual(NativeRefreshFixtures.legacyPair().refresh_token, tokens.refreshToken())
    }

    /// A prepare server's first enable ends every session and answers a plain JWT pair as
    /// `session`; a legacy login publishes it through the fence and goes on with it.
    func testALegacyLoginPublishesAPrepareServersPlainPairOnEnable() async throws {
        try tokens.save(NativeRefreshFixtures.legacyPair())
        let signedIn = try XCTUnwrap(tokens.refreshOwner()).generation
        RecoveryURLProtocol.route("/auth/2fa/enable", .init(
            body: #"{"recovery_codes":["rc-one"],"recovery_generation":"g2","session":{"access_token":"prepare-access","refresh_token":"prepare.legacy.refresh","token_type":"bearer"}}"#))
        let enabled = try await repository().twofaEnable(TwoFAEnableRequest(code: "123456", current_password: "pw"))
        let out = try XCTUnwrap(enabled)
        XCTAssertEqual("g2", out.recovery_generation)
        let owner = try XCTUnwrap(tokens.refreshOwner())
        XCTAssertEqual(signedIn, owner.generation, "the same login goes on")
        XCTAssertNil(owner.sessionId)
        XCTAssertEqual("prepare-access", tokens.accessToken())
        XCTAssertEqual("prepare.legacy.refresh", tokens.refreshToken())
        XCTAssertEqual(1, RecoveryURLProtocol.count("/auth/2fa/enable"), "not retried")
    }

    func testDisablePublishesItsReplacement() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        RecoveryURLProtocol.route("/auth/2fa/disable", .init(body: #"{"session":\#(Self.replacement)}"#))
        try await repository().twofaDisable(TwoFACodeRequest(code: "123456", current_password: "pw"))
        XCTAssertEqual(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
    }

    /// A change whose caller stopped waiting while it queued (its form
    /// deadline already said "unconfirmed") is never sent later. TWIN: Android
    /// `credentialChangeLock.withLock`, whose wait is cancellable.
    func testAChangeAbandonedWhileQueuedIsNeverSent() async throws {
        let repo = repository()
        let gate = Gate()
        let sent = Counter()
        let first = Task { try await repo.runCredentialChange { await gate.wait(); return 1 } }
        while await gate.waiting == 0 { await Task.yield() }
        // Like production's bounded form write: the deadline race releases the caller (nil) and
        // cancels its worker, which abandons the queued change before the first one ends.
        let second = try await OfflinePolicy.withDeadline(0.2) {
            try await repo.runCredentialChange { await sent.bump(); return 2 }
        }
        XCTAssertNil(second, "the caller is released at its deadline, not when its turn comes")
        await gate.open()
        let one = try await first.value
        XCTAssertEqual(1, one)
        let three = try await repo.runCredentialChange { 3 }
        XCTAssertEqual(3, three, "an abandoned change does not block the next one")
        let count = await sent.value
        XCTAssertEqual(0, count, "the abandoned change was never sent")
    }

    private actor Gate {
        private(set) var waiting = 0
        private var continuations: [CheckedContinuation<Void, Never>] = []
        private var isOpen = false
        func wait() async {
            if isOpen { return }
            waiting += 1
            await withCheckedContinuation { continuations.append($0) }
        }
        func open() {
            isOpen = true
            continuations.forEach { $0.resume() }
            continuations = []
        }
    }

    private actor Counter {
        private(set) var value = 0
        func bump() { value += 1 }
    }
}
