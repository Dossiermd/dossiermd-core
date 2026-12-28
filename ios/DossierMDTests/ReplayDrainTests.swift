import CryptoKit
import XCTest
@testable import DossierMD

/// The REAL `ReplayWorker.drain` over a real repository, vault queue and ApiService, answered by the
/// `AuthStubURLProtocol` from ApiServiceAuthTests.
///
/// The queue is the only copy of an entry the user was told is "Saved on this device". The drain
/// used to decide on status class alone: one captive portal's HTML 403 parked every queued row
/// behind "won't send on its own", and the 200 sign-in page URLSession followed a portal's redirect
/// to deleted the row as if DossierMD had stored it.
final class ReplayDrainTests: XCTestCase {
    private var clock = MutableRetryClock()
    private var directory: URL!
    private let key = SymmetricKey(data: Data(repeating: 9, count: 32))
    private var tokens: TokenStore!
    private var repo: DossierMDRepository!
    private var vault: OfflineVault!

    override func setUpWithError() throws {
        clock = MutableRetryClock()
        directory = FileManager.default.temporaryDirectory.appendingPathComponent("drain-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        AuthStubURLProtocol.reset()
        tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config))
        let vault = OfflineVault(baseDir: directory, key: { [key] in key }, retryClock: clock.clock)
        self.vault = vault
        vault.setActiveScope("user-1", "family-1")
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
    }

    override func tearDownWithError() throws {
        VaultUnlockPrompt.shared.clear()
        tokens.clear()
        AuthStubURLProtocol.reset()
        try? FileManager.default.removeItem(at: directory)
    }

    private func row(_ key: String, _ kind: String = "measurement", _ path: String = "measurements",
                     method: String = "POST") -> OfflineQueue.PendingWrite {
        var write = OfflineQueue.PendingWrite(idempotencyKey: key, kind: kind, familyId: "family-1",
            pathSuffix: path, bodyJson: #"{"member_id":"m1"}"#, capturedAtEpochMs: 1_792_152_000_000)
        write.method = method
        return write
    }

    private var writes: [URLRequest] {
        AuthStubURLProtocol.requests.filter { $0.url?.path.contains("/families/family-1/") == true && ["POST", "PUT"].contains($0.httpMethod ?? "") }
    }

    func testJson2xxWithoutVerifiedIdKeepsCapture() async throws {
        // TWIN: ReplayUnreachableAnswerTest.json_2xx_without_verified_id_keeps_capture.
        let vectors: [(Int, String)] = [(201, ""), (201, "{"), (200, "{}"), (201, #"{"id":null}"#),
            (201, #"{"id":""}"#), (201, #"{"id":" \t\n"}"#), (201, #"{"id":42}"#), (201, #"{"id":true}"#),
            (201, #"{"id":"saved","idempotent_replay":"true"}"#), (201, #"{"id":"saved","idempotent_replay":null}"#), (204, "")]
        for method in ["POST", "PUT"] { for (status, body) in vectors {
            try tearDownWithError(); try setUpWithError() // fresh encrypted vault, owner and transport per vector
            let queue = try XCTUnwrap(repo.offlineQueue())
            let original = row("invalid-ack-key", method == "PUT" ? "journal_entry" : "measurement",
                               method == "PUT" ? "journal-entries" : "measurements", method: method)
            try await queue.enqueue(original); try await queue.enqueue(row("next-eligible-key"))
            AuthStubURLProtocol.respond { _ in .init(status: status, contentType: status == 204 ? nil : "application/json", body: body) }
            await ReplayWorker.drain(repo)
            let rows = await queue.snapshot()
            let retained = try XCTUnwrap(rows.first)
            XCTAssertEqual(rows.count, 2); XCTAssertEqual(writes.count, 1)
            XCTAssertEqual(writes.first?.httpMethod, method)
            XCTAssertEqual(writes.first?.value(forHTTPHeaderField: "Idempotency-Key"), original.idempotencyKey)
            XCTAssertEqual(RepoStubURLProtocol.bodyData(writes[0]), Data(original.bodyJson.utf8))
            XCTAssertEqual(retained.bodyJson, original.bodyJson); XCTAssertEqual(retained.capturedAtEpochMs, original.capturedAtEpochMs)
            XCTAssertNil(retained.confirmedId); XCTAssertNil(retained.failureStatus); XCTAssertEqual(retained.serverFailures, 0)
            XCTAssertTrue(retained.willReplay); XCTAssertNotNil(tokens.refreshOwner())
            let reopened = await OfflineQueue(baseDir: directory, key: { [key] in key }, userId: "user-1", retryClock: clock.clock).snapshot()
            XCTAssertEqual(reopened.count, 2); XCTAssertEqual(reopened.first?.bodyJson, original.bodyJson)
            XCTAssertEqual(reopened.first?.idempotencyKey, original.idempotencyKey)
            XCTAssertEqual(reopened.first?.capturedAtEpochMs, original.capturedAtEpochMs)
            AuthStubURLProtocol.respond { request in
                guard ["POST", "PUT"].contains(request.httpMethod ?? "") else { return .init(status: 503, contentType: "text/html", body: "") }
                return .init(status: 201, contentType: "application/json", body: request.value(forHTTPHeaderField: "Idempotency-Key") == original.idempotencyKey
                    ? #"{"id":"saved-1","idempotent_replay":true}"# : #"{"id":"saved-2"}"#)
            }
            await ReplayWorker.drain(repo)
            XCTAssertEqual(writes.count, 3)
            XCTAssertEqual(RepoStubURLProtocol.bodyData(writes[1]), Data(original.bodyJson.utf8))
            XCTAssertEqual(writes[1].value(forHTTPHeaderField: "Idempotency-Key"), original.idempotencyKey)
            let projection = await queue.projectionSnapshot()
            let ack = try XCTUnwrap(projection.first { $0.idempotencyKey == original.idempotencyKey })
            XCTAssertEqual(ack.confirmedId, "saved-1"); XCTAssertFalse(ack.willReplay)
        } }
    }

    /// A retry tapped while a drain runs gets one more drain, which starts after the tap; an automatic
    /// trigger leaves the running drain alone. TWIN: Android ReplayTrigger.USER_RETRY / CAPTURE.
    @MainActor
    func testAUserRetryDuringADrainStartsOneMoreDrain() async {
        let original = OfflineReplay.runner
        defer { OfflineReplay.runner = original }
        for (userRetry, expected) in [(false, 1), (true, 2)] {
            let gate = Parked<Void>("first drain")
            var drains = 0
            OfflineReplay.runner = CoalescedRun { @MainActor in
                drains += 1
                if drains == 1 { await gate.wait() }
            }
            OfflineReplay.schedule()
            await fulfillment(of: [gate.entered], timeout: 30)
            for _ in 0..<3 { OfflineReplay.schedule(userRetry: userRetry) }
            // Each schedule hops to the main actor first: let all three get there.
            for _ in 0..<20 { await Task.yield() }
            gate.release(())
            for _ in 0..<200 where OfflineReplay.runner.isRunning { try? await Task.sleep(nanoseconds: 10_000_000) }
            XCTAssertFalse(OfflineReplay.runner.isRunning)
            XCTAssertEqual(drains, expected)
        }
    }

    /// TWIN: Android SessionReplayPolicyTest, the same four strings.
    func testTheRefusalNoticeReadsAsOnAndroid() {
        XCTAssertEqual(refusedSyncNotificationTitle(1), "The server wouldn't accept an entry")
        XCTAssertEqual(refusedSyncNotificationTitle(4), "The server wouldn't accept 4 entries")
        XCTAssertEqual(refusedSyncNotificationBody(1), "It's still saved on this device. Open DossierMD to retry it or discard it.")
        XCTAssertEqual(refusedSyncNotificationBody(4), "They're still saved on this device. Open DossierMD to retry them or discard them.")
    }

    func testExpiredAndPrunableCapturesNeverReachHttpButTheLastSafeMillisecondDoes() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        let original = row("last-safe-key")
        try await queue.enqueue(original)
        clock.wall += 358 * 86_400_000 - 1
        AuthStubURLProtocol.respond { request in
            request.httpMethod == "POST" ? .init(status: 201, contentType: "application/json", body: #"{"id":"saved-1","idempotent_replay":true}"#)
                : .init(status: 503, contentType: "text/html", body: "")
        }
        await ReplayWorker.drain(repo)
        XCTAssertEqual(writes.count, 1)
        for (index, age) in [Int64(358 * 86_400_000), Int64(365 * 86_400_000 + 1)].enumerated() {
            let old = row("expired-key-\(index)")
            try await queue.enqueue(old); clock.wall = original.capturedAtEpochMs + age
            await ReplayWorker.drain(repo)
            XCTAssertEqual(writes.count, 1)
            let rows = await queue.snapshot()
            XCTAssertEqual(rows.first { $0.idempotencyKey == old.idempotencyKey }?.retryBlockedReason, "expired")
            XCTAssertNotNil(tokens.refreshOwner())
        }
    }

    @MainActor
    func testSyncFailureLateAddJoinsEveryExitDrain() async throws {
        for exit in Exit.allCases {
            let f = ReminderPollFixture(stage: .add)
            addTeardownBlock { await f.close() }
            let queue = try XCTUnwrap(f.repo.offlineQueue())
            try await queue.enqueue(row("refused-entry"))
            ReminderLifecycleURLProtocol.reply("/measurements", status: 404, body: #"{"detail":"not found"}"#)
            let drain = Task { await ReplayWorker.drain(f.repo) }
            await fulfillment(of: [f.parked], timeout: 30)
            let retirement = f.begin(exit)
            XCTAssertFalse(retirement.isFinished)
            f.release()
            await retirement.finish()
            await drain.value
            XCTAssertTrue(f.deliveredIds.isEmpty)
            XCTAssertTrue(f.pendingIds.isEmpty)
            XCTAssertTrue(f.tokens.shownNotificationIds().isEmpty)
            XCTAssertEqual(f.addAttempts, ["mm-offline-sync-failed"])
            await f.close()
        }
    }

    @MainActor
    func testOwnedSyncFailureNotifiesWithoutReminderShownIdsAndRetainsEntry() async throws {
        let f = ReminderPollFixture()
        addTeardownBlock { await f.close() }
        let queue = try XCTUnwrap(f.repo.offlineQueue())
        try await queue.enqueue(row("refused-entry"))
        ReminderLifecycleURLProtocol.reply("/measurements", status: 404, body: #"{"detail":"not found"}"#)
        await ReplayWorker.drain(f.repo)
        XCTAssertEqual(f.deliveredIds, ["mm-offline-sync-failed"])
        XCTAssertTrue(f.tokens.shownNotificationIds().isEmpty)
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.failureStatus), [404])
    }

    @MainActor
    func testRetirementBeforeSyncFailurePublishMakesNoAdd() async throws {
        let f = ReminderPollFixture()
        addTeardownBlock { await f.close() }
        let queue = try XCTUnwrap(f.repo.offlineQueue())
        try await queue.enqueue(row("refused-entry"))
        let receipt = Parked<Void>("refused replay receipt")
        ReminderLifecycleURLProtocol.reply("/measurements", status: 404, body: #"{"detail":"not found"}"#)
        ReminderLifecycleURLProtocol.park("/measurements", receipt)
        let drain = Task { await ReplayWorker.drain(f.repo) }
        await fulfillment(of: [receipt.entered], timeout: 30)
        await f.begin(.familySwitch).finish() // Queue/session stay current; notification ownership does not.
        receipt.release(())
        await drain.value
        XCTAssertTrue(f.addAttempts.isEmpty)
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.failureStatus), [404])
    }

    @MainActor
    func testReplayWithoutAdoptedNotificationOwnerStillRetainsRefusal() async throws {
        let f = ReminderPollFixture()
        addTeardownBlock { await f.close() }
        let queue = try XCTUnwrap(f.repo.offlineQueue())
        try await queue.enqueue(row("refused-entry"))
        await f.begin(.familySwitch).finish()
        ReminderLifecycleURLProtocol.reply("/measurements", status: 404, body: #"{"detail":"not found"}"#)
        await ReplayWorker.drain(f.repo)
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.failureStatus), [404])
        XCTAssertTrue(f.addAttempts.isEmpty)
    }

    func testAnHtml403StopsTheDrainAndParksNothing() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        try await queue.enqueue(row("key-a-aaaaaaaa"))
        try await queue.enqueue(row("key-b-aaaaaaaa", "dose", "doses"))
        AuthStubURLProtocol.respond { _ in
            .init(status: 403, contentType: "text/html; charset=utf-8", body: "<html>Sign in to the Wi-Fi</html>")
        }

        await ReplayWorker.drain(repo)

        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["key-a-aaaaaaaa", "key-b-aaaaaaaa"])
        XCTAssertEqual(rows.compactMap(\.failureStatus), [], "an appliance's answer parked a row")
        XCTAssertEqual(writes.count, 2, "one more entry is tried, then the drain stops")
        XCTAssertEqual(rows.map(\.serverFailures), [0, 0], "the account could not be read either")
    }

    func testA200HtmlStopsTheDrainWithoutDequeueing() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        try await queue.enqueue(row("key-a-aaaaaaaa"))
        try await queue.enqueue(row("key-b-aaaaaaaa"))
        AuthStubURLProtocol.respond { _ in .init(status: 200, contentType: "text/html", body: "<html>portal</html>") }

        await ReplayWorker.drain(repo)

        let rows = await queue.snapshot()
        XCTAssertEqual(rows.count, 2, "a portal's page is not a receipt")
        XCTAssertEqual(writes.count, 1)
    }

    func testDossierMDsReceiptsDrainTheQueueAndAPutEntryReplaysAsPut() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        try await queue.enqueue(row("key-a-aaaaaaaa"))
        try await queue.enqueue(row("key-j-aaaaaaaa", "journal_entry", "journal-entries", method: "PUT"))
        AuthStubURLProtocol.respond { request in
            request.url?.path.contains("/families/family-1/") == true
                ? .init(status: 201, contentType: "application/json", body: #"{"id":"x","idempotent_replay":false}"#)
                : .init(status: 503, contentType: "text/html", body: "") // the post-drain session reload
        }

        await ReplayWorker.drain(repo)

        let rows = await queue.snapshot()
        XCTAssertTrue(rows.isEmpty)
        XCTAssertEqual(writes.map { $0.httpMethod ?? "" }, ["POST", "PUT"])
        XCTAssertEqual(writes.map { $0.value(forHTTPHeaderField: "Idempotency-Key") ?? "" },
                       ["key-a-aaaaaaaa", "key-j-aaaaaaaa"])
    }

    func testDossierMDsOwnRefusalParksItsEntryAndTheDrainGoesOn() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        try await queue.enqueue(row("key-a-aaaaaaaa"))
        try await queue.enqueue(row("key-b-aaaaaaaa"))
        AuthStubURLProtocol.respond { request in
            switch request.value(forHTTPHeaderField: "Idempotency-Key") {
            case "key-a-aaaaaaaa": return .init(status: 422, contentType: "application/json", body: #"{"detail":"bad"}"#)
            case "key-b-aaaaaaaa": return .init(status: 201, contentType: "application/json", body: #"{"id":"b"}"#)
            default: return .init(status: 503, contentType: "text/html", body: "")
            }
        }

        await ReplayWorker.drain(repo)

        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["key-a-aaaaaaaa"])
        XCTAssertEqual(rows.first?.failureStatus, 422)
    }

    // MARK: - A poisoned head (twin of android ReplayPoisonedHeadTest)

    // One entry the server keeps failing must not hold every entry behind it. A 5xx used to stop
    // the drain at the head, so a body DossierMD fails DETERMINISTICALLY (a regression that 500s one
    // metric, a route the proxy times out on) sat there for ever and everything captured after it
    // waited behind it. Now a 5xx passes over its entry, once, to the next one that may go first.
    // When no other entry gets an answer, one read of `/me` decides whether it was an outage.

    /// Answers each write by its Idempotency-Key ([statuses], JSON; anything unlisted is created)
    /// and records the keys in the order they were sent. Everything else (the post-drain session
    /// reload) is a 503 page.
    private func answer(_ statuses: [String: Int], pages: Set<String> = [],
                        me: @escaping () -> AuthStubURLProtocol.Reply = { .init(status: 503, contentType: "text/html", body: "") }) {
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/me") == true { return me() }
            guard request.url?.path.contains("/families/family-1/") == true else {
                return .init(status: 503, contentType: "text/html", body: "")
            }
            let key = request.value(forHTTPHeaderField: "Idempotency-Key") ?? ""
            let code = statuses[key] ?? 201
            if pages.contains(key) { return .init(status: code, contentType: "text/html", body: "<html>proxy</html>") }
            return .init(status: code, contentType: "application/json",
                         body: (200 ..< 300).contains(code) ? #"{"id":"row"}"# : #"{"detail":"Internal Server Error"}"#)
        }
    }

    private var sentKeys: [String] { writes.map { $0.value(forHTTPHeaderField: "Idempotency-Key") ?? "" } }

    func testAPoisonedHeadPassesToTheNextEntry() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        answer(["poisoned-head": 500])
        for key in ["poisoned-head", "glucose-0800", "glucose-0900"] { try await queue.enqueue(row(key)) }

        await ReplayWorker.drain(repo)

        XCTAssertEqual(sentKeys, ["poisoned-head", "glucose-0800", "glucose-0900"])
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.count, 1)
        let left = try XCTUnwrap(rows.first)
        XCTAssertEqual(left.idempotencyKey, "poisoned-head")
        XCTAssertTrue(left.willReplay, "one strike is not a verdict: it stays in the drain")
        XCTAssertEqual(left.serverFailures, 1, "DossierMD answered the next entry, so the 5xx was about this one")
    }

    func testASecondConsecutive5xxStopsTheDrain() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        answer(["outage-a-key": 503, "outage-b-key": 503, "outage-c-key": 503])
        for key in ["outage-a-key", "outage-b-key", "outage-c-key"] { try await queue.enqueue(row(key)) }

        await ReplayWorker.drain(repo)

        // Two 5xx in a row is DossierMD down, not two bad entries: nothing more is sent into it.
        XCTAssertEqual(sentKeys, ["outage-a-key", "outage-b-key"])
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.count, 3)
        XCTAssertTrue(rows.allSatisfy { $0.willReplay && $0.serverFailures == 0 }, "an outage parks nothing")
    }

    /// Records being restored answer EVERY entry with the exact JSON 503.
    /// The drain stops at once — no pass-over, no server-failure strike toward review — and every
    /// queued entry survives live. Twin of android ReplayPoisonedHeadTest.aRestoreReplay503KeepsEveryQueuedEntryLive.
    func testRestoreReplay503KeepsEveryQueuedEntryLive() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        AuthStubURLProtocol.respond { request in
            guard request.url?.path.contains("/families/family-1/") == true else {
                return .init(status: 503, contentType: "text/html", body: "")
            }
            return .init(status: 503, contentType: "application/json",
                         body: #"{"detail":{"code":"restore_replay_pending","message":"Your records are being restored. Please try again shortly."}}"#)
        }
        for key in ["restore-a-key", "restore-b-key"] { try await queue.enqueue(row(key)) }

        await ReplayWorker.drain(repo)

        XCTAssertEqual(sentKeys, ["restore-a-key"], "the first exact refusal stops the drain")
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["restore-a-key", "restore-b-key"])
        XCTAssertTrue(rows.allSatisfy { $0.willReplay && $0.serverFailures == 0 && $0.failureStatus == nil },
                      "recovery parks nothing and strikes nothing")
    }

    /// ADR-0062: a replayed write answered 426 `client_upgrade_required` is not a verdict on the
    /// entry. The drain stops at once with every entry live: nothing parked for review, nothing
    /// counted, no session end. The answer also raises "Update required".
    /// Twin of the Android replay test for the same answer.
    func testUpgradeRequired426KeepsEveryQueuedEntryLive() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        await MainActor.run { ClientUpgradeState.shared.reset() }
        AuthStubURLProtocol.respond { _ in
            .init(status: 426, contentType: "application/json",
                  body: #"{"detail":{"code":"client_upgrade_required","message":"x","minimum_version":"9.0"}}"#)
        }
        for key in ["upgrade-a-key", "upgrade-b-key"] { try await queue.enqueue(row(key)) }

        await ReplayWorker.drain(repo)

        XCTAssertEqual(sentKeys, ["upgrade-a-key"], "the first 426 stops the drain")
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["upgrade-a-key", "upgrade-b-key"])
        XCTAssertTrue(rows.allSatisfy { $0.willReplay && $0.serverFailures == 0 && $0.failureStatus == nil },
                      "an update-required answer parks nothing and strikes nothing")
        XCTAssertEqual(tokens.accessToken(), "access")
        XCTAssertEqual(tokens.refreshToken(), "refresh")
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 0)
        var waits = 0
        while waits < 100, await MainActor.run(body: { !ClientUpgradeState.shared.required }) {
            try await Task.sleep(nanoseconds: 20_000_000)
            waits += 1
        }
        let required = await MainActor.run { ClientUpgradeState.shared.required }
        XCTAssertTrue(required)
        await MainActor.run { ClientUpgradeState.shared.reset() }
    }

    /// tno_v3: a queued write replayed while this device holds no vault keys answers 428
    /// `vault_locked` (or a sibling code). Not a refusal of the entry: the drain stops at once,
    /// nothing is parked or struck, the session survives, and the next drain with keys sends both.
    /// Twin of android ReplayPoisonedHeadTest.aVaultKeys428KeepsEveryQueuedEntryLive.
    func testVaultKeys428KeepsEveryQueuedEntryLive() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        for code in ["vault_locked", "vault_grant_stale", "vault_private_key_required",
                     "vault_pending_batches", "vault_key_epoch_mismatch"] {
            AuthStubURLProtocol.reset()
            AuthStubURLProtocol.respond { request in
                guard request.url?.path.contains("/families/family-1/") == true else {
                    return .init(status: 503, contentType: "text/html", body: "")
                }
                return .init(status: 428, contentType: "application/json",
                             body: #"{"detail":{"code":"\#(code)","family_id":"family-1"}}"#)
            }
            for key in ["\(code)-a", "\(code)-b"] { try await queue.enqueue(row(key)) }

            await ReplayWorker.drain(repo)

            XCTAssertEqual(sentKeys, ["\(code)-a"], "\(code): the first 428 stops the drain")
            let rows = await queue.snapshot()
            XCTAssertEqual(rows.map(\.idempotencyKey), ["\(code)-a", "\(code)-b"])
            XCTAssertTrue(rows.allSatisfy { $0.willReplay && $0.serverFailures == 0 && $0.failureStatus == nil },
                          "\(code): parks nothing, strikes nothing")
            XCTAssertTrue(repo.hasSession(), "\(code): never ends the session")

            // Keys are back: the next drain sends both, in order.
            AuthStubURLProtocol.respond { request in
                guard request.url?.path.contains("/families/family-1/") == true else {
                    return .init(status: 503, contentType: "text/html", body: "")
                }
                let key = request.value(forHTTPHeaderField: "Idempotency-Key") ?? ""
                return .init(status: 201, contentType: "application/json", body: #"{"id":"\#(key)"}"#)
            }
            await ReplayWorker.drain(repo)
            let left = await queue.snapshot()
            XCTAssertTrue(left.isEmpty, "\(code): drained once keys are back")
        }
    }

    private final class Counter: @unchecked Sendable {
        private let lock = NSLock()
        private var value = 0
        func bump() { lock.lock(); value += 1; lock.unlock() }
        var count: Int { lock.lock(); defer { lock.unlock() }; return value }
    }

    /// The unlock that brings the keys back runs a drain the 428 stopped, at once and only once;
    /// an unlock with no such stop asks for nothing.
    /// TWIN: Android ReplayPoisonedHeadTest `aVaultUnlockKicksTheReplayA428ForKeysStopped`.
    func testVaultUnlockKicksAReplayTheVaultKeys428Stopped() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        let replays = Counter()
        repo.scheduleSessionReplay = { replays.bump() }
        repo.onVaultUnlocked()
        XCTAssertEqual(replays.count, 0, "no 428 stopped a drain: nothing to kick")

        AuthStubURLProtocol.respond { request in
            guard request.url?.path.contains("/families/family-1/") == true else {
                return .init(status: 503, contentType: "text/html", body: "")
            }
            return .init(status: 428, contentType: "application/json",
                         body: #"{"detail":{"code":"vault_locked","family_id":"family-1"}}"#)
        }
        try await queue.enqueue(row("kick-a"))
        await ReplayWorker.drain(repo)
        XCTAssertEqual(sentKeys, ["kick-a"])
        XCTAssertEqual(replays.count, 0)

        repo.onVaultUnlocked()
        XCTAssertEqual(replays.count, 1, "the unlock asks for a replay")
        repo.onVaultUnlocked()
        XCTAssertEqual(replays.count, 1, "once per stop")
    }

    /// Any other 428 is still DossierMD's refusal of the entry and parks it for review.
    func testANonVault428StillParksItsEntry() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        AuthStubURLProtocol.respond { request in
            guard request.url?.path.contains("/families/family-1/") == true else {
                return .init(status: 503, contentType: "text/html", body: "")
            }
            return .init(status: 428, contentType: "application/json", body: #"{"detail":"precondition"}"#)
        }
        try await queue.enqueue(row("other-428-key"))

        await ReplayWorker.drain(repo)

        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.failureStatus), [428])
    }

    private static func account(_ id: String = "user-1") -> AuthStubURLProtocol.Reply {
        .init(status: 200, contentType: "application/json", body: #"{"id":"\#(id)","email":"a@example.com","display_name":"A","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#)
    }

    /// TWIN: Android ReplayPoisonedHeadTest.aSoleEntryTheServerAlwaysFailsIsParked.
    func testASoleEntryTheServerAlwaysFailsIsParked() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        answer(["alone-key": 500], me: { Self.account() })
        try await queue.enqueue(row("alone-key"))
        for strikes in 1 ... 3 {
            await ReplayWorker.drain(repo)
            let entry = await queue.snapshot().first
            XCTAssertEqual(entry?.serverFailures, strikes)
            XCTAssertEqual(entry?.failureStatus, strikes == 3 ? 500 : nil)
        }
    }

    /// TWIN: Android ReplayPoisonedHeadTest.parkingAnEntryLetsTheOnesHeldBehindItGo.
    func testParkingAnEntryLetsTheOnesHeldBehindItGo() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        answer(["day-first-key": 500], me: { Self.account() })
        let day = "members/m1/journal-entries/2026-09-22"
        try await queue.enqueue(row("day-first-key", "journal_entry", day, method: "PUT"))
        try await queue.enqueue(row("day-amended-key", "journal_entry", day, method: "PUT"))

        for _ in 0 ..< 3 { await ReplayWorker.drain(repo) }

        XCTAssertEqual(sentKeys, ["day-first-key", "day-first-key", "day-first-key", "day-amended-key"])
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["day-first-key"])
        XCTAssertEqual(rows.first?.willReplay, false)
    }

    /// TWIN: Android ReplayPoisonedHeadTest.aFailedCheckParksNothing.
    func testAFailedCheckParksNothing() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        try await queue.enqueue(row("alone-key"))
        let down: [AuthStubURLProtocol.Reply] = [
            .init(status: 503, contentType: "text/html", body: ""), .init(status: 200, contentType: "text/html", body: "<html>portal</html>"),
            .init(status: 403, contentType: "text/html", body: "<html>portal</html>"), .init(status: 200, contentType: "application/json", body: "{}"),
            Self.account("someone-else"),
        ]
        for reply in down {
            answer(["alone-key": 500], me: { reply })
            for _ in 0 ..< 3 { await ReplayWorker.drain(repo) }
        }

        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.serverFailures), [0])
        XCTAssertEqual(rows.first?.willReplay, true)
    }

    /// A page a proxy gives for one body every time (413) no longer holds what is behind it, and it
    /// is parked by the same count as a 5xx.
    /// TWIN: Android ReplayPoisonedHeadTest.aPageAProxyAlwaysGivesParksItsEntryAndSendsTheRest.
    func testAPageAProxyAlwaysGivesParksItsEntryAndSendsTheRest() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        for code in [403, 404, 405, 413] {
            let page = "page-\(code)-key"
            answer([page: code], pages: [page], me: { Self.account() })
            try await queue.enqueue(row(page))
            try await queue.enqueue(row("behind-\(code)-key"))

            await ReplayWorker.drain(repo)
            var left = await queue.snapshot()
            XCTAssertEqual(left.last?.idempotencyKey, page, "what was behind it was sent")
            XCTAssertEqual(left.last?.willReplay, true)
            await ReplayWorker.drain(repo)
            await ReplayWorker.drain(repo)
            left = await queue.snapshot()
            XCTAssertEqual(left.last?.idempotencyKey, page)
            XCTAssertEqual(left.last?.failureStatus, 502, "a page is not DossierMD's refusal, so Retry stays")
        }
    }

    /// "Slow down" and "sign in" pages are not about the entry.
    /// TWIN: Android ReplayPoisonedHeadTest.aPageAboutTheMomentCountsNothing.
    func testAPageAboutTheMomentCountsNothing() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        try await queue.enqueue(row("head-key"))
        try await queue.enqueue(row("behind-key"))
        for code in [408, 429] {
            answer(["head-key": code], pages: ["head-key"], me: { Self.account() })
            for _ in 0 ..< 3 { await ReplayWorker.drain(repo) }
        }

        XCTAssertFalse(sentKeys.contains("behind-key"))
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.serverFailures), [0, 0])
        XCTAssertTrue(rows.allSatisfy(\.willReplay))
        XCTAssertFalse(replayMayBlameEntry(401))
    }

    /// Each drain blames the first one only.
    /// TWIN: Android ReplayPoisonedHeadTest.twoEntriesThatAlwaysFailAreParkedInTurn.
    func testTwoEntriesThatAlwaysFailAreParkedInTurn() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        answer(["bad-a-key": 500, "bad-b-key": 500], me: { Self.account() })
        for key in ["bad-a-key", "bad-b-key", "good-key"] { try await queue.enqueue(row(key)) }

        for _ in 0 ..< 3 { await ReplayWorker.drain(repo) }
        var rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.serverFailures), [3, 0, 0])
        XCTAssertEqual(rows.map(\.failureStatus), [500, nil, nil])
        for _ in 0 ..< 3 { await ReplayWorker.drain(repo) }
        rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["bad-a-key", "bad-b-key"])
        XCTAssertEqual(rows.map(\.failureStatus), [500, 500])
    }

    /// A 503 means "not now" (the key service is busy, say) while the account still reads.
    /// TWIN: Android ReplayPoisonedHeadTest.aBusyServerCountsNothing.
    func testABusyServerCountsNothing() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        answer(["busy-a-key": 503, "busy-b-key": 503], me: { Self.account() })
        for key in ["busy-a-key", "busy-b-key"] {
            try await queue.enqueue(row(key))
            for _ in 0 ..< 3 { await ReplayWorker.drain(repo) }
        }

        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.serverFailures), [0, 0])
        XCTAssertTrue(rows.allSatisfy(\.willReplay))
    }

    /// TWIN: Android ReplayPoisonedHeadTest.aSwitchOfFamilyDuringTheCheckCountsNothing.
    func testASwitchOfFamilyDuringTheCheckCountsNothing() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        let vault = try XCTUnwrap(self.vault)
        answer(["alone-key": 500], me: { vault.setActiveScope("user-1", "family-2"); return Self.account() })
        try await queue.enqueue(row("alone-key"))

        await ReplayWorker.drain(repo)

        // The queue is per person, so the switch keeps it; the switch retired the old object.
        let reopened = try XCTUnwrap(repo.offlineQueue())
        let rows = await reopened.snapshot()
        XCTAssertEqual(rows.map(\.serverFailures), [0])
    }

    func testTheHeadParksAfterThreeDrains() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        answer(["poisoned-head": 500])
        try await queue.enqueue(row("poisoned-head"))
        for round in 0 ..< 3 {
            try await queue.enqueue(row("later-\(round)-aaaaaaaa"))
            await ReplayWorker.drain(repo)
        }

        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["poisoned-head"])
        XCTAssertEqual(rows.first?.failureStatus, 500)
        XCTAssertEqual(rows.first?.willReplay, false, "parked: it no longer replays, and no longer blocks anything")
    }

    func testAPutNeverPassesAWriteToTheSamePath() async throws {
        // A journal save is a whole-day replace: sending the later one first, then the earlier one on
        // a later drain, would leave the OLDER text as the day's entry.
        let queue = try XCTUnwrap(repo.offlineQueue())
        answer(["day-first-key": 500])
        let day = "members/m1/journal-entries/2026-09-22"
        try await queue.enqueue(row("day-first-key", "journal_entry", day, method: "PUT"))
        try await queue.enqueue(row("day-amended-key", "journal_entry", day, method: "PUT"))
        try await queue.enqueue(row("glucose-0800"))

        await ReplayWorker.drain(repo)

        XCTAssertEqual(sentKeys, ["day-first-key", "glucose-0800"])
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["day-first-key", "day-amended-key"])
    }
}
