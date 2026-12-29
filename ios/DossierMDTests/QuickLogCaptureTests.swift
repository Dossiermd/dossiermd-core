import CryptoKit
import XCTest
@testable import DossierMD

/// The quick-log capture rule through the REAL repository,
/// the real ApiService and a real encrypted queue. Twin of Android `QuickLogCaptureTest.kt`.
///
/// - "Could not reach DossierMD" is `OfflinePolicy.isUnreachable`, not the `URLError` type: a
///   proxy's 503 during a server restart is exactly when the queue is needed, and was refused.
/// - The key is minted BEFORE the attempt and the capture keeps it, so a write the server did
///   commit (its answer lost) replays into that row's receipt instead of a second row.
/// - Once durable, cancellation of the editor cannot retract a capture or start a second identity.
/// - A capture marks the app known-offline, so the next write does not pay the wait again.
/// - Every kind the backend's offline queue replays (`QUEUE_KINDS`) has a wrapper, and the
///   journal's, a whole-day replace, is only called behind the read gate.
final class QuickLogCaptureTests: XCTestCase {
    private let clock = MutableRetryClock()
    private var directory: URL!
    private var tokens: TokenStore!
    private var repo: DossierMDRepository!
    private var vaultKey: SymmetricKey!
    private var keyAvailable = true

    override func setUp() async throws { try await openRepository() }

    private func openRepository(deadlines: any DeadlineScheduler = SystemDeadlineScheduler.shared) async throws {
        RepoStubURLProtocol.reset()
        if let directory { try? FileManager.default.removeItem(at: directory) }
        tokens = TokenStore(deadlineScheduler: deadlines)
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        vaultKey = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: directory, key: { self.keyAvailable ? self.vaultKey : nil }, retryClock: clock.clock)
        vault.setActiveScope("user-1", "family-1")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        await MainActor.run { OfflineState.shared.markOnline() }
    }

    override func tearDown() async throws {
        tokens?.clear()
        // A confirmed reading starts a session read that outlives its test.
        await RepoStubURLProtocol.cancelAll()
        RepoStubURLProtocol.reset()
        await MainActor.run { OfflineState.shared.markOnline() }
        if let directory { try? FileManager.default.removeItem(at: directory) }
    }

    // URLProtocol invokes the responder under its lock; the fictional rows have their own lock
    // because assertions read them from the test task. No production server/body persistence.
    private final class CommittedRows: @unchecked Sendable {
        private let lock = NSLock()
        private var rows: [String: String] = [:]
        var count: Int { lock.lock(); defer { lock.unlock() }; return rows.count }
        func insert(_ key: String) -> Bool {
            lock.lock(); defer { lock.unlock() }
            let first = rows[key] == nil
            rows[key] = "saved-1"
            return first
        }
    }

    func testCommittedReadingResponseLostRetryShowsOneSavedReading() async throws { try await responseLoss(restart: false) }
    func testResponseLossRestartReusesEncryptedCapture() async throws { try await responseLoss(restart: true) }

    private func responseLoss(restart: Bool) async throws {
        let rows = CommittedRows()
        RepoStubURLProtocol.respond { request in
            guard request.httpMethod == "POST", request.url?.path.hasSuffix("/measurements") == true else {
                return .init(status: 503, contentType: "application/json", body: #"{"detail":"Hold history handoff"}"#)
            }
            if rows.insert(request.value(forHTTPHeaderField: "Idempotency-Key") ?? "") {
                return .init(status: 201, contentType: "application/json", body: "", error: URLError(.networkConnectionLost))
            }
            return .init(status: 201, contentType: "application/json", body: #"{"id":"saved-1","idempotent_replay":true}"#)
        }
        let frozen = WriteSnapshot(owner: WriteOwner(epoch: tokens.refreshOwner()?.generation,
            userId: "user-1", familyId: "family-1", subjectId: "m", endpoint: "measurements"),
            bodyJson: #"{"member_id":"m","metric_type":"weight","value":72.5,"measured_at":"2026-10-16T08:15:00Z","unit":"kg","notes":"Fictional note"}"#,
            key: "w2a-measurement-0001", capturedAtEpochMs: clock.wall)
        let outcome = try await submitMeasurement(repo, frozen)
        XCTAssertEqual(outcome, .CAPTURED)
        try await awaitSender { await self.isOffline() }
        let captured = await queued()
        let original = try XCTUnwrap(captured.first)
        XCTAssertEqual(original.idempotencyKey, frozen.key)
        XCTAssertEqual(original.bodyJson, frozen.bodyJson)
        if restart {
            let vault = OfflineVault(baseDir: directory, key: { self.vaultKey }, retryClock: clock.clock)
            vault.setActiveScope("user-1", "family-1")
            let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
            repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
            let reopened = await queued()
            XCTAssertEqual(reopened, [original])
        }
        await ReplayWorker.drain(repo)
        let projection = await repo.offlineQueue()!.projectionSnapshot()
        let confirmed = try XCTUnwrap(projection.first)
        let sent = RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/measurements", method: "POST")
        XCTAssertEqual(sent.count, 2)
        XCTAssertEqual(original.bodyJson, sent[0].body.flatMap { String(data: $0, encoding: .utf8) })
        XCTAssertEqual(sent[0].body, sent[1].body)
        XCTAssertEqual(sent[0].request.value(forHTTPHeaderField: "Idempotency-Key"),
                       sent[1].request.value(forHTTPHeaderField: "Idempotency-Key"))
        XCTAssertEqual(rows.count, 1)
        XCTAssertEqual(confirmed.confirmedId, "saved-1")
        XCTAssertEqual(confirmed.capturedAtEpochMs, original.capturedAtEpochMs)
        XCTAssertFalse(confirmed.willReplay)
        XCTAssertNotNil(tokens.refreshOwner())
    }

    func testMeasurement401RefreshResendsTheFrozenBodyAndWriteKey() async throws {
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(status: 200, contentType: "application/json",
                    body: #"{"access_token":"fresh-access","refresh_token":"fresh-refresh","token_type":"bearer"}"#)
            }
            if request.value(forHTTPHeaderField: "Authorization") == "Bearer access" {
                return .init(status: 401, contentType: "application/json", body: #"{"detail":"expired"}"#)
            }
            return .init(status: 201, contentType: "application/json", body: #"{"id":"saved-1","idempotent_replay":true}"#)
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repository = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        let frozen = WriteSnapshot(owner: WriteOwner(epoch: tokens.refreshOwner()?.generation, userId: "user-1",
            familyId: "family-1", subjectId: "m", endpoint: "measurements"),
            bodyJson: #"{ "member_id":"m", "metric_type":"weight", "value":72.5, "measured_at":"2026-10-16T08:15:00Z" }"#,
            key: "w2a-auth-reading", capturedAtEpochMs: clock.wall)
        let outcome = try await submitMeasurement(repository, frozen)
        XCTAssertEqual(outcome, .SYNCED)
        let sent = RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST")
        XCTAssertEqual(sent.count, 2)
        XCTAssertEqual(sent.map(\.body), [Data(frozen.bodyJson.utf8), Data(frozen.bodyJson.utf8)])
        XCTAssertEqual(sent.map { $0.request.value(forHTTPHeaderField: "Idempotency-Key") }, [frozen.key, frozen.key])
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/auth/refresh", method: "POST").count, 1)
        XCTAssertNotNil(tokens.refreshOwner())
    }

    func testCancellationBeforeEnqueueCannotClaimCapture() async throws {
        let cancelled = await Task {
            withUnsafeCurrentTask { $0?.cancel() }
            do { _ = try await self.repo.logMeasurement("family-1", self.weight(), confirmOffline: false); return false }
            catch is CancellationError { return true }
            catch { return false }
        }.value
        XCTAssertTrue(cancelled)
        let captures = await queued()
        XCTAssertTrue(captures.isEmpty)
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/measurements").isEmpty)
    }

    func testInvalidMeasurementSuccessNeverAcknowledgesOrRefusesTheCapture() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        for (index, body) in ["{}", #"{"id":null}"#, #"{"id":false}"#, #"{"id":4}"#, #"{"id":" "}"#, "[]", "{", ""].enumerated() {
            RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: body) }
            let key = "invalid-measurement-\(index)"
            _ = try await CaptureIdentity.$idempotencyKey.withValue(key) { try await repo.logMeasurement("family-1", weight(), confirmOffline: false) }
            try await awaitSender { RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST").count > index }
            await queue.sender.acquire(); await queue.sender.release()
            let projection = await queue.snapshot()
            let retained = try XCTUnwrap(projection.first { $0.idempotencyKey == key })
            XCTAssertTrue(retained.willReplay); XCTAssertNil(retained.failureStatus); XCTAssertNil(retained.confirmedId)
            let sent = RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST").last!
            XCTAssertEqual(sent.request.value(forHTTPHeaderField: "Idempotency-Key"), key)
            XCTAssertEqual(sent.body, Data(retained.bodyJson.utf8))
            let offline = await isOffline()
            XCTAssertFalse(offline); XCTAssertNotNil(tokens.refreshOwner())
            try await queue.remove(key)
        }
    }

    func testJsonOutagesRateLimitAndHtml401KeepOriginalCaptureAndSession() async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        for (index, response) in [(500, "application/json"), (503, "application/json"),
            (429, "application/json"), (422, "application/json"), (403, "application/json"),
            // The 401 is last: its refresh meets the same portal and stays pending, and a pending
            // refresh is settled before any later request is sent.
            (403, "text/html"), (401, "text/html")].enumerated() {
            let (status, contentType) = response
            await MainActor.run { OfflineState.shared.markOnline() }
            RepoStubURLProtocol.respond { _ in .init(status: status,
                contentType: contentType,
                body: contentType == "text/html" ? "<html>Portal</html>" : #"{"detail":"Synthetic response"}"#) }
            let key = "matrix-measurement-\(index)"
            _ = try await CaptureIdentity.$idempotencyKey.withValue(key) { try await repo.logMeasurement("family-1", weight(), confirmOffline: false) }
            try await awaitSender { RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST").count > index }
            await queue.sender.acquire(); await queue.sender.release()
            let projection = await queue.snapshot(), sent = RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST").last!
            let retained = try XCTUnwrap(projection.first { $0.idempotencyKey == key })
            let refused = contentType == "application/json" && status < 500
            XCTAssertEqual(retained.failureStatus, refused ? status : nil)
            XCTAssertEqual(retained.willReplay, !refused)
            XCTAssertEqual(sent.body, Data(retained.bodyJson.utf8))
            XCTAssertNotNil(tokens.refreshOwner()); try await queue.remove(key)
        }
    }

    func testFailedEnqueueDoesNotClaimCaptureAndFailedAckKeepsOriginalCapture() async throws {
        keyAvailable = false
        do { _ = try await repo.logMeasurement("family-1", weight()); XCTFail("failed storage is not capture") }
        catch is CaptureStorageError {}
        let absent = await queued()
        XCTAssertTrue(absent.isEmpty)
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/measurements").isEmpty)
        keyAvailable = true
        RepoStubURLProtocol.respond { _ in
            .init(status: 201, contentType: "application/json", body: #"{"id":"saved-1"}"#,
                beforeResponse: { self.keyAvailable = false })
        }
        _ = try await repo.logMeasurement("family-1", weight(), confirmOffline: false)
        try await awaitSender { !RepoStubURLProtocol.requests(pathSuffix: "/measurements").isEmpty }
        let queue = try XCTUnwrap(repo.offlineQueue())
        await queue.sender.acquire(); await queue.sender.release()
        let projection = await queue.snapshot()
        let retained = try XCTUnwrap(projection.first)
        XCTAssertTrue(retained.willReplay); XCTAssertNil(retained.failureStatus); XCTAssertNil(retained.confirmedId)
        let offline = await isOffline()
        XCTAssertFalse(offline); XCTAssertNotNil(tokens.refreshOwner())
        keyAvailable = true
        let reopened = OfflineVault(baseDir: directory, key: { self.vaultKey }, retryClock: clock.clock)
        let persisted = await reopened.queue("user-1").snapshot()
        XCTAssertEqual(persisted, [retained])
    }

    func testDirectCaptureAndWorkoutRespectAgeBeforeEveryHttpWrite() async throws {
        let generation = try XCTUnwrap(tokens.refreshOwner()).generation
        let q = try XCTUnwrap(repo.offlineQueue())
        for (index, age) in [Int64(358 * 86_400_000), Int64(365 * 86_400_000 + 1)].enumerated() {
            let captured = clock.wall - age, key = "aged-reading-\(index)"
            _ = try await CaptureIdentity.$ownerGeneration.withValue(generation) {
                try await CaptureIdentity.$capturedAtEpochMs.withValue(captured) {
                    try await CaptureIdentity.$idempotencyKey.withValue(key) { try await repo.logMeasurement("family-1", weight()) }
                }
            }
            try await awaitSender { await q.snapshot().contains { $0.idempotencyKey == key && $0.retryBlockedReason == "expired" } }
            let workout = "aged-workout-\(index)"
            let outcome = try await CaptureIdentity.$ownerGeneration.withValue(generation) {
                try await CaptureIdentity.$capturedAtEpochMs.withValue(captured) {
                    try await repo.logWorkout("family-1", #"{"member_id":"m"}"#, workout)
                }
            }
            XCTAssertEqual(outcome, .SAVED_OFFLINE)
            let rows = await q.snapshot()
            XCTAssertEqual(rows.first { $0.idempotencyKey == workout }?.retryBlockedReason, "expired")
            XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/measurements").isEmpty)
            XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/workout-sessions").isEmpty)
            XCTAssertNotNil(tokens.refreshOwner())
        }
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: #"{"id":"saved-workout","idempotent_replay":true}"#) }
        let outcome = try await CaptureIdentity.$capturedAtEpochMs.withValue(clock.wall - 358 * 86_400_000 + 1) {
            try await repo.logWorkout("family-1", #"{"member_id":"m"}"#, "safe-workout-key")
        }
        XCTAssertEqual(outcome, .SYNCED)
        let sent = RepoStubURLProtocol.requests(pathSuffix: "/workout-sessions")
        XCTAssertEqual(sent.count, 1)
        XCTAssertEqual(sent.first?.request.value(forHTTPHeaderField: "Idempotency-Key"), "safe-workout-key")
    }

    func testCaptureConfirmationCannotPublishAfterOwnerChangesOnMainActor() async throws {
        await MainActor.run { OfflineState.shared.toast = nil; OfflineState.shared.markOffline(nil) }
        let release = DispatchSemaphore(value: 0), entered = DispatchSemaphore(value: 0)
        DispatchQueue.main.async { entered.signal(); _ = release.wait(timeout: .now() + 30) }
        XCTAssertEqual(entered.wait(timeout: .now() + 30), .success)
        defer { release.signal() }
        let repository = try XCTUnwrap(repo), body = weight(), queue = try XCTUnwrap(repo.offlineQueue())
        let task = Task.detached { try await repository.logMeasurement("family-1", body) }
        try await awaitSender { !(await queue.snapshot()).isEmpty }
        tokens.clear(); try tokens.save(TokenPair(access_token: "replacement", refresh_token: "replacement-refresh", token_type: "bearer"))
        release.signal()
        do { _ = try await task.value; XCTFail("old owner must not receive a capture result") }
        catch is CancellationError { }
        let toast = await MainActor.run { OfflineState.shared.toast }
        XCTAssertNil(toast)
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/measurements").isEmpty)
    }

    func testStaleCaptureGenerationCannotEnqueueForTheReplacementOwner() async throws {
        let generation = try XCTUnwrap(tokens.refreshOwner()).generation
        tokens.clear(); try tokens.save(TokenPair(access_token: "new-access", refresh_token: "new-refresh", token_type: "bearer"))
        do {
            _ = try await CaptureIdentity.$ownerGeneration.withValue(generation) { try await repo.logMeasurement("family-1", weight()) }
            XCTFail("stale owner")
        } catch is CancellationError { }
        let rows = await queued(); XCTAssertTrue(rows.isEmpty)
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/measurements").isEmpty)
    }

    @MainActor func testOlderSnapshotCannotOverwriteAnAcknowledgement() async throws {
        let queue = repo.offlineQueue()!
        let entry = OfflineQueue.PendingWrite(idempotencyKey: "snapshot-capture", kind: "measurement", familyId: "family-1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 0)
        try await queue.enqueue(entry)
        let captures = PendingCaptures()
        let gate = SnapshotGate()
        let started = expectation(description: "Old snapshot held")
        let old = Task { await captures.refresh(repo) { queue in
            let rows = await queue.projectionSnapshot()
            started.fulfill()
            await gate.wait()
            return rows
        } }
        await fulfillment(of: [started], timeout: 30)
        try await queue.acknowledge(entry.idempotencyKey, "server-capture")
        await captures.refresh(repo)
        await gate.open()
        await old.value
        XCTAssertEqual(captures.writes.first?.confirmedId, "server-capture")
    }

    private func weight() -> MeasurementCreate {
        MeasurementCreate(member_id: "m", metric_type: "weight", value: 70)
    }

    private func queued() async -> [OfflineQueue.PendingWrite] {
        await repo.offlineQueue()?.snapshot() ?? []
    }

    private func isOffline() async -> Bool {
        await MainActor.run { OfflineState.shared.offline }
    }

    private func awaitSender(_ condition: @escaping () async -> Bool) async throws {
        let deadline = Date().addingTimeInterval(30)
        while !(await condition()) {
            if Date() >= deadline { XCTFail("Sender did not settle"); return }
            try await Task.sleep(nanoseconds: 10_000_000)
        }
    }

    // TWIN: Android QuickLogCaptureTest.anEpisodeConfirmationIsAvailableToTheMountedRead.
    func testAnEpisodeConfirmationIsAvailableToTheMountedRead() async throws {
        RepoStubURLProtocol.respond { request in
            .init(status: 200, contentType: "application/json", body: request.httpMethod == "POST"
                ? #"{"id":"episode-1","member_id":"m","kind":"dose_change","started_at":"2026-10-08T12:00:00Z"}"# : "[]")
        }
        let outcome = try await repo.logEpisode("family-1", EpisodeCreate(
            member_id: "m", started_at: "2026-10-08T12:00:00Z", kind: "dose_change"
        ))
        XCTAssertEqual(outcome, .CAPTURED)
        try await awaitSender { await self.repo.offlineQueue()!.projectionSnapshot().contains { $0.confirmedId == "episode-1" } }
        let receipt = await repo.offlineQueue()!.projectionSnapshot()
        let sent = RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/episodes")
        XCTAssertEqual(receipt.first?.idempotencyKey, sent.first?.request.value(forHTTPHeaderField: "Idempotency-Key"))
        XCTAssertEqual(receipt.first?.confirmedId, "episode-1")
        XCTAssertEqual(receipt.first?.willReplay, false)
    }

    /// A proxy answering 503 while the server restarts is "could not reach DossierMD": captured, not
    /// refused — and under the key the online attempt already carried.
    func testA503IsCapturedUnderTheKeyTheAttemptSent() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>") }

        let outcome = try await repo.logMeasurement("family-1", weight())

        XCTAssertEqual(outcome, .CAPTURED)
        try await awaitSender { await self.isOffline() }
        let sent = RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/measurements")
        XCTAssertEqual(sent.count, 1)
        let sentKey = sent.first?.request.value(forHTTPHeaderField: "Idempotency-Key")
        XCTAssertNotNil(sentKey, "the online attempt must carry the key the capture will replay under")
        let entries = await queued()
        XCTAssertEqual(entries.map(\.idempotencyKey), [sentKey].compactMap { $0 },
                       "a fresh key on the capture would let a committed-but-unanswered write replay as a second row")
        XCTAssertEqual(entries.first?.pathSuffix, "measurements")
        XCTAssertEqual(entries.first?.kind, "measurement")
    }

    /// A canonical form passes its frozen attempt's key explicitly. Without a runner
    /// identity that key IS the capture's; inside the keyed runner it must equal the runner's own
    /// key — a second identity is refused before any capture or HTTP.
    /// TWIN: Android QuickLogCaptureTest.anExplicitKeyIsTheCaptureKeyAndCannotContradictTheRunner.
    func testAnExplicitKeyIsTheCaptureKeyAndCannotContradictTheRunner() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>") }
        let outcome = try await repo.logMeasurement("family-1", weight(), idempotencyKey: "explicit-key-0001")
        XCTAssertEqual(outcome, .CAPTURED)
        try await awaitSender { await self.isOffline() }
        let sent = RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/measurements")
        XCTAssertEqual(sent.map { $0.request.value(forHTTPHeaderField: "Idempotency-Key") }, ["explicit-key-0001"])
        let entries = await queued()
        XCTAssertEqual(entries.map(\.idempotencyKey), ["explicit-key-0001"])
        try await repo.offlineQueue()?.remove("explicit-key-0001")
        await MainActor.run { OfflineState.shared.markOnline() }
        do {
            _ = try await CaptureIdentity.$idempotencyKey.withValue("runner-key-0001") {
                try await repo.logMeasurement("family-1", weight(), idempotencyKey: "other-key-0001")
            }
            XCTFail("an explicit key contradicting the runner's must not capture")
        } catch is CancellationError {}
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/measurements").count, 1)
        let after = await queued()
        XCTAssertTrue(after.isEmpty)
    }

    /// Inside the keyed runner `captureWithReceipt` reuses the attempt's key, so a
    /// Retry replays the first capture instead of queueing a second. TWIN: Android
    /// CaptureReceiptIdentityTest.
    func testCaptureWithReceiptReusesTheRunnersKey() async throws {
        let inner = try await CaptureIdentity.$idempotencyKey.withValue("runner-key-0001") {
            try await captureWithReceipt { XCTAssertEqual(CaptureIdentity.idempotencyKey, "runner-key-0001"); return .CAPTURED }
        }
        XCTAssertEqual(inner.key, "runner-key-0001")
        let first = try await captureWithReceipt { .CAPTURED }
        let second = try await captureWithReceipt { .CAPTURED }
        XCTAssertNotEqual(first.key, second.key)
    }

    // TWIN: QuickLogCaptureTest.sleepRefusalKeepsTheLiveEditorAndEncryptedReceipt.
    func testSleepRefusalIsObservedAfterDurableCapture() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 422, contentType: "application/json",
            body: #"{"detail":"Time asleep can't be longer than time in bed."}"#) }
        let body = SleepEntryCreate(member_id: "m", night_of: "2026-07-02", duration_min: 420.5, journal: "draft", duration_basis: "reported")
        do {
            _ = try await repo.logSleep("family-1", body)
            XCTFail("A live refusal must reach the editor, not close it on CAPTURED")
        } catch let error as ApiError {
            XCTAssertEqual(error.status, 422)
            XCTAssertTrue(error.body.contains("Time asleep"))
        }
        let rows = await queued()
        let receipt = try XCTUnwrap(rows.first)
        XCTAssertEqual(receipt.failureStatus, 422)
        XCTAssertFalse(receipt.willReplay)
        XCTAssertTrue(receipt.bodyJson.contains("draft"))
        let offline = await isOffline()
        XCTAssertFalse(offline)
        await ReplayWorker.drain(repo)
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/sleep-entries").count, 1)
    }

    /// A keyed sleep form corrects a live 422 under the SAME key. The server commits no
    /// receipt for a refused request, so the corrected body replaces the refused capture and sends
    /// once; Needs review is empty afterwards.
    /// TWIN: Android QuickLogCaptureTest.keyedSleepCorrectionAfterALiveRefusalSendsOnceWithTheNewBody.
    func testKeyedSleepCorrectionAfterALiveRefusalSendsOnce() async throws {
        let key = "sleep-form-key-0001"
        RepoStubURLProtocol.respond { _ in .init(status: 422, contentType: "application/json",
            body: #"{"detail":"Time asleep can't be longer than time in bed."}"#) }
        do {
            _ = try await repo.logSleep("family-1", SleepEntryCreate(member_id: "m", night_of: "2026-07-02", duration_min: 900, duration_basis: "reported"), idempotencyKey: key)
            XCTFail("The live refusal must reach the editor")
        } catch let error as ApiError {
            XCTAssertEqual(error.status, 422)
        }
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json",
            body: #"{"id":"sleep-1","member_id":"m","night_of":"2026-07-02"}"#) }
        _ = try await repo.logSleep("family-1", SleepEntryCreate(member_id: "m", night_of: "2026-07-02", duration_min: 420, duration_basis: "reported"), idempotencyKey: key)
        let path = "/families/family-1/sleep-entries"
        try await awaitSender { RepoStubURLProtocol.requests(pathSuffix: path).count == 2 }
        let posts = RepoStubURLProtocol.requests(pathSuffix: path)
        XCTAssertEqual(posts.map { $0.request.value(forHTTPHeaderField: "Idempotency-Key") }, [key, key])
        XCTAssertTrue(String(decoding: posts[1].body ?? Data(), as: UTF8.self).contains("420"))
        let rows = await queued()
        XCTAssertTrue(rows.allSatisfy { $0.failureStatus == nil }, "Needs review is empty")
        await ReplayWorker.drain(repo)
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: path).count, 2, "the corrected night is sent once, nothing duplicated")
    }

    func testSleepObservesARefusalThatReplayParkedBeforeItsSender() async throws {
        let queue = repo.offlineQueue()!
        await queue.sender.acquire()
        let sending = Task { try await self.repo.logSleep("family-1", SleepEntryCreate(member_id: "m", night_of: "2026-07-02")) }
        try await awaitSender { await self.queued().count == 1 }
        let rows = await queued()
        try await queue.setFailure(rows[0].idempotencyKey, 422, failureBody: #"{"detail":"Refused sleep"}"#)
        await queue.sender.release()
        do { _ = try await sending.value; XCTFail("The parked refusal must keep the editor open") }
        catch let error as ApiError { XCTAssertEqual(error.status, 422) }
    }

    func testSleepDoesNotResubmitWhenReplayAcknowledgedBeforeItsSender() async throws {
        let queue = repo.offlineQueue()!
        await queue.sender.acquire()
        let sending = Task { try await self.repo.logSleep("family-1", SleepEntryCreate(member_id: "m", night_of: "2026-07-02")) }
        do {
            try await awaitSender { await self.queued().count == 1 }
            let rows = await queued()
            // Replay owns this lease and has already committed the capture's receipt.
            try await queue.acknowledge(try XCTUnwrap(rows.first).idempotencyKey, "sleep-1")
        } catch {
            await queue.sender.release()
            throw error
        }
        await queue.sender.release()
        let outcome = try await sending.value
        XCTAssertEqual(outcome, .CAPTURED)
        let receipts = await queue.projectionSnapshot()
        XCTAssertEqual(receipts.first?.confirmedId, "sleep-1")
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/sleep-entries").isEmpty)
    }

    /// A widget tap waits for the verdict, because its tile is rebuilt from it.
    /// TWIN: Android `awaitSync` in QuickLogCaptureTest.
    func testAWaitingTapLearnsWhetherItsDoseArrived() async throws {
        // No write deadline here: on a slow machine it would turn the first dose into a capture.
        try await openRepository(deadlines: ManualDeadlineScheduler())
        func log() async throws -> QuickLogOutcome {
            try await repo.logSupplementIntake("family-1", "s", SupplementIntakeCreate(source: "manual"), headless: true, awaitSync: true)
        }
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: #"{"id":"i-1"}"#, delay: 0.3) }
        let sent = try await log()
        XCTAssertEqual(sent, .SYNCED)

        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "text/html", body: "down") }
        let unanswered = try await log()
        XCTAssertEqual(unanswered, .CAPTURED)

        RepoStubURLProtocol.respond { _ in .init(status: 422, contentType: "application/json", body: #"{"detail":"Refused"}"#) }
        do { _ = try await log(); XCTFail("a refused dose must not count as taken") }
        catch let refused as RefusedForReviewError { XCTAssertEqual((refused.cause as? ApiError)?.status, 422) }
        let rows = await queued()
        XCTAssertEqual(rows.compactMap(\.failureStatus), [422], "kept for review")
    }

    func testAWaitingTapSentByReplayIsSynced() async throws {
        try await openRepository(deadlines: ManualDeadlineScheduler())
        let queue = repo.offlineQueue()!
        await queue.sender.acquire()
        let sending = Task { try await self.repo.logSupplementIntake("family-1", "s", SupplementIntakeCreate(source: "manual"), headless: true, awaitSync: true) }
        do {
            try await awaitSender { await self.queued().count == 1 }
            let rows = await queued()
            try await queue.acknowledge(try XCTUnwrap(rows.first).idempotencyKey, "i-1")
        } catch {
            await queue.sender.release()
            throw error
        }
        await queue.sender.release()
        let outcome = try await sending.value
        XCTAssertEqual(outcome, .SYNCED)
    }

    func testAWaitingTapGivesUpAtTheWriteDeadline() async throws {
        let clock = ManualDeadlineScheduler()
        try await openRepository(deadlines: clock)
        let waiting = expectation(description: "the tap waits for its verdict")
        clock.observe(OfflinePolicy.writeDeadline, waiting)
        let queue = repo.offlineQueue()!
        await queue.sender.acquire()
        let sending = Task { try await self.repo.logSupplementIntake("family-1", "s", SupplementIntakeCreate(source: "manual"), headless: true, awaitSync: true) }
        await fulfillment(of: [waiting], timeout: 30)
        clock.advance(to: OfflinePolicy.writeDeadline)
        let outcome = try? await sending.value
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: #"{"id":"i-1"}"#) }
        await queue.sender.release()
        XCTAssertEqual(outcome, .CAPTURED)
        // The dose is still sent.
        try await awaitSender { await queue.projectionSnapshot().contains { $0.confirmedId == "i-1" } }
    }

    func testOfflineSleepStillReturnsItsDurableCapture() async throws {
        await MainActor.run { OfflineState.shared.markOffline(nil) }
        let result = try await repo.logSleep("family-1", SleepEntryCreate(member_id: "m", night_of: "2026-07-02"))
        XCTAssertEqual(result, .SAVED_OFFLINE)
        let rows = await queued()
        XCTAssertEqual(rows.count, 1)
    }

    // TWIN: Android QuickLogCaptureTest.sleepLeaseWaitExpiresWithoutCancellingTheSender.
    func testSleepLeaseWaitExpiresWithoutCancellingTheSender() async throws {
        RepoStubURLProtocol.respond { request in .init(status: 200, contentType: "application/json",
            body: request.httpMethod == "POST" ? #"{"id":"sleep-1","member_id":"m","night_of":"2026-07-02"}"# : "[]") }
        let queue = repo.offlineQueue()!
        await queue.sender.acquire()
        var leaseHeld = true
        let sending = Task { try await self.repo.logSleep("family-1", SleepEntryCreate(member_id: "m", night_of: "2026-07-02")) }
        do {
            try await awaitSender { await self.queued().count == 1 }
            let rows = await queued()
            let key = try XCTUnwrap(rows.first?.idempotencyKey)
            // The save must answer at its own deadline; the 30 s only end a hang on a slow machine.
            let outcome = try await OfflinePolicy.withDeadline(OfflinePolicy.writeDeadline + 30) { try await sending.value }
            XCTAssertEqual(outcome, .CAPTURED)
            let pending = await queued()
            XCTAssertTrue(try XCTUnwrap(pending.first).willReplay)
            XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/sleep-entries").isEmpty)
            await queue.sender.release()
            leaseHeld = false
            // The observer's deadline leaves the detached sender alive, with the captured key.
            try await awaitSender { await queue.projectionSnapshot().contains { $0.confirmedId == "sleep-1" } }
            await ReplayWorker.drain(repo)
            await ReplayWorker.drain(repo)
            let posts = RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/sleep-entries").filter { $0.request.httpMethod == "POST" }
            XCTAssertEqual(posts.map { $0.request.value(forHTTPHeaderField: "Idempotency-Key") }, [key])
        } catch {
            if leaseHeld { await queue.sender.release() }
            throw error
        }
    }

    func testSleepTransportFailureClosesOnCaptureAndReplaysWithTheSameKey() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 0, contentType: nil, body: "", error: URLError(.notConnectedToInternet)) }
        let outcome = try await repo.logSleep("family-1", SleepEntryCreate(member_id: "m", night_of: "2026-07-02"))
        XCTAssertEqual(outcome, .CAPTURED)
        let rows = await queued()
        let pending = try XCTUnwrap(rows.first)
        XCTAssertTrue(pending.willReplay)
        let offline = await isOffline()
        XCTAssertTrue(offline)
        let path = "/families/family-1/sleep-entries"
        XCTAssertEqual(pending.idempotencyKey, RepoStubURLProtocol.requests(pathSuffix: path).first?.request.value(forHTTPHeaderField: "Idempotency-Key"))
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json",
            body: #"{"id":"sleep-1","member_id":"m","night_of":"2026-07-02"}"#) }
        await MainActor.run { OfflineState.shared.markOnline() }
        await ReplayWorker.drain(repo)
        await ReplayWorker.drain(repo)
        let posts = RepoStubURLProtocol.requests(pathSuffix: path).filter { $0.request.httpMethod == "POST" }
        XCTAssertEqual(posts.map { $0.request.value(forHTTPHeaderField: "Idempotency-Key") }, [pending.idempotencyKey, pending.idempotencyKey])
        let receipts = await repo.offlineQueue()!.projectionSnapshot()
        XCTAssertFalse(try XCTUnwrap(receipts.first).willReplay)
    }

    func testAcceptedSleepKeepsItsCaptureIdentity() async throws {
        RepoStubURLProtocol.respond { request in .init(status: 200, contentType: "application/json",
            body: request.httpMethod == "POST" ? #"{"id":"sleep-1","member_id":"m","night_of":"2026-07-02"}"# : "[]") }
        _ = try await repo.logSleep("family-1", SleepEntryCreate(member_id: "m", night_of: "2026-07-02"))
        let rows = await repo.offlineQueue()!.projectionSnapshot()
        let receipt = try XCTUnwrap(rows.first)
        XCTAssertEqual(receipt.confirmedId, "sleep-1")
        XCTAssertFalse(receipt.willReplay)
        XCTAssertEqual(receipt.idempotencyKey, RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/sleep-entries").first?.request.value(forHTTPHeaderField: "Idempotency-Key"))
    }

    func testA422IsVisibleAndNeverReplayed() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 422, contentType: "application/json", body: #"{"detail":"value out of range"}"#) }
        let outcome = try await repo.logMeasurement("family-1", weight())
        XCTAssertEqual(outcome, .CAPTURED)
        try await awaitSender { await self.queued().first?.failureStatus == 422 }
        let entries = await queued()
        XCTAssertEqual(entries.first?.failureStatus, 422)
        XCTAssertEqual(entries.first?.willReplay, false)
        let offline = await isOffline()
        XCTAssertFalse(offline)
    }

    func testAJson403IsVisibleAndNeverReplayed() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 403, contentType: "application/json", body: #"{"detail":"viewer"}"#) }
        let outcome = try await repo.logMeasurement("family-1", weight())
        XCTAssertEqual(outcome, .CAPTURED)
        try await awaitSender { await self.queued().first?.failureStatus == 403 }
        let entries = await queued()
        XCTAssertEqual(entries.first?.willReplay, false)
    }

    /// No family keys on hand is no verdict on the entry: it waits, and the unlock sends it.
    /// TWIN: Android QuickLogCaptureTest.aVaultKeys428KeepsTheEntryAndTheUnlockSendsIt.
    func testAVaultKeys428KeepsTheEntryAndTheUnlockSendsIt() async throws {
        let replays = CommittedRows()
        repo.scheduleSessionReplay = { _ = replays.insert(UUID().uuidString) }
        RepoStubURLProtocol.respond { _ in
            .init(status: 428, contentType: "application/json", body: #"{"detail":{"code":"vault_locked","family_id":"family-1"}}"#)
        }
        let outcome = try await repo.logSupplementIntake("family-1", "s", SupplementIntakeCreate(), headless: true)
        XCTAssertEqual(outcome, .CAPTURED)
        try await awaitSender { !RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/supplements/s/log").isEmpty }
        let queue = try XCTUnwrap(repo.offlineQueue())
        await queue.sender.acquire()
        await queue.sender.release()
        let kept = await queued()
        XCTAssertEqual(kept.count, 1)
        XCTAssertEqual(kept.first?.willReplay, true)
        XCTAssertNil(kept.first?.failureStatus)
        let offline = await isOffline()
        XCTAssertFalse(offline)

        XCTAssertEqual(replays.count, 0)
        repo.onVaultUnlocked()
        XCTAssertEqual(replays.count, 1, "the unlock asks for a replay")
    }

    /// Any other 428 is still a refusal.
    func testAnother428IsVisibleAndNeverReplayed() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 428, contentType: "application/json", body: #"{"detail":"Precondition required"}"#) }
        _ = try await repo.logMeasurement("family-1", weight())
        try await awaitSender { await self.queued().first?.failureStatus == 428 }
        let entries = await queued()
        XCTAssertEqual(entries.first?.willReplay, false)
    }

    /// A captive portal's HTML 403 is not DossierMD refusing the write: captured.
    func testACaptivePortalsHtml403IsCaptured() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 403, contentType: "text/html", body: "<html>Sign in to Hotel Wi-Fi</html>") }

        let outcome = try await repo.logMeasurement("family-1", weight())

        XCTAssertEqual(outcome, .CAPTURED)
        let entries = await queued()
        XCTAssertEqual(entries.count, 1)
    }

    func testCancellingTheEditorKeepsTheDurableCapture() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: "{}", delay: 12) }
        let repo = self.repo!
        let write = Task { try await repo.logMeasurement("family-1", self.weight()) }
        let outcome = try await write.value
        write.cancel()
        XCTAssertEqual(outcome, .CAPTURED)
        let entries = await queued()
        XCTAssertEqual(entries.count, 1)
        let offline = await isOffline()
        XCTAssertFalse(offline)
    }

    /// A capture marks the app known-offline, so the next write short-circuits instead of paying the
    /// wait again (Android quickLog; it used to be missing here).
    func testCaptureMarksTheAppOffline() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 0, contentType: nil, body: "", error: URLError(.notConnectedToInternet)) }

        let outcome = try await repo.logMeasurement("family-1", weight())

        XCTAssertEqual(outcome, .CAPTURED)
        try await awaitSender { await self.isOffline() }
        let offline = await isOffline()
        XCTAssertTrue(offline)
    }

    /// A capture from a process with no MainViewModel — the notification's Taken action, or the
    /// widget drain in a background launch — is still queued under the key it sent, but must not
    /// latch the app known-offline: nothing in that process runs the recovery loop that clears it,
    /// so every later write would short-circuit to the queue. Twin: Android `quickLog(headless)`.
    func testAHeadlessCaptureDoesNotLatchTheAppOffline() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>") }

        let outcome = try await repo.logSupplementIntake("family-1", "s", SupplementIntakeCreate(), headless: true)

        XCTAssertEqual(outcome, .CAPTURED)
        try await awaitSender { !RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/supplements/s/log").isEmpty }
        let sentKey = RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/supplements/s/log").first?.request
            .value(forHTTPHeaderField: "Idempotency-Key")
        XCTAssertNotNil(sentKey)
        let entries = await queued()
        XCTAssertEqual(entries.map(\.idempotencyKey), [sentKey].compactMap { $0 })
        let offline = await isOffline()
        XCTAssertFalse(offline, "a headless capture latched the whole process known-offline")
    }

    /// An unsent entry is replaced only while nothing is being sent. TWIN: Android aCycleDayOnItsWayIsNotReplaced.
    func testACycleDayOnItsWayIsNotReplaced() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>") }
        let queue = try XCTUnwrap(repo.offlineQueue())
        let first = OfflineQueue.PendingWrite(idempotencyKey: "cycle-day-1", kind: "cycle_log", familyId: "family-1",
            pathSuffix: "cycle-logs", bodyJson: #"{"member_id":"m","logged_on":"2026-10-16","notes":"First"}"#, capturedAtEpochMs: clock.wall)
        try await queue.enqueue(first)
        var newer = CycleLogCreate(member_id: "m", logged_on: "2026-10-16")
        newer.notes = "Second"
        await queue.sender.acquire()
        do {
            _ = try await repo.logCycleDay("family-1", newer, idempotencyKey: "cycle-day-2", replaces: first.idempotencyKey)
            XCTFail("the entry was on its way")
        } catch is UnsentEntryGone { }
        await queue.sender.release()
        var rows = await queued()
        XCTAssertEqual(rows, [first])
        _ = try await repo.logCycleDay("family-1", newer, idempotencyKey: "cycle-day-2", replaces: first.idempotencyKey)
        rows = await queued()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["cycle-day-2"])
        try await awaitSender { await self.isOffline() }
        await queue.sender.acquire(); await queue.sender.release()
    }

    /// The dose on disk from the tick is the one the closing Undo window sends: one entry, one POST.
    /// TWIN: Android aHeldTickIsSentOnceWhenItsWindowClosesAndNeverForAnotherOwner.
    func testAHeldTickIsSentOnceWhenItsWindowClosesAndNeverForAnotherOwner() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>") }
        let epoch = tokens.formEpoch(), body = SupplementIntakeCreate(taken_at: "2026-10-16T08:15:00Z")
        func dose(_ key: String, _ family: String = "family-1") throws -> OfflineQueue.PendingWrite {
            OfflineQueue.PendingWrite(idempotencyKey: key, kind: "supplement_intake", familyId: family,
                pathSuffix: "supplements/s/log", bodyJson: try captureBodyJson(body), capturedAtEpochMs: clock.wall)
        }
        let stale = await repo.holdTicked([try dose("held-tick-1")], generation: epoch + 1)
        let foreign = await repo.holdTicked([try dose("held-tick-1", "another-family")], generation: epoch)
        let stored = await repo.holdTicked([try dose("held-tick-1")], generation: epoch)
        XCTAssertFalse(stale); XCTAssertFalse(foreign); XCTAssertTrue(stored)
        var rows = await queued()
        XCTAssertTrue(rows.isEmpty)
        let outcome = try await repo.logSupplementIntake("family-1", "s", body, idempotencyKey: "held-tick-1")
        XCTAssertEqual(outcome, .CAPTURED)
        try await awaitSender { !RepoStubURLProtocol.requests(pathSuffix: "/supplements/s/log").isEmpty }
        rows = await queued()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["held-tick-1"])

        let second = await repo.holdTicked([try dose("held-tick-2")], generation: epoch)
        XCTAssertTrue(second)
        await repo.undoTicked(["held-tick-2"])
        guard case .entries(let left, _) = await repo.offlineQueue()!.open() else { return XCTFail("the saved dose is gone") }
        XCTAssertEqual(left.map(\.idempotencyKey), ["held-tick-1"], "only the saved dose is left")
        let sent = RepoStubURLProtocol.requests(pathSuffix: "/supplements/s/log")
            .compactMap { $0.request.value(forHTTPHeaderField: "Idempotency-Key") }
        XCTAssertEqual(sent, ["held-tick-1"])

        // Its own save never ran: the app locked first.
        final class Drains: @unchecked Sendable { var count = 0 }
        let drains = Drains()
        repo.scheduleUserRetry = { drains.count += 1 }
        let third = await repo.holdTicked([try dose("held-tick-3")], generation: epoch)
        XCTAssertTrue(third)
        tokens.clearMemory()
        XCTAssertTrue(repo.releaseTicked(["held-tick-3"]))
        XCTAssertFalse(repo.releaseTicked(["held-tick-3", "held-tick-1"]))
        XCTAssertEqual(drains.count, 1)
        rows = await queued()
        XCTAssertTrue(rows.contains { $0.idempotencyKey == "held-tick-3" })
    }

    /// A network that accepts the connection and never answers: the write is captured at
    /// `OfflinePolicy.writeDeadline`, not after the socket timeout, and under the key it was sent with.
    func testAStalledSenderCannotDelayTheDurableCapture() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: "{}", delay: 12) }

        let started = Date()
        let outcome = try await repo.logMeasurement("family-1", weight())
        let elapsed = Date().timeIntervalSince(started)

        XCTAssertEqual(outcome, .CAPTURED)
        XCTAssertLessThan(elapsed, 5, "the local receipt waited for the stalled sender")
        try await awaitSender { !RepoStubURLProtocol.requests(pathSuffix: "/measurements").isEmpty }
        let sentKey = RepoStubURLProtocol.requests(pathSuffix: "/measurements").first?.request
            .value(forHTTPHeaderField: "Idempotency-Key")
        let entries = await queued()
        XCTAssertEqual(entries.map(\.idempotencyKey), [sentKey].compactMap { $0 })
    }

    // TWIN: Android QuickLogCaptureTest.everyWrapperConsumesFrozenCaptureBytesAndIdsOnlyReplayAfterRestart.
    private let frozenBodies: [String: String] = [
        "measurements": #"{ "member_id":"m", "metric_type":"weight","value":72.5,"measured_at":"2026-10-16T08:15:00Z", "notes":"café 🌱", "explicit_null":null }"#,
        "doses": #"{ "member_id":"m", "name":"Fictional dose","taken_at":"2026-10-16T08:15:00Z", "notes":"café 🌱", "explicit_null":null }"#,
        "sleep-entries": #"{ "member_id":"m", "night_of":"2026-10-16", "notes":"café 🌱", "explicit_null":null }"#,
        "supplements/s/log": #"{ "member_id":"m", "taken_at":"2026-10-16T08:15:00Z", "notes":"café 🌱", "explicit_null":null }"#,
        "intimacy-log": #"{ "member_id":"m", "logged_on":"2026-10-16", "notes":"café 🌱", "explicit_null":null }"#,
        "food-entries": #"{ "member_id":"m", "logged_on":"2026-10-16","name":"Apple","nutrients":{}, "notes":"café 🌱", "explicit_null":null }"#,
        "meal-presets/p/log": #"{ "member_id":"m", "logged_on":"2026-10-16", "notes":"café 🌱", "explicit_null":null }"#,
        "daily-checkins": #"{ "member_id":"m", "logged_on":"2026-10-16", "notes":"café 🌱", "explicit_null":null }"#,
        "stand-tests": #"{ "member_id":"m", "taken_at":"2026-10-16T08:15:00Z","supine_hr":60, "notes":"café 🌱", "explicit_null":null }"#,
        "episodes": #"{ "member_id":"m", "started_at":"2026-10-16T08:15:00Z","kind":"migraine", "notes":"café 🌱", "explicit_null":null }"#,
        "journal-entries": #"{ "member_id":"m", "entry_date":"2026-10-16","text":"Fictional", "notes":"café 🌱", "explicit_null":null }"#,
        "cycle-logs": #"{ "member_id":"m", "logged_on":"2026-10-16", "notes":"café 🌱", "explicit_null":null }"#,
        "newborn-logs": #"{ "member_id":"m", "started_at":"2026-10-16T08:15:00Z","kind":"feed", "notes":"café 🌱", "explicit_null":null }"#,
        "pregnancy-logs": #"{ "member_id":"m", "pregnancy_id":"p","started_at":"2026-10-16T08:15:00Z","kind":"kick", "notes":"café 🌱", "explicit_null":null }"#,
        "workout-sessions": #"{ "member_id":"m", "activity_type":"run", "notes":"café 🌱", "route":null }"#,
    ]

    // TWIN: Android QuickLogCaptureTest.frozenCaptureScopeMismatchCannotEnqueueOrSend.
    // Each case must fail if its repository scope guard is removed, even with a valid key/age.
    func testFrozenCaptureRejectsAnotherUser() async throws { try await assertScopeRefused(user: "other") }
    func testFrozenCaptureRejectsAnotherFamily() async throws { try await assertScopeRefused(family: "other") }
    func testFrozenCaptureRejectsAnotherEndpoint() async throws { try await assertScopeRefused(endpoint: "doses") }
    func testFrozenWorkoutRejectsAnotherUser() async throws { try await assertScopeRefused(workout: true, user: "other") }
    func testFrozenWorkoutRejectsAnotherFamily() async throws { try await assertScopeRefused(workout: true, family: "other") }
    func testFrozenWorkoutRejectsAnotherEndpoint() async throws { try await assertScopeRefused(workout: true, endpoint: "doses") }

    private func assertScopeRefused(workout: Bool = false, user: String = "user-1",
                                    family: String = "family-1", endpoint: String? = nil) async throws {
        let queue = try XCTUnwrap(repo.offlineQueue())
        // A malformed response cannot hide a missing guard: it leaves the wrongly captured row visible.
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "application/json", body: "{}") }
        let key = "scope-refusal-0001"
        let body = workout ? #"{"member_id":"m","activity_type":"run"}"# : try XCTUnwrap(frozenBodies["measurements"])
        do {
            _ = try await CaptureIdentity.$idempotencyKey.withValue(key) {
                try await CaptureIdentity.$capturedAtEpochMs.withValue(clock.wall) {
                    try await CaptureIdentity.$ownerGeneration.withValue(tokens.refreshOwner()?.generation) {
                        try await CaptureIdentity.$frozenBodyJson.withValue(body) {
                            try await CaptureIdentity.$userId.withValue(user) {
                                try await CaptureIdentity.$familyId.withValue(family) {
                                    try await CaptureIdentity.$endpoint.withValue(endpoint ?? (workout ? "workout-sessions" : "measurements")) {
                                        if workout { return try await repo.logWorkout("family-1", body, key) }
                                        return try await repo.logMeasurement("family-1", weight(), confirmOffline: false)
                                    }
                                }
                            }
                        }
                    }
                }
            }
            XCTFail("A mismatched capture must be cancelled before capture or dispatch")
        } catch is CancellationError {
            // Expected refusal, without ending the session.
        }
        let entries = await queue.projectionSnapshot()
        XCTAssertTrue(entries.isEmpty)
        XCTAssertTrue(RepoStubURLProtocol.requests.isEmpty)
        XCTAssertNotNil(tokens.refreshOwner())
    }

    func testEveryWrapperUsesFrozenBytesForDirectAndRestartReplay() async throws {
        for (index, wrapper) in wrappers.enumerated() {
            await MainActor.run { OfflineState.shared.markOnline() }
            RepoStubURLProtocol.reset()
            let rows = CommittedRows()
            RepoStubURLProtocol.respond { request in
                guard request.httpMethod == wrapper.method else { return .init(status: 503, contentType: "application/json", body: "{}") }
                let first = rows.insert(request.value(forHTTPHeaderField: "Idempotency-Key") ?? "")
                return .init(status: first ? 503 : 201, contentType: "application/json",
                    body: first ? "{}" : #"{"id":"saved-1","idempotent_replay":true}"#)
            }
            let frozen = try XCTUnwrap(frozenBodies[wrapper.pathSuffix]), key = "w2b-frozen-wrapper-\(index)"
            let snapshot = WriteSnapshot(owner: WriteOwner(epoch: tokens.refreshOwner()?.generation, userId: "user-1",
                familyId: "family-1", subjectId: "m", endpoint: wrapper.pathSuffix), bodyJson: frozen, key: key, capturedAtEpochMs: clock.wall)
            let repository = try XCTUnwrap(repo)
            let result = await runFormWrite(snapshot: snapshot) { _ in try await wrapper.call(repository) }
            XCTAssertNil(result.error)
            XCTAssertEqual(result.outcome, wrapper.backendKind == "workout" ? .SAVED_OFFLINE : .CAPTURED)
            try await awaitSender { await self.isOffline() }
            let originalRows = await queued()
            let original = try XCTUnwrap(originalRows.first)
            XCTAssertEqual(original.bodyJson, frozen); XCTAssertEqual(original.idempotencyKey, key)
            let vault = OfflineVault(baseDir: directory, key: { self.vaultKey }, retryClock: clock.clock)
            vault.setActiveScope("user-1", "family-1")
            let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
            repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
            await ReplayWorker.drain(repo)
            let sent = RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/" + wrapper.pathSuffix, method: wrapper.method)
            XCTAssertEqual(sent.count, 2); XCTAssertEqual(sent.first?.body, Data(frozen.utf8)); XCTAssertEqual(sent.first?.body, sent.last?.body)
            XCTAssertEqual(sent.last?.request.value(forHTTPHeaderField: "Idempotency-Key"), key); XCTAssertEqual(rows.count, 1)
            let confirmed = await repo.offlineQueue()!.projectionSnapshot()
            // Workout's shipped path removes the acknowledged capture; other quick logs retain its receipt.
            if wrapper.backendKind != "workout" {
                XCTAssertEqual(confirmed.first?.confirmedId, "saved-1"); XCTAssertEqual(confirmed.first?.willReplay, false)
            }
            try await repo.offlineQueue()!.remove(key)
        }
    }

    func testEveryWrapperKeepsMalformedSuccessReplayable() async throws {
        for wrapper in wrappers {
            await MainActor.run { OfflineState.shared.markOnline() }
            RepoStubURLProtocol.reset()
            RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: #"{"id":true}"#) }
            _ = try await wrapper.call(repo)
            try await awaitSender { !RepoStubURLProtocol.requests(pathSuffix: "/" + wrapper.pathSuffix, method: wrapper.method).isEmpty }
            let queue = try XCTUnwrap(repo.offlineQueue())
            await queue.sender.acquire(); await queue.sender.release()
            let entries = await queue.snapshot()
            let retained = try XCTUnwrap(entries.first)
            XCTAssertTrue(retained.willReplay); XCTAssertNil(retained.failureStatus); XCTAssertNil(retained.confirmedId)
            XCTAssertNotNil(tokens.refreshOwner())
            try await queue.remove(retained.idempotencyKey)
        }
    }

    // MARK: - A wrapper for every backend queue kind

    /// The backend's `QUEUE_KINDS` (app/services/idempotency.py) — the kinds the mobile queue
    /// replays and the server keeps a year of receipts for. Checked against the source below when
    /// the repo is on disk (a simulator run), so a kind added there fails here until it gets a wrapper.
    private static let backendQueueKinds: Set<String> = [
        "measurement", "dose", "sleep_entry", "supplement_intake", "workout", "food_entry",
        "meal_preset_log", "daily_checkin", "stand_test", "episode", "newborn_log", "pregnancy_log",
        "intimacy_log", "cycle_log", "journal_entry",
    ]

    private struct Wrapper: Sendable {
        let backendKind: String
        let pathSuffix: String
        let method: String
        let call: @Sendable (DossierMDRepository) async throws -> QuickLogOutcome
    }

    private let wrappers: [Wrapper] = [
        Wrapper(backendKind: "measurement", pathSuffix: "measurements", method: "POST") {
            try await $0.logMeasurement("family-1", MeasurementCreate(member_id: "m", metric_type: "weight", value: 70))
        },
        Wrapper(backendKind: "dose", pathSuffix: "doses", method: "POST") {
            try await $0.logDose("family-1", DoseLogCreate(member_id: "m", name: "Ibuprofen"))
        },
        Wrapper(backendKind: "sleep_entry", pathSuffix: "sleep-entries", method: "POST") {
            try await $0.logSleep("family-1", SleepEntryCreate(member_id: "m", night_of: "2026-09-23"))
        },
        Wrapper(backendKind: "supplement_intake", pathSuffix: "supplements/s/log", method: "POST") {
            try await $0.logSupplementIntake("family-1", "s", SupplementIntakeCreate())
        },
        Wrapper(backendKind: "workout", pathSuffix: "workout-sessions", method: "POST") {
            try await $0.logWorkout("family-1", #"{"member_id":"m","activity_type":"run"}"#, CaptureIdentity.idempotencyKey ?? UUID().uuidString)
        },
        Wrapper(backendKind: "food_entry", pathSuffix: "food-entries", method: "POST") {
            try await $0.logFood("family-1", FoodEntryCreate(member_id: "m", logged_on: "2026-09-23", name: "Apple", nutrients: Nutrients()))
        },
        Wrapper(backendKind: "meal_preset_log", pathSuffix: "meal-presets/p/log", method: "POST") {
            try await $0.logMealPreset("family-1", "p", MealPresetLog(member_id: "m", logged_on: "2026-09-23"))
        },
        Wrapper(backendKind: "daily_checkin", pathSuffix: "daily-checkins", method: "POST") {
            try await $0.logCheckin("family-1", DailyCheckinCreate(member_id: "m", logged_on: "2026-09-23"))
        },
        Wrapper(backendKind: "stand_test", pathSuffix: "stand-tests", method: "POST") {
            try await $0.logStandTest("family-1", StandTestCreate(member_id: "m", taken_at: "2026-09-23T08:00:00Z", supine_hr: 60))
        },
        Wrapper(backendKind: "episode", pathSuffix: "episodes", method: "POST") {
            try await $0.logEpisode("family-1", EpisodeCreate(member_id: "m", started_at: "2026-09-23T08:00:00Z", kind: "migraine"))
        },
        Wrapper(backendKind: "newborn_log", pathSuffix: "newborn-logs", method: "POST") {
            try await $0.logNewborn("family-1", NewbornLogCreate(member_id: "m", kind: "feed", started_at: "2026-09-23T08:00:00Z"))
        },
        Wrapper(backendKind: "pregnancy_log", pathSuffix: "pregnancy-logs", method: "POST") {
            try await $0.logPregnancyEvent("family-1", PregnancyLogCreate(pregnancy_id: "p", kind: "kick", started_at: "2026-09-23T08:00:00Z"))
        },
        Wrapper(backendKind: "intimacy_log", pathSuffix: "intimacy-log", method: "POST") {
            try await $0.logIntimacy("family-1", IntimacyLogCreate(member_id: "m", logged_on: "2026-09-23"))
        },
        Wrapper(backendKind: "cycle_log", pathSuffix: "cycle-logs", method: "POST") {
            try await $0.logCycleDay("family-1", CycleLogCreate(member_id: "m", logged_on: "2026-09-23"))
        },
        Wrapper(backendKind: "journal_entry", pathSuffix: "journal-entries", method: "PUT") {
            try await $0.saveJournalEntry("family-1", JournalEntryUpsert(member_id: "m", entry_date: "2026-09-23", text: "Slept well"))
        },
    ]

    /// Every backend queue kind has a repository wrapper, and each one — on a 503 — sends its own
    /// endpoint once, with a key, and captures the write under that key, that path and that method.
    /// Ten kinds used to go straight to `api.*` behind `try?`, and the sheet closed as if it had saved.
    func testEveryBackendQueueKindHasAWrapper() async throws {
        XCTAssertEqual(Set(wrappers.map(\.backendKind)), Self.backendQueueKinds)
        let source = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("app/services/idempotency.py")
        if let python = try? String(contentsOf: source, encoding: .utf8) {
            // Supplement creation also has a server queue receipt for legacy clients,
            // but the shipped native editor is an online form (no native queue wrapper).
            // The mcp_* kinds are the patient MCP connector's retried writes, not a phone queue.
            XCTAssertEqual(Self.queueKinds(in: python),
                           Self.backendQueueKinds.union(["supplement", "mcp_measurement", "mcp_dose", "mcp_event"]),
                           "QUEUE_KINDS changed in app/services/idempotency.py: add the repository wrapper")
        }

        for wrapper in wrappers {
            await MainActor.run { OfflineState.shared.markOnline() }
            RepoStubURLProtocol.reset()
            RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "text/html", body: "<h1>Bad gateway</h1>") }
            let before = Set(await queued().map(\.idempotencyKey))

            let outcome = try await wrapper.call(repo)

            XCTAssertEqual(outcome, wrapper.backendKind == "workout" ? .SAVED_OFFLINE : .CAPTURED, wrapper.backendKind)
            try await awaitSender { await self.isOffline() }
            let sent = RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/" + wrapper.pathSuffix)
            XCTAssertEqual(sent.count, 1, wrapper.backendKind)
            XCTAssertEqual(sent.first?.request.httpMethod, wrapper.method, wrapper.backendKind)
            let captured = await queued().filter { !before.contains($0.idempotencyKey) }
            XCTAssertEqual(captured.count, 1, wrapper.backendKind)
            XCTAssertEqual(captured.first?.pathSuffix, wrapper.pathSuffix, wrapper.backendKind)
            XCTAssertEqual(captured.first?.method, wrapper.method, "\(wrapper.backendKind) would replay with the wrong method")
            XCTAssertEqual(captured.first?.idempotencyKey, sent.first?.request.value(forHTTPHeaderField: "Idempotency-Key"),
                           wrapper.backendKind)
            let offline = await isOffline()
            XCTAssertTrue(offline, "\(wrapper.backendKind): a capture must mark the app known-offline")
        }
    }

    /// `saveJournalEntry` captures a WHOLE-DAY REPLACE offline. A screen may call it only behind the
    /// read gate (Android `journalSaveEnabled`): Save needs a successful read of the day. Without it, an editor that opened blank because the
    /// read failed captures the user's one new line, and the replay deletes the entry the server held
    /// for that day. Checked against the app sources when the repo is on disk (a simulator run).
    func testTheJournalWrapperIsOnlyUsedBehindTheReadGate() {
        let app = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let files = FileManager.default.enumerator(at: app, includingPropertiesForKeys: nil)?.allObjects as? [URL] ?? []
        for file in files where file.pathExtension == "swift" && file.lastPathComponent != "DossierMDRepository.swift" {
            guard let source = try? String(contentsOf: file, encoding: .utf8),
                  source.contains(".saveJournalEntry(") else { continue }
            XCTAssertTrue(source.contains("journalSaveEnabled("),
                          "\(file.lastPathComponent) saves the journal offline without the read gate, so a failed read replays over the day")
        }
    }

    /// The quoted names inside `QUEUE_KINDS: frozenset[str] = frozenset({ ... })`.
    private static func queueKinds(in python: String) -> Set<String> {
        guard let start = python.range(of: "QUEUE_KINDS: frozenset[str] = frozenset("),
              let open = python.range(of: "{", range: start.upperBound ..< python.endIndex),
              let close = python.range(of: "}", range: open.upperBound ..< python.endIndex) else { return [] }
        let body = python[open.upperBound ..< close.lowerBound]
        return Set(body.split(separator: "\"").enumerated().filter { $0.offset % 2 == 1 }.map { String($0.element) })
    }
}

/// A URLProtocol stub shared by the repository tests (QuickLogCaptureTests, VaultSweepLifecycleTests,
/// HealthSyncCursorTests, RefreshAccessTests): one responder for every request, an optional delay
/// that a cancelled task cuts short, and a record of every request with its body.
final class RepoStubURLProtocol: URLProtocol {
    struct Reply {
        let status: Int
        let contentType: String?
        let body: String
        var delay: TimeInterval = 0
        var error: URLError? = nil
        var headers: [String: String] = [:]
        var beforeResponse: (@Sendable () -> Void)? = nil
        var gate: RecoveryResponseGate? = nil
    }

    struct Seen {
        let request: URLRequest
        let body: Data?
    }

    private static let lock = NSLock()
    private static var responder: (URLRequest) -> Reply = defaultResponder
    private static var seen: [Seen] = []
    private static var abortedRequests: [URLRequest] = []
    private static var sessions: [String: URLSession] = [:]
    private static var retired: Set<String> = []
    private static let sessionHeader = "X-Test-Session"
    private static let defaultResponder: (URLRequest) -> Reply = { _ in
        Reply(status: 200, contentType: "application/json", body: "{}")
    }

    static func session() -> URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [RepoStubURLProtocol.self]
        let id = UUID().uuidString
        configuration.httpAdditionalHeaders = [sessionHeader: id]
        let session = URLSession(configuration: configuration)
        lock.lock(); defer { lock.unlock() }
        sessions[id] = session
        return session
    }

    /// Cancel what a finished test left loading, and refuse what its repository still sends, so
    /// neither is counted in the next test.
    static func cancelAll() async {
        for session in takeSessions() { for task in await session.allTasks { task.cancel() } }
    }

    /// The same for every test, called before each one starts (`TestBundleSetup`). A cancelled task
    /// may still start late: its session is refused from now on, so it is never counted.
    static func retireSessions() {
        for session in takeSessions() { session.getAllTasks { $0.forEach { $0.cancel() } } }
    }

    private static func takeSessions() -> [URLSession] {
        lock.lock(); defer { lock.unlock() }
        defer { sessions = [:] }
        retired.formUnion(sessions.keys)
        return Array(sessions.values)
    }

    static func reset() {
        lock.lock(); defer { lock.unlock() }
        responder = defaultResponder
        seen = []
        abortedRequests = []
    }

    static func respond(_ responder: @escaping (URLRequest) -> Reply) {
        lock.lock(); defer { lock.unlock() }
        self.responder = responder
    }

    static var requests: [Seen] {
        lock.lock(); defer { lock.unlock() }
        return seen
    }

    static func requests(pathSuffix: String, method: String? = nil) -> [Seen] {
        requests.filter {
            $0.request.url?.path.hasSuffix(pathSuffix) == true && (method == nil || $0.request.httpMethod == method)
        }
    }

    /// Requests whose task was cancelled before the stub answered them.
    static func aborted(pathSuffix: String) -> Int {
        lock.lock(); defer { lock.unlock() }
        return abortedRequests.filter { $0.url?.path.hasSuffix(pathSuffix) == true }.count
    }

    /// The JSON body a request carried: `httpBody`, or — as URLSession hands it to a protocol — the stream.
    static func bodyData(_ request: URLRequest) -> Data? {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return nil }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let read = stream.read(&buffer, maxLength: buffer.count)
            if read <= 0 { break }
            data.append(buffer, count: read)
        }
        return data
    }

    private var pending: DispatchWorkItem?
    private var settled = false // under `lock`: answered, or stopped before it was

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let body = Self.bodyData(request)
        Self.lock.lock()
        if let id = request.value(forHTTPHeaderField: Self.sessionHeader), Self.retired.contains(id) {
            settled = true
            Self.lock.unlock()
            client?.urlProtocol(self, didFailWithError: URLError(.cancelled))
            return
        }
        Self.seen.append(Seen(request: request, body: body))
        let reply = Self.responder(request)
        Self.lock.unlock()
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            Self.lock.lock()
            let stopped = self.settled
            self.settled = true
            Self.lock.unlock()
            if stopped { return }
            reply.beforeResponse?()
            if let error = reply.error {
                self.client?.urlProtocol(self, didFailWithError: error)
                return
            }
            var headers = reply.headers
            if let contentType = reply.contentType { headers["Content-Type"] = contentType }
            let response = HTTPURLResponse(
                url: self.request.url!, statusCode: reply.status, httpVersion: "HTTP/1.1", headerFields: headers
            )!
            self.client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            self.client?.urlProtocol(self, didLoad: Data(reply.body.utf8))
            self.client?.urlProtocolDidFinishLoading(self)
        }
        pending = work
        if let gate = reply.gate { gate.hold(work); return }
        if reply.delay > 0 {
            DispatchQueue.global().asyncAfter(deadline: .now() + reply.delay, execute: work)
        } else {
            DispatchQueue.global().async(execute: work)
        }
    }

    override func stopLoading() {
        Self.lock.lock()
        if !settled {
            settled = true
            // The cancel of a retired session can arrive after the next test has reset the counts.
            let id = request.value(forHTTPHeaderField: Self.sessionHeader)
            if id.map(Self.retired.contains) != true { Self.abortedRequests.append(request) }
        }
        Self.lock.unlock()
        pending?.cancel()
    }
}

private actor SnapshotGate {
    private var continuation: CheckedContinuation<Void, Never>?
    private var opened = false
    func wait() async {
        if opened { return }
        await withCheckedContinuation { continuation = $0 }
    }
    func open() {
        opened = true
        continuation?.resume(); continuation = nil
    }
}
