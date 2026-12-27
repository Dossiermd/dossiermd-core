import XCTest
@testable import DossierMD

/// The repository's session reads under a bad network.
///
/// - `refreshAccess` decides whether an unlock signs the user out — and a sign-out wipes the vault
///   and the unsent queue. Only DossierMD's own JSON 401/403 may say `.rejected`; a captive portal's,
///   a WAF's or a reverse-proxy auth gate's HTML 401/403 is "offline". Twin: Android `refreshAccess`.
/// - `loadSession(callDeadline:)` bounds each of its three reads on its own: one budget round all
///   three could never be met on a link where every round trip takes seconds, though each answered.
final class RefreshAccessTests: XCTestCase {
    private var tokens: TokenStore!
    private var repo: DossierMDRepository!
    /// These tests judge an answer, not the wait. The first request in a test process has taken
    /// over 8 s on a busy simulator, and the default 4 s would end it as offline.
    private let answerDeadline = OfflinePolicy.readDeadline

    override func setUp() {
        RepoStubURLProtocol.reset()
        tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
    }

    override func tearDown() {
        tokens?.clear()
        RepoStubURLProtocol.reset()
    }

    // MARK: - Only DossierMD ends the session

    // TWIN: Android RefreshAccessRejectionTest. A checked Retry must recover the journal
    // before asking its owner to rotate, including a live unlock without access.
    func testRefreshRevalidatesAnUnreadableCredentialOwner() async throws {
        for refreshOnly in [false, true] {
            let pair = TokenPair(access_token: "access", refresh_token: "refresh")
            if refreshOnly { try NativeRefreshFixtures.saveRefreshOnly(tokens, pair: pair) }
            else { try tokens.save(pair) }
            tokens.beforeCredentialRead = { throw CredentialStorageError() }
            XCTAssertEqual(tokens.credentialState(), .unavailable)
            let unavailable = await repo.refreshAccess(deadline: answerDeadline)
            XCTAssertEqual(unavailable, .offline)
            tokens.beforeCredentialRead = {}
            RepoStubURLProtocol.respond { _ in
                .init(status: 200, contentType: "application/json",
                      body: #"{"access_token":"fresh-access","refresh_token":"fresh-refresh","token_type":"bearer"}"#)
            }
            let outcome = await repo.refreshAccess(deadline: answerDeadline)
            XCTAssertEqual(outcome, .ok)
            XCTAssertTrue(tokens.accessToken() == "fresh-access")
            XCTAssertFalse(tokens.isCurrentRejection())
        }
    }

    func testAnHtml403OnTheRefreshIsOfflineNotRejected() async {
        RepoStubURLProtocol.respond { _ in .init(status: 403, contentType: "text/html", body: "<html>Access denied</html>") }

        let outcome = await repo.refreshAccess(deadline: answerDeadline)

        XCTAssertEqual(outcome, .offline, "an appliance's 403 would have signed the user out and wiped the queue")
        XCTAssertEqual(tokens.refreshToken(), "refresh")
    }

    func testAnHtml401FromAProxyAuthGateIsOffline() async {
        RepoStubURLProtocol.respond { _ in .init(status: 401, contentType: "text/html; charset=utf-8", body: "<html>Sign in</html>") }

        let outcome = await repo.refreshAccess(deadline: answerDeadline)

        XCTAssertEqual(outcome, .offline)
    }

    /// Control: DossierMD refusing the refresh token still ends the session.
    func testAJson401FromDossierMDIsRejected() async {
        RepoStubURLProtocol.respond { _ in
            .init(status: 401, contentType: "application/json", body: #"{"detail":"invalid refresh token"}"#)
        }

        let outcome = await repo.refreshAccess(deadline: answerDeadline)

        XCTAssertEqual(outcome, .rejected)
    }

    // MARK: - Held on refresh_expired

    /// A refresh token that merely aged out is `.expired`, not `.rejected`: the unlock and the
    /// recovery loop then hold the offline data for the same user's next sign-in instead of wiping
    /// it. Twin: Android `RefreshAccessRejectionTest.anExpiredRefreshIsExpiredNotRejected`.
    func testAnExpiredRefreshIsExpiredNotRejected() async {
        RepoStubURLProtocol.respond { _ in
            .init(status: 401, contentType: "application/json",
                  body: #"{"detail":{"code":"refresh_expired","message":"Please sign in again."}}"#)
        }

        let outcome = await repo.refreshAccess(deadline: answerDeadline)

        XCTAssertEqual(outcome, .expired)
    }

    /// Every other code still signs out and wipes — the backend answers `revoked` for a token from
    /// before a password change even once it has expired.
    func testARevokedExpiredTokenIsRejected() async {
        RepoStubURLProtocol.respond { _ in
            .init(status: 401, contentType: "application/json",
                  body: #"{"detail":{"code":"revoked","message":"Please sign in again."}}"#)
        }

        let outcome = await repo.refreshAccess(deadline: answerDeadline)

        XCTAssertEqual(outcome, .rejected)
    }

    func testRepositoryRefusalDuringCredentialChangeKeepsTheFence() async throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        RepoStubURLProtocol.respond { _ in .init(status: 401, contentType: "application/json",
            body: #"{"detail":{"code":"revoked","message":"sign in again"}}"#) }
        let outcome = await repo.refreshAccess(deadline: answerDeadline)
        XCTAssertEqual(outcome, .offline)
        XCTAssertEqual(tokens.refreshToken(), "refresh")
        let published = try await tokens.publishCredentialPair(before: owner,
            pair: TokenPair(access_token: "changed-access", refresh_token: "changed-refresh", token_type: "bearer"))
        XCTAssertTrue(published)
        tokens.endCredentialChange(owner, published: true)
        XCTAssertEqual(tokens.refreshToken(), "changed-refresh")
        XCTAssertFalse(tokens.isCurrentRejection())
    }

    func testUnlockDeadlineLeavesTheSharedReadFlightRunning() async {
        AuthStubURLProtocol.reset()
        defer { AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration), refreshDeadline: 1)
        let repository = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(status: 429, contentType: "application/json", body: "{}",
                    headers: ["Retry-After": "120"], delay: 0.2)
            }
            return .init(status: 401, contentType: "application/json", body: "{}")
        }
        let read = Task { () -> AuthRetry? in
            do { _ = try await api.me(); return nil }
            catch { return authRetry(error) }
        }
        let outcome = await repository.refreshAccess(deadline: 0.03)
        XCTAssertEqual(outcome, .offline)
        let retry = await read.value
        XCTAssertNotNil(retry, "the short unlock waiter must not cancel the shared POST")
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        XCTAssertEqual(tokens.refreshToken(), "refresh")
    }

    func testRepositoryLedRefreshUsesAnIndependentURLSession() async throws {
        try await refreshWithInvalidatedMainSession(repositoryLed: true)
    }

    func testAuthenticatedRefreshUsesAnIndependentURLSession() async throws {
        try await refreshWithInvalidatedMainSession(repositoryLed: false)
    }

    private func refreshWithInvalidatedMainSession(repositoryLed: Bool) async throws {
        AuthStubURLProtocol.reset()
        defer { AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let main = URLSession(configuration: configuration)
        let api = ApiService(tokens: tokens, session: main)
        let repository = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        AuthStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json",
            body: #"{"access_token":"fresh-access","refresh_token":"fresh-refresh","token_type":"bearer"}"#) }
        // Neither entry point may depend on the main session's connections or lifetime.
        main.invalidateAndCancel()
        if repositoryLed {
            let restored = await repository.refreshAccess(deadline: answerDeadline)
            XCTAssertEqual(restored, .ok)
        } else {
            let refreshed = try await api.refreshOwned(XCTUnwrap(tokens.refreshOwner()))
            XCTAssertEqual(refreshed, .refreshed("fresh-access"))
        }
        XCTAssertEqual(tokens.accessToken(), "fresh-access")
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
    }

    func testRepositoryPublicationHandoffIsConsumedOnce() async throws {
        try await publicationHandoff(credentialFence: false)
    }

    func testCredentialChangeCannotReuseAnEarlierRefreshPublication() async throws {
        try await publicationHandoff(credentialFence: true)
    }

    private func publicationHandoff(credentialFence: Bool) async throws {
        AuthStubURLProtocol.reset()
        defer { AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration))
        let repository = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        var posts = 0
        AuthStubURLProtocol.respond { _ in
            posts += 1
            return .init(status: 200, contentType: "application/json",
                body: "{\"access_token\":\"fresh-\(posts)-access\",\"refresh_token\":\"fresh-\(posts)-refresh\",\"token_type\":\"bearer\"}")
        }
        let first = try await api.refreshOwned(XCTUnwrap(tokens.refreshOwner()))
        XCTAssertEqual(first, .refreshed("fresh-1-access"))
        let published = try XCTUnwrap(tokens.refreshOwner())
        if credentialFence {
            tokens.beginCredentialChange(published)
            tokens.endCredentialChange(published, published: false)
        } else {
            let handoff = await repository.refreshAccess(deadline: answerDeadline)
            XCTAssertEqual(handoff, .ok)
            XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        }
        let refreshed = await repository.refreshAccess(deadline: answerDeadline)
        XCTAssertEqual(refreshed, .ok)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 2)
        XCTAssertEqual(tokens.accessToken(), "fresh-2-access")
    }

    func testRepositoryReusesPublishedAccessButANew401AndANewLoginRefreshAgain() async throws {
        AuthStubURLProtocol.reset()
        defer { AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration))
        let repository = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        var posts = 0
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                posts += 1
                let number = posts
                return .init(status: 200, contentType: "application/json",
                    body: "{\"access_token\":\"fresh-\(number)-access\",\"refresh_token\":\"fresh-\(number)-refresh\",\"token_type\":\"bearer\"}")
            }
            if request.value(forHTTPHeaderField: "Authorization") == "Bearer fresh-2-access" {
                return .init(status: 200, contentType: "application/json", body: Self.meJson)
            }
            return .init(status: 401, contentType: "application/json", body: "{}")
        }
        let first = try await api.refreshOwned(XCTUnwrap(tokens.refreshOwner()))
        XCTAssertEqual(first, .refreshed("fresh-1-access"))
        // Restore arrives after publication, rather than while the POST is still running.
        let restored = await repository.refreshAccess(deadline: answerDeadline)
        XCTAssertEqual(restored, .ok)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        _ = try await api.me()
        let restoredAgain = await repository.refreshAccess(deadline: answerDeadline)
        XCTAssertEqual(restoredAgain, .ok)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 2)
        try! tokens.save(TokenPair(access_token: "fresh-2-access", refresh_token: "fresh-2-refresh", token_type: "bearer"))
        let newLogin = await repository.refreshAccess(deadline: answerDeadline)
        XCTAssertEqual(newLogin, .ok)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 3)
    }

    // MARK: - A budget per round trip

    private static let meJson =
        #"{"id":"user-1","email":"ada@example.com","display_name":"Ada","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#

    private static func sessionReply(_ request: URLRequest, delay: TimeInterval) -> RepoStubURLProtocol.Reply {
        let path = request.url?.path ?? ""
        let body = path.hasSuffix("/me") ? meJson : path.hasSuffix("/members") ? "[]" : "{}"
        return .init(status: 200, contentType: "application/json", body: body, delay: delay)
    }

    /// Three reads of 1.2 s each under a 3 s bound per read: each answers inside its own deadline,
    /// so the session loads although the three together take longer than one read's budget. The gap
    /// between the two is wide because a busy test machine can hold one read up for a second.
    func testEachSessionReadGetsItsOwnDeadline() async throws {
        RepoStubURLProtocol.respond { Self.sessionReply($0, delay: 1.2) }

        let started = Date()
        let session = try await repo.loadSession(refreshVault: false, applyPreferences: false, callDeadline: 3)

        XCTAssertEqual(session.activeFamilyId, "family-1")
        XCTAssertGreaterThan(Date().timeIntervalSince(started), 3, "the reads were not sequential, so this proves nothing")
    }

    /// A read that stalls gives up at its own deadline with a transport failure — which the vault and
    /// the recovery loop read as "could not reach", never as the caller's own cancellation.
    func testAStalledSessionReadGivesUpAtItsOwnDeadline() async throws {
        RepoStubURLProtocol.respond { Self.sessionReply($0, delay: 30) }

        let started = Date()
        do {
            _ = try await repo.loadSession(refreshVault: false, applyPreferences: false, callDeadline: 0.3)
            XCTFail("a stalled /me must not load a session")
        } catch {
            XCTAssertEqual((error as? URLError)?.code, .timedOut)
            XCTAssertTrue(OfflinePolicy.isUnreachable(error))
        }
        XCTAssertLessThan(Date().timeIntervalSince(started), 15)
    }
}
