import XCTest
@testable import DossierMD

/// A held change on a new device is DossierMD's own JSON 403, the exact shape
/// that ends a session on `/auth/refresh`. Every held route must leave the session, the tokens, the
/// offline vault and the queue exactly as they were, and say `detail.message`.
/// TWIN: android SecurityHoldSessionTest.kt.
final class SecurityHoldSessionTests: XCTestCase {
    private var fixture: VMFixture!
    private let message = "For your safety, this change is available 42 minutes after signing in on a new device."
    private var hold: String {
        #"{"detail":{"code":"security_hold","message":"\#(message)","retry_after_seconds":2520}}"#
    }
    private let entry = OfflineQueue.PendingWrite(idempotencyKey: "held-key-1", kind: "measurement", familyId: "family-1",
        pathSuffix: "measurements", bodyJson: #"{"member_id":"m","metric_type":"weight","value":71}"#,
        capturedAtEpochMs: 1_788_851_100_000)

    override func setUp() async throws {
        await MainActor.run {
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
        fixture = VMFixture.make()
        try! fixture.tokens.save(TokenPair(access_token: "access-1", refresh_token: "refresh-1", token_type: "bearer"))
        fixture.seedVault()
        try await fixture.vault.queue("user-1").enqueue(entry)
        for path in ["/auth/change-email", "/auth/2fa/setup", "/auth/2fa/disable", "/auth/2fa/enable",
                     "/me/api-tokens", "/units/family-1/recovery-phrase"] {
            RecoveryURLProtocol.route(path, .init(status: 403, body: hold))
        }
    }

    override func tearDown() async throws {
        await MainActor.run {
            fixture?.tearDown()
            OfflineState.shared.markOnline()
            RecoveryURLProtocol.reset()
        }
    }

    private func held(_ call: () async throws -> Void, line: UInt = #line) async throws {
        var failure: Error?
        do { try await call() } catch { failure = error }
        let error = try XCTUnwrap(failure, line: line)
        XCTAssertEqual(securityHoldMessage(error), message, line: line)
        XCTAssertTrue(OfflinePolicy.isSecurityHold(error), line: line)
        XCTAssertFalse(OfflinePolicy.isSessionRejected(error), "a hold is about the change, not the session", line: line)
        XCTAssertFalse(OfflinePolicy.isUnreachable(error), "DossierMD answered: nothing queues and no vault answers", line: line)
        XCTAssertEqual(fixture.tokens.accessToken(), "access-1", line: line)
        XCTAssertEqual(fixture.tokens.refreshToken(), "refresh-1", line: line)
        XCTAssertEqual(fixture.vault.activeScope()?.user, "user-1", line: line)
        let queued = await fixture.repository.offlineQueue()?.snapshot() ?? []
        XCTAssertEqual(queued.map(\.idempotencyKey), [entry.idempotencyKey], line: line)
    }

    func testEveryHeldRouteLeavesTheSessionVaultAndQueueAlone() async throws {
        let repo = fixture.repository
        repo.api.provingPasswords()
        try await held { _ = try await repo.api.changeEmail(ChangeEmailRequest(new_email: "new@example.test", current_password: "")) }
        try await held { _ = try await repo.twofaSetup(TwoFASetupRequest(current_password: "pw")) }
        try await held { try await repo.twofaDisable(TwoFACodeRequest(code: "123456", current_password: "pw")) }
        // The recovery-code reissue: 2fa/enable on an account that already has TOTP.
        try await held { _ = try await repo.twofaEnable(TwoFAEnableRequest(code: "123456", current_password: "pw")) }
        try await held { _ = try await repo.createApiToken(ApiTokenCreate(name: "Dashboard", current_password: "pw")) }
        try await held { _ = try await repo.api.reissueRecoveryPhrase("family-1", RecoveryReissueRequest(password: "pw")) }
    }
}
