import Foundation
import CryptoKit
import XCTest
@testable import DossierMD

// TWIN: Android data/NativeRefreshFlightTest.kt.
final class NativeRefreshFlightTests: XCTestCase {
    private var directory: URL!
    private var tokens: TokenStore!
    private var repo: DossierMDRepository!
    private var vault: OfflineVault!
    private var session: URLSession!
    private var api: ApiService!
    private var key: SymmetricKey? = SymmetricKey(data: Data(repeating: 9, count: 32))
    private var keyDeletes = 0
    private let retryClock = AuthTestClock(1000)
    private var failCredentialWrite = false
    private let clock = ManualDeadlineScheduler()
    private var joined: XCTestExpectation!
    private let arrived = XCTestExpectation(description: "refresh arrived")
    private let release = AsyncEvent()
    private let shortDone = CompletionFlag()
    private let longDone = CompletionFlag()
    private let captureKey = "queued-native-aaaaaaaa"
    private let refreshDeliveries = RefreshDeliveries()

    override func setUp() async throws {
        AuthStubURLProtocol.reset()
        await MainActor.run { OfflineState.shared.markOnline() }
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        tokens = TokenStore(beforeCredentialWrite: { [unowned self] in if self.failCredentialWrite { throw CredentialStorageError() } }, requestIdFactory: { NativeRefreshFixtures.RID },
            apiBase: { NativeRefreshFixtures.BASE }, deadlineScheduler: clock)
        tokens.authRetryNow = { [retryClock] in retryClock.now }
        tokens.clear()
        try tokens.save(NativeRefreshFixtures.pair())
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        session = URLSession(configuration: config)
        api = ApiService(tokens: tokens, session: session,
            baseURL: { URL(string: NativeRefreshFixtures.BASE)! })
        vault = OfflineVault(baseDir: directory, key: { [unowned self] in self.key })
        vault.setActiveScope("user-1", "family-1")
        XCTAssertTrue(vault.write("user-1", "family-1", "members", "[]"))
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault,
            deleteVaultKey: { [unowned self] in self.keyDeletes += 1; self.key = nil })
        let queue = try XCTUnwrap(repo.offlineQueue())
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: captureKey,
            kind: "measurement", familyId: "family-1", pathSuffix: "measurements",
            bodyJson: "{}", capturedAtEpochMs: queue.retryClock.wallMs()))
        AuthStubURLProtocol.respondAsync { [self] request in
            if request.url?.path == "/auth/refresh" {
                let bytes = Self.body(request)
                _ = await refreshDeliveries.add(bytes)
                let body = try! JSONDecoder().decode(NativeRefreshRequest.self, from: bytes)
                let restarted = TokenStore(apiBase: { NativeRefreshFixtures.BASE })
                _ = restarted.loadCredentials()
                XCTAssertTrue(restarted.pendingRefreshRequestId() == body.request_id)
                if AuthStubURLProtocol.count(pathSuffix: "/auth/refresh") == 1 { arrived.fulfill() }
                await release.wait()
                let pair = NativeRefreshFixtures.pair(generation: 8)
                return .init(status: 200, contentType: "application/json",
                    body: String(decoding: try! JSONEncoder().encode(pair), as: UTF8.self))
            }
            guard request.value(forHTTPHeaderField: "Authorization") == "Bearer fixture-access-1" else {
                return .init(status: 401, contentType: "application/json", body: #"{"detail":"expired"}"#)
            }
            switch request.url?.path {
            case "/me": return .init(status: 200, contentType: "application/json",
                body: RecoveryURLProtocol.me("T"))
            case "/families/family-1/measurements": return .init(status: 201, contentType: "application/json",
                body: #"{"id":"saved-1","idempotent_replay":false}"#)
            case "/families/family-1/assistant/chat/stream": return .init(status: 200, contentType: "text/event-stream", body: "data: {}\n\n")
            default: return .init(status: 503, contentType: "application/json", body: "{}")
            }
        }
    }
    // URLProtocol can receive a streamed body. Consume it once, only in its responder.
    private static func body(_ request: URLRequest) -> Data {
        if let data = request.httpBody { return data }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open(); defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 1024)
        while true {
            let count = stream.read(&buffer, maxLength: buffer.count)
            precondition(count >= 0)
            if count == 0 { return data }
            data.append(contentsOf: buffer.prefix(count))
        }
    }
    private func observeJoins(_ count: Int) {
        joined = expectation(description: "all refresh waiters joined")
        joined.expectedFulfillmentCount = count
        tokens.onRefreshJoined = { [joined] in joined!.fulfill() }
    }

    // TWIN: NativeRefreshFlightTest logout regressions. Revocation needs access, not refresh.
    func testPendingLogoutUsesAccessWithoutRefresh() async throws { try await logoutWithoutRefresh(false, status: 204) }
    func testSupersededLogoutUsesAccessWithoutRefresh() async throws { try await logoutWithoutRefresh(true, status: 204) }
    func testRefusedLogoutDoesNotRefreshOrReplay() async throws { try await logoutWithoutRefresh(false, status: 401) }

    // TWIN: NativeRefreshFlightTest; keep OfflinePolicyTests' original direct-clear regression.
    func testDirectClearWipesVaultWithoutViewModel() { directClear(false) }
    func testDirectClearWipesVaultWithoutCredentials() { directClear(true) }

    private func directClear(_ absent: Bool) {
        if absent { tokens.clear() }
        tokens.clearBlocking()
        XCTAssertTrue(tokens.isCurrentRejection())
        XCTAssertNil(tokens.refreshOwner())
        XCTAssertNil(vault.activeScope())
        XCTAssertFalse(FileManager.default.fileExists(atPath: directory.appendingPathComponent("user-1/queue.bin").path))
        XCTAssertEqual(keyDeletes, 1)
    }

    // TWIN: NativeRefreshFlightTest.workerDeadlineIncludesRefusalCleanup.
    func testWorkerDeadlineIncludesRefusalCleanup() async throws {
        observeJoins(2)
        let shortScheduled = expectation(description: "session deadline registered")
        let longScheduled = expectation(description: "worker deadline registered")
        clock.observe(4, shortScheduled); clock.observe(20, longScheduled)
        let cleaning = expectation(description: "refusal cleanup blocked")
        let finished = expectation(description: "reserved cleanup finalized")
        let longReturned = expectation(description: "worker deadline released waiter")
        let finishCleanup = DispatchSemaphore(value: 0)
        defer { finishCleanup.signal() }
        let factory = try XCTUnwrap(tokens.rejectionCleanupFactory)
        tokens.rejectionCleanupFactory = { reservation, refusal in
            let cleanup = factory(reservation, refusal)
            return {
                cleaning.fulfill()
                XCTAssertEqual(finishCleanup.wait(timeout: .now() + 10), .success)
                return cleanup()
            }
        }
        let finalization = tokens.onReservedSessionFinalized
        tokens.onReservedSessionFinalized = { finalization(); finished.fulfill() }
        AuthStubURLProtocol.respondAsync { [self] _ in
            arrived.fulfill()
            await release.wait()
            return .init(status: 401, contentType: "application/json", body: #"{"detail":{"code":"refresh_expired"}}"#)
        }
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let short = Task { await repo.refreshAccess() }
        let long = Task {
            let result = try await api.refreshSession(owner)
            longDone.set(); longReturned.fulfill()
            return result
        }
        await fulfillment(of: [arrived, joined], timeout: 30)
        await fulfillment(of: [shortScheduled, longScheduled], timeout: 30)
        await release.open()
        await fulfillment(of: [cleaning], timeout: 30)
        clock.advance(to: 4)
        let shortResult = await short.value
        XCTAssertEqual(shortResult, .offline)
        clock.advance(to: 19.999)
        XCTAssertFalse(longDone.isSet)
        clock.advance(to: 20)
        await fulfillment(of: [longReturned], timeout: 30)
        let longResult = try await long.value
        XCTAssertEqual(longResult, .unreachable)
        XCTAssertTrue(FileManager.default.fileExists(atPath: directory.appendingPathComponent("user-1/queue.bin").path))
        finishCleanup.signal()
        await fulfillment(of: [finished], timeout: 30)
        XCTAssertEqual(vault.heldUser(), "user-1")
        XCTAssertEqual(keyDeletes, 0)
    }

    private func logoutWithoutRefresh(_ superseded: Bool, status: Int) async throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        _ = try await tokens.prepareRefresh(owner)
        if superseded {
            let marked = try await tokens.markRefreshSuperseded(owner)
            XCTAssertTrue(marked)
        }
        AuthStubURLProtocol.respond { request in
            if request.url?.path == "/auth/logout" { return .init(status: status, contentType: "application/json", body: "{}") }
            return .init(status: 503, contentType: "application/json", body: #"{"detail":{"code":"security_store_unavailable"}}"#)
        }
        do {
            try await api.logout()
            XCTAssertEqual(status, 204)
        } catch {
            XCTAssertEqual(status, 401)
            XCTAssertTrue(OfflinePolicy.isSessionRejected(error))
        }
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 1)
        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.first)
        XCTAssertEqual(sent.url?.path, "/auth/logout")
        XCTAssertEqual(sent.value(forHTTPHeaderField: "Authorization"), "Bearer fixture-access-0")
        XCTAssertTrue(tokens.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        XCTAssertEqual(tokens.requiresRefreshSignIn(), superseded)
        XCTAssertEqual(keyDeletes, 0)
    }
    override func tearDown() async throws {
        session?.invalidateAndCancel()
        await release.open()
        tokens?.onRefreshJoined = {}
        tokens?.clear()
        AuthStubURLProtocol.reset()
        try? FileManager.default.removeItem(at: directory)
        await MainActor.run { OfflineState.shared.markOnline(); ClientUpgradeState.shared.reset() }
    }
    func testUnlockForegroundAndReplayShareOneFlight() async throws {
        observeJoins(3)
        let explicit = Task { await repo.refreshAccess() }
        await fulfillment(of: [arrived], timeout: 10)
        let foreground = Task { try await repo.rawApi.me() }
        let replay = Task { await ReplayWorker.drain(repo) }
        await fulfillment(of: [joined], timeout: 10)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        XCTAssertTrue(tokens.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        await release.open()
        let refreshResult = await explicit.value
        let me = try await foreground.value
        await replay.value
        XCTAssertEqual(refreshResult, .ok)
        XCTAssertEqual(me.id, "user-1")
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        XCTAssertEqual(tokens.refreshOwner()?.refreshGeneration, 8)
        XCTAssertNil(tokens.pendingRefreshRequestId())
        let writes = AuthStubURLProtocol.requests.filter { $0.url?.path == "/families/family-1/measurements" }
        XCTAssertFalse(writes.isEmpty)
        XCTAssertTrue(writes.allSatisfy { $0.value(forHTTPHeaderField: "Authorization") == "Bearer fixture-access-1" })
        XCTAssertTrue(writes.allSatisfy { $0.value(forHTTPHeaderField: "Idempotency-Key") == captureKey })
        let queued = await repo.offlineQueue()!.snapshot()
        XCTAssertFalse(queued.contains { $0.willReplay })
    }
    // TWIN: NativeRefreshFlightTest direct transports: pending auth precedes any resource POST.
    func testDirectReplayWaitsForPendingRefresh() async throws { try await pendingDirectRequest(false) }
    func testDirectStreamWaitsForPendingRefresh() async throws { try await pendingDirectRequest(true) }
    func testSupersededDirectReplaySendsNothing() async throws { try await supersededDirectRequest(false) }
    func testSupersededDirectStreamSendsNothing() async throws { try await supersededDirectRequest(true) }

    private func directRequest(_ stream: Bool) async throws {
        if stream {
            let bytes = try await api.assistantChatStream("family-1", AssistantChatRequest(question: "Fixture"))
            for try await _ in bytes { }
        } else {
            let answer = try await api.replayQuickLog("family-1", "measurements", captureKey, Data("{}".utf8))
            XCTAssertEqual(answer.status, 201)
        }
    }

    private func pendingDirectRequest(_ stream: Bool) async throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let pending = try await tokens.prepareRefresh(owner)
        XCTAssertNotNil(pending)
        let request = Task { try await directRequest(stream) }
        await fulfillment(of: [arrived], timeout: 30)
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 1) // Only refresh; no resource POST.
        XCTAssertEqual(tokens.refreshOwner(), owner)
        await release.open()
        try await request.value
        let requests = AuthStubURLProtocol.requests
        XCTAssertEqual(requests.count, 2)
        XCTAssertEqual(requests.first?.url?.path, "/auth/refresh")
        let sent = try XCTUnwrap(requests.last)
        XCTAssertEqual(sent.url?.path, stream ? "/families/family-1/assistant/chat/stream" : "/families/family-1/measurements")
        XCTAssertEqual(sent.value(forHTTPHeaderField: "Authorization"), "Bearer fixture-access-1")
        if !stream { XCTAssertEqual(sent.value(forHTTPHeaderField: "Idempotency-Key"), captureKey) }
        XCTAssertEqual(tokens.refreshOwner()?.refreshGeneration, 8)
        XCTAssertNil(tokens.pendingRefreshRequestId())
    }

    private func supersededDirectRequest(_ stream: Bool) async throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let pending = try await tokens.prepareRefresh(owner)
        XCTAssertNotNil(pending)
        let marked = try await tokens.markRefreshSuperseded(owner)
        XCTAssertTrue(marked)
        let predecessor = KeychainStore.readCredential(account: "native_credentials_v1")
        do { try await directRequest(stream); XCTFail("Superseded credentials must block dispatch") }
        catch { XCTAssertTrue(OfflinePolicy.isUnreachable(error)) }
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 0)
        XCTAssertEqual(tokens.refreshOwner(), owner)
        XCTAssertTrue(tokens.requiresRefreshSignIn())
        XCTAssertEqual(tokens.pendingRefreshRequestId(), NativeRefreshFixtures.RID)
        XCTAssertTrue(KeychainStore.readCredential(account: "native_credentials_v1") == predecessor)
        let queued = await repo.offlineQueue()!.snapshot()
        XCTAssertEqual(queued.filter { $0.willReplay }.count, 1)
        XCTAssertEqual(keyDeletes, 0)
    }

    func testFourSecondWaiterLeavesButWorkerCanPublish() async throws { try await deadlineCase(true) }
    func testTwentySecondCeilingPreservesPendingAndQueue() async throws { try await deadlineCase(false) }

    private func deadlineCase(_ succeed: Bool) async throws {
        observeJoins(2)
        let atFour = expectation(description: "4 s timer registered")
        let atTwenty = expectation(description: "20 s timer registered")
        clock.observe(4, atFour); clock.observe(20, atTwenty)
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let short = Task { let result = await repo.refreshAccess(); shortDone.set(); return result }
        let long = Task {
            let result = try await api.refreshSession(owner)
            longDone.set()
            return result
        }
        await fulfillment(of: [arrived, joined, atFour, atTwenty], timeout: 10)
        clock.advance(to: 3.999)
        XCTAssertFalse(shortDone.isSet)
        clock.advance(to: 4)
        let shortResult = await short.value
        XCTAssertEqual(shortResult, .offline)
        XCTAssertFalse(longDone.isSet)
        XCTAssertTrue(tokens.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        if succeed {
            clock.advance(to: 10)
            await release.open()
            let result = try await long.value
            guard case .refreshed = result else { return XCTFail("worker did not publish") }
            XCTAssertEqual(tokens.refreshOwner()?.refreshGeneration, 8)
            XCTAssertNil(tokens.pendingRefreshRequestId())
        } else {
            clock.advance(to: 19.999)
            XCTAssertFalse(longDone.isSet)
            clock.advance(to: 20)
            let result = try await long.value
            XCTAssertEqual(result, .unreachable)
            let restarted = TokenStore(apiBase: { NativeRefreshFixtures.BASE })
            _ = restarted.loadCredentials()
            XCTAssertEqual(restarted.refreshOwner()?.refreshGeneration, 7)
            XCTAssertTrue(restarted.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        }
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        let queued = await repo.offlineQueue()!.snapshot()
        XCTAssertEqual(queued.filter { $0.willReplay }.count, 1)
        XCTAssertEqual(keyDeletes, 0)
    }

    func testFailedRetentionDoesNotClearAuthDataOrKey() async throws {
        _ = try await tokens.prepareRefresh(try XCTUnwrap(tokens.refreshOwner()))
        let marked = try await tokens.markRefreshSuperseded(try XCTUnwrap(tokens.refreshOwner()))
        XCTAssertTrue(marked)
        let queueFile = directory.appendingPathComponent("user-1/queue.bin")
        let activeFile = directory.appendingPathComponent("active.json")
        let snapshot = try Data(contentsOf: directory.appendingPathComponent("user-1/family-1/members.bin"))
        let ciphertext = try Data(contentsOf: queueFile)
        let active = try Data(contentsOf: activeFile)
        let credentials = try XCTUnwrap(KeychainStore.data("native_credentials_v1"))
        let queue = try XCTUnwrap(repo.offlineQueue())
        vault.beforeRetentionMarkerWrite = { throw CredentialStorageError() }
        do {
            _ = try await repo.beginReauthentication()
            XCTFail("marker write failure was acknowledged")
        } catch { XCTAssertTrue(error is CredentialStorageError) }
        XCTAssertTrue(try Data(contentsOf: directory.appendingPathComponent("user-1/family-1/members.bin")) == snapshot)
        XCTAssertTrue(try Data(contentsOf: queueFile) == ciphertext)
        XCTAssertTrue(try Data(contentsOf: activeFile) == active)
        XCTAssertTrue(KeychainStore.data("native_credentials_v1") == credentials)
        XCTAssertEqual(keyDeletes, 0)
        XCTAssertNotNil(key)
        let originalRows = await queue.snapshot()
        XCTAssertEqual(originalRows.count, 1)
        let restarted = TokenStore(apiBase: { NativeRefreshFixtures.BASE })
        guard case .present = restarted.loadCredentials() else { return XCTFail("credential missing") }
        XCTAssertTrue(restarted.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        XCTAssertTrue(restarted.requiresRefreshSignIn())
        let reopened = OfflineVault(baseDir: directory, key: { [unowned self] in self.key })
        let rows = await reopened.queue("user-1").snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), [captureKey])
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 0)
    }

    func testSupersededSurvivesRestartWithoutAnotherPost() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 409, contentType: "application/json",
            body: #"{"detail":{"code":"refresh_superseded"}}"#) }
        let result = await repo.refreshAccess()
        XCTAssertEqual(result, .signInRequired)
        XCTAssertTrue(tokens.requiresRefreshSignIn())
        let restarted = TokenStore(apiBase: { NativeRefreshFixtures.BASE })
        _ = restarted.loadCredentials()
        let client = ApiService(tokens: restarted, session: session, baseURL: { URL(string: NativeRefreshFixtures.BASE)! })
        let second = try await client.refreshSession(XCTUnwrap(restarted.refreshOwner()))
        XCTAssertEqual(second, .signInRequired)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        XCTAssertNil(vault.heldUser())
        let rows = await repo.offlineQueue()!.snapshot()
        XCTAssertEqual(rows.filter { $0.willReplay }.count, 1)
        XCTAssertEqual(keyDeletes, 0)
    }

    func testNonTerminalAndMalformedRepliesKeepPendingQueueAndKey() async throws {
        let cases: [(Int, String, String)] = [
            (429, "application/json", #"{"detail":{"code":"refresh_retry_limit"}}"#),
            (503, "application/json", #"{"detail":{"code":"security_store_unavailable"}}"#),
            // ADR-0062: a refresh answered "update required" is deferred, never a refusal.
            (426, "application/json", #"{"detail":{"code":"client_upgrade_required","message":"x","minimum_version":"9.0"}}"#),
            (401, "text/html", "proxy"), (403, "text/html", "proxy"), (200, "application/json", "{}"),
            (200, "application/json", #"{"access_token":"","refresh_token":""}"#),
            (200, "application/json", #"{"access_token":"a","refresh_token":"r","session_id":"partial"}"#),
            (200, "text/html", "<html>portal</html>")]
        for (status, type, body) in cases {
            try tokens.save(NativeRefreshFixtures.pair())
            AuthStubURLProtocol.respond { _ in .init(status: status, contentType: type, body: body) }
            let result = await repo.refreshAccess()
            XCTAssertEqual(result, .offline)
            XCTAssertEqual(tokens.refreshOwner()?.refreshGeneration, 7)
            XCTAssertTrue(tokens.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
            XCTAssertNil(vault.heldUser())
            let rows = await repo.offlineQueue()!.snapshot()
            XCTAssertEqual(rows.filter { $0.willReplay }.count, 1)
            XCTAssertEqual(keyDeletes, 0)
        }
    }

    func testRetentionActiveMarkerRemovalFailureKeepsAuthAndCiphertext() async throws {
        _ = try await tokens.markRefreshSuperseded(XCTUnwrap(tokens.refreshOwner()))
        let auth = KeychainStore.data("native_credentials_v1")
        let queue = try XCTUnwrap(repo.offlineQueue())
        let file = directory.appendingPathComponent("user-1/queue.bin")
        let ciphertext = try Data(contentsOf: file)
        vault.beforeRetentionActiveRemoval = { throw CredentialStorageError() }
        do { _ = try await repo.beginReauthentication(); XCTFail("pointer failure acknowledged") } catch {}
        XCTAssertTrue(KeychainStore.data("native_credentials_v1") == auth)
        XCTAssertTrue(try Data(contentsOf: file) == ciphertext)
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.count, 1)
        XCTAssertEqual(keyDeletes, 0)
        XCTAssertNotNil(vault.activeScope())
        XCTAssertEqual(vault.heldUser(), "user-1")
        vault.beforeRetentionActiveRemoval = {}
        let retained = try await repo.beginReauthentication()
        XCTAssertTrue(retained)
        XCTAssertNil(tokens.refreshOwner())
        XCTAssertNil(vault.activeScope())
        XCTAssertEqual(repo.reconcileHeldVault("user-1"), .resumed)
        let reopened = await repo.offlineQueue()!.snapshot()
        XCTAssertEqual(reopened.map(\.idempotencyKey), [captureKey])
    }

    private func installedPublication() throws -> VaultRefreshGuard {
        try XCTUnwrap(Mirror(reflecting: repo!).children.first { $0.label == "vaultPublication" }?.value as? VaultRefreshGuard)
    }

    func testABackgroundWriteDuringRetentionCannotRefuseReauthentication() async throws {
        _ = try await tokens.markRefreshSuperseded(XCTUnwrap(tokens.refreshOwner()))
        let publication = try installedPublication()
        let vault = vault!
        let entered = DispatchSemaphore(value: 0)
        let ended = expectation(description: "background write ended")
        vault.beforeRetentionActiveRemoval = {
            Thread.detachNewThread {
                publication.publish { entered.signal(); vault.setActiveScope("user-1", "family-1") }
                ended.fulfill()
            }
            // Time for the write to get past the guard, if the guard lets it.
            _ = entered.wait(timeout: .now() + 1)
        }
        let retained = try await repo.beginReauthentication()
        await fulfillment(of: [ended], timeout: 30)
        XCTAssertTrue(retained)
        XCTAssertNil(tokens.refreshOwner())
        XCTAssertNil(vault.activeScope())
        XCTAssertEqual(vault.heldUser(), "user-1")
        XCTAssertTrue(try installedPublication().active)
    }

    func testReauthenticationOvertakenByANewLoginLeavesAWorkingGuard() async throws {
        _ = try await tokens.markRefreshSuperseded(XCTUnwrap(tokens.refreshOwner()))
        let tokens = tokens!
        vault.beforeRetentionActiveRemoval = {
            try tokens.save(NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID))
        }
        let retained = try await repo.beginReauthentication()
        XCTAssertFalse(retained)
        XCTAssertEqual(tokens.refreshOwner()?.sessionId, NativeRefreshFixtures.OTHER_SID)
        XCTAssertTrue(try installedPublication().active)
    }

    func testRetentionScopeChangedDoesNothing() throws {
        let stamp = vault.scopeStamp()
        vault.setActiveScope("user-2", "family-2")
        XCTAssertFalse(try vault.retainForReauthentication(expected: stamp))
        XCTAssertEqual(vault.activeScope()?.user, "user-2")
        XCTAssertNil(vault.heldUser())
        XCTAssertNotNil(tokens.refreshOwner())
    }

    func testExplicitSignInKeepsQueueForSameUserOnly() async throws {
        _ = try await tokens.markRefreshSuperseded(XCTUnwrap(tokens.refreshOwner()))
        let retained = try await repo.beginReauthentication()
        XCTAssertTrue(retained)
        XCTAssertNil(tokens.refreshOwner())
        XCTAssertEqual(keyDeletes, 0)
        XCTAssertEqual(repo.reconcileHeldVault("user-2"), .discarded)
        XCTAssertFalse(FileManager.default.fileExists(atPath: directory.appendingPathComponent("user-1/queue.bin").path))
        XCTAssertEqual(keyDeletes, 1)
    }

    func testRestartAfterManualHoldBeforeClearKeepsClaim() async throws {
        _ = try await tokens.markRefreshSuperseded(XCTUnwrap(tokens.refreshOwner()))
        XCTAssertTrue(try vault.retainForReauthentication(expected: vault.scopeStamp()))
        let restarted = TokenStore(apiBase: { NativeRefreshFixtures.BASE })
        _ = restarted.loadCredentials()
        XCTAssertTrue(restarted.requiresRefreshSignIn())
        let retained = try await repo.beginReauthentication()
        XCTAssertTrue(retained)
        XCTAssertEqual(vault.heldUser(), "user-1")
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 0)
        XCTAssertEqual(keyDeletes, 0)
    }

    func testLostResponseRestartsWithSameBodyBeyondGrace() async throws {
        let deliveries = RefreshDeliveries()
        AuthStubURLProtocol.respondAsync { request in
            let count = await deliveries.addAtFixedInstant(Self.body(request))
            if count == 1 { return .init(status: 0, contentType: nil, body: "", error: URLError(.networkConnectionLost)) }
            return .init(status: 200, contentType: "application/json",
                body: String(decoding: try! JSONEncoder().encode(NativeRefreshFixtures.pair(generation: 8)), as: UTF8.self))
        }
        let first = await repo.refreshAccess()
        XCTAssertEqual(first, .offline)
        let restarted = TokenStore(requestIdFactory: { throw CredentialStorageError() }, apiBase: { NativeRefreshFixtures.BASE })
        _ = restarted.loadCredentials()
        let client = ApiService(tokens: restarted, session: session, baseURL: { URL(string: NativeRefreshFixtures.BASE)! })
        let result = try await client.refreshSession(XCTUnwrap(restarted.refreshOwner()))
        guard case .refreshed = result else { return XCTFail("restart did not recover") }
        let bodies = await deliveries.bodies
        XCTAssertEqual(bodies.count, 2)
        XCTAssertTrue(bodies.first == bodies.last)
        let instants = await deliveries.deliveryInstants
        let rotations = await deliveries.rotations
        XCTAssertEqual(rotations, 1)
        let parser = ISO8601DateFormatter()
        XCTAssertEqual(try XCTUnwrap(parser.date(from: instants.last!)).timeIntervalSince(XCTUnwrap(parser.date(from: instants.first!))), 31)
        XCTAssertEqual(restarted.refreshOwner()?.refreshGeneration, 8)
    }

    func testCooldownResumesSamePendingOperation() async throws {
        let deliveries = RefreshDeliveries()
        AuthStubURLProtocol.respondAsync { request in
            let count = await deliveries.add(Self.body(request))
            if count == 1 { return .init(status: 429, contentType: "application/json", body: "{}", headers: ["Retry-After": "120"]) }
            return .init(status: 200, contentType: "application/json",
                body: String(decoding: try! JSONEncoder().encode(NativeRefreshFixtures.pair(generation: 8)), as: UTF8.self))
        }
        let first = await repo.refreshAccess(), blocked = await repo.refreshAccess()
        XCTAssertEqual(first, .offline); XCTAssertEqual(blocked, .offline)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        retryClock.advance(120)
        let resumed = await repo.refreshAccess()
        XCTAssertEqual(resumed, .ok)
        let bodies = await deliveries.bodies
        XCTAssertEqual(bodies.count, 2)
        XCTAssertTrue(bodies.first == bodies.last)
        XCTAssertNil(tokens.pendingRefreshRequestId())
    }

    func testStagingFailureBlocksResourceRetryAndReplay() async throws {
        try NativeRefreshFixtures.saveRefreshOnly(tokens, pair: NativeRefreshFixtures.pair())
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let predecessor = try XCTUnwrap(KeychainStore.data("native_credentials_v1"))
        XCTAssertNil(tokens.pendingRefreshRequestId())
        failCredentialWrite = true
        AuthStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "application/json",
                  body: String(decoding: try! JSONEncoder().encode(NativeRefreshFixtures.pair(generation: 8)), as: UTF8.self))
        }
        // Fail the FIRST pending write: an already-durable pending operation needs no rewrite.
        let result = await repo.refreshAccess()
        XCTAssertEqual(result, .offline)
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 0)
        do { _ = try await api.me(); XCTFail("unstaged refresh sent resource") } catch {}
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 0)
        await ReplayWorker.drain(repo)
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 0)
        XCTAssertTrue(tokens.refreshOwner() == owner)
        XCTAssertNil(tokens.pendingRefreshRequestId())
        XCTAssertTrue(KeychainStore.data("native_credentials_v1") == predecessor)
        let rows = await repo.offlineQueue()!.snapshot()
        XCTAssertEqual(rows.filter { $0.willReplay }.count, 1)
        XCTAssertEqual(keyDeletes, 0)
    }

    func testExpiryAloneHoldsQueueAndOtherRefusalsWipe() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 401, contentType: "application/json", body: #"{"detail":{"code":"refresh_expired"}}"#) }
        let expired = await repo.refreshAccess()
        XCTAssertEqual(expired, .expired)
        XCTAssertNil(tokens.refreshOwner())
        XCTAssertEqual(vault.heldUser(), "user-1")
        XCTAssertEqual(keyDeletes, 0)
        XCTAssertEqual(repo.reconcileHeldVault("user-1"), .resumed)
        let rows = await repo.offlineQueue()!.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), [captureKey])
        try tokens.save(NativeRefreshFixtures.pair())
        AuthStubURLProtocol.respond { _ in .init(status: 401, contentType: "application/json", body: #"{"detail":{"code":"revoked"}}"#) }
        let revoked = await repo.refreshAccess()
        XCTAssertEqual(revoked, .rejected)
        XCTAssertFalse(FileManager.default.fileExists(atPath: directory.appendingPathComponent("user-1/queue.bin").path))
        XCTAssertEqual(keyDeletes, 1)
    }

    func testNewOwnerDoesNotJoinOldFlight() async throws {
        let old = try XCTUnwrap(tokens.refreshOwner())
        let first = Task { try await api.refreshSession(old) }
        await fulfillment(of: [arrived], timeout: 10)
        try tokens.save(NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID))
        AuthStubURLProtocol.respond { _ in .init(status: 503, contentType: "application/json", body: "{}") }
        let newResult = await repo.refreshAccess()
        XCTAssertEqual(newResult, .offline)
        await release.open()
        let oldResult = try await first.value
        XCTAssertEqual(oldResult, .rejected)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 2)
        XCTAssertEqual(tokens.refreshOwner()?.sessionId, NativeRefreshFixtures.OTHER_SID)
    }
    func testSupersededWithNewDurableOwnerRetriesResourceOnce() async throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        AuthStubURLProtocol.respondAsync { [self] request in
            if request.url?.path == "/auth/refresh" {
                let saved = try! await tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8))
                XCTAssertTrue(saved)
                return .init(status: 409, contentType: "application/json", body: #"{"detail":{"code":"refresh_superseded"}}"#)
            }
            if request.value(forHTTPHeaderField: "Authorization") == "Bearer fixture-access-1" {
                return .init(status: 200, contentType: "application/json", body: #"{"id":"user-1","email":"a@example.test","display_name":"T"}"#)
            }
            return .init(status: 401, contentType: "application/json", body: "{}")
        }
        let me = try await api.me()
        XCTAssertEqual(me.id, "user-1")
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/me"), 2)
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 3)
        XCTAssertFalse(tokens.requiresRefreshSignIn())
        XCTAssertEqual(keyDeletes, 0)
    }

    func testCrashAfterExpiryHoldBeforeCredentialClear() async throws {
        let held = expectation(description: "hold durable before credential clear")
        let finish = DispatchSemaphore(value: 0)
        let factory = try XCTUnwrap(tokens.rejectionCleanupFactory)
        tokens.rejectionCleanupFactory = { reservation, refusal in
            let cleanup = factory(reservation, refusal)
            return { let applied = cleanup(); held.fulfill(); XCTAssertEqual(finish.wait(timeout: .now() + 10), .success); return applied }
        }
        AuthStubURLProtocol.respond { _ in .init(status: 401, contentType: "application/json", body: #"{"detail":{"code":"refresh_expired"}}"#) }
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let attempt = Task { try await api.refreshSession(owner) }
        await fulfillment(of: [held], timeout: 10)
        let restarted = TokenStore(apiBase: { NativeRefreshFixtures.BASE })
        guard case .present = restarted.loadCredentials() else { finish.signal(); return XCTFail("credential cleared before hold") }
        XCTAssertEqual(vault.heldUser(), "user-1")
        XCTAssertNil(vault.activeScope())
        XCTAssertTrue(FileManager.default.fileExists(atPath: directory.appendingPathComponent("user-1/queue.bin").path))
        XCTAssertEqual(keyDeletes, 0)
        finish.signal()
        let result = try await attempt.value
        XCTAssertEqual(result, .refused(.expired))
    }

    func testNewLoginDuringExpiryCleanupKeepsNewScope() async throws {
        let started = expectation(description: "cleanup reserved")
        let finish = DispatchSemaphore(value: 0)
        let previous = try XCTUnwrap(Mirror(reflecting: repo!).children.first { $0.label == "vaultPublication" }?.value as? VaultRefreshGuard)
        repo.onReservedPublicationDetached = { started.fulfill(); XCTAssertEqual(finish.wait(timeout: .now() + 10), .success) }
        defer { finish.signal() }
        AuthStubURLProtocol.respond { _ in .init(status: 401, contentType: "application/json", body: #"{"detail":{"code":"refresh_expired"}}"#) }
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let attempt = Task { try await api.refreshSession(owner) }
        await fulfillment(of: [started], timeout: 10)
        try tokens.save(NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID))
        vault.setActiveScope("user-2", "family-2")
        XCTAssertTrue(vault.write("user-2", "family-2", "members", "[]"))
        finish.signal()
        let result = try await attempt.value
        XCTAssertEqual(result, .unreachable)
        XCTAssertEqual(tokens.refreshOwner()?.sessionId, NativeRefreshFixtures.OTHER_SID)
        XCTAssertEqual(vault.activeScope()?.user, "user-2")
        XCTAssertEqual(vault.read("user-2", "family-2", "members")?.json, "[]")
        XCTAssertEqual(keyDeletes, 0)
        let current = try XCTUnwrap(Mirror(reflecting: repo!).children.first { $0.label == "vaultPublication" }?.value as? VaultRefreshGuard)
        XCTAssertFalse(previous === current)
        XCTAssertFalse(previous.active)
        XCTAssertTrue(current.active)
        XCTAssertNil(vault.heldUser())
    }

    func testStorageFailureBlocksResourceRetryAndReplay() async throws {
        let attempt = Task { try await api.me() }
        await fulfillment(of: [arrived], timeout: 10)
        let predecessor = try XCTUnwrap(KeychainStore.data("native_credentials_v1"))
        failCredentialWrite = true
        await release.open()
        do { _ = try await attempt.value; XCTFail("uncommitted successor retried resource") } catch {}
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/me"), 1)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        await ReplayWorker.drain(repo)
        // The explicit drain retries the same durable refresh; neither resource is sent.
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 2)
        let bodies = await refreshDeliveries.bodies
        XCTAssertEqual(bodies.count, 2)
        XCTAssertTrue(bodies.allSatisfy {
            $0.request_id == NativeRefreshFixtures.RID && $0.refresh_token == NativeRefreshFixtures.R0
        })
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/me"), 1)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/families/family-1/measurements"), 0)
        XCTAssertTrue(KeychainStore.data("native_credentials_v1") == predecessor)
        XCTAssertEqual(tokens.refreshOwner()?.refreshGeneration, 7)
        XCTAssertTrue(tokens.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        let rows = await repo.offlineQueue()!.snapshot()
        XCTAssertEqual(rows.filter { $0.willReplay }.count, 1)
        XCTAssertEqual(keyDeletes, 0)
    }

    func testRestartAfterSuccessorCommitDoesNotSendPredecessor() async throws {
        await release.open()
        let result = await repo.refreshAccess()
        XCTAssertEqual(result, .ok)
        let restarted = TokenStore(apiBase: { NativeRefreshFixtures.BASE })
        guard case .present = restarted.loadCredentials() else { return XCTFail("missing committed successor") }
        XCTAssertFalse(restarted.hasPendingRefresh())
        let client = ApiService(tokens: restarted, session: session, baseURL: { URL(string: NativeRefreshFixtures.BASE)! })
        let me = try await client.me()
        XCTAssertEqual(me.id, "user-1")
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        XCTAssertEqual(restarted.refreshOwner()?.refreshGeneration, 8)
    }

    func testAbsentVaultAndRepeatedRetentionAreSafe() async throws {
        let empty = OfflineVault(baseDir: directory.appendingPathComponent("never-created"), key: { [self] in key })
        XCTAssertTrue(try empty.retainForReauthentication(expected: empty.scopeStamp()))
        XCTAssertTrue(try vault.retainForReauthentication(expected: vault.scopeStamp()))
        XCTAssertTrue(try vault.retainForReauthentication(expected: vault.scopeStamp()))
        XCTAssertEqual(vault.heldUser(), "user-1")
        XCTAssertEqual(repo.reconcileHeldVault("user-1"), .resumed)
        let rows = await repo.offlineQueue()!.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), [captureKey])
    }

    func testStaleScopeCannotClearCredentialsBeforeExpiryHold() async throws {
        let factory = try XCTUnwrap(tokens.rejectionCleanupFactory)
        tokens.rejectionCleanupFactory = { [self] reservation, refusal in
            let cleanup = factory(reservation, refusal)
            return { self.vault.setActiveScope("user-1", "family-2"); return cleanup() }
        }
        AuthStubURLProtocol.respond { _ in .init(status: 401, contentType: "application/json", body: #"{"detail":{"code":"refresh_expired"}}"#) }
        let result = await repo.refreshAccess()
        XCTAssertEqual(result, .offline)
        XCTAssertNotNil(tokens.refreshOwner())
        XCTAssertNil(vault.heldUser())
        XCTAssertEqual(vault.activeScope()?.family, "family-2")
        XCTAssertEqual(keyDeletes, 0)
        tokens.rejectionCleanupFactory = factory
        let retry = await repo.refreshAccess()
        XCTAssertEqual(retry, .expired)
        XCTAssertNil(tokens.refreshOwner())
        XCTAssertEqual(vault.heldUser(), "user-1")
    }

    func testLockedAndSupersededDrainsStopWithoutSend() async throws {
        let plaintext = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
        try tokens.enablePinLock(PinLock.seal("246813", Data(plaintext.utf8)), PinLock.sealFillerDuress(), realPin: "246813")
        tokens.clearMemory()
        await ReplayWorker.drain(repo)
        try await tokens.unlockCredentials(plaintext, proof: tokens.beginUnlock(), pin: "246813")
        _ = try await tokens.markRefreshSuperseded(XCTUnwrap(tokens.refreshOwner()))
        await ReplayWorker.drain(repo)
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 0)
        let rows = await repo.offlineQueue()!.snapshot()
        XCTAssertEqual(rows.filter { $0.willReplay }.count, 1)
    }

    func testHeadlessRefusalFinalizesOnlyTheReservedOwner() async throws {
        let finalized = expectation(description: "headless finalization")
        let cleanup = tokens.onReservedSessionFinalized
        tokens.onReservedSessionFinalized = { cleanup(); finalized.fulfill() }
        AuthStubURLProtocol.respond { _ in .init(status: 401, contentType: "application/json", body: #"{"detail":{"code":"revoked"}}"#) }
        let result = await repo.refreshAccess()
        XCTAssertEqual(result, .rejected)
        await fulfillment(of: [finalized], timeout: 10)
        XCTAssertEqual(keyDeletes, 1)
    }

    func testCancelledReauthenticationKeepsHeldQueue() async throws {
        _ = try await tokens.markRefreshSuperseded(XCTUnwrap(tokens.refreshOwner()))
        let retained = try await repo.beginReauthentication()
        XCTAssertTrue(retained)
        repo.abandonSignIn()
        XCTAssertEqual(vault.heldUser(), "user-1")
        XCTAssertEqual(keyDeletes, 0)
        XCTAssertTrue(FileManager.default.fileExists(atPath: directory.appendingPathComponent("user-1/queue.bin").path))
        XCTAssertEqual(repo.reconcileHeldVault("user-1"), .resumed)
        let rows = await repo.offlineQueue()!.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), [captureKey])
    }

}

private actor RefreshDeliveries {
    /// Decoded: a repeated request may send its keys in another order.
    private(set) var bodies: [NativeRefreshRequest] = []
    private(set) var deliveryInstants: [String] = []
    var rotations: Int { Set(bodies).count }
    func addAtFixedInstant(_ body: Data) -> Int {
        deliveryInstants.append(["2026-10-18T12:00:00Z", "2026-10-18T12:00:31Z"][bodies.count])
        return add(body)
    }
    func add(_ body: Data) -> Int {
        bodies.append(try! JSONDecoder().decode(NativeRefreshRequest.self, from: body))
        return bodies.count
    }
}
