import CryptoKit
import XCTest
@testable import DossierMD

/// ApiService's bearer + refresh-retry machinery and the `ApiError` contract.
///
/// `streamRequest` and `replayQuickLog` called a zero-argument `refreshTokens()` that an earlier
/// change removed — the app did not compile, and the quick-log replay's 401 retry was dead code. Both now
/// capture a `TokenStore.RefreshOwner` before sending and refresh through the same owner-checked
/// single-flight path as `execute`, so an access token that expires while a queued write waits is
/// refreshed once and the write retried once with the new bearer.
///
/// A refresh that could not reach DossierMD used to hand back the original JSON 401, which
/// every caller reads as "DossierMD answered" — no vault read, no quick-log capture. It now fails
/// as a transport error. Also here, because they use the same stub: the replay's content type
/// (the 2xx receipt rule's input) and the long first-byte wait on the backup and archive downloads.
final class ApiServiceAuthTests: XCTestCase {
    private let tokens = TokenStore(apiBase: { "http://localhost/" })
    private var api: ApiService!

    override func setUp() {
        AuthStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
    }

    override func tearDown() {
        tokens.clear()
        AuthStubURLProtocol.reset()
    }

    /// The server's view of the bearer: the old access token has expired (JSON 401, a genuine API
    /// answer), `/auth/refresh` mints a new pair, and the new access token is accepted.
    private func expireTheOldAccessToken(accepted: AuthStubURLProtocol.Reply) {
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(
                    status: 200, contentType: "application/json",
                    body: #"{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}"#
                )
            }
            if request.value(forHTTPHeaderField: "Authorization") == "Bearer new-access" { return accepted }
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
        }
    }

    // TWIN: TokenRefreshOwnershipTest.unreadableCredentialsBeforeRequestAreUnreachable.
    func testUnreadableCredentialsBeforeRequestAreUnreachable() async throws {
        tokens.beforeCredentialRead = { throw CredentialStorageError() }
        defer { tokens.beforeCredentialRead = {} }
        do { _ = try await api.me(); XCTFail("unreadable credentials reached network") }
        catch { XCTAssertTrue(OfflinePolicy.isTransportFailure(error)) }
        XCTAssertTrue(AuthStubURLProtocol.requests.isEmpty)
        XCTAssertFalse(tokens.isCurrentRejection())
    }

    // TWIN: TokenRefreshOwnershipTest.unreadableOwnerOn401IsUnreachableBeforeAndAfterRefresh.
    func testUnreadableOwnerOn401IsUnreachableBeforeAndAfterRefresh() async throws {
        for phase in ["beforeRefresh", "afterUnavailable", "afterRefused"] {
            let afterRefresh = phase != "beforeRefresh"
            tokens.beforeCredentialRead = {}
            try tokens.save(TokenPair(access_token: "old-access", refresh_token: "old-refresh"))
            let before = KeychainStore.readCredential(account: "native_credentials_v1")
            AuthStubURLProtocol.reset()
            AuthStubURLProtocol.respond { [self] request in
                let refresh = request.url?.path.hasSuffix("/auth/refresh") == true
                if refresh || !afterRefresh { tokens.beforeCredentialRead = { throw CredentialStorageError() } }
                let status = refresh && phase != "afterRefused" ? 503 : 401
                return .init(status: status, contentType: "application/json", body: #"{"detail":{"code":"revoked"}}"#)
            }
            do { _ = try await api.me(); XCTFail("unreadable owner surfaced the original 401") }
            catch { XCTAssertTrue(OfflinePolicy.isTransportFailure(error)) }
            XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), afterRefresh ? 1 : 0)
            XCTAssertFalse(tokens.isCurrentRejection())
            // A refresh first stores the id it will be retried under; without one nothing is written.
            if !afterRefresh { XCTAssertTrue(KeychainStore.readCredential(account: "native_credentials_v1") == before) }
            tokens.beforeCredentialRead = {}
            // A failed read holds the owner back until the stored record is checked again.
            guard case .present = tokens.credentialState() else { return XCTFail("the readable session did not come back") }
            XCTAssertEqual(tokens.refreshToken(), "old-refresh")
            XCTAssertEqual(tokens.hasPendingRefresh(), afterRefresh)
        }
    }

    func testReplayRetriesOnceAfterA401WithTheRefreshedToken() async throws {
        expireTheOldAccessToken(accepted: .init(
            status: 201, contentType: "application/json", body: #"{"id":"m-1","idempotent_replay":false}"#
        ))

        let (status, contentType) = try await api.replayQuickLog(
            "family-1", "measurements", "key-1", Data(#"{"value":1}"#.utf8)
        )

        XCTAssertEqual(201, status)
        XCTAssertEqual("application/json", contentType)
        XCTAssertEqual(1, AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"))
        let writes = AuthStubURLProtocol.requests.filter { $0.url?.path.hasSuffix("/families/family-1/measurements") == true }
        XCTAssertEqual(
            ["Bearer old-access", "Bearer new-access"],
            writes.map { $0.value(forHTTPHeaderField: "Authorization") ?? "" }
        )
        // The retry is the SAME write: it must carry the same key or the server would store it twice.
        XCTAssertEqual(["key-1", "key-1"], writes.map { $0.value(forHTTPHeaderField: "Idempotency-Key") ?? "" })
        XCTAssertEqual("new-access", tokens.accessToken())
    }

    func testAStreamRequestRetriesWithTheRefreshedToken() async throws {
        expireTheOldAccessToken(accepted: .init(
            status: 200, contentType: "text/event-stream", body: "data: {\"type\":\"done\"}\n\n"
        ))

        let bytes = try await api.assistantChatStream("family-1", AssistantChatRequest(question: "How am I?"))
        var lines: [String] = []
        for try await line in bytes.lines where !line.isEmpty { lines.append(line) }

        XCTAssertEqual(["data: {\"type\":\"done\"}"], lines)
        XCTAssertEqual(1, AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"))
        let streams = AuthStubURLProtocol.requests.filter { $0.url?.path.hasSuffix("/assistant/chat/stream") == true }
        XCTAssertEqual(
            ["Bearer old-access", "Bearer new-access"],
            streams.map { $0.value(forHTTPHeaderField: "Authorization") ?? "" }
        )
    }

    /// The access token expired — a JSON 401, DossierMD speaking — and then the refresh got no answer
    /// from DossierMD: no network, a proxy's 503, or a captive portal's HTML 403. Throwing that first
    /// 401 told the caller DossierMD had answered, which `OfflinePolicy.isUnreachable` refuses, so a
    /// vaulted read skipped the snapshot and a quick-log was refused instead of queued — on every
    /// access-token expiry over a flaky link. It must fail as offline, with the session untouched.
    func testAnOfflineRefreshSurfacesAsTransportNotAs401() async throws {
        let refreshAnswers: [AuthStubURLProtocol.Reply] = [
            .init(status: 0, contentType: nil, body: "", error: URLError(.notConnectedToInternet)),
            .init(status: 503, contentType: "text/html", body: "<html>Service Unavailable</html>"),
            .init(status: 403, contentType: "text/html; charset=utf-8", body: "<html>Sign in to the Wi-Fi</html>"),
        ]
        for refresh in refreshAnswers {
            AuthStubURLProtocol.respond { request in
                if request.url?.path.hasSuffix("/auth/refresh") == true { return refresh }
                return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
            }
            do {
                _ = try await api.me()
                XCTFail("expected a transport failure when the refresh answered \(refresh.status)")
            } catch {
                XCTAssertTrue(error is URLError, "refresh \(refresh.status): got \(error)")
                XCTAssertTrue(OfflinePolicy.isUnreachable(error), "refresh \(refresh.status)")
            }
            XCTAssertEqual("old-access", tokens.accessToken(), "refresh \(refresh.status)")
            XCTAssertEqual("old-refresh", tokens.refreshToken(), "refresh \(refresh.status)")
        }
    }

    /// Control for the one refresh answer that DOES end the session: DossierMD's own JSON refusal.
    /// The caller still sees the original JSON 401, so it signs out rather than going offline.
    func testAJsonRefusalOfTheRefreshEndsTheSessionWithTheOriginal401() async throws {
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(status: 401, contentType: "application/json",
                             body: #"{"detail":{"code":"revoked","message":"session expired, please sign in again"}}"#)
            }
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
        }
        do {
            _ = try await api.me()
            XCTFail("expected the original 401")
        } catch let error as ApiError {
            XCTAssertEqual(401, error.status)
            XCTAssertEqual("token expired", error.detail)
            XCTAssertTrue(OfflinePolicy.isApiRejection(error))
        }
        XCTAssertNil(tokens.refreshToken())
        XCTAssertTrue(tokens.isCurrentRejection())
    }

    /// The replay's own 401 path: a queued write whose refresh cannot reach DossierMD must stay
    /// "offline" (the drain stops, the workout stays queued), not come back as a 401 the replay
    /// worker reads as a verdict on the entry.
    func testAReplayWhoseRefreshCannotReachDossierMDThrowsTransport() async throws {
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(status: 502, contentType: nil, body: "")
            }
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
        }
        do {
            _ = try await api.replayQuickLog("family-1", "measurements", "key-1", Data(#"{"value":1}"#.utf8))
            XCTFail("expected a transport failure")
        } catch {
            XCTAssertTrue(OfflinePolicy.isTransportFailure(error), "got \(error)")
        }
        XCTAssertEqual("old-refresh", tokens.refreshToken())
    }

    /// The replay needs to know WHO answered: a 2xx is only a receipt when it is the API's JSON,
    /// never a redirect's HTML page, and a proxy's bare 5xx carries no content type at all.
    func testAReplayReportsTheContentTypeItWasAnsweredWith() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 200, contentType: "text/html", body: "<html>Welcome</html>") }
        let html = try await api.replayQuickLog("family-1", "doses", "key-2", Data("{}".utf8))
        XCTAssertEqual(200, html.status)
        XCTAssertEqual("text/html", html.contentType)

        AuthStubURLProtocol.respond { _ in .init(status: 502, contentType: nil, body: "") }
        let bare = try await api.replayQuickLog("family-1", "doses", "key-2", Data("{}".utf8))
        XCTAssertEqual(502, bare.status)
        XCTAssertNil(bare.contentType)
    }

    /// The journal is a per-day upsert, so its queued write replays as a PUT (twin of Android
    /// `replayQuickLogPut`): a POST to the same path is a 405 and would park the entry for ever.
    /// The refresh retry must keep both the method and the key.
    func testAPutReplayKeepsItsMethodAndKeyAcrossTheRefreshRetry() async throws {
        expireTheOldAccessToken(accepted: .init(
            status: 200, contentType: "application/json", body: #"{"id":"j-1","idempotent_replay":false}"#
        ))

        let (status, _) = try await api.replayQuickLogPut(
            "family-1", "journal-entries", "key-3", Data(#"{"text":"ok"}"#.utf8)
        )

        XCTAssertEqual(200, status)
        let writes = AuthStubURLProtocol.requests.filter { $0.url?.path.hasSuffix("/families/family-1/journal-entries") == true }
        XCTAssertEqual(["PUT", "PUT"], writes.map { $0.httpMethod ?? "" })
        XCTAssertEqual(["key-3", "key-3"], writes.map { $0.value(forHTTPHeaderField: "Idempotency-Key") ?? "" })
        XCTAssertEqual(1, AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"))
    }

    /// The streaming twin of `testAnOfflineRefreshSurfacesAsTransportNotAs401`.
    func testAStreamWhoseRefreshCannotReachDossierMDThrowsTransport() async throws {
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(status: 0, contentType: nil, body: "", error: URLError(.timedOut))
            }
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
        }
        do {
            _ = try await api.assistantChatStream("family-1", AssistantChatRequest(question: "How am I?"))
            XCTFail("expected a transport failure")
        } catch {
            XCTAssertTrue(error is URLError, "got \(error)")
        }
        XCTAssertEqual("old-refresh", tokens.refreshToken())
    }

    /// The server builds the whole backup or archive ZIP before it sends the first byte, so the
    /// session's 10 s inactivity timer (Network.swift) gave up on every sizeable unit — and each
    /// attempt still spent the export budget. Both downloads wait `longRequestDeadline` instead.
    func testBackupAndArchiveDownloadsWaitForTheirFirstByte() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        config.timeoutIntervalForRequest = 10 // what Network.create configures
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })

        _ = try await api.downloadBackup("family-1")
        _ = try await api.downloadArchive("family-1", passphrase: "correct horse")

        let downloads = AuthStubURLProtocol.requests
        XCTAssertEqual(["/families/family-1/backup", "/families/family-1/archive"], downloads.map { $0.url?.path ?? "" })
        XCTAssertEqual(
            [OfflinePolicy.longRequestDeadline, OfflinePolicy.longRequestDeadline],
            downloads.map(\.timeoutInterval)
        )
    }

    /// Only a JSON 401/403 is the API speaking; an HTML 403 is a captive portal or a proxy.
    /// The policy can only tell them apart if the error keeps the response's Content-Type.
    func testApiErrorCarriesContentType() async throws {
        AuthStubURLProtocol.respond { _ in
            .init(status: 403, contentType: "text/html; charset=utf-8", body: "<html>Sign in to the Wi-Fi</html>")
        }
        do {
            _ = try await api.me()
            XCTFail("expected an ApiError")
        } catch let error as ApiError {
            XCTAssertEqual(403, error.status)
            XCTAssertEqual("text/html; charset=utf-8", error.contentType)
        }

        AuthStubURLProtocol.respond { _ in
            .init(status: 403, contentType: "application/json", body: #"{"detail":"forbidden"}"#)
        }
        do {
            _ = try await api.assistantChatStream("family-1", AssistantChatRequest(question: "How am I?"))
            XCTFail("expected an ApiError")
        } catch let error as ApiError {
            // The streaming path builds its own ApiError; it must carry the header too.
            XCTAssertEqual(403, error.status)
            XCTAssertEqual("application/json", error.contentType)
            XCTAssertEqual("forbidden", error.detail)
        }

        AuthStubURLProtocol.respond { _ in .init(status: 502, contentType: nil, body: "") }
        do {
            _ = try await api.me()
            XCTFail("expected an ApiError")
        } catch let error as ApiError {
            XCTAssertEqual(502, error.status)
            XCTAssertNil(error.contentType)
        }

        // Errors built without a response (and every existing call site) default to nil.
        XCTAssertNil(ApiError.http(status: 401, body: "", contentType: nil, requestId: nil, retryAfterSeconds: nil).contentType)
    }

    /// A null 202 must throw: nil tells the dialog the change completed and signs the user out.
    func testChangeEmailRejectsANull202Body() async throws {
        AuthStubURLProtocol.respond { _ in
            .init(status: 202, contentType: "application/json", body: "null")
        }

        do {
            _ = try await api.changeEmail(ChangeEmailRequest(new_email: "new@example.test", current_password: "secret"))
            XCTFail("a null 202 must not be treated as a completed email change")
        } catch is DecodingError {
            // The dialog reports the error instead of signing out.
        }
    }

    func testChangeEmailRejectsMissingOrMalformedSuccessfulBodies() async throws {
        for status in [200, 202] {
            for body in ["", "null", "{}", "{"] {
                AuthStubURLProtocol.respond { _ in
                    .init(status: status, contentType: "application/json", body: body)
                }

                do {
                    _ = try await api.changeEmail(ChangeEmailRequest(new_email: "new@example.test", current_password: "secret"))
                    XCTFail("expected a DecodingError for HTTP \(status) with body \(body)")
                } catch is DecodingError {
                    // An unusable body never means the email change completed.
                }
            }
        }
    }

    func testBlockedRefreshDoesNotBlockRequestInspectionOrOtherReplies() async throws {
        let arrived = expectation(description: "gated request")
        let release = AsyncEvent()
        AuthStubURLProtocol.respondAsync { request in
            if request.url?.path == "/gated" { arrived.fulfill(); await release.wait() }
            return .init(status: 200, contentType: "application/json", body: "{}")
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let session = URLSession(configuration: config)
        let gated = Task { try await session.data(from: URL(string: "http://localhost/gated")!) }
        await fulfillment(of: [arrived], timeout: 10)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/gated"), 1)
        _ = try await session.data(from: URL(string: "http://localhost/other")!)
        await release.open()
        _ = try await gated.value
        session.invalidateAndCancel()
    }

    func testCancelledGatedReplyIsNeverDelivered() async throws {
        let arrived = expectation(description: "gated request")
        let returned = expectation(description: "responder unwound")
        let release = AsyncEvent()
        AuthStubURLProtocol.respondAsync { _ in
            arrived.fulfill(); await release.wait(); returned.fulfill()
            return .init(status: 200, contentType: "application/json", body: "{}")
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let session = URLSession(configuration: config)
        let gated = Task { try await session.data(from: URL(string: "http://localhost/gated")!) }
        await fulfillment(of: [arrived], timeout: 10)
        gated.cancel()
        do { _ = try await gated.value; XCTFail("cancelled request delivered") } catch {}
        await release.open()
        await fulfillment(of: [returned], timeout: 10)
        session.invalidateAndCancel()
    }

    func testChangeEmailReturnsPendingChangeForSuccessfulBodies() async throws {
        for status in [200, 202] {
            AuthStubURLProtocol.respond { _ in
                .init(status: status, contentType: "application/json", body: #"{"pending_email":"new@example.test","status":"verification_sent"}"#)
            }

            let out = try await api.changeEmail(ChangeEmailRequest(new_email: "new@example.test", current_password: "secret"))

            XCTAssertEqual("new@example.test", out?.pending_email)
            XCTAssertEqual("verification_sent", out?.status)
        }
    }

    func testChangeEmailReturnsNilForLegacy204() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 204, contentType: nil, body: "") }

        let out = try await api.changeEmail(ChangeEmailRequest(new_email: "new@example.test", current_password: "secret"))

        XCTAssertNil(out)
    }

    func testTwentyExpiredAccessReadsShareRateLimitAndRepositoryJoinsCooldown() async throws {
        try await assertRefreshWait(status: 429, seconds: 120,
            body: #"{"detail":{"code":"rate_limited","message":"wait","retry_after_seconds":1}}"#)
    }

    func testSecurityStoreOutageSharesFiveSecondWaitWithoutEndingSession() async throws {
        try await assertRefreshWait(status: 503, seconds: 5,
            body: #"{"detail":{"code":"security_store_unavailable","message":"unavailable"}}"#)
    }

    private func assertRefreshWait(status: Int, seconds: Double, body: String) async throws {
        let clock = AuthTestClock(1767225600)
        tokens.authRetryNow = { clock.now }
        let before = try XCTUnwrap(tokens.refreshOwner())
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: directory, key: { key })
        vault.setActiveScope("user-1", "family-1")
        XCTAssertTrue(vault.write("user-1", "family-1", "members", "[]"))
        try await vault.queue("user-1").enqueue(OfflineQueue.PendingWrite(
            idempotencyKey: "retry-keeps-draft", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: #"{"metric":"weight","value":70}"#, capturedAtEpochMs: 1))
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(status: status, contentType: "application/json", body: body,
                    headers: ["Retry-After": "\(Int(seconds))"], delay: 0.1)
            }
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
        }
        let retries = await withTaskGroup(of: AuthRetry?.self) { group in
            for _ in 0..<20 {
                group.addTask { [api] in
                    do { _ = try await api!.me(); return nil }
                    catch {
                        XCTAssertTrue(OfflinePolicy.isUnreachable(error))
                        XCTAssertEqual((error as? URLError)?.code, .notConnectedToInternet)
                        return authRetry(error, clock.now)
                    }
                }
            }
            var results: [AuthRetry?] = []
            for await retry in group { results.append(retry) }
            return results
        }
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        XCTAssertEqual(retries.compactMap { $0 }.count, 20)
        XCTAssertTrue(retries.allSatisfy { $0?.deadlineEpochSeconds == clock.now + seconds })
        let outcome = await repo.refreshAccess()
        XCTAssertEqual(outcome, .offline)
        do { _ = try await api.me(); XCTFail("still cooling down") } catch {
            XCTAssertNotNil(authRetry(error, clock.now))
        }
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        XCTAssertEqual(tokens.refreshOwner(), before, "No credential, generation or lock teardown on a wait")
        XCTAssertEqual(vault.read("user-1", "family-1", "members")?.json, "[]", "The vault key still opens the snapshot")
        let queued = await vault.queue("user-1").snapshot()
        XCTAssertEqual(queued.map(\.idempotencyKey), ["retry-keeps-draft"])
        XCTAssertNotNil(vault.activeScope())
        XCTAssertNil(vault.heldUser())
        clock.advance(seconds)
        _ = await repo.refreshAccess()
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 2)
    }

    func testRepositoryAndAuthenticatedReadsJoinTheSameInitialFlight() async {
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(status: 429, contentType: "application/json", body: "{}",
                    headers: ["Retry-After": "120"], delay: 0.15)
            }
            return .init(status: 401, contentType: "application/json", body: "{}")
        }
        await withTaskGroup(of: Void.self) { group in
            for index in 0..<20 {
                group.addTask { [api] in
                    if index % 2 == 0 { _ = await repo.refreshAccess() }
                    else { _ = try? await api!.me() }
                }
            }
        }
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        XCTAssertEqual(tokens.refreshToken(), "old-refresh")
    }

    func testADelayedPriorOwner429IsTransportAndCannotPoisonTheNewSession() async throws {
        let started = expectation(description: "old owner's refresh started")
        // The answer waits for the new sign-in, however slowly this machine runs.
        let (signedIn, signIn) = AsyncStream.makeStream(of: Void.self)
        AuthStubURLProtocol.respondAsync { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                started.fulfill()
                for await _ in signedIn {}
                return .init(status: 429, contentType: "application/json", body: "{}",
                    headers: ["Retry-After": "120"])
            }
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"expired access"}"#)
        }
        let read = Task { [api] in
            do { _ = try await api!.me(); XCTFail("expected deferred transport failure") }
            catch {
                XCTAssertEqual((error as? URLError)?.code, .notConnectedToInternet)
                XCTAssertTrue(OfflinePolicy.isUnreachable(error))
                XCTAssertNil(authRetry(error), "old account's wait must not be carried into the new session")
            }
        }
        await fulfillment(of: [started], timeout: 10)
        try! tokens.save(TokenPair(access_token: "new-account-access", refresh_token: "new-account-refresh", token_type: "bearer"))
        let newer = try XCTUnwrap(tokens.refreshOwner())
        signIn.finish()
        await read.value
        XCTAssertEqual(tokens.refreshOwner(), newer)
        XCTAssertNil(tokens.refreshCooldown(newer))
        XCTAssertFalse(tokens.isCurrentRejection())
    }

    // TWIN: AuthRefreshCooldownTest.delayedPriorOwnerWaitCannotPoisonReplacementAndCredentialPublicationClearsWait.
    func testCredentialPublicationClearsPriorOwnersRefreshCooldown() async throws {
        tokens.authRetryNow = { 1_000 }
        let owner = try XCTUnwrap(tokens.refreshOwner())
        AuthStubURLProtocol.respond { _ in .init(status: 429, contentType: "application/json", body: "{}",
            headers: ["Retry-After": "120"]) }
        let outcome = try await api.refreshOwned(owner)
        guard case .deferred = outcome else { return XCTFail("expected refresh cooldown") }
        XCTAssertNotNil(tokens.refreshCooldown(owner))
        tokens.beginCredentialChange(owner)
        var published = false
        defer { tokens.endCredentialChange(owner, published: published) }
        published = try await tokens.publishCredentialPair(before: owner,
            pair: TokenPair(access_token: "changed-access", refresh_token: "changed-refresh", token_type: "bearer"))
        XCTAssertTrue(published)
        XCTAssertEqual(tokens.accessToken(), "changed-access")
        XCTAssertEqual(tokens.refreshToken(), "changed-refresh")
        let replacement = try XCTUnwrap(tokens.refreshOwner())
        XCTAssertNil(tokens.refreshCooldown(replacement))
        XCTAssertEqual(replacement.generation, owner.generation)
    }

    func testHttpAndStreamErrorsRetainRetryMetadata() async {
        let reference = "c2959ed8-d071-45dd-970b-ad3570aeeae6"
        let clock = AuthTestClock(1000)
        tokens.authRetryNow = { clock.now }
        AuthStubURLProtocol.respond { _ in .init(status: 429, contentType: "application/json", body: "{}",
            headers: ["Retry-After": "120", "Date": "Thu, 01 Jan 2026 00:00:00 GMT", "X-Request-ID": reference]) }
        do { _ = try await api.me(); XCTFail("expected429") } catch {
            XCTAssertEqual((error as? ApiError)?.retryAfterSeconds, 120)
            XCTAssertEqual((error as? ApiError)?.requestId, reference)
            XCTAssertEqual(authRetry(error, 1030)?.deadlineEpochSeconds, 1120)
            XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
        }
        do {
            _ = try await api.assistantChatStream("family-1", AssistantChatRequest(question: "test"))
            XCTFail("expected429")
        } catch {
            XCTAssertEqual((error as? ApiError)?.retryAfterSeconds, 120)
            XCTAssertEqual((error as? ApiError)?.requestId, reference)
            XCTAssertEqual(authRetry(error, 1030)?.deadlineEpochSeconds, 1120)
            XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
        }
    }

    func testStreamReceiptDeadlineSurvivesBodyDrainAndDelayedRetryStateConsumption() async throws {
        let clock = AuthTestClock(1000)
        // streamRequest captures this before draining its error body. Advance the virtual clock
        // here so both the drain and the UI handoff occur after the original header receipt.
        tokens.authRetryNow = {
            let receipt = clock.now
            clock.advance(30)
            return receipt
        }
        let reference = "c2959ed8-d071-45dd-970b-ad3570aeeae6"
        AuthStubURLProtocol.respond { _ in .init(status: 429, contentType: "application/json",
            body: #"{"detail":{"code":"rate_limited","message":"wait","retry_after_seconds":9}}"#,
            headers: ["Retry-After": "120", "X-Request-ID": reference]) }
        do {
            _ = try await api.assistantChatStream("family-1", AssistantChatRequest(question: "test"))
            XCTFail("expected429")
        } catch let error as ApiError {
            XCTAssertEqual(clock.now, 1030)
            XCTAssertEqual(error.detail, "wait")
            XCTAssertEqual(error.requestId, reference)
            XCTAssertEqual(error.retryAfterSeconds, 120)
            XCTAssertEqual(error.retryDeadlineEpochSeconds, 1120)
            clock.advance(30) // The main actor can consume the same HTTP error later still.
            await MainActor.run {
                let state = AuthRetryState()
                state.record("signin", error, now: clock.now)
                XCTAssertEqual(state.retry("signin")?.deadlineEpochSeconds, 1120)
                XCTAssertEqual(state.message("signin", now: 1090), "Too many attempts. Try again in 30 seconds.")
                XCTAssertFalse(state.canRetry("signin", 1119.99))
                XCTAssertTrue(state.canRetry("signin", 1120))
                XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
            }
            XCTAssertEqual(tokens.accessToken(), "old-access")
            XCTAssertEqual(tokens.refreshToken(), "old-refresh")
        }
    }
}

final class AuthTestClock: @unchecked Sendable {
    private let lock = NSLock()
    private var epoch: Double
    init(_ epoch: Double) { self.epoch = epoch }
    var now: Double { lock.lock(); defer { lock.unlock() }; return epoch }
    func advance(_ seconds: Double) { lock.lock(); defer { lock.unlock() }; epoch += seconds }
}

/// URLSession stand-in answering per request (path + bearer). Unlike `RecoveryURLProtocol`
/// (OfflineRecoveryTests), the Content-Type is part of every reply — including none at all —
/// because JSON vs non-JSON 401/403 is exactly what the session policy distinguishes. A reply
/// with an `error` fails the request in transport instead. Shared with CreateIdempotencyTests.
final class AuthStubURLProtocol: URLProtocol {
    struct Reply {
        let status: Int
        let contentType: String?
        let body: String
        var error: URLError? = nil
        var headers: [String: String] = [:]
        var delay: TimeInterval = 0
    }
    private static let lock = NSLock()
    private static var responder: (URLRequest) async -> Reply = defaultResponder
    private static var seen: [URLRequest] = []
    private static var active: [ObjectIdentifier: AuthStubURLProtocol] = [:]
    private static let defaultResponder: (URLRequest) async -> Reply = { _ in
        Reply(status: 200, contentType: "application/json", body: "{}")
    }
    static func reset() {
        lock.lock()
        let old = Array(active.values)
        active.removeAll(); responder = defaultResponder; seen = []
        lock.unlock()
        old.forEach { $0.stopLoading() }
    }
    static func respond(_ responder: @escaping (URLRequest) -> Reply) {
        respondAsync { responder($0) }
    }
    static func respondAsync(_ responder: @escaping (URLRequest) async -> Reply) {
        lock.lock(); self.responder = responder; lock.unlock()
    }
    static var requests: [URLRequest] {
        lock.lock(); defer { lock.unlock() }; return seen
    }
    static func count(pathSuffix: String) -> Int {
        requests.filter { $0.url?.path.hasSuffix(pathSuffix) == true }.count
    }
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    private let loadingLock = NSRecursiveLock()
    private var stopped = false
    private var loadingTask: Task<Void, Never>?
    override func startLoading() {
        Self.lock.lock()
        Self.seen.append(request)
        Self.active[ObjectIdentifier(self)] = self
        let handler = Self.responder
        Self.lock.unlock()
        start(handler)
    }
    private func start(_ handler: @escaping (URLRequest) async -> Reply) {
        loadingLock.lock(); defer { loadingLock.unlock() }
        guard !stopped else { return }
        loadingTask = Task {
            let reply = await handler(request)
            if reply.delay > 0 { try? await Task.sleep(nanoseconds: UInt64(reply.delay * 1_000_000_000)) }
            deliver(reply)
        }
    }
    override func stopLoading() {
        loadingLock.lock()
        stopped = true
        let task = loadingTask; loadingTask = nil
        loadingLock.unlock()
        task?.cancel()
        forget()
    }
    private func forget() {
        Self.lock.lock(); Self.active[ObjectIdentifier(self)] = nil; Self.lock.unlock()
    }
    private func deliver(_ reply: Reply) {
        loadingLock.lock(); defer { loadingLock.unlock(); forget() }
        guard !stopped else { return }
        loadingTask = nil
        if let error = reply.error { client?.urlProtocol(self, didFailWithError: error); return }
        var headers = reply.headers
        if let contentType = reply.contentType { headers["Content-Type"] = contentType }
        let response = HTTPURLResponse(url: request.url!, statusCode: reply.status,
            httpVersion: "HTTP/1.1", headerFields: headers)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        guard !stopped else { return }
        client?.urlProtocol(self, didLoad: Data(reply.body.utf8))
        guard !stopped else { return }
        client?.urlProtocolDidFinishLoading(self)
    }
}

extension ApiServiceAuthTests {
    func testBulkProofHeaderIsExplicitAndNeverInURLOrBody() async throws {
        AuthStubURLProtocol.respond { request in
            XCTAssertEqual(request.value(forHTTPHeaderField:"X-Step-Up-Token"),"receipt-sentinel")
            XCTAssertFalse(request.url!.absoluteString.contains("receipt-sentinel"))
            XCTAssertFalse(String(data:request.httpBody ?? Data(),encoding:.utf8)!.contains("receipt-sentinel"))
            return .init(status:200,contentType:"application/json",body:request.httpMethod=="POST" ? #"{"id":"job","kind":"archive","status":"pending","created_at":"2026-01-01"}"# : "file")
        }
        _ = try await api.downloadArchive("family",passphrase:"archive-pass",stepUpToken:"receipt-sentinel")
        _ = try await api.downloadBackup("family",stepUpToken:"receipt-sentinel")
        _ = try await api.requestExport("family",ExportRequest(kind:"archive"),stepUpToken:"receipt-sentinel")
        _ = try await api.downloadExportJob("family","job",stepUpToken:"receipt-sentinel")
        _ = try await api.exportMeasurementsCsv("family",stepUpToken:"receipt-sentinel")
    }
    func testStepUpRefusalsPreserveSessionAndStructuredDetail() async throws {
        for status in [400,428,429,503] {
            AuthStubURLProtocol.respond{_ in .init(status:status,contentType:"application/json",body:#"{"detail":{"code":"recent_auth_required","purpose":"bulk_egress","max_age_seconds":300}}"#)}
            let before=tokens.refreshOwner()?.generation
            do {_ = try await api.stepUp(StepUpRequest(family_id:"family",current_password:"secret"));XCTFail()}
            catch let error as ApiError {XCTAssertEqual(error.structuredDetail?["purpose"] as? String,"bulk_egress");XCTAssertFalse(OfflinePolicy.isApiRejection(error))}
            XCTAssertEqual(tokens.refreshOwner()?.generation,before)
            XCTAssertEqual(tokens.accessToken(),"old-access")
        }
    }
}

extension ApiServiceAuthTests {
    @MainActor func testPreAServerRefusesWithoutBulkFallback() async throws {
        for status in [404,405] {
            AuthStubURLProtocol.reset()
            AuthStubURLProtocol.respond{_ in .init(status:status,contentType:"application/json",body:#"{"detail":"not found"}"#)}
            let owner=RecentAuthOwner(user_id:"user",family_id:"family",server_origin:"server",session_generation:tokens.refreshOwner()!.generation)
            let controller=RecentAuthController(getOwner:{owner},requestProof:{_ in
                let response=try await self.api.stepUp(StepUpRequest(family_id:"family",current_password:"secret"))
                return RecentAuthReceipt(token:response.step_up_token,expires_at:Double.greatestFiniteMagnitude,owner:owner)
            })
            do{try await controller.run(.backup("family")){_,_,_ in XCTFail("no bulk request")};XCTFail()}
            catch{XCTAssertEqual(friendlyError(error),RECENT_AUTH_UNAVAILABLE)}
            XCTAssertEqual(AuthStubURLProtocol.requests.count,1)
            XCTAssertEqual(tokens.refreshOwner()?.generation,owner.session_generation)
        }
    }
    func testProof401IsNeverReplayedAutomatically() async throws {
        expireTheOldAccessToken(accepted:.init(status:200,contentType:"application/json",body:#"{"step_up_token":"unused","expires_at":"2099-01-01T00:00:00Z"}"#))
        do{_ = try await api.stepUp(StepUpRequest(family_id:"family",current_password:"secret"));XCTFail()}catch{}
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix:"/auth/step-up"),1)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix:"/auth/refresh"),0)
    }

    // TWIN: Android NetworkDispatchTest.recoveryAcknowledgement401IsNeverRefreshedOrReplayed.
    func testRecoveryAcknowledgement401IsNeverRefreshedOrReplayed() async throws {
        expireTheOldAccessToken(accepted: .init(status: 204, contentType: "application/json", body: ""))
        let owner = try XCTUnwrap(tokens.refreshOwner())
        do {
            try await api.twofaAcknowledge(TwoFARecoveryAcknowledgeRequest(
                recovery_generation: "00000000-0000-4000-8000-000000000001", saved: true))
            XCTFail("Acknowledgement must return its original 401 without replay")
        } catch let error as ApiError {
            XCTAssertEqual(error.status, 401)
        }
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/2fa/recovery/acknowledge"), 1)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 0)
        XCTAssertEqual(tokens.refreshOwner(), owner)
    }
}

extension ApiServiceAuthTests {
    func testPreparation401IsNeverReplayedAutomatically() async throws {
        expireTheOldAccessToken(accepted:.init(status:200,contentType:"application/json",body:#"{"id":"job","kind":"archive","status":"pending","created_at":"2026-01-01"}"#))
        do{_ = try await api.requestExport("family",ExportRequest(kind:"archive"),stepUpToken:"sentinel");XCTFail()}catch{}
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix:"/families/family/exports"),1)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix:"/auth/refresh"),0)
    }
}
