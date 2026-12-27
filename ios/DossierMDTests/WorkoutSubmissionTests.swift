import CryptoKit
import XCTest
@testable import DossierMD

final class WorkoutSubmissionTests: XCTestCase {
    private var clock = MutableRetryClock()
    private var directory: URL!
    private let key = SymmetricKey(data: Data(repeating: 7, count: 32))
    private var entry: OfflineQueue.PendingWrite {
        .init(idempotencyKey: "workout-stable-key", kind: "workout", familyId: "f", pathSuffix: "workout-sessions",
            bodyJson: #"{"member_id":"m","performed_on":"2026-09-18","started_at":"2026-09-18T08:00:00Z","ended_at":"2026-09-18T08:30:00Z","exercises":[{"name":"Squat","sets":[{"reps":8,"weight":40}]}]}"#,
            capturedAtEpochMs: 1_792_152_000_000)
    }
    override func setUpWithError() throws {
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }
    override func tearDownWithError() throws { try? FileManager.default.removeItem(at: directory) }
    // A capture that could not reach DossierMD marks the process-wide offline flag, so every test
    // starts, and leaves, the singleton online.
    override func setUp() async throws {
        try await super.setUp()
        await MainActor.run { OfflineState.shared.markOnline() }
    }
    override func tearDown() async throws {
        await MainActor.run { OfflineState.shared.markOnline() }
        try await super.tearDown()
    }
    private func queue() -> OfflineQueue { OfflineQueue(baseDir: directory, key: { [key] in key }, userId: "u", retryClock: clock.clock) }
    private func isOffline() async -> Bool { await MainActor.run { OfflineState.shared.offline } }

    func testworkout_waits_for_replay_lease_and_rechecks_age() async throws {
        for offset: Int64 in [0, -1] {
            clock.wall = entry.capturedAtEpochMs
            let q = OfflineQueue(baseDir: directory, key: { [key] in key }, userId: "u-\(offset)", retryClock: clock.clock)
            await q.sender.acquire()
            let sends = SendCount()
            let waiting = Task { try await captureWorkout(q, entry, true, { true }) { sent in
                sends.add(); XCTAssertEqual(sent.bodyJson, self.entry.bodyJson)
                XCTAssertEqual(sent.capturedAtEpochMs, self.entry.capturedAtEpochMs)
                return (201, "application/json")
            } }
            try await waitForCapture(q)
            XCTAssertEqual(sends.value, 0)
            clock.wall += 358 * 86_400_000 + offset
            await q.sender.release()
            let result = try await waiting.value
            XCTAssertEqual(result, offset == 0 ? .SAVED_OFFLINE : .SYNCED)
            XCTAssertEqual(sends.value, offset == 0 ? 0 : 1)
            if offset == 0 {
                let rows = await q.snapshot()
                XCTAssertEqual(rows.first?.retryBlockedReason, "expired")
                XCTAssertEqual(rows.first?.bodyJson, entry.bodyJson)
                XCTAssertEqual(rows.first?.capturedAtEpochMs, entry.capturedAtEpochMs)
            }
        }
    }

    func testworkout_first_lease_wait_observes_monotonic_age_and_wall_rollback() async throws {
        for rollback in [false, true] {
            let fixed = MutableRetryClock()
            let q = OfflineQueue(baseDir: directory, key: { [key] in key }, userId: "waiting-\(rollback)", retryClock: fixed.clock)
            let sends = SendCount()
            await q.sender.acquire()
            let waiting = Task { try await captureWorkout(q, entry, true, { true }) { _ in sends.add(); return (201, "application/json") } }
            try await waitForCapture(q)
            fixed.wall += rollback ? -2 * 86_400_000 : 3_600_000; fixed.mono += 358 * 86_400_000
            await q.sender.release()
            let result = try await waiting.value, rows = await q.snapshot()
            XCTAssertEqual(result, .SAVED_OFFLINE); XCTAssertEqual(sends.value, 0)
            XCTAssertEqual(rows.first?.retryBlockedReason, rollback ? "clock" : "expired")
        }
    }

    private func waitForCapture(_ queue: OfflineQueue) async throws {
        for _ in 0..<2000 {
            if !(await queue.snapshot()).isEmpty { return }
            try await Task.sleep(nanoseconds: 1_000_000)
        }
        XCTFail("capture did not persist while waiting for sender")
        throw URLError(.timedOut)
    }

    func testworkout_rechecks_owner_after_waiting_for_lease() async throws {
        let q = queue(), sends = SendCount()
        var current = true
        await q.sender.acquire()
        let waiting = Task { try await captureWorkout(q, entry, true, { current }) { _ in sends.add(); return (201, "application/json") } }
        try await waitForCapture(q)
        current = false
        await q.sender.release()
        do { _ = try await waiting.value; XCTFail("old owner must cancel") } catch is CancellationError { }
        XCTAssertEqual(sends.value, 0)
        let replacement = await OfflineQueue(baseDir: directory, key: { [key] in key }, userId: "replacement", retryClock: clock.clock).snapshot()
        XCTAssertTrue(replacement.isEmpty)
        let lease = expectation(description: "lease released")
        Task { await q.sender.acquire(); lease.fulfill(); await q.sender.release() }
        await fulfillment(of: [lease], timeout: 30)
    }

    func testworkout_sends_stored_capture_and_preserves_origin() async throws {
        let q = queue(), sends = SendCount()
        _ = try await captureWorkout(q, entry, true, { true }) { sent in
            sends.add()
            let persisted = await q.snapshot()
            XCTAssertEqual(sent.bodyJson, persisted.first?.bodyJson)
            XCTAssertEqual(sent.idempotencyKey, persisted.first?.idempotencyKey)
            throw URLError(.networkConnectionLost)
        }
        clock.wall += 1000
        let renewed = OfflineQueue.PendingWrite(idempotencyKey: entry.idempotencyKey, kind: entry.kind, familyId: entry.familyId,
            pathSuffix: entry.pathSuffix, bodyJson: entry.bodyJson, capturedAtEpochMs: clock.wall)
        let reopened = queue()
        _ = try await captureWorkout(reopened, renewed, true, { true }) { _ in sends.add(); return (201, "application/json") }
        let changed = OfflineQueue.PendingWrite(idempotencyKey: entry.idempotencyKey, kind: entry.kind, familyId: entry.familyId,
            pathSuffix: entry.pathSuffix, bodyJson: "{}", capturedAtEpochMs: clock.wall)
        do { _ = try await captureWorkout(reopened, changed, true, { true }) { _ in sends.add(); return (201, "application/json") }; XCTFail("body mismatch") } catch { }
        XCTAssertEqual(sends.value, 1)
        let replay = try await reopened.prepareForSend(entry.idempotencyKey, clock.wall)
        XCTAssertEqual(replay?.bodyJson, entry.bodyJson); XCTAssertEqual(replay?.idempotencyKey, entry.idempotencyKey)
        XCTAssertEqual(replay?.capturedAtEpochMs, entry.capturedAtEpochMs)
    }

    func testworkout_clock_or_parking_io_failure_never_dispatches() async throws {
        for capture: Int64 in [0, clock.wall + 2 * 86_400_000] {
            let q = OfflineQueue(baseDir: directory, key: { [key] in key }, userId: "u-\(capture)", retryClock: clock.clock)
            let invalid = OfflineQueue.PendingWrite(idempotencyKey: entry.idempotencyKey, kind: entry.kind, familyId: entry.familyId,
                pathSuffix: entry.pathSuffix, bodyJson: entry.bodyJson, capturedAtEpochMs: capture)
            let sends = SendCount()
            let result = try await captureWorkout(q, invalid, true, { true }) { _ in sends.add(); return (201, "application/json") }
            XCTAssertEqual(result, .SAVED_OFFLINE); XCTAssertEqual(sends.value, 0)
            let rows = await q.snapshot(); XCTAssertEqual(rows.first?.retryBlockedReason, "clock")
        }
        var canSeal = true
        let q = OfflineQueue(baseDir: directory, key: { [key] in canSeal ? key : nil }, userId: "u", retryClock: clock.clock)
        await q.sender.acquire()
        let sends = SendCount()
        let waiting = Task { try await captureWorkout(q, entry, true, { true }) { _ in sends.add(); return (201, "application/json") } }
        try await waitForCapture(q)
        clock.wall += 358 * 86_400_000; canSeal = false
        await q.sender.release()
        do { _ = try await waiting.value; XCTFail("must surface storage failure") } catch { }
        canSeal = true
        XCTAssertEqual(sends.value, 0)
        let offline = await isOffline(); XCTAssertFalse(offline)
        let rows = await queue().snapshot(); XCTAssertEqual(rows.first?.bodyJson, entry.bodyJson)
    }

    func testLostResponseAndCrashBeforeDraftClearKeepExactCapture() async throws {
        let result = try await captureWorkout(queue(), entry, true, { true }) { sent in
            let persisted = await self.queue().snapshot()
            XCTAssertEqual(persisted.first?.bodyJson, self.entry.bodyJson) // durable BEFORE the first POST
            XCTAssertEqual(sent.idempotencyKey, "workout-stable-key")
            throw URLError(.networkConnectionLost)
        }
        guard case .SAVED_OFFLINE = result else { return XCTFail("Expected durable offline receipt") }
        let sends = SendCount()
        _ = try await captureWorkout(queue(), entry, true, { true }) { _ in sends.add(); return (201, "application/json") }
        XCTAssertEqual(sends.value, 0)
        let captured = await queue().snapshot()
        XCTAssertEqual(captured.count, 1)
        XCTAssertEqual(captured.first?.bodyJson, entry.bodyJson)
        XCTAssertEqual(captured.first?.capturedAtEpochMs, 1_792_152_000_000)
    }

    func testInitialValidationKeepsNoQueueAndReceiptOnlySuccessAcknowledges() async throws {
        do {
            _ = try await captureWorkout(queue(), entry, true, { true }) { _ in (422, "application/json") }
            XCTFail("Rejected initial capture must surface")
        } catch let rejected as WorkoutRejected { XCTAssertEqual(rejected.status, 422) }
        let rejectedRows = await queue().snapshot()
        XCTAssertTrue(rejectedRows.isEmpty)
        _ = try await captureWorkout(queue(), entry, true, { true }) { _ in (201, "application/json") }
        let acknowledgedRows = await queue().snapshot()
        XCTAssertTrue(acknowledgedRows.isEmpty)
    }

    // MARK: - The send is bounded

    /// Twin of android WorkoutSubmissionTest.aStalledSendIsCapturedAtTheWriteDeadlineAndMarksOffline.
    /// The send used to run bare, so on a network that associates but never routes the finish sheet
    /// (which cannot be dismissed while it saves) sat through URLSession's timers, and nothing marked
    /// the app offline, so the next save paid them again. The capture is durable before the send,
    /// so giving up loses nothing: the replay carries the same key.
    func testAStalledSendIsCapturedAtTheWriteDeadline() async throws {
        let started = Date()
        let outcome = try await captureWorkout(queue(), entry, true, { true }, deadline: 0.2) { _ in
            try await Task.sleep(nanoseconds: 30_000_000_000)
            return (201, "application/json")
        }
        guard case .SAVED_OFFLINE = outcome else { return XCTFail("a stalled send is saved on the device") }
        XCTAssertLessThan(Date().timeIntervalSince(started), 15, "the send is abandoned at the write deadline")
        let rows = await queue().snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), [entry.idempotencyKey])
        let offline = await isOffline()
        XCTAssertTrue(offline, "a timed-out workout marks the app known-offline")
    }

    /// The same, for a send that never looks at cancellation (a waiter parked on another task's
    /// token refresh, a URLSession callback that has not fired). The deadline bounds the CALLER.
    func testAStalledSendThatIgnoresCancellationIsStillCapturedAtTheDeadline() async throws {
        let started = Date()
        let outcome = try await captureWorkout(queue(), entry, true, { true }, deadline: 0.2) { _ in
            await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
                DispatchQueue.global().asyncAfter(deadline: .now() + 30) { done.resume() }
            }
            return (201, "application/json")
        }
        guard case .SAVED_OFFLINE = outcome else { return XCTFail("a stalled send is saved on the device") }
        XCTAssertLessThan(Date().timeIntervalSince(started), 15)
        let rows = await queue().snapshot()
        XCTAssertEqual(rows.count, 1)
    }

    /// With no queue to fall back on (no vault on this install), a timeout surfaces as a transport
    /// failure, so the editor keeps the draft and offers Retry.
    func testWithNoQueueAStalledSendThrowsTimedOut() async throws {
        do {
            _ = try await captureWorkout(nil, entry, true, { true }, deadline: 0.2) { _ in
                try await Task.sleep(nanoseconds: 30_000_000_000)
                return (201, "application/json")
            }
            XCTFail("expected a timeout")
        } catch let error as URLError {
            XCTAssertEqual(error.code, .timedOut)
        }
    }

    /// Twin of android aWorkoutCarryingARouteGetsTheLongerFormWriteDeadline: the quick-log bound is
    /// sized for a tiny POST, and a long run's GPS route is hundreds of KB — abandoned at 6 s on a
    /// slow but WORKING uplink, it was saved on the device and flipped the whole app offline.
    func testAWorkoutCarryingARouteGetsTheLongerFormWriteDeadline() {
        XCTAssertEqual(workoutSendDeadline(entry), OfflinePolicy.writeDeadline)
        let points = (1 ... 1_500).map { #"{"lat":51.5007,"lng":-0.1246,"ele":12.0,"t":\#(1_789_000_000 + $0)}"# }
            .joined(separator: ",")
        let routed = OfflineQueue.PendingWrite(idempotencyKey: "routed-workout-key", kind: "workout", familyId: "f",
            pathSuffix: "workout-sessions",
            bodyJson: #"{"member_id":"m","performed_on":"2026-09-18","activity_type":"run","route":[\#(points)]}"#,
            capturedAtEpochMs: 1)
        XCTAssertEqual(workoutSendDeadline(routed), OfflinePolicy.formWriteDeadline)
    }

    /// The call site, not just the helper: `captureWorkout` with no `deadline:` must bound a routed
    /// body by the form deadline. Bounded by ``OfflinePolicy/writeDeadline`` instead, a send that
    /// answers half a second past it is abandoned — saved on the device and the app flipped offline
    /// after a long run on a slow but working uplink. Twin of the Android case that drives
    /// captureWorkout itself. Costs about 6.5 s of wall time, deliberately: the real deadlines.
    func testARoutedWorkoutIsNotAbandonedAtTheQuickLogDeadline() async throws {
        let points = (1 ... 1_500).map { #"{"lat":51.5007,"lng":-0.1246,"ele":12.0,"t":\#(1_789_000_000 + $0)}"# }
            .joined(separator: ",")
        let routed = OfflineQueue.PendingWrite(idempotencyKey: "routed-workout-key", kind: "workout", familyId: "f",
            pathSuffix: "workout-sessions",
            bodyJson: #"{"member_id":"m","performed_on":"2026-09-18","activity_type":"run","route":[\#(points)]}"#,
            // Captured now: a workout older than a year is held for review instead of being sent.
            capturedAtEpochMs: entry.capturedAtEpochMs)
        let outcome = try await captureWorkout(queue(), routed, true, { true }) { _ in
            try await Task.sleep(nanoseconds: UInt64((OfflinePolicy.writeDeadline + 0.5) * 1_000_000_000))
            return (201, "application/json")
        }
        guard case .SYNCED = outcome else { return XCTFail("a routed workout outlasting the quick-log bound was abandoned") }
        let rows = await queue().snapshot()
        XCTAssertTrue(rows.isEmpty, "DossierMD's receipt removes the capture")
        let offline = await isOffline()
        XCTAssertFalse(offline)
    }

    // MARK: - Only DossierMD's own answer decides

    /// A 401 whose refresh could not reach DossierMD now throws a transport error. And a
    /// JSON 401 that survives the refresh is "this session", never "this body". Either way the
    /// capture used to be deleted and the workout reported as refused.
    func testA401AfterAFailedRefreshKeepsTheWorkoutQueued() async throws {
        let offlineRefresh = try await captureWorkout(queue(), entry, true, { true }) { _ in
            throw URLError(.notConnectedToInternet)
        }
        guard case .SAVED_OFFLINE = offlineRefresh else { return XCTFail("an unreachable refresh is saved on the device") }
        try await queue().remove(entry.idempotencyKey)

        let answered = try await captureWorkout(queue(), entry, true, { true }) { _ in
            (401, "application/json")
        }
        guard case .SAVED_OFFLINE = answered else { return XCTFail("a 401 is not a refusal of the workout") }
        let rows = await queue().snapshot()
        let kept = try XCTUnwrap(rows.first)
        XCTAssertEqual(rows.count, 1)
        XCTAssertNil(kept.failureStatus, "a 401 must leave the capture live for the drain")
    }

    /// A captive portal's HTML 403 is not DossierMD refusing the workout. By status class alone it
    /// deleted the capture and told the user the server had refused it.
    func testAnHtml403KeepsTheWorkoutQueued() async throws {
        let outcome = try await captureWorkout(queue(), entry, true, { true }) { _ in
            (403, "text/html; charset=utf-8")
        }
        guard case .SAVED_OFFLINE = outcome else { return XCTFail("an appliance's 403 is saved on the device") }
        let rows = await queue().snapshot()
        XCTAssertEqual(rows.count, 1)
        XCTAssertNil(rows.first.flatMap { $0.failureStatus })
        let offline = await isOffline()
        XCTAssertTrue(offline, "an appliance in front of DossierMD means DossierMD was not reached")
    }

    /// Twin of android aServerErrorIsSavedOnTheDeviceAndMarksOffline.
    func testAServerErrorIsSavedOnTheDeviceAndMarksOffline() async throws {
        let outcome = try await captureWorkout(queue(), entry, true, { true }) { _ in (503, "application/json") }
        guard case .SAVED_OFFLINE = outcome else { return XCTFail("a 503 is saved on the device") }
        let rows = await queue().snapshot()
        XCTAssertEqual(rows.count, 1)
        let offline = await isOffline()
        XCTAssertTrue(offline)
    }

    /// At capture: URLSession follows redirects, so a portal answering the POST with a redirect
    /// to its sign-in page arrives as that page's 200 — which removed the capture and said "synced".
    func testA200HtmlAnswerDoesNotAcknowledgeTheWorkout() async throws {
        let outcome = try await captureWorkout(queue(), entry, true, { true }) { _ in (200, "text/html") }
        guard case .SAVED_OFFLINE = outcome else { return XCTFail("a portal's page is not a receipt") }
        let rows = await queue().snapshot()
        XCTAssertEqual(rows.count, 1)
    }

    /// Control: DossierMD's own JSON 403 is still a refusal of this workout.
    func testAJson403StillRejectsTheWorkout() async throws {
        do {
            _ = try await captureWorkout(queue(), entry, true, { true }) { _ in (403, "application/json") }
            XCTFail("DossierMD's own refusal must surface")
        } catch let rejected as WorkoutRejected { XCTAssertEqual(rejected.status, 403) }
        let rows = await queue().snapshot()
        XCTAssertTrue(rows.isEmpty)
        let offline = await isOffline()
        XCTAssertFalse(offline, "DossierMD answered; nothing is offline")
    }

    /// URLSession reports a cancelled task as `URLError(.cancelled)`. That is the caller leaving, not
    /// the network failing: it must not mark the app offline. The capture stays queued (it was
    /// durable before the send) and replays under the same key.
    func testACancelledSendIsNotReportedAsOffline() async throws {
        do {
            _ = try await captureWorkout(queue(), entry, true, { true }) { _ in throw URLError(.cancelled) }
            XCTFail("a cancelled send must not report an outcome")
        } catch is CancellationError {}
        let offline = await isOffline()
        XCTAssertFalse(offline)
        let rows = await queue().snapshot()
        XCTAssertEqual(rows.count, 1)
    }

    // MARK: - Replay verdicts

    func testReplayRejectionRetainsEveryKindNotJustWorkouts() async throws {
        // Regression, twin of android WorkoutSubmissionTest.replayRejectionRetainsEveryKind…:
        // `applyReplayResponse` deleted a rejected entry for every kind except "workout", and the
        // queue is the only copy — the capture path had told the user "Saved on this device". So
        // an ordinary multi-device 4xx (403 after a role change, 404 because the member or
        // supplement was deleted elsewhere, 422 from a fast clock) destroyed a medical entry, and
        // the sole trace was a notification that is a silent no-op without permission.
        let kinds = [
            ("measurement", "measurements"),
            ("dose", "doses"),
            ("supplement_intake", "supplements/s1/log"),
            ("sleep", "sleep-entries"),
        ]
        for (kind, path) in kinds {
            let q = queue()
            let row = OfflineQueue.PendingWrite(idempotencyKey: "key-\(kind)-aaaaaaaa", kind: kind,
                familyId: "f", pathSuffix: path, bodyJson: #"{"member_id":"m"}"#, capturedAtEpochMs: 99)
            try await q.enqueue(row)
            _ = try await applyReplayResponse(q, row, 422, "application/json")
            let reopened = await queue().snapshot() // a fresh instance: it survived the write too
            XCTAssertEqual(reopened.count, 1, "\(kind) was deleted instead of retained")
            // Unwrap the row first. `reopened.first?.failureStatus` is an `Int??`, and XCTest's
            // assertions only ever see the OUTER optional — a present row carrying no failure is
            // `.some(.none)`, which is NOT nil to XCTAssertNil, so the double optional would
            // assert the opposite of what it reads.
            let retained = try XCTUnwrap(reopened.first)
            XCTAssertEqual(retained.bodyJson, row.bodyJson, "\(kind) lost its body")
            XCTAssertEqual(retained.failureStatus, 422, "\(kind) lost its failure status")
            let blocked = await q.peek()
            XCTAssertNil(blocked, "\(kind) blocks the drain behind it")
            // ...and clearing the failure (what Retry sync does) puts it back in line.
            try await q.setFailure(row.idempotencyKey, nil)
            let released = await q.peek()
            XCTAssertEqual(released?.idempotencyKey, row.idempotencyKey, "\(kind) cannot be retried")
            try await q.remove(row.idempotencyKey)
        }
    }

    func testRecapturingARefusedEntryClearsItsFailureAndDrainsAgain() async throws {
        // The retention rule parks a refused entry behind `failureStatus`, and `peek` steps over
        // it — so re-capturing the same draft (the workout editor keeps its submission key across
        // a resume) has to clear the flag in `enqueue`. Without that the editor reports "Saved on
        // this device" a second time and the entry never moves again.
        let q = queue()
        try await q.enqueue(entry)
        _ = try await applyReplayResponse(q, entry, 403, "application/json")
        let parked = await q.peek()
        XCTAssertNil(parked)
        let sends = SendCount()
        let outcome = try await captureWorkout(q, entry, true, { true }) { _ in sends.add(); return (201, "application/json") }
        guard case .SAVED_OFFLINE = outcome else { return XCTFail("A re-captured entry stays queued") }
        XCTAssertEqual(sends.value, 0) // already captured: the drain sends it, not the capture path
        let released = await queue().snapshot()
        XCTAssertEqual(released.count, 1)
        let releasedRow = try XCTUnwrap(released.first) // see above: never assert on an `Int??`
        XCTAssertNil(releasedRow.failureStatus)
        let head = await q.peek()
        XCTAssertEqual(head?.idempotencyKey, entry.idempotencyKey)
    }

    func test401IsNotABodyRejectionAndKeepsTheEntryReplayable() async throws {
        // Twin of android WorkoutSubmissionTest.a401IsNotABodyRejectionAndKeepsTheEntryReplayable.
        // Widening the refusal branch from "workout" to every kind is what makes the `case 401`
        // ahead of `case 400..<500` essential for every kind: 401 means "this session", never
        // "this body", so a token that expired mid-drain must leave the entry live rather than
        // park it where only a human tapping Retry could release it — and on iOS there is no
        // such tap for anything but a workout.
        let q = queue()
        let row = OfflineQueue.PendingWrite(idempotencyKey: "key-401-aaaa", kind: "measurement",
            familyId: "f", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1)
        try await q.enqueue(row)
        let handled = try await applyReplayResponse(q, row, 401, "application/json")
        XCTAssertFalse(handled)
        let head = await q.peek()
        XCTAssertEqual(head?.idempotencyKey, row.idempotencyKey)
        let stillQueued = await q.snapshot()
        let live = try XCTUnwrap(stillQueued.first)
        XCTAssertNil(live.failureStatus)
    }

    /// At replay: a hotel portal, a WAF block page or a self-hosted auth gate answering in
    /// front of DossierMD is not DossierMD refusing the entry. Parking on status class alone put
    /// every queued row behind "won't send on its own" in one drain. So is any other non-JSON 4xx:
    /// our API answers every error as JSON.
    func testAnHtml403DuringReplayDoesNotParkTheEntry() async throws {
        let q = queue()
        let row = OfflineQueue.PendingWrite(idempotencyKey: "key-html-aaaa", kind: "measurement",
            familyId: "f", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1)
        try await q.enqueue(row)
        let answers: [(Int, String?)] = [
            (403, "text/html; charset=utf-8"), (401, "text/html"), (404, "text/html"), (403, nil),
            (502, "text/html"), (503, "application/json"),
        ]
        for (status, contentType) in answers {
            let handled = try await applyReplayResponse(q, row, status, contentType)
            XCTAssertFalse(handled, "\(status) \(contentType ?? "nil") must stop the drain")
            let rows = await queue().snapshot()
            let live = try XCTUnwrap(rows.first, "\(status) \(contentType ?? "nil") deleted the entry")
            XCTAssertNil(live.failureStatus, "\(status) \(contentType ?? "nil") parked the entry")
        }
    }

    /// At replay: the 200 page a portal redirected the POST to deleted the queue's only copy.
    /// Only DossierMD's JSON 2xx — or a body-less 204 — is a receipt.
    func testA200HtmlReplayDoesNotDequeue() async throws {
        let q = queue()
        let row = OfflineQueue.PendingWrite(idempotencyKey: "key-portal-aaaa", kind: "dose",
            familyId: "f", pathSuffix: "doses", bodyJson: "{}", capturedAtEpochMs: 1)
        try await q.enqueue(row)
        for contentType in ["text/html", nil] as [String?] {
            let handled = try await applyReplayResponse(q, row, 200, contentType)
            XCTAssertFalse(handled, "a 200 \(contentType ?? "with no content type") is not a receipt")
            let rows = await queue().snapshot()
            XCTAssertEqual(rows.count, 1)
        }
        let received = try await applyReplayResponse(q, row, 201, "application/json; charset=utf-8")
        XCTAssertTrue(received)
        let drained = await queue().snapshot()
        XCTAssertTrue(drained.isEmpty)
        try await q.enqueue(row)
        let noContent = try await applyReplayResponse(q, row, 204, nil)
        XCTAssertTrue(noContent, "a 204 has no body to type")
        let empty = await queue().snapshot()
        XCTAssertTrue(empty.isEmpty)
    }

    func testOwnerInvalidationNeverSends() async {
        let sends = SendCount()
        do {
            _ = try await captureWorkout(queue(), entry, true, { false }) { _ in sends.add(); return (201, "application/json") }
            XCTFail("Stale capture must fail")
        } catch { }
        XCTAssertEqual(sends.value, 0)
    }
}

/// The send closure is `@Sendable` (it runs under `OfflinePolicy.withDeadline`), so it cannot
/// mutate a captured `var`.
private final class SendCount: @unchecked Sendable {
    private let lock = NSLock()
    private var count = 0
    func add() { lock.lock(); count += 1; lock.unlock() }
    var value: Int { lock.lock(); defer { lock.unlock() }; return count }
}
