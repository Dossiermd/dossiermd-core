import CryptoKit
import Security
import XCTest
@testable import DossierMD

/// Tests for the durable offline write queue: FIFO order,
/// persistence across reinstantiation (the file survives a process death), and a concurrency
/// smoke. Runs with a temp dir + software key (the [PinLockTests] pattern). Twin of
/// android OfflineQueueTest.kt.
final class OfflineQueueTests: XCTestCase {
    private func ageEntry(_ captured: Int64, body: String = "{}") -> OfflineQueue.PendingWrite {
        OfflineQueue.PendingWrite(idempotencyKey: "age-key-aaaa", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: body, capturedAtEpochMs: captured)
    }

    // Twin: Android ui/JournalOfflineSafetyTest, parked journal capture after a failed read.
    func testParkedJournalCaptureCannotUnlockSaveAfterFailedRead() async throws {
        for reason in ["clock", "expired"] {
            let clock = MutableRetryClock()
            func makeQueue() -> OfflineQueue {
                OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "journal-\(reason)", retryClock: clock.clock)
            }
            let queue = makeQueue()
            let json = #"{"member_id":"mem-1","entry_date":"2026-09-22","text":"My local words.","tags":[],"record_ids":[]}"#
            let capture = OfflineQueue.PendingWrite(idempotencyKey: "journal-key-1", kind: "journal_entry",
                familyId: "family", pathSuffix: "journal-entries", bodyJson: json,
                capturedAtEpochMs: clock.wall, method: "PUT")
            try await queue.enqueue(capture)
            let live = await queue.projectionSnapshot()
            XCTAssertTrue(try XCTUnwrap(live.first).willReplay)
            clock.wall += reason == "clock" ? -2 * 86_400_000 : 358 * 86_400_000
            let blocked = try await queue.prepareForSend(capture.idempotencyKey, clock.wall)
            XCTAssertNil(blocked)

            let reopened = makeQueue()
            let rows = await reopened.projectionSnapshot()
            let projected = PendingProjection<JournalEntryOut>().update(rows, [])
            let parked = try XCTUnwrap(projected.first)
            XCTAssertEqual(parked.retryBlockedReason, reason)
            XCTAssertNil(parked.failureStatus)
            XCTAssertFalse(parked.willReplay)
            let local = try XCTUnwrap(projectJournal([], projected, "family", "mem-1").first)
            XCTAssertEqual(local.text, "My local words.")
            // Local words remain visible; they are not evidence that the server day was read.
            XCTAssertFalse(journalSaveEnabled(.failed("Couldn't reach DossierMD."),
                text: local.text, hasOtherContent: true))
            XCTAssertTrue(journalSaveEnabled(.loaded([]), text: "a new body", hasOtherContent: false))
        }
    }

    func testRetryAgeParkSurvivesReopenAndCannotBeRearmed() async throws {
        let clock = MutableRetryClock()
        func makeQueue() -> OfflineQueue { OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "age", retryClock: clock.clock) }
        let q = makeQueue(), original = ageEntry(clock.wall)
        try await q.enqueue(original)
        let first = try await q.prepareForSend(original.idempotencyKey, clock.wall)
        XCTAssertEqual(first?.bodyJson, original.bodyJson)
        clock.wall += 358 * 86_400_000
        let blocked = try await q.prepareForSend(original.idempotencyKey, clock.wall)
        XCTAssertNil(blocked)
        let reopened = makeQueue()
        let rows = await reopened.projectionSnapshot()
        let parked = try XCTUnwrap(rows.first)
        XCTAssertEqual(parked.retryBlockedReason, "expired")
        XCTAssertEqual(parked.bodyJson, original.bodyJson)
        XCTAssertEqual(parked.capturedAtEpochMs, original.capturedAtEpochMs)
        XCTAssertFalse(parked.willReplay)
        try await reopened.setFailure(original.idempotencyKey, nil)
        try await reopened.enqueue(ageEntry(clock.wall))
        let retried = try await reopened.prepareForSend(original.idempotencyKey, clock.wall + 1)
        XCTAssertNil(retried)
    }

    func testRetryUsesFirstCaptureAndNondecreasingWallAcrossRestart() async throws {
        let clock = MutableRetryClock()
        func makeQueue() -> OfflineQueue { OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "age", retryClock: clock.clock) }
        let q = makeQueue(), original = ageEntry(clock.wall)
        try await q.enqueue(original)
        try await q.setFailure(original.idempotencyKey, 422)
        clock.wall += 1000
        try await q.enqueue(ageEntry(clock.wall))
        let prepared = try await q.prepareForSend(original.idempotencyKey, clock.wall)
        XCTAssertEqual(prepared?.capturedAtEpochMs, original.capturedAtEpochMs)
        do { try await q.enqueue(ageEntry(clock.wall, body: "{\"changed\":true}")); XCTFail("body changed") }
        catch { }
        let reopened = makeQueue()
        let blocked = try await reopened.prepareForSend(original.idempotencyKey, clock.wall - 2 * 86_400_000)
        let rows = await reopened.snapshot()
        XCTAssertNil(blocked)
        XCTAssertEqual(rows.first?.retryBlockedReason, "clock")
    }

    /// TWIN: Android aSmallClockCorrectionNeverParksAnEntry.
    func testASmallClockCorrectionNeverParksAnEntry() async throws {
        let clock = MutableRetryClock()
        func makeQueue() -> OfflineQueue { OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "age", retryClock: clock.clock) }
        let q = makeQueue(), original = ageEntry(clock.wall)
        try await q.enqueue(original)
        for _ in 0..<3 { // Before the first send, then between two attempts.
            clock.wall -= 1_000; clock.mono += 5_000
            let prepared = try await q.prepareForSend(original.idempotencyKey, clock.wall)
            XCTAssertEqual(prepared?.bodyJson, original.bodyJson)
        }
        let reopened = makeQueue()
        clock.wall -= 1_000
        let again = try await reopened.prepareForSend(original.idempotencyKey, clock.wall)
        XCTAssertEqual(again?.bodyJson, original.bodyJson)
        // Many small steps back never add up to more than the one day allowed.
        clock.wall -= 86_400_000
        let blocked = try await reopened.prepareForSend(original.idempotencyKey, clock.wall)
        XCTAssertNil(blocked)
        let rows = await reopened.snapshot()
        XCTAssertEqual(rows.first?.retryBlockedReason, "clock")
    }

    /// TWIN: Android theSameKeyTakesOnlyTheExactSameBody, same vectors.
    func testTheSameKeyTakesOnlyTheExactSameBody() async throws {
        let vectors: [(String, String, Bool)] = [
            (#"{"value":1}"#, #"{"value":1}"#, true),
            (#"{"value":1}"#, #"{"value":1.0}"#, false),
            (#"{"value":true}"#, #"{"value":1}"#, false),
            ("{\"text\":\"\u{e9}\"}", "{\"text\":\"e\u{301}\"}", false),
        ]
        for (index, (first, second, same)) in vectors.enumerated() {
            let q = OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "exact-\(index)")
            try await q.enqueue(ageEntry(1_000, body: first))
            var accepted = true
            do { try await q.enqueue(ageEntry(1_000, body: second)) } catch { accepted = false }
            XCTAssertEqual(accepted, same, "\(first) then \(second)")
            let rows = await q.snapshot()
            XCTAssertEqual(rows.count, 1)
            XCTAssertTrue(rows[0].bodyJson.utf8.elementsEqual(first.utf8))
        }
    }

    /// The exact comparison above only works because one body always encodes to one text.
    func testACaptureBodyIsEncodedInOneKeyOrder() throws {
        let body = MeasurementCreate(member_id: "m1", metric_type: "blood_pressure", value: 120, value2: 80,
            unit: "mmHg", measured_at: "2026-10-16T08:15:00Z", source: "manual", notes: "Fictional note")
        let text = try captureBodyJson(body)
        for _ in 0..<20 { XCTAssertEqual(try captureBodyJson(body), text) }
        let keys = ["measured_at", "member_id", "metric_type", "notes", "source", "unit", "value", "value2"]
        let places = keys.compactMap { text.range(of: "\"\($0)\":")?.lowerBound }
        XCTAssertEqual(places.count, keys.count)
        XCTAssertEqual(places, places.sorted())
    }

    func testRetryUsesMonotonicAgeAndRejectsDiscontinuity() async throws {
        for elapsed: Int64 in [358 * 86_400_000, -1] {
            let clock = MutableRetryClock()
            let q = OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "age-\(elapsed)", retryClock: clock.clock)
            let original = ageEntry(clock.wall)
            try await q.enqueue(original)
            _ = try await q.prepareForSend(original.idempotencyKey, clock.wall)
            clock.wall += 3_600_000; clock.mono += elapsed
            let blocked = try await q.prepareForSend(original.idempotencyKey, clock.wall)
            let rows = await q.snapshot()
            XCTAssertNil(blocked)
            XCTAssertEqual(rows.first?.retryBlockedReason, elapsed < 0 ? "clock" : "expired")
        }
    }

    func testFirstDispatchCountsTimeWaitingSinceEnqueueOrOpen() async throws {
        for state in ["live", "reopen", "refusal"] {
            let clock = MutableRetryClock(), user = "waiting-\(state)"
            let original = ageEntry(clock.wall)
            let initial = OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: user, retryClock: clock.clock)
            try await initial.enqueue(original)
            if state == "refusal" { try await initial.setFailure(original.idempotencyKey, 422) }
            let q = state != "live" ? OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: user, retryClock: clock.clock) : initial
            _ = await q.snapshot()
            if state == "refusal" { try await q.enqueue(original) }
            clock.wall += 3_600_000; clock.mono += 358 * 86_400_000
            let blocked = try await q.prepareForSend(original.idempotencyKey, clock.wall)
            let rows = await q.snapshot()
            XCTAssertNil(blocked); XCTAssertEqual(rows.first?.retryBlockedReason, "expired")
        }
    }

    func testAcknowledgedCaptureCannotBecomeExpiredPendingWork() async throws {
        let clock = MutableRetryClock()
        let q = OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "age", retryClock: clock.clock)
        let original = ageEntry(clock.wall - 358 * 86_400_000)
        try await q.enqueue(original); try await q.acknowledge(original.idempotencyKey, "saved-reading")
        let prepared = try await q.prepareForSend(original.idempotencyKey, clock.wall)
        XCTAssertNil(prepared)
        try await q.enqueue(ageEntry(clock.wall))
        let rows = await q.projectionSnapshot(), ack = try XCTUnwrap(rows.first)
        XCTAssertEqual(ack.confirmedId, "saved-reading"); XCTAssertNil(ack.retryBlockedReason); XCTAssertFalse(ack.willReplay)
        clock.wall += 30 * 86_400_000
        let retired = await q.projectionSnapshot()
        XCTAssertTrue(retired.isEmpty)
    }

    func testFailedParkingPersistCannotAuthorizeASendOrLoseTheOriginal() async throws {
        let clock = MutableRetryClock()
        var canSeal = true
        let q = OfflineQueue(baseDir: tmp, key: { [key] in canSeal ? key : nil }, userId: "age", retryClock: clock.clock)
        let original = ageEntry(clock.wall)
        try await q.enqueue(original)
        canSeal = false
        var sends = 0
        do {
            if try await q.prepareForSend(original.idempotencyKey, clock.wall + 358 * 86_400_000) != nil { sends += 1 }
            XCTFail("persist must fail")
        } catch { }
        canSeal = true
        XCTAssertEqual(sends, 0)
        let rows = await OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "age", retryClock: clock.clock).snapshot()
        XCTAssertEqual(rows.first?.bodyJson, original.bodyJson)
        XCTAssertEqual(rows.first?.capturedAtEpochMs, original.capturedAtEpochMs)
        XCTAssertNil(rows.first?.retryBlockedReason)
    }

    func testLegacyAgeDecodingKeepsEveryEncryptedCapture() async throws {
        let clock = MutableRetryClock()
        for (index, age) in [nil, "null", "\"bad\"", "1.5", "9223372036854775808", "1792152000000"].enumerated() {
            let raw = "[{\"idempotencyKey\":\"legacy-age-key\",\"kind\":\"measurement\",\"familyId\":\"family-1\",\"pathSuffix\":\"measurements\",\"bodyJson\":\"{}\"" + (age.map { ",\"capturedAtEpochMs\":\($0)" } ?? "") + "}]"
            let user = "age-\(index)"
            let dir = tmp.appendingPathComponent(user)
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            try VaultCodec.seal(key, Data(raw.utf8), VaultCodec.aad(user, "", "queue")).write(to: dir.appendingPathComponent("queue.bin"))
            let q = OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: user, retryClock: clock.clock)
            let rows = await q.snapshot()
            XCTAssertEqual(rows.count, 1)
            let prepared = try await q.prepareForSend("legacy-age-key", clock.wall)
            if age == "1792152000000" { XCTAssertNotNil(prepared) }
            else {
                let parked = await q.snapshot()
                XCTAssertNil(prepared); XCTAssertEqual(parked.first?.retryBlockedReason, "clock")
            }
        }
    }

    // TWIN: Android OfflineQueueTest.aVaultedNonProjectedConfirmationSurvivesRestartUntilDurableHandoff.
    func testAVaultedNonProjectedConfirmationSurvivesRestartUntilDurableHandoff() async throws {
        let q = queue()
        let episode = OfflineQueue.PendingWrite(idempotencyKey: "key-episode-aaaa", kind: "episode", familyId: "family-1", pathSuffix: "episodes", bodyJson: "{}", capturedAtEpochMs: 0)
        try await q.enqueue(episode)
        try await q.acknowledge(episode.idempotencyKey, "server-episode")
        let durable = await q.snapshot()
        let receipt = await q.projectionSnapshot()
        let reopened = await queue().projectionSnapshot()
        XCTAssertTrue(durable.isEmpty)
        XCTAssertEqual(receipt.first?.confirmedId, "server-episode")
        XCTAssertEqual(reopened.first?.confirmedId, "server-episode")
        XCTAssertNotNil(reopened.first?.acknowledgedAtEpochMs)
    }

    private var tmp: URL!

    private let key = SymmetricKey(data: Data((0 ..< 32).map { UInt8(($0 * 7) % 256) }))

    override func setUpWithError() throws {
        tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("queue-test-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: tmp)
    }

    private func queue(_ userId: String = "user-1") -> OfflineQueue {
        OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: userId)
    }

    private func entry(_ n: Int, kind: String = "measurement") -> OfflineQueue.PendingWrite {
        OfflineQueue.PendingWrite(
            idempotencyKey: "key-\(n)-aaaaaaaa", // ≥8 chars of [A-Za-z0-9_-], like a real UUID
            kind: kind,
            familyId: "family-1",
            pathSuffix: kind == "supplement_intake" ? "supplements/s\(n)/log" : "measurements",
            bodyJson: #"{"member_id":"m1","metric_type":"weight","value":\#(n)}"#,
            capturedAtEpochMs: 1_000 + Int64(n)
        )
    }

    // TWIN: Android aReplacementTakesTheUnsentEntrysPlaceInOneWrite / onlyAnEntryThatStillWaitsIsReplaced.
    func testAReplacementTakesTheUnsentEntrysPlaceInOneWrite() async throws {
        let q = queue(), newer = entry(4)
        for n in 1...3 { try await q.enqueue(entry(n)) }
        try q.enqueueNow(newer, replaces: entry(2).idempotencyKey)
        let rows = await q.snapshot(), stored = await queue().snapshot()
        XCTAssertEqual(rows, [entry(1), newer, entry(3)]); XCTAssertEqual(stored, rows)
        try q.enqueueNow(newer, replaces: entry(2).idempotencyKey)
        let count = await q.size()
        XCTAssertEqual(count, 3, "the same save again changes nothing")
    }

    func testOnlyAnEntryThatStillWaitsIsReplaced() async throws {
        let q = queue()
        try await q.enqueue(entry(1)); try await q.enqueue(entry(2, kind: "journal_entry"))
        try await q.setFailure(entry(1).idempotencyKey, 422)
        try await q.acknowledge(entry(2).idempotencyKey, "sent")
        let before = await queue().projectionSnapshot()
        for gone in [entry(1).idempotencyKey, entry(2).idempotencyKey, "never-queued"] {
            XCTAssertThrowsError(try q.enqueueNow(entry(3), replaces: gone)) { XCTAssertTrue($0 is UnsentEntryGone) }
        }
        let after = await queue().projectionSnapshot()
        XCTAssertEqual(after, before)
    }

    // The held doses below are the TWINs of Android OfflineQueueTest's.
    /// A dose is on disk from the tick, but nothing sends or shows it while Undo is open.
    func testAHeldDoseIsOnDiskButNeitherSentNorShown() async throws {
        let clock = MutableRetryClock()
        func makeQueue() -> OfflineQueue { OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "held", retryClock: clock.clock) }
        let q = makeQueue(), doses = [entry(1, kind: "supplement_intake"), entry(2, kind: "supplement_intake")]
        try q.holdNow(doses)
        let next = await q.peek(), prepared = try await q.prepareForSend(doses[0].idempotencyKey, clock.wall)
        XCTAssertNil(next); XCTAssertNil(prepared)
        let shown = await q.snapshot(), projected = await q.projectionSnapshot(), count = await q.size()
        XCTAssertTrue(shown.isEmpty); XCTAssertTrue(projected.isEmpty); XCTAssertEqual(count, 0)
        XCTAssertTrue((q.openedProjection() ?? []).isEmpty)
        guard case .entries(let waiting, _) = await q.open() else { return XCTFail("sign-out still counts them") }
        XCTAssertEqual(waiting, doses)
        // The process died inside the window: nothing is held in the next one, and the drain sends it.
        let reopened = makeQueue()
        let rows = await reopened.snapshot(), first = await reopened.peek()
        XCTAssertEqual(rows, doses); XCTAssertEqual(first, doses[0])
    }

    func testSavingAHeldDoseForGoodReleasesIt() async throws {
        let clock = MutableRetryClock()
        let q = OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "held", retryClock: clock.clock)
        let dose = OfflineQueue.PendingWrite(idempotencyKey: "key-1-aaaaaaaa", kind: "supplement_intake", familyId: "family-1",
            pathSuffix: "supplements/s1/log", bodyJson: "{}", capturedAtEpochMs: clock.wall)
        try q.holdNow([dose]); try await q.enqueue(dose)
        let next = await q.peek(), prepared = try await q.prepareForSend(dose.idempotencyKey, clock.wall)
        XCTAssertEqual(next, dose); XCTAssertEqual(q.openedProjection(), [dose]); XCTAssertEqual(prepared?.bodyJson, dose.bodyJson)
        XCTAssertFalse(q.discardHeld([dose.idempotencyKey]), "too late to undo")
        try q.holdNow([dose])
        let late = await q.peek(), count = await q.size()
        XCTAssertEqual(late?.idempotencyKey, dose.idempotencyKey, "a late tick never holds a saved dose"); XCTAssertEqual(count, 1)
    }

    func testUndoingAHeldDoseLeavesNothingOnDisk() async throws {
        let q = queue(), dose = entry(1, kind: "supplement_intake")
        try await q.enqueue(entry(2)); try q.holdNow([dose])
        XCTAssertTrue(q.discardHeld([dose.idempotencyKey]))
        let rows = await q.snapshot(), stored = await queue().snapshot()
        XCTAssertEqual(rows, [entry(2)]); XCTAssertEqual(stored, [entry(2)])
    }

    func testAHoldNobodyEndedLapsesByItself() async throws {
        let clock = MutableRetryClock()
        let q = OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "held", retryClock: clock.clock)
        let dose = entry(1, kind: "supplement_intake")
        try q.holdNow([dose])
        clock.mono += 59_999
        let held = await q.peek()
        XCTAssertNil(held)
        clock.mono += 1
        let lapsed = await q.peek()
        XCTAssertEqual(lapsed, dose)
        XCTAssertFalse(q.discardHeld([dose.idempotencyKey]))
    }

    func testAFailedHoldOrUndoNeverLeavesTheDoseSendable() async throws {
        var available = true
        let q = OfflineQueue(baseDir: tmp, key: { [key] in available ? key : nil }, userId: "user-1")
        let dose = entry(1, kind: "supplement_intake"), undone = entry(2, kind: "supplement_intake")
        try await q.enqueue(entry(3)); try q.holdNow([undone])
        available = false
        XCTAssertThrowsError(try q.holdNow([dose]))
        XCTAssertFalse(q.discardHeld([undone.idempotencyKey]), "the person is told it may still be saved")
        available = true
        let kept = await q.snapshot()
        XCTAssertEqual(kept, [entry(3)])
        try await q.enqueue(dose)
        let stored = await queue().snapshot()
        XCTAssertEqual(stored, [entry(3), dose], "the next save drops the undone dose from the file")
    }

    // TWIN: Android IntimacyQuickLogTest.reopeningFindsTheStoredRefusalAndReviewsOnlyThisPersonsOriginalDraft.
    func testStoredIntimacyRefusalRemainsScopedToItsOriginalPerson() async throws {
        let original = OfflineQueue.PendingWrite(idempotencyKey: "intimacy-review", kind: "intimacy", familyId: "family-1",
            pathSuffix: "intimacy-log", bodyJson: #"{"member_id":"m1","logged_on":"2026-10-07","sexual_activity":"unprotected"}"#, capturedAtEpochMs: 1)
        let other = OfflineQueue.PendingWrite(idempotencyKey: "other-person", kind: original.kind, familyId: original.familyId,
            pathSuffix: original.pathSuffix, bodyJson: original.bodyJson.replacingOccurrences(of: "m1", with: "m2"),
            capturedAtEpochMs: original.capturedAtEpochMs)
        let captured = queue()
        try await captured.enqueue(original); try await captured.setFailure(original.idempotencyKey, 422, failureBody: "Review this date")
        try await captured.enqueue(other); try await captured.setFailure(other.idempotencyKey, 422)
        let reopened = await queue().snapshot()
        let own = intimacyRefusals(reopened, "family-1", "m1")
        XCTAssertEqual(own.map(\.idempotencyKey), [original.idempotencyKey])
        XCTAssertTrue(intimacyRefusals(reopened, "another-family", "m1").isEmpty)
        XCTAssertFalse(try XCTUnwrap(own.first).willReplay)
        let draft = try JSONDecoder().decode(IntimacyLogCreate.self, from: Data(try XCTUnwrap(own.first).bodyJson.utf8))
        XCTAssertEqual(draft.logged_on, "2026-10-07")
        XCTAssertEqual(draft.sexual_activity, "unprotected")
    }

    func testUnchangedReviewIgnoresJSONPropertyOrderAndKeepsTheOriginalBody() async throws {
        let q = queue()
        let original = entry(1)
        try await q.enqueue(original)
        try await q.setFailure(original.idempotencyKey, 422)
        let reordered = OfflineQueue.PendingWrite(idempotencyKey: original.idempotencyKey, kind: original.kind,
            familyId: original.familyId, pathSuffix: original.pathSuffix,
            bodyJson: #"{"value":1,"metric_type":"weight","member_id":"m1"}"#, capturedAtEpochMs: original.capturedAtEpochMs)
        try await q.enqueue(reordered)
        let rows = await q.snapshot()
        XCTAssertEqual(rows.first?.bodyJson, original.bodyJson)
        XCTAssertTrue(try XCTUnwrap(rows.first).willReplay)
    }

    func testAnExtractedReadingKeepsItsDocumentRouteWithoutChangingTheReplayBody() async throws {
        var captured = entry(1)
        captured.sourceDocumentId = "document-1"
        try await queue().enqueue(captured)
        try await queue().setFailure(captured.idempotencyKey, 422, failureBody: "correct the unit")
        let rows = await queue().snapshot()
        let reopened = try XCTUnwrap(rows.first)
        XCTAssertEqual(reopened.sourceDocumentId, "document-1")
        XCTAssertEqual(reopened.bodyJson, captured.bodyJson)
        XCTAssertFalse(reopened.willReplay)
        XCTAssertEqual(reopened.failureBody, "correct the unit")
    }

    // TWIN: Android aKnownRefusalStaysParkedInMemoryWhileItsReceiptCannotBeSealed.
    func testARefusalDoesNotReplayWhileItsReceiptCannotBeSealed() async throws {
        let lock = NSLock()
        var sealingAvailable = true
        let q = OfflineQueue(baseDir: tmp, key: { [key] in
            lock.lock(); defer { lock.unlock() }
            return sealingAvailable ? key : nil
        }, userId: "user-1")
        let captured = entry(1)
        try await q.enqueue(captured)
        lock.lock(); sealingAvailable = false; lock.unlock()
        do { try await q.setFailure(captured.idempotencyKey, 422, failureBody: "reason"); XCTFail("fixture must refuse sealing") }
        catch { }
        let head = await q.peek()
        let refused = await q.snapshot()
        XCTAssertNil(head)
        XCTAssertEqual(refused.first?.failureStatus, 422)
        XCTAssertEqual(refused.first?.bodyJson, captured.bodyJson)
        lock.lock(); sealingAvailable = true; lock.unlock()
        try await q.setFailure(captured.idempotencyKey, 422, failureBody: "reason")
        let reopened = await queue().snapshot()
        XCTAssertEqual(reopened.first?.failureStatus, 422)
        XCTAssertEqual(reopened.first?.failureBody, "reason")
    }

    func testConfirmedCaptureSurvivesRestartUntilVaultHandoff() async throws {
        let q = queue()
        let captured = entry(1)
        try await q.enqueue(captured)
        try await q.acknowledge(captured.idempotencyKey, "server-1")
        let reopened = queue()
        let head = await reopened.peek()
        let size = await reopened.size()
        let held = await reopened.projectionSnapshot()
        XCTAssertNil(head); XCTAssertEqual(size, 0)
        XCTAssertEqual(held.first?.confirmedId, "server-1")
        try await reopened.reconcile("measurement", "family-1", [])
        let stillHeld = await reopened.projectionSnapshot()
        XCTAssertEqual(stillHeld.count, 1)
        XCTAssertTrue(reopened.awaitingHistory(captured.idempotencyKey))
        try await reopened.reconcile("measurement", "family-1", ["server-1"])
        XCTAssertFalse(reopened.awaitingHistory(captured.idempotencyKey))
        let disk = await queue().projectionSnapshot()
        let receipt = await reopened.projectionSnapshot()
        XCTAssertTrue(disk.isEmpty)
        XCTAssertEqual(receipt.first?.confirmedId, "server-1")
        reopened.invalidate()
        let cleared = await reopened.projectionSnapshot()
        XCTAssertTrue(cleared.isEmpty)
    }

    func testAColdCaptureInventoryRemainsUnknown() async throws {
        try await queue().enqueue(entry(1))
        let reopened = queue()
        let read = captureRead(reopened, nil)
        XCTAssertFalse(read.ready)
        XCTAssertNil(PendingProjection<Int>().baseline([250], !read.ready))
        _ = await reopened.projectionSnapshot()
        XCTAssertTrue(captureRead(reopened, nil).ready)
    }

    func testOpenedMemoryDoesNotWaitForColdQueueDecryption() async throws {
        try await queue().enqueue(entry(1))
        let opening = expectation(description: "Queue opening")
        let rendered = expectation(description: "Render reads memory without waiting")
        let gate = DispatchSemaphore(value: 0)
        let softwareKey = key
        let reopened = OfflineQueue(baseDir: tmp, key: { opening.fulfill(); gate.wait(); return softwareKey }, userId: "user-1")
        let loading = Task.detached { await reopened.projectionSnapshot() }
        await fulfillment(of: [opening], timeout: 1)
        Task.detached { XCTAssertNil(reopened.openedProjection()); rendered.fulfill() }
        await fulfillment(of: [rendered], timeout: 1)
        gate.signal()
        _ = await loading.value
    }

    func testAGetBeforeTheCaptureObserverKeepsTheOriginalBaseline() async throws {
        let q = queue()
        let model = PendingProjection<Int>()
        _ = model.baseline([250], false)
        let observed: [OfflineQueue.PendingWrite] = []
        try await q.enqueue(entry(1))
        let current = q.openedProjection() ?? observed
        XCTAssertEqual(model.baseline([250, 250], current.contains { $0.willReplay }), [250])
    }

    func testAServerConfirmedKindWithNoSavedCopyNeedsOnlyTheMountedReadReceipt() async throws {
        let q = queue()
        let workout = entry(1, kind: "workout")
        try await q.enqueue(workout)
        try await q.acknowledge(workout.idempotencyKey, "server-workout")
        let memory = await q.projectionSnapshot()
        let disk = await queue().projectionSnapshot()
        XCTAssertEqual(memory.first?.confirmedId, "server-workout")
        XCTAssertTrue(disk.isEmpty)
    }

    // TWIN: Android OfflineQueueTest.confirmedFoodStaysUntilTheSavedDiaryAnswersForIt.
    func testConfirmedFoodStaysUntilTheSavedDiaryAnswersForIt() async throws {
        let clock = MutableRetryClock()
        func reopened() -> OfflineQueue { OfflineQueue(baseDir: tmp, key: { [key] in key }, userId: "food", retryClock: clock.clock) }
        let q = reopened()
        for (index, kind) in ["food_entry", "meal_preset_log"].enumerated() {
            let write = entry(index + 1, kind: kind)
            try await q.enqueue(write)
            try await q.acknowledge(write.idempotencyKey, "server-\(kind)")
        }
        let first = await q.projectionSnapshot().first
        let acknowledged = try XCTUnwrap(first?.acknowledgedAtEpochMs)
        func diary(_ sentAt: Int64, _ ids: [String]) -> String {
            let rows = ids.map { #"{"id":"\#($0)","member_id":"m1","logged_on":"2026-08-30","meal":"lunch","name":"Soup","nutrients":{"calories":100}}"# }
            return #"{"rows":[\#(rows.joined(separator: ","))],"start":"2026-08-01","end":"2026-08-31","fetched_at":\#(sentAt)}"#
        }
        func read(_ json: String) async throws {
            for kind in ["food_entry", "meal_preset_log"] { try await q.reconcileSnapshot(kind, "family-1", json) }
        }

        // An unreadable copy, and a read already on the wire when the server confirmed, settle nothing.
        try await read("[]")
        try await read(diary(acknowledged - 1, []))
        var left = await reopened().projectionSnapshot()
        XCTAssertEqual(left.count, 2)
        // The row is in the copy: only that capture is done.
        try await read(diary(acknowledged - 1, ["server-food_entry"]))
        left = await reopened().projectionSnapshot()
        XCTAssertEqual(left.map(\.kind), ["meal_preset_log"])
        // A read sent after the confirmation, without the row: it was deleted since.
        try await read(diary(acknowledged + 1, []))
        left = await reopened().projectionSnapshot()
        XCTAssertTrue(left.isEmpty)
    }

    // TWIN: Android OfflineQueueTest. ACK without a successful snapshot publication is durable.
    func testAcknowledgedVaultedKindsRemainVisibleAfterFailedRefreshAndRestart() async throws {
        let q = queue()
        let kinds = ["journal_entry", "newborn_log", "dose", "episode", "checkin", "stand_test", "cycle_log", "pregnancy_log"]
        for (index, kind) in kinds.enumerated() {
            let capture = entry(index, kind: kind)
            try await q.enqueue(capture)
            try await q.acknowledge(capture.idempotencyKey, "server-" + kind)
        }
        let reopened = await queue().projectionSnapshot()
        XCTAssertEqual(Set(reopened.map(\.kind)), Set(kinds))
        XCTAssertFalse(reopened.contains { $0.willReplay })
        for (index, kind) in kinds.enumerated() {
            XCTAssertEqual(reopened.first { $0.kind == kind }?.bodyJson, entry(index, kind: kind).bodyJson)
        }
    }

    func testStaleJournalDayIdCannotRetireTheAcceptedRevision() async throws {
        let q = queue()
        let body = #"{"member_id":"m","entry_date":"2026-10-08","text":"accepted","tags":[],"record_ids":[]}"#
        try await q.enqueue(.init(idempotencyKey: "journal-revision", kind: "journal_entry", familyId: "family-1", pathSuffix: "journal-entries", bodyJson: body, capturedAtEpochMs: Int64(Date().timeIntervalSince1970 * 1000), method: "PUT"))
        try await q.acknowledge("journal-revision", "journal-day")
        try await q.reconcileSnapshot("journal_entry", "family-1", #"[{"id":"journal-day","member_id":"m","entry_date":"2026-10-08","text":"old","tags":[],"record_ids":[]}]"#)
        let stale = await queue().projectionSnapshot()
        XCTAssertEqual(stale.first?.bodyJson, body)
        try await q.reconcileSnapshot("journal_entry", "family-1", #"[{"id":"journal-day","member_id":"m","entry_date":"2026-10-08","text":"accepted","tags":[],"record_ids":[]}]"#)
        let handedOff = await queue().projectionSnapshot()
        XCTAssertTrue(handedOff.isEmpty)
    }

    func testAnOutOfWindowIntakeAcknowledgementHasABoundedDiskLifetime() async throws {
        let old = Int64(Date().timeIntervalSince1970 * 1000) - 31 * 86_400_000
        let q = queue()
        try await q.enqueue(.init(idempotencyKey: "old-intake", kind: "supplement_intake", familyId: "family-1", pathSuffix: "supplements/s/log", bodyJson: #"{"taken_on":"2026-07-10","source":"manual"}"#, capturedAtEpochMs: old, confirmedId: "server-old-intake"))
        let reopened = await queue().projectionSnapshot()
        XCTAssertTrue(reopened.isEmpty)
    }

    func testADownsampledMeasurementAcknowledgementHasABoundedDiskLifetime() async throws {
        var capture = entry(1)
        capture.confirmedId = "omitted-by-sampling"
        capture.acknowledgedAtEpochMs = Int64(Date().timeIntervalSince1970 * 1000) - 31 * 86_400_000
        let q = queue()
        try await q.enqueue(capture)
        try await q.reconcile("measurement", "family-1", ["different-sampled-id"])
        let reopened = await queue().projectionSnapshot()
        XCTAssertTrue(reopened.isEmpty)
    }

    func testRetirementNeverDropsUnsentOrRefusedCapturesAndAckStartsANewWindow() async throws {
        let q = queue()
        try await q.enqueue(entry(1))
        var refused = entry(2)
        refused.failureStatus = 422
        try await q.enqueue(refused)
        try await q.enqueue(entry(3))
        try await q.acknowledge(entry(3).idempotencyKey, "just-accepted")
        let reopened = await queue().projectionSnapshot()
        XCTAssertEqual(reopened.count, 3)
        XCTAssertEqual(reopened.first { $0.idempotencyKey == entry(3).idempotencyKey }?.confirmedId, "just-accepted")
    }

    func testFifoOrder() async throws {
        let q = queue()
        let empty = await q.size()
        XCTAssertEqual(0, empty)
        let none = await q.peek()
        XCTAssertNil(none)
        try await q.enqueue(entry(1))
        try await q.enqueue(entry(2))
        try await q.enqueue(entry(3))
        let three = await q.size()
        XCTAssertEqual(3, three)
        let head = await q.peek()
        XCTAssertEqual("key-1-aaaaaaaa", head?.idempotencyKey)
        let first = try await q.removeFirst()
        XCTAssertEqual("key-1-aaaaaaaa", first?.idempotencyKey)
        let second = try await q.removeFirst()
        XCTAssertEqual("key-2-aaaaaaaa", second?.idempotencyKey)
        let one = await q.size()
        XCTAssertEqual(1, one)
        let last = await q.peek()
        XCTAssertEqual("key-3-aaaaaaaa", last?.idempotencyKey)
    }

    func testPersistsAcrossReinstantiation() async throws {
        let q1 = queue()
        try await q1.enqueue(entry(1))
        try await q1.enqueue(entry(2, kind: "supplement_intake"))
        // A fresh instance over the same dir + key (≈ app restart) reads the same FIFO,
        // entries intact — including the capture-time payload that must replay verbatim.
        let q2 = queue()
        let two = await q2.size()
        XCTAssertEqual(2, two)
        let first = try await q2.removeFirst()
        XCTAssertEqual("measurement", first?.kind)
        XCTAssertEqual(#"{"member_id":"m1","metric_type":"weight","value":1}"#, first?.bodyJson)
        XCTAssertEqual(1_001, first?.capturedAtEpochMs)
        let second = try await q2.removeFirst()
        XCTAssertEqual("supplements/s2/log", second?.pathSuffix)
        // Fully drained → the file is gone, and a third instance sees an empty queue.
        let drained = await queue().size()
        XCTAssertEqual(0, drained)
        let file = tmp.appendingPathComponent("user-1").appendingPathComponent("queue.bin")
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.path))
    }

    func testQueuesAreUserScoped() async throws {
        try await queue("user-1").enqueue(entry(1))
        let other = await queue("user-2").size()
        XCTAssertEqual(0, other)
        let own = await queue("user-1").size()
        XCTAssertEqual(1, own)
    }

    // MARK: - "Cannot open" is never "empty" (TWIN: Android OfflineQueueTest, same cases)

    private func queueFile(_ userId: String = "user-1") -> URL {
        tmp.appendingPathComponent(userId).appendingPathComponent("queue.bin")
    }

    private func sealQueueFile(_ plaintext: String, _ userId: String = "user-1") throws {
        try FileManager.default.createDirectory(at: queueFile(userId).deletingLastPathComponent(), withIntermediateDirectories: true)
        try VaultCodec.seal(key, Data(plaintext.utf8), VaultCodec.aad(userId, "", "queue")).write(to: queueFile(userId))
    }

    private func isCannotOpen(_ open: QueueOpen) -> Bool {
        if case .cannotOpen = open { return true }
        return false
    }

    /// The file stays byte for byte, every mutation is refused, and the queue says cannot-open.
    /// `damage` is what a person may discard; without it (it may open later) no discard is taken up.
    private func assertKeptAndRefused(_ q: OfflineQueue, _ before: Data, _ what: String, damage: QueueDamage?) async throws {
        let open = await q.open()
        guard case .cannotOpen(let found) = open else { return XCTFail("\(what): expected cannot-open") }
        XCTAssertEqual(found, damage, what)
        for other in [QueueDamage.entries, .file] where other != damage {
            let discarded = try await q.discardUnreadable(other)
            XCTAssertFalse(discarded, "\(what): discarded as \(other)")
        }
        do { try await q.enqueue(entry(9)); XCTFail("\(what): a capture must be refused") }
        catch { XCTAssertEqual(error.localizedDescription, QUEUE_CANNOT_OPEN_MESSAGE, what) }
        do { try await q.remove("key-1-aaaaaaaa"); XCTFail("\(what): a removal must be refused") } catch {}
        do { try await q.setFailure("key-1-aaaaaaaa", nil); XCTFail("\(what): a release must be refused") } catch {}
        _ = try? await q.removeFirst()
        XCTAssertEqual(try Data(contentsOf: queueFile()), before, "\(what): the file must not change")
        XCTAssertEqual(q.unreadableNow(), UnreadableQueue(cannotOpen: true, entries: [], damage: damage), what)
    }

    /// Byte-identical with Android `QUEUE_CANNOT_OPEN_MESSAGE`.
    func testTheCannotOpenCopy() {
        XCTAssertEqual(QUEUE_CANNOT_OPEN_MESSAGE, "Entries waiting to be sent can't be opened on this device right now. They are kept.")
        XCTAssertEqual(QUEUE_CANNOT_OPEN_SIGN_OUT, "Entries waiting to be sent can't be opened on this device right now. Signing out deletes them.")
        XCTAssertEqual(QueueCannotOpenError().localizedDescription, QUEUE_CANNOT_OPEN_MESSAGE)
        XCTAssertEqual(QUEUE_SCHEMA_VERSION, 1)
    }

    func testAnAbsentFileIsEmpty() async {
        let q = queue()
        let open = await q.open()
        guard case .empty = open else { return XCTFail("an absent file is an empty queue") }
        XCTAssertFalse(q.unreadableNow().cannotOpen)
        let size = await q.size()
        XCTAssertEqual(size, 0)
    }

    func testAQueueWithEntriesOpensAsEntriesAtTheCurrentSchemaVersion() async throws {
        try await queue().enqueue(entry(1))
        let open = await queue().open()
        guard case .entries(let rows, let unreadable) = open else { return XCTFail("expected entries") }
        XCTAssertEqual(rows.map(\.idempotencyKey), ["key-1-aaaaaaaa"])
        XCTAssertEqual(unreadable, [])
        let plain = try XCTUnwrap(VaultCodec.open(key, try Data(contentsOf: queueFile()), VaultCodec.aad("user-1", "", "queue")))
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: plain) as? [String: Any])
        XCTAssertEqual(object["schema_version"] as? Int, QUEUE_SCHEMA_VERSION)
        XCTAssertEqual((object["entries"] as? [Any])?.count, 1)
    }

    func testATamperedFileIsKeptAndNeverOverwritten() async throws {
        try await queue().enqueue(entry(1))
        var bytes = try Data(contentsOf: queueFile())
        bytes[bytes.index(before: bytes.endIndex)] &+= 1
        try bytes.write(to: queueFile())
        try await assertKeptAndRefused(queue(), bytes, "GCM failure", damage: .file)
    }

    func testAJsonErrorAndAnUnknownShapeAreKept() async throws {
        for plain in ["not json", #"{"entries":[]}"#, #"{"schema_version":0,"entries":[]}"#, "7"] {
            try sealQueueFile(plain)
            let before = try Data(contentsOf: queueFile())
            try await assertKeptAndRefused(queue(), before, plain, damage: .file)
        }
    }

    func testANewerSchemaVersionIsKept() async throws {
        try sealQueueFile(#"{"schema_version":\#(QUEUE_SCHEMA_VERSION + 1),"entries":[],"added_later":true}"#)
        let before = try Data(contentsOf: queueFile())
        try await assertKeptAndRefused(queue(), before, "newer schema", damage: nil)
    }

    /// A key that cannot be read is not an absent key: the file stays, and once the key reads
    /// again the same entries are back.
    func testAKeyThatCannotBeReadIsCannotOpenAndTheEntriesReturnWithIt() async throws {
        try await queue().enqueue(entry(1))
        let before = try Data(contentsOf: queueFile())
        var readable = false
        let q = OfflineQueue(baseDir: tmp, key: { [key] in readable ? key : nil }, userId: "user-1")
        try await assertKeptAndRefused(q, before, "key unreadable", damage: nil)
        readable = true
        let rows = await q.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["key-1-aaaaaaaa"])
        XCTAssertFalse(q.unreadableNow().cannotOpen)
        try await q.enqueue(entry(2))
        let size = await queue().size()
        XCTAssertEqual(size, 2)
    }

    /// With no key and NO file there is nothing to protect: empty, and a capture fails without
    /// leaving a file behind.
    func testNoKeyAndNoFileIsEmptyAndWritesNothing() async {
        let q = OfflineQueue(baseDir: tmp, key: { nil }, userId: "user-1")
        let open = await q.open()
        guard case .empty = open else { return XCTFail("no file is empty") }
        do { try await q.enqueue(entry(1)); XCTFail("nothing can be sealed") } catch {}
        XCTAssertFalse(FileManager.default.fileExists(atPath: queueFile().path))
    }

    func testOneUndecodableEntryKeepsTheOthersAndStaysOnDisk() async throws {
        let good = #"{"idempotencyKey":"key-1-aaaaaaaa","kind":"measurement","familyId":"family-1","pathSuffix":"measurements","bodyJson":"{}","capturedAtEpochMs":7}"#
        let bad = #"{"idempotencyKey":42,"note":"from another build","capturedAtEpochMs":8}"#
        for plain in [#"{"schema_version":1,"entries":[\#(bad),\#(good)]}"#, "[\(bad),\(good)]"] {
            try sealQueueFile(plain)
            let q = queue()
            let rows = await q.snapshot()
            XCTAssertEqual(rows.map(\.idempotencyKey), ["key-1-aaaaaaaa"], "the readable entry loads")
            XCTAssertFalse(q.unreadableNow().cannotOpen)
            // A rewrite (a new capture, then draining every readable entry) keeps the raw entry.
            try await q.enqueue(entry(2))
            try await q.remove("key-1-aaaaaaaa")
            try await q.remove("key-2-aaaaaaaa")
            let stored = try XCTUnwrap(VaultCodec.open(key, try Data(contentsOf: queueFile()), VaultCodec.aad("user-1", "", "queue")))
            let object = try XCTUnwrap(JSONSerialization.jsonObject(with: stored) as? [String: Any])
            XCTAssertEqual(object["schema_version"] as? Int, QUEUE_SCHEMA_VERSION)
            let entries = try XCTUnwrap(object["entries"] as? [[String: Any]])
            XCTAssertEqual(entries.count, 1)
            XCTAssertEqual(entries.first?["note"] as? String, "from another build")
            XCTAssertEqual(entries.first?["idempotencyKey"] as? Int, 42)
            let reopened = await queue().size()
            XCTAssertEqual(reopened, 0)
            try FileManager.default.removeItem(at: queueFile())
        }
    }

    // MARK: - Discarding what can never be read (TWIN: Android OfflineQueueOpenTest "discarding")

    private let readable = #"{"idempotencyKey":"key-1-aaaaaaaa","kind":"measurement","familyId":"family-1","pathSuffix":"measurements","bodyJson":"{}","capturedAtEpochMs":7}"#

    /// A framing byte above this build's is a newer build's file: never offered for deletion.
    func testAFileANewerBuildFramedIsKeptWithNoDiscard() async throws {
        try await queue().enqueue(entry(1))
        var bytes = try Data(contentsOf: queueFile())
        bytes[bytes.startIndex] = 9
        try bytes.write(to: queueFile())
        try await assertKeptAndRefused(queue(), bytes, "newer framing", damage: nil)
    }

    func testAnUnreadableEntryIsCountedAndDescribed() async throws {
        try sealQueueFile(#"{"schema_version":1,"entries":[42,{"kind":"dose_log","capturedAtEpochMs":1790000000000},{"kind":" ","capturedAtEpochMs":1e300}]}"#)
        let q = queue()
        let open = await q.open()
        guard case .entries(let live, let unreadable) = open else { return XCTFail("entries this build cannot read are waiting, not empty") }
        XCTAssertTrue(live.isEmpty)
        let expected = [UnreadableEntry(kind: nil, capturedAtEpochMs: nil),
                        UnreadableEntry(kind: "dose_log", capturedAtEpochMs: 1_790_000_000_000),
                        UnreadableEntry(kind: nil, capturedAtEpochMs: nil)]
        XCTAssertEqual(unreadable, expected)
        XCTAssertEqual(q.unreadableNow(), UnreadableQueue(cannotOpen: false, entries: expected, damage: .entries))
        XCTAssertEqual(signOutConfirmCopy(open), "3 entries saved on this device have not been sent yet. Signing out deletes them.")
    }

    func testDiscardingUnreadableEntriesKeepsEveryReadableOneAsItIs() async throws {
        try sealQueueFile(#"{"schema_version":1,"entries":[42,\#(readable),{"kind":"dose"}]}"#)
        let q = queue()
        let before = await q.snapshot()
        XCTAssertEqual(before.count, 1)
        let told = expectation(forNotification: OfflineQueue.didChange, object: nil)
        told.assertForOverFulfill = false
        let discarded = try await q.discardUnreadable(.entries)
        XCTAssertTrue(discarded)
        await fulfillment(of: [told], timeout: 5)
        XCTAssertEqual(q.unreadableNow(), UnreadableQueue())
        let after = await q.snapshot(), reread = await queue().snapshot()
        XCTAssertEqual(after, before)
        XCTAssertEqual(reread, before)
        // A second tap finds nothing left to discard.
        let again = try await q.discardUnreadable(.entries)
        XCTAssertFalse(again)
        let size = await queue().size()
        XCTAssertEqual(size, 1)
    }

    func testAFailedDiscardKeepsTheUnreadableEntries() async throws {
        try sealQueueFile(#"{"schema_version":1,"entries":[42,\#(readable)]}"#)
        let bytes = try Data(contentsOf: queueFile())
        var hasKey = true
        let q = OfflineQueue(baseDir: tmp, key: { [key] in hasKey ? key : nil }, userId: "user-1")
        _ = await q.open()
        hasKey = false // The rewrite cannot be sealed.
        do { _ = try await q.discardUnreadable(.entries); XCTFail("nothing was written") } catch {}
        XCTAssertEqual(try Data(contentsOf: queueFile()), bytes)
        XCTAssertEqual(q.unreadableNow().entries.count, 1)
        hasKey = true
        let discarded = try await q.discardUnreadable(.entries)
        XCTAssertTrue(discarded)
    }

    func testDiscardingAnUnreadableFileLeavesAnEmptyQueueThatWorks() async throws {
        try sealQueueFile("not json")
        let q = queue()
        let open = await q.open()
        XCTAssertTrue(isCannotOpen(open))
        let discarded = try await q.discardUnreadable(.file)
        XCTAssertTrue(discarded)
        XCTAssertFalse(FileManager.default.fileExists(atPath: queueFile().path))
        XCTAssertEqual(q.unreadableNow(), UnreadableQueue())
        guard case .empty = await q.open() else { return XCTFail("a discarded queue is empty") }
        try await q.enqueue(entry(2))
        let size = await queue().size()
        XCTAssertEqual(size, 1)
    }

    /// The dialog named damage that is no longer there: the file reads again, or the queue was wiped.
    func testDamageThatIsNoLongerThereIsNotDiscarded() async throws {
        try await queue().enqueue(entry(1))
        let good = try Data(contentsOf: queueFile())
        try sealQueueFile("not json")
        let q = queue()
        _ = await q.open()
        XCTAssertEqual(q.unreadableNow().damage, .file)
        try good.write(to: queueFile())
        let discarded = try await q.discardUnreadable(.file)
        XCTAssertFalse(discarded)
        XCTAssertEqual(try Data(contentsOf: queueFile()), good)

        let vault = OfflineVault(baseDir: tmp, key: { [key] in key })
        let stale = vault.queue("user-1")
        vault.wipe("user-1")
        try sealQueueFile("not json") // Someone else's sign-in; the old dialog is not about it.
        let wiped = try await stale.discardUnreadable(.file)
        XCTAssertFalse(wiped)
        XCTAssertTrue(FileManager.default.fileExists(atPath: queueFile().path))
    }

    /// A deliberate wipe removes the file whatever its state, and the next queue starts empty.
    func testADeliberateWipeRemovesAFileThatCannotBeOpened() async throws {
        let vault = OfflineVault(baseDir: tmp, key: { [key] in key })
        try sealQueueFile("not json")
        let q = vault.queue("user-1")
        let open = await q.open()
        XCTAssertTrue(isCannotOpen(open))
        vault.wipe("user-1")
        XCTAssertFalse(FileManager.default.fileExists(atPath: queueFile().path))
        let fresh = await vault.queue("user-1").open()
        guard case .empty = fresh else { return XCTFail("a wiped queue is empty") }

        try sealQueueFile("not json")
        _ = await vault.queue("user-1").open()
        vault.wipeAll()
        XCTAssertFalse(FileManager.default.fileExists(atPath: queueFile().path))
    }

    // MARK: - The vault key: created only when provably absent

    func testAKeyIsMintedOnlyWhenTheStoreSaysItIsAbsent() {
        let stored = Data(repeating: 7, count: 32)
        var minted = 0
        func create() -> SymmetricKey? { minted += 1; return SymmetricKey(size: .bits256) }

        guard case .key(let found) = VaultKey.keyRead(status: errSecSuccess, data: stored) else { return XCTFail("a stored key reads") }
        XCTAssertEqual(found.withUnsafeBytes { Data($0) }, stored)
        XCTAssertNotNil(VaultKey.resolve(.key(found), create: create))
        XCTAssertEqual(minted, 0)

        guard case .absent = VaultKey.keyRead(status: errSecItemNotFound, data: nil) else { return XCTFail("not found is absent") }
        XCTAssertNotNil(VaultKey.resolve(.absent, create: create))
        XCTAssertEqual(minted, 1)

        // Locked before first unlock, interaction not allowed, any other status, a damaged item.
        let unreadable: [(OSStatus, Data?)] = [
            (errSecInteractionNotAllowed, nil), (errSecAuthFailed, nil), (errSecNotAvailable, nil), (errSecDecode, nil),
            (errSecSuccess, nil), (errSecSuccess, Data(repeating: 7, count: 31)), (errSecSuccess, Data()),
        ]
        for (status, data) in unreadable {
            let read = VaultKey.keyRead(status: status, data: data)
            guard case .cannotOpen = read else { XCTFail("status \(status) must be cannot-open"); continue }
            XCTAssertNil(VaultKey.resolve(read, create: create), "status \(status)")
        }
        XCTAssertEqual(minted, 1, "a key that could not be read is never replaced")
    }

    func testConcurrentEnqueueSmoke() async throws {
        // One shared instance (as handed out by OfflineVault.queue): 32 concurrent enqueues
        // must all land, and the persisted file must reflect all of them.
        let q = queue()
        try await withThrowingTaskGroup(of: Void.self) { group in
            for n in 1 ... 32 {
                group.addTask { try await q.enqueue(self.entry(n)) }
            }
            try await group.waitForAll()
        }
        let size = await q.size()
        XCTAssertEqual(32, size)
        let reread = await queue().size() // fresh instance re-reads the persisted file
        XCTAssertEqual(32, reread)
        // Drain fully; every idempotency key is distinct (no lost/duplicated writes).
        var keys = Set<String>()
        while let removed = try await q.removeFirst() {
            keys.insert(removed.idempotencyKey)
        }
        XCTAssertEqual(32, keys.count)
    }

    func testDiskFailureNeverPublishesPhantomCapture() async throws {
        let blocked = tmp.appendingPathComponent("blocked")
        try Data("not a directory".utf8).write(to: blocked)
        let q = OfflineQueue(baseDir: blocked, key: { [key] in key }, userId: "u")
        do { try await q.enqueue(entry(1, kind: "workout")); XCTFail("Storage error must surface") }
        catch { }
        let rows = await q.snapshot()
        XCTAssertTrue(rows.isEmpty)
    }

    func testRestartDeduplicatesSameKeyAndInvalidationRejectsStaleWriter() async throws {
        try await queue().enqueue(entry(1, kind: "workout"))
        let reopened = queue()
        try await reopened.enqueue(entry(1, kind: "workout"))
        let rows = await reopened.snapshot()
        XCTAssertEqual(rows.count, 1)
        reopened.invalidate()
        do { try await reopened.enqueue(entry(2, kind: "workout")); XCTFail("Old owner may not persist") }
        catch { }
    }

    func testRejectedWorkoutRemainsReviewableAndDoesNotBlockNextCapture() async throws {
        let q = queue()
        try await q.enqueue(entry(1, kind: "workout"))
        try await q.enqueue(entry(2, kind: "workout"))
        // DossierMD's own JSON 403 parks it. A bare 403 no longer does (an appliance in front of
        // DossierMD answers HTML), which WorkoutSubmissionTests pins.
        _ = try await applyReplayResponse(q, entry(1, kind: "workout"), 403, "application/json")
        let failed = await queue().snapshot()
        XCTAssertEqual(failed.first?.failureStatus, 403)
        XCTAssertEqual(failed.first?.bodyJson, entry(1, kind: "workout").bodyJson)
        XCTAssertEqual(failed.first?.willReplay, false)
        let next = await q.peek()
        XCTAssertEqual(next?.idempotencyKey, "key-2-aaaaaaaa")
        XCTAssertEqual(next?.willReplay, true)
    }

    /// The journal's per-day upsert replays as a PUT (a POST would be a 405 and park it), so the
    /// method rides the durable file. Twin of android `PendingWrite.method`.
    func testAPutEntryKeepsItsMethodAcrossReinstantiation() async throws {
        var put = entry(1)
        put.method = "PUT"
        try await queue().enqueue(put)
        let reread = await queue().snapshot()
        XCTAssertEqual(reread.map(\.method), ["PUT"])
        // The same key with another method is a different write, not a re-capture of this one.
        var asPost = put
        asPost.method = "POST"
        do { try await queue().enqueue(asPost); XCTFail("a key must not change its method") } catch { }
    }

    /// Every entry already on a device predates `method`. The synthesized decoder REQUIRES a
    /// non-optional key, and the queue reads an undecodable file as empty — so without an explicit
    /// fallback, the first launch after this change would have shown every unsent entry as gone and
    /// the next capture would have overwritten them.
    func testAnEntryPersistedBeforeTheMethodFieldReadsBackAsPost() async throws {
        let legacy = #"[{"idempotencyKey":"key-legacy-aaaa","kind":"measurement","familyId":"family-1","pathSuffix":"measurements","bodyJson":"{}","capturedAtEpochMs":7,"failureStatus":422}]"#
        let dir = tmp.appendingPathComponent("user-1", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try VaultCodec.seal(key, Data(legacy.utf8), VaultCodec.aad("user-1", "", "queue"))
            .write(to: dir.appendingPathComponent("queue.bin"))

        let rows = await queue().snapshot()

        XCTAssertEqual(rows.count, 1, "an entry written before `method` existed must still be read")
        let row = try XCTUnwrap(rows.first)
        XCTAssertEqual(row.method, "POST")
        XCTAssertEqual(row.idempotencyKey, "key-legacy-aaaa")
        XCTAssertEqual(row.capturedAtEpochMs, 7)
        XCTAssertEqual(row.failureStatus, 422)
    }

    /// Every entry already on a device predates `serverFailures` too, and must read back with no
    /// strikes rather than making the whole file undecodable (the `method` precedent above).
    func testALegacyQueueDecodesServerFailuresAsZero() async throws {
        let legacy = #"[{"idempotencyKey":"key-legacy-aaaa","kind":"measurement","familyId":"family-1","pathSuffix":"measurements","bodyJson":"{}","capturedAtEpochMs":7,"method":"POST"}]"#
        let dir = tmp.appendingPathComponent("user-1", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try VaultCodec.seal(key, Data(legacy.utf8), VaultCodec.aad("user-1", "", "queue"))
            .write(to: dir.appendingPathComponent("queue.bin"))

        let rows = await queue().snapshot()

        XCTAssertEqual(rows.map(\.idempotencyKey), ["key-legacy-aaaa"])
        XCTAssertEqual(rows.first?.serverFailures, 0)
        XCTAssertEqual(rows.first?.willReplay, true)
    }

    /// Twin of android ReplayPoisonedHeadTest.retryingAParkedEntryStartsItsCountAgain: the third
    /// strike parks the entry with that 5xx, and both ways back into the drain ("Retry sync" via
    /// `setFailure(_, nil)`, and re-capturing the same key) start its count again, so one more
    /// failure cannot park it straight back.
    func testRetryingAParkedEntryStartsItsCountAgain() async throws {
        let q = queue()
        try await q.enqueue(entry(1))
        let key = entry(1).idempotencyKey
        var parks: [Bool] = []
        for _ in 0 ..< 3 { parks.append(try await q.recordServerFailure(key, 500, limit: 3)) }
        XCTAssertEqual(parks, [false, false, true])
        var rows = await q.snapshot()
        XCTAssertEqual(rows.first?.failureStatus, 500)
        XCTAssertEqual(rows.first?.willReplay, false)
        let parkedAgain = try await q.recordServerFailure(key, 500, limit: 3)
        XCTAssertFalse(parkedAgain, "a parked entry is out of the drain; it collects no more strikes")

        try await q.setFailure(key, nil)
        rows = await q.snapshot()
        XCTAssertEqual(rows.first?.failureStatus, nil)
        XCTAssertEqual(rows.first?.serverFailures, 0)
        let afterRetry = try await q.recordServerFailure(key, 500, limit: 3)
        XCTAssertFalse(afterRetry, "one more failure must not park it straight back")

        _ = try await q.recordServerFailure(key, 500, limit: 3)
        _ = try await q.recordServerFailure(key, 500, limit: 3)
        try await q.enqueue(entry(1)) // the re-capture re-arm
        rows = await q.snapshot()
        XCTAssertEqual(rows.first?.failureStatus, nil)
        XCTAssertEqual(rows.first?.serverFailures, 0)
    }

    func testFormerQueueCannotPublishAfterWipeOrFamilySwitch() {
        let vault = OfflineVault(baseDir: tmp, key: { [key] in key })
        vault.setActiveScope("u", "f")
        let old = vault.queue("u")
        var writes = 0
        XCTAssertTrue(vault.publishForQueue(old, "u", "f") { writes += 1 })
        vault.setActiveScope("u", "new-family")
        XCTAssertFalse(vault.publishForQueue(old, "u", "f") { writes += 1 })
        let active = vault.queue("u")
        vault.wipeAll()
        XCTAssertFalse(vault.publishForQueue(active, "u", "new-family") { writes += 1 })
        XCTAssertEqual(writes, 1)
        XCTAssertNil(vault.activeScope())
    }
    func testRefusalDetailAndReminderIdentitySurviveRestartAndRetry() async throws {
        let q = queue()
        var capture = entry(7, kind: "dose")
        capture.notificationId = "reminder-7"
        try await q.enqueue(capture)
        let detail = #"{"detail":{"message":"Already logged","entry_id":"existing"}}"#
        try await q.setFailure(capture.idempotencyKey, 409, failureBody: detail)
        let reopened = queue()
        let refused = await reopened.snapshot()
        XCTAssertEqual(refused.first?.failureBody, detail)
        XCTAssertEqual(refused.first?.notificationId, "reminder-7")
        XCTAssertEqual(refused.first?.willReplay, false)
        try await reopened.setFailure(capture.idempotencyKey, nil)
        let retry = await reopened.snapshot()
        XCTAssertNil(retry.first?.failureBody)
        XCTAssertEqual(retry.first?.notificationId, "reminder-7")
        XCTAssertEqual(retry.first?.willReplay, true)
    }

}
