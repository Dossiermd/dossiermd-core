import XCTest
import CryptoKit
@testable import DossierMD

/// `ApiService.changePassword` hands back the pair the server minted for this session.
///
/// A password change bumps `token_version`, which revokes every access and refresh token the
/// account holds, the caller's own included. The endpoint used to answer 204, so the phone kept
/// tokens that were already dead: its next 401 refreshed with a revoked refresh token, DossierMD
/// refused it (a JSON 401), and the rejection cleanup signed the user out and wiped the offline
/// vault and the unsent queue. It now answers 200 with a fresh `TokenPair`, which the caller saves.
///
/// Xcode-only like the rest of DossierMDTests (see ApiServiceAuthTests); uses its `AuthStubURLProtocol`,
/// and `RecoveryURLProtocol` (OfflineRecoveryTests) for the repository cases, which need a delayed answer.
final class ChangePasswordTests: XCTestCase {
    private let tokens = TokenStore()
    private var api: ApiService!
    private let body = ChangePasswordRequest(current_password: "old-secret", new_password: "new-secret-123")

    override func setUp() {
        AuthStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        api = ApiService(tokens: tokens, session: URLSession(configuration: config))
    }

    override func tearDown() {
        tokens.setSessionRejectionHandler(nil)
        tokens.clear()
        AuthStubURLProtocol.reset()
        RecoveryURLProtocol.reset()
    }

    /// What `/auth/change-password` answers once the password has changed: a pair minted with the
    /// bumped `token_version`.
    private static let changedPair = AuthStubURLProtocol.Reply(
        status: 200, contentType: "application/json",
        body: #"{"access_token":"pw-access","refresh_token":"pw-refresh","token_type":"bearer"}"#
    )

    func testChangePasswordReturnsThePairTheServerMinted() async throws {
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/change-password") == true { return Self.changedPair }
            return .init(status: 404, contentType: "application/json", body: #"{"detail":"Not Found"}"#)
        }

        let pair = try await api.changePassword(body)

        XCTAssertEqual(TokenPair(access_token: "pw-access", refresh_token: "pw-refresh", token_type: "bearer"), pair)
        let sent = AuthStubURLProtocol.requests
        XCTAssertEqual(["POST"], sent.map { $0.httpMethod ?? "" })
        XCTAssertEqual("Bearer old-access", sent.first?.value(forHTTPHeaderField: "Authorization"))
    }

    /// An access token that expired before the change is refreshed once and the change retried
    /// (nothing changed server-side on the 401). The pair to keep is the one change-password minted
    /// AFTER the bump — the refresh's pair carries the old `token_version` and is already dead.
    func testAnExpiredAccessTokenRefreshesOnceAndReturnsTheChangePasswordPair() async throws {
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(
                    status: 200, contentType: "application/json",
                    body: #"{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}"#
                )
            }
            if request.value(forHTTPHeaderField: "Authorization") == "Bearer new-access" { return Self.changedPair }
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
        }

        let pair = try await api.changePassword(body)

        XCTAssertEqual("pw-access", pair.access_token)
        XCTAssertEqual("pw-refresh", pair.refresh_token)
        XCTAssertEqual(1, AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"))
        XCTAssertEqual(2, AuthStubURLProtocol.count(pathSuffix: "/auth/change-password"))
    }

    /// A wrong current password is DossierMD's JSON 403. It is not a session rejection: nothing
    /// changed server-side, so the session and its tokens must stay exactly as they were.
    /// Characterization, not a pair guard: the 403 path is the same whatever the call returns on
    /// success. It pins the one failure the dialog may call "check your current one".
    func testAWrongCurrentPasswordIsAnApiErrorThatLeavesTheSessionAlone() async throws {
        AuthStubURLProtocol.respond { _ in
            .init(status: 403, contentType: "application/json", body: #"{"detail":"current password is incorrect"}"#)
        }

        do {
            _ = try await api.changePassword(body)
            XCTFail("expected an ApiError")
        } catch let error as ApiError {
            XCTAssertEqual(403, error.status)
            XCTAssertEqual("application/json", error.contentType)
        }

        XCTAssertEqual("old-access", tokens.accessToken())
        XCTAssertEqual("old-refresh", tokens.refreshToken())
        XCTAssertEqual(0, AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"))
    }

    /// A self-hosted server that predates the pair still answers 204, and it answers only AFTER it
    /// has changed the password and revoked this phone's tokens. That must reach the caller as
    /// neither a refusal (ApiError) nor an unknown outcome (URLError, DecodingError): a dialog that
    /// reads it as either tells the user the change failed, or may have, when it did not. It
    /// surfaces as its own error, so the caller can say "changed — sign in again with the new
    /// password".
    func testAServerThatPredatesThePairAnswers204AndTheCallSaysThePasswordChanged() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 204, contentType: nil, body: "") }

        do {
            _ = try await api.changePassword(body)
            XCTFail("expected PasswordChangedWithoutTokens")
        } catch is PasswordChangedWithoutTokens {
            // The password changed; only the pair is missing.
        }
    }

    /// A 2xx that is not the pair did not come from DossierMD's change-password. A self-hosted
    /// reverse-proxy auth gate (oauth2-proxy, Authelia) whose cookie lapsed redirects the POST to
    /// its sign-in page, and URLSession follows it to a 200 HTML answer. The request never
    /// reached DossierMD and the password is unchanged, so this must NOT surface as
    /// `PasswordChangedWithoutTokens`: "changed — sign in again with the new password" would send
    /// the user to sign out and then fail to sign in with a password that never took. It stays the
    /// DecodingError it is, which the caller treats as an unknown outcome, like a dropped connection.
    func testAnHtml200FromAProxyIsNotReadAsAPasswordChange() async throws {
        AuthStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "text/html", body: "<html>Sign in to continue</html>")
        }

        do {
            _ = try await api.changePassword(body)
            XCTFail("expected a DecodingError")
        } catch is PasswordChangedWithoutTokens {
            XCTFail("an HTML page is not DossierMD saying the password changed")
        } catch is DecodingError {
            // Outcome unknown.
        }
    }

    // MARK: - The credential-change fence

    /// A repository over ``RecoveryURLProtocol`` (it can delay an answer, which the race needs), with
    /// this class's token store. Records every refusal the rejection cleanup is handed.
    private func repository() -> (DossierMDRepository, RefusalLog) {
        RecoveryURLProtocol.reset()
        let api = ApiService(tokens: tokens, session: RecoveryURLProtocol.session())
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let log = RefusalLog()
        tokens.setSessionRejectionHandler { log.append($0) }
        return (repo, log)
    }

    private static let changed = #"{"access_token":"pw-access","refresh_token":"pw-refresh","token_type":"bearer"}"#
    private static let revoked = #"{"detail":{"code":"revoked","message":"Please sign in again."}}"#

    func testPolicyRefusalKeepsTheSessionVaultQueueAndOriginalTokens() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("user-1", "family-1")
        vault.write("user-1", "family-1", VaultDatasets.MEMBERS, "[]")
        RecoveryURLProtocol.reset()
        let repo = DossierMDRepository(api: ApiService(tokens: tokens, session: RecoveryURLProtocol.session()), tokens: tokens, vault: vault)
        let log = RefusalLog()
        tokens.setSessionRejectionHandler { log.append($0) }
        let queue = try XCTUnwrap(repo.offlineQueue())
        let generation = try XCTUnwrap(tokens.refreshOwner()).generation
        try await queue.enqueue(.init(idempotencyKey: "policy-queued", kind: "measurement", familyId: "family-1",
                                      pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1_788_851_100_000))
        RecoveryURLProtocol.route("/auth/change-password", .init(status: 422,
            body: #"{"detail":{"code":"password_contains_context","field":"new_password","message":"untrusted"}}"#))
        do {
            try await repo.changePassword(body)
            XCTFail("expected a policy refusal")
        } catch let error as ApiError {
            XCTAssertEqual(422, error.status)
            XCTAssertEqual(AuthMessages.PASSWORD_PREDICTABLE_MESSAGE, changePasswordFailureMessage(error))
            XCTAssertEqual("new_password", AuthMessages.passwordPolicyError(error)?.field)
        }
        XCTAssertEqual("old-access", tokens.accessToken())
        XCTAssertEqual("old-refresh", tokens.refreshToken())
        XCTAssertEqual([], log.refusals)
        XCTAssertEqual(generation, tokens.refreshOwner()?.generation)
        XCTAssertEqual(0, RecoveryURLProtocol.count("/auth/refresh"))
        XCTAssertEqual("user-1", vault.activeScope()?.user)
        XCTAssertEqual("family-1", vault.activeScope()?.family)
        XCTAssertEqual("[]", vault.read("user-1", "family-1", VaultDatasets.MEMBERS)?.json)
        let queued = await queue.snapshot()
        XCTAssertEqual(["policy-queued"], queued.map { $0.idempotencyKey })
    }

    /// The strict-mode change answers with a replacement pair too. Saving it as a new sign-in turned
    /// the app lock off.
    func testAStrictModeChangeKeepsThePinLock() async throws {
        let (repo, _) = repository()
        let pin = "246810"
        let plaintext = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
        try tokens.enablePinLock(PinLock.seal(pin, Data(plaintext.utf8)), PinLock.sealFillerDuress(), realPin: pin)
        RecoveryURLProtocol.route("/auth/strict-tno", .init(body:
            #"{"family_id":"family-1","strict_tno":true,"recovery_escrow_active":false,"has_secret_key":false,"tokens":\#(Self.changed)}"#))

        try await repo.setStrictTno(StrictTnoIn(family_id: "family-1", strict_tno: true))

        XCTAssertTrue(tokens.pinMode, "the change turned the PIN lock off")
        XCTAssertEqual("pw-access", tokens.accessToken())
        let sealed = try XCTUnwrap(tokens.pinSealedRefresh().flatMap { PinLock.open(pin, $0) })
        let record = try CredentialRecord.decodeUnlocked(String(decoding: sealed, as: UTF8.self), apiBase: Network.baseURL.absoluteString)
        XCTAssertEqual("pw-refresh", record.refresh_token)
    }

    /// Start the change, and once its POST is on the wire, send a request under the old access token.
    /// DossierMD has committed the `token_version` bump, so that request is a JSON 401, and the refresh
    /// it triggers is refused `revoked`. The change's answer is held until the request has ended, so
    /// a slow machine can't reorder them. Returns the change's task and the request's error.
    private func raceARequestAgainstTheChange(
        _ repo: DossierMDRepository, _ answer: RecoveryResponseGate, whileOpen: () -> Void = {}
    ) async throws -> (Task<Void, Error>, Error?) {
        let change = Task { try await repo.changePassword(body) }
        let end = Date().addingTimeInterval(30)
        while RecoveryURLProtocol.count("/auth/change-password") == 0, Date() < end {
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTAssertEqual(1, RecoveryURLProtocol.count("/auth/change-password"))
        var failure: Error?
        do { _ = try await repo.api.notifications("family-1") } catch { failure = error }
        whileOpen()
        answer.release()
        return (change, failure)
    }

    /// The race. Once the change commits, any request in flight under the old access token (a
    /// vault sweep, an SSE ticket, a reminder poll, a replay, a glucose ingest) gets a JSON 401, and its
    /// refresh is refused `revoked`. That rejection used to clear the tokens and run the cleanup, which
    /// wiped the vault and the unsent queue, before the change's own answer could save the new pair.
    /// While the change is open the refusal is held: the request fails as unreachable (URLError), the
    /// cleanup does not run, and the pair lands.
    func testARefusedRefreshDuringAPasswordChangeDoesNotSignOut() async throws {
        let (repo, log) = repository()
        let answer = RecoveryResponseGate()
        RecoveryURLProtocol.route("/auth/change-password", .init(body: Self.changed, gate: answer))
        RecoveryURLProtocol.route("/notifications", .init(status: 401, body: #"{"detail":"token revoked"}"#))
        RecoveryURLProtocol.route("/auth/refresh", .init(status: 401, body: Self.revoked))

        let (change, failure) = try await raceARequestAgainstTheChange(repo, answer)
        try await change.value

        XCTAssertTrue(failure is URLError, "the request should fail as unreachable, not \(String(describing: failure))")
        XCTAssertEqual([], log.refusals, "the rejection cleanup ran")
        XCTAssertEqual("pw-access", tokens.accessToken())
        XCTAssertEqual("pw-refresh", tokens.refreshToken())
    }

    /// The control: a change DossierMD refused (a JSON 403, wrong current password) committed nothing,
    /// so the refusal held while it was open was DossierMD ending this session after all. It is applied
    /// when the change ends: signed out, and the cleanup is told why.
    func testARefusedRefreshDuringAFailedPasswordChangeStillSignsOut() async throws {
        let (repo, log) = repository()
        let answer = RecoveryResponseGate()
        RecoveryURLProtocol.route("/auth/change-password", .init(
            status: 403, body: #"{"detail":"current password is incorrect"}"#, gate: answer
        ))
        RecoveryURLProtocol.route("/notifications", .init(status: 401, body: #"{"detail":"token revoked"}"#))
        RecoveryURLProtocol.route("/auth/refresh", .init(status: 401, body: Self.revoked))

        let (change, failure) = try await raceARequestAgainstTheChange(repo, answer)
        do {
            try await change.value
            XCTFail("expected the 403")
        } catch let error as ApiError {
            XCTAssertEqual(403, error.status)
        }

        XCTAssertTrue(failure is URLError, "\(String(describing: failure))")
        XCTAssertEqual([.revoked], log.refusals)
        XCTAssertNil(tokens.accessToken())
        XCTAssertNil(tokens.refreshToken())
    }

    /// A refresh that rotated the pair while the change was on the wire (same session) minted it under
    /// the old `token_version`, so it is already dead: the change's pair replaces it.
    func testARefreshPublishedMidChangeDoesNotDropThePair() async throws {
        let (repo, log) = repository()
        let answer = RecoveryResponseGate()
        RecoveryURLProtocol.route("/auth/change-password", .init(body: Self.changed, gate: answer))
        RecoveryURLProtocol.route("/notifications",
            .init(status: 401, body: #"{"detail":"token expired"}"#), .init(body: "[]"))
        RecoveryURLProtocol.route("/auth/refresh", .init(
            body: #"{"access_token":"rotated-access","refresh_token":"rotated-refresh","token_type":"bearer"}"#
        ))

        let (change, failure) = try await raceARequestAgainstTheChange(repo, answer) {
            XCTAssertEqual("rotated-access", self.tokens.accessToken())
        }
        XCTAssertNil(failure, "the rotated token should have been retried")
        try await change.value

        XCTAssertEqual("pw-access", tokens.accessToken())
        XCTAssertEqual("pw-refresh", tokens.refreshToken())
        XCTAssertEqual([], log.refusals)
    }

    /// One change at a time. The dialog can be dismissed and reopened while a change is still on the
    /// wire; a second change started then used to reset the first's fence and, failing, apply a
    /// refusal the first's pair was about to make stale — signing out and wiping the vault and the
    /// unsent queue. The second now waits for the first to end. Twin: Android `changePasswordLock`.
    func testASecondChangeWaitsForTheFirstToEnd() async throws {
        let (repo, log) = repository()
        RecoveryURLProtocol.route("/auth/change-password",
            .init(body: Self.changed, delay: 0.5), .init(body: Self.changed, delay: 0.5))

        let first = Task { try await repo.changePassword(body) }
        let end = Date().addingTimeInterval(30)
        while RecoveryURLProtocol.count("/auth/change-password") == 0, Date() < end {
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        let second = Task { try await repo.changePassword(body) }
        try await Task.sleep(nanoseconds: 200_000_000)
        XCTAssertEqual(1, RecoveryURLProtocol.count("/auth/change-password"),
                       "the second change went out while the first was still open")

        try await first.value
        try await second.value
        XCTAssertEqual(2, RecoveryURLProtocol.count("/auth/change-password"))
        XCTAssertEqual([], log.refusals)
        XCTAssertEqual("pw-refresh", tokens.refreshToken())
    }

    /// An older server's 204 reaches the dialog as "changed, sign in again", through the repository.
    func testAnOldServers204SaysThePasswordChanged() async throws {
        let (repo, _) = repository()
        RecoveryURLProtocol.route("/auth/change-password", .init(status: 204, contentType: nil, body: ""))

        do {
            try await repo.changePassword(body)
            XCTFail("expected PasswordChangedWithoutTokens")
        } catch {
            XCTAssertTrue(error is PasswordChangedWithoutTokens, "\(error)")
            XCTAssertEqual("Your password was changed. Sign in again with your new password.", changePasswordFailureMessage(error))
        }
    }

    /// The change is bounded (a form write): a stalled answer gives up, as a transport failure, which the
    /// dialog reports as an unknown outcome, never as a wrong current password.
    func testAStalledChangeIsAnUnknownOutcome() async throws {
        let (repo, _) = repository()
        RecoveryURLProtocol.route("/auth/change-password", .init(body: Self.changed, delay: 30))
        RecoveryURLProtocol.route("/auth/refresh", .init(failure: .notConnectedToInternet))
        let started = Date()

        do {
            try await repo.changePassword(body, deadline: 0.3)
            XCTFail("expected a timeout")
        } catch let error as URLError {
            XCTAssertEqual(.timedOut, error.code)
            XCTAssertLessThan(Date().timeIntervalSince(started), 15)
            XCTAssertTrue(changePasswordFailureMessage(error).hasPrefix("We couldn't confirm the change."))
        }
        XCTAssertEqual("old-access", tokens.accessToken())
    }
}

/// The refusals the rejection handler was handed, in order.
private final class RefusalLog: @unchecked Sendable {
    private let lock = NSLock()
    private var seen: [RefreshRefusal] = []
    func append(_ refusal: RefreshRefusal) { lock.lock(); seen.append(refusal); lock.unlock() }
    var refusals: [RefreshRefusal] { lock.lock(); defer { lock.unlock() }; return seen }
}
