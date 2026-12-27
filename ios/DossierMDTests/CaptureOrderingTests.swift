import CryptoKit
import XCTest
@testable import DossierMD

// TWIN: Android data/CaptureOrderingTest.kt.
final class CaptureOrderingTests: XCTestCase {
    private var directory: URL!
    private var tokens: TokenStore!
    private var vault: OfflineVault!
    private var repo: DossierMDRepository!

    override func setUp() async throws {
        RepoStubURLProtocol.reset()
        tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(size: .bits256)
        vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("user-1", "family-1")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        await MainActor.run { OfflineState.shared.markOnline() }
    }

    override func tearDown() async throws {
        tokens.clear()
        RepoStubURLProtocol.reset()
        await MainActor.run { OfflineState.shared.markOnline() }
        try? FileManager.default.removeItem(at: directory)
    }

    // TWIN: CaptureOrderingTest.unreadableOwnerAfter401KeepsCapturedWriteReplayable.
    func testUnreadableOwnerAfter401KeepsCapturedWriteReplayable() async throws {
        let before = KeychainStore.readCredential(account: "native_credentials_v1")
        let attempted = expectation(description: "Captured write reached server")
        RepoStubURLProtocol.respond { [self] _ in
            tokens.beforeCredentialRead = { throw CredentialStorageError() }
            attempted.fulfill()
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
        }
        let receipt = try await captureWithReceipt {
            try await repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id: "m", entry_date: "2026-10-08", text: "kept"))
        }
        await fulfillment(of: [attempted], timeout: 30)
        let queue = try XCTUnwrap(repo.offlineQueue())
        await queue.sender.acquire(); await queue.sender.release()
        let pending = await queue.snapshot()
        let captured = try XCTUnwrap(pending.first)
        XCTAssertEqual(pending.count, 1)
        XCTAssertEqual(captured.idempotencyKey, receipt.key)
        XCTAssertTrue(captured.willReplay)
        XCTAssertNil(captured.failureStatus)
        XCTAssertFalse(tokens.isCurrentRejection())
        XCTAssertTrue(KeychainStore.readCredential(account: "native_credentials_v1") == before)
        tokens.beforeCredentialRead = {}
        // TWIN: Android CaptureOrderingTest. Recovery revalidates the stored record before the owner is usable.
        guard case .present = tokens.credentialState() else { return XCTFail("the readable session did not come back") }
        XCTAssertEqual(tokens.refreshToken(), "refresh")
    }

    func testReviewedRefusalKeepsItsKeyUntilTheContentChanges() async throws {
        await MainActor.run { OfflineState.shared.markOffline(nil) }
        let queue = try XCTUnwrap(repo.offlineQueue())
        let original = JournalEntryUpsert(member_id: "m", entry_date: "2026-10-08", text: "draft")
        let retries = RetryCount()
        repo.scheduleUserRetry = { retries.add() }
        let first = try await recaptureReviewed(repo, nil, original) { _ in try await repo.saveJournalEntry("family-1", original) }
        XCTAssertEqual(retries.value, 0, "a first capture keeps a drain that is already running")
        await queue.sender.acquire(); await queue.sender.release()
        try await queue.setFailure(first.key, 422, failureBody: "reason")
        let refusedRows = await queue.snapshot()
        let refused = try XCTUnwrap(refusedRows.first)
        let retry = try await recaptureReviewed(repo, refused, original) { _ in try await repo.saveJournalEntry("family-1", original) }
        XCTAssertEqual(first.key, retry.key)
        XCTAssertEqual(retries.value, 1)
        let retried = await queue.snapshot()
        XCTAssertTrue(try XCTUnwrap(retried.first).willReplay)
        await queue.sender.acquire(); await queue.sender.release()
        try await queue.setFailure(first.key, 422, failureBody: "reason")
        let parkedRows = await queue.snapshot()
        let parked = try XCTUnwrap(parkedRows.first)
        let corrected = JournalEntryUpsert(member_id: "m", entry_date: "2026-10-08", text: "corrected")
        let replacement = try await recaptureReviewed(repo, parked, corrected) { _ in try await repo.saveJournalEntry("family-1", corrected) }
        XCTAssertNotEqual(first.key, replacement.key)
        XCTAssertEqual(retries.value, 2)
        let entries = await queue.snapshot()
        XCTAssertEqual(entries.count, 1)
        XCTAssertEqual(entries.first?.idempotencyKey, replacement.key)
        XCTAssertEqual(try JSONDecoder().decode(JournalEntryUpsert.self, from: Data(try XCTUnwrap(entries.first).bodyJson.utf8)).text, "corrected")
        await queue.sender.acquire(); await queue.sender.release()
        try await queue.setFailure(replacement.key, 422, failureBody: "reason")
        let refusedAgain = await queue.snapshot()
        _ = try await replaceReviewed(repo, try XCTUnwrap(refusedAgain.first)) { try await repo.saveJournalEntry("family-1", original) }
        XCTAssertEqual(retries.value, 3)
    }

    func testRefusedSendWithFailedReceiptStorageKeepsTheOriginalCapture() async throws {
        let key = SymmetricKey(size: .bits256)
        let keyLock = NSLock()
        var failKeyOnce = false
        let failed = expectation(description: "Refusal receipt key failure")
        vault = OfflineVault(baseDir: directory) {
            keyLock.lock(); defer { keyLock.unlock() }
            if failKeyOnce { failKeyOnce = false; failed.fulfill(); return nil }
            return key
        }
        vault.setActiveScope("user-1", "family-1")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        RepoStubURLProtocol.respond { request in
            if request.httpMethod == "PUT" {
                keyLock.lock(); failKeyOnce = true; keyLock.unlock()
                return .init(status: 422, contentType: "application/json", body: #"{"detail":"fix this entry"}"#)
            }
            return .init(status: 503, contentType: "application/json", body: "{}")
        }
        _ = try await repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id: "m", entry_date: "2026-10-08", text: "accepted"))
        await fulfillment(of: [failed], timeout: 30)
        let queue = try XCTUnwrap(repo.offlineQueue())
        await queue.sender.acquire(); await queue.sender.release()
        let pending = await queue.snapshot()
        XCTAssertFalse(try XCTUnwrap(pending.first).willReplay)
        XCTAssertEqual(pending.first?.failureStatus, 422)
        let offline = await MainActor.run { OfflineState.shared.offline }
        let toast = await MainActor.run { OfflineState.shared.toast }
        XCTAssertFalse(offline)
        XCTAssertTrue(toast?.contains("needs review") ?? false)
        // A later explicit retry recovers the original capture after storage is available again.
        RepoStubURLProtocol.respond { request in
            .init(status: request.httpMethod == "PUT" ? 200 : 503, contentType: "application/json", body: #"{"id":"journal-day"}"#)
        }
        try await queue.setFailure(try XCTUnwrap(pending.first).idempotencyKey, nil)
        await ReplayWorker.drain(repo)
        let puts = RepoStubURLProtocol.requests.filter { $0.request.httpMethod == "PUT" }
        XCTAssertEqual(puts.count, 2)
        XCTAssertEqual(puts.first?.body, puts.last?.body)
        XCTAssertEqual(puts.first?.request.value(forHTTPHeaderField: "Idempotency-Key"), puts.last?.request.value(forHTTPHeaderField: "Idempotency-Key"))
        let held = await queue.projectionSnapshot()
        XCTAssertEqual(held.first?.confirmedId, "journal-day")
    }

    func testAcceptedSendWithFailedAckStorageStaysReplayableWithoutARefusal() async throws {
        let key = SymmetricKey(size: .bits256)
        let keyLock = NSLock()
        var failKeyOnce = false
        let failed = expectation(description: "ACK key failure")
        vault = OfflineVault(baseDir: directory) {
            keyLock.lock(); defer { keyLock.unlock() }
            if failKeyOnce { failKeyOnce = false; failed.fulfill(); return nil }
            return key
        }
        vault.setActiveScope("user-1", "family-1")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        RepoStubURLProtocol.respond { request in
            if request.httpMethod == "PUT" {
                keyLock.lock(); failKeyOnce = true; keyLock.unlock()
                return .init(status: 200, contentType: "application/json", body: #"{"id":"journal-day"}"#)
            }
            return .init(status: 503, contentType: "application/json", body: "{}")
        }
        _ = try await repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id: "m", entry_date: "2026-10-08", text: "accepted"))
        await fulfillment(of: [failed], timeout: 30)
        let queue = try XCTUnwrap(repo.offlineQueue())
        await queue.sender.acquire(); await queue.sender.release()
        let pending = await queue.snapshot()
        XCTAssertTrue(try XCTUnwrap(pending.first).willReplay)
        let offline = await MainActor.run { OfflineState.shared.offline }
        let toast = await MainActor.run { OfflineState.shared.toast }
        XCTAssertFalse(offline)
        XCTAssertFalse(toast?.contains("needs review") ?? false)
        // A later idempotent receipt recovers the same capture after storage is available again.
        RepoStubURLProtocol.respond { request in
            .init(status: request.httpMethod == "PUT" ? 200 : 503, contentType: "application/json", body: #"{"id":"journal-day"}"#)
        }
        await ReplayWorker.drain(repo)
        let puts = RepoStubURLProtocol.requests.filter { $0.request.httpMethod == "PUT" }
        XCTAssertEqual(puts.count, 2)
        XCTAssertEqual(puts.first?.body, puts.last?.body)
        XCTAssertEqual(puts.first?.request.value(forHTTPHeaderField: "Idempotency-Key"), puts.last?.request.value(forHTTPHeaderField: "Idempotency-Key"))
        let held = await queue.projectionSnapshot()
        XCTAssertEqual(held.first?.confirmedId, "journal-day")
    }

    func testOnlineJournalEditCannotOvertakeTheEarlierOfflineEdit() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "application/json", body: "{}") }
        _ = try await repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id: "m", entry_date: "2026-10-08", text: "A"))
        let deadline = Date().addingTimeInterval(30)
        while !(await MainActor.run { OfflineState.shared.offline }) {
            if Date() > deadline { XCTFail("Offline capture did not settle"); return }
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        RepoStubURLProtocol.reset()
        RepoStubURLProtocol.respond { request in
            .init(status: request.httpMethod == "PUT" ? 200 : 503, contentType: "application/json",
                  body: #"{"id":"journal-day","member_id":"m","entry_date":"2026-10-08","text":"B"}"#)
        }
        await MainActor.run { OfflineState.shared.markOnline() }
        _ = try await repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id: "m", entry_date: "2026-10-08", text: "B"))
        try await Task.sleep(nanoseconds: 200_000_000)
        await ReplayWorker.drain(repo)
        let texts = try RepoStubURLProtocol.requests.filter { $0.request.httpMethod == "PUT" }.map {
            try XCTUnwrap((JSONSerialization.jsonObject(with: XCTUnwrap($0.body)) as? [String: Any])?["text"] as? String)
        }
        XCTAssertEqual(texts, ["A", "B"])
        XCTAssertEqual(texts.last, "B")
    }

    func testReplayWaitingForALeaseNeverDrainsTheReplacementQueue() async throws {
        let oldQueue = try XCTUnwrap(repo.offlineQueue())
        await oldQueue.sender.acquire()
        let waiting = Task { await ReplayWorker.drain(repo!) }
        try await Task.sleep(nanoseconds: 100_000_000)
        vault.setActiveScope("user-2", "family-2")
        let replacement = try XCTUnwrap(repo.offlineQueue())
        try await replacement.enqueue(.init(idempotencyKey: "replacement-key", kind: "measurement", familyId: "family-2", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 0))
        await replacement.sender.acquire()
        await oldQueue.sender.release()
        await waiting.value
        XCTAssertEqual(RepoStubURLProtocol.requests.count, 0)
        let rows = await replacement.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["replacement-key"])
        await replacement.sender.release()
    }
}

private final class RetryCount: @unchecked Sendable {
    private let lock = NSLock()
    private var count = 0
    var value: Int { lock.lock(); defer { lock.unlock() }; return count }
    func add() { lock.lock(); count += 1; lock.unlock() }
}
