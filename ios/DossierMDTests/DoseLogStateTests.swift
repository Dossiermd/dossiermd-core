import XCTest
@testable import DossierMD

// TWIN: Android ui/DoseLogStateTest.kt. Test the shared transaction independently of the UI.
@MainActor final class DoseLogStateTests: XCTestCase {
    /// A sender's durable local capture (the queue answered for it).
    static let captured = FormWriteResult(outcome: .CAPTURED, error: nil)

    private func entry() -> OfflineQueue.PendingWrite {
        OfflineQueue.PendingWrite(idempotencyKey: "capture-dose", kind: "supplement_intake", familyId: "family",
            pathSuffix: "supplements/regimen/log", bodyJson: #"{"taken_at":"2026-10-08T09:00:00Z"}"#, capturedAtEpochMs: 0)
    }

    func testCompletionIsImmediateAndUndoRetractsItWithoutWriting() async {
        let state = DoseLogState()
        state.configure("user", "family")
        var writes = 0
        state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D") { _ in writes += 1; return Self.captured }
        XCTAssertEqual(state.provisional.count, 1)
        XCTAssertTrue(state.blockedIds.contains("regimen"))
        XCTAssertEqual(writes, 0)
        state.undo()
        state.flush()
        await Task.yield()
        XCTAssertTrue(state.provisional.isEmpty)
        XCTAssertFalse(state.blockedIds.contains("regimen"))
        XCTAssertEqual(writes, 0)
    }

    func testTheUndoLineSaysADoseWasSkipped() {
        let state = DoseLogState()
        state.configure("user", "family")
        state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D", skipped: true) { _ in Self.captured }
        XCTAssertEqual(state.message, "Vitamin D skipped")
        state.undo()
        state.reset()
    }

    /// "Mark all taken", with two doses of one medicine among them.
    func testJoinedDosesShareOneUndoAndAreAllSent() async {
        func dose(_ key: String, _ regimen: String) -> OfflineQueue.PendingWrite {
            OfflineQueue.PendingWrite(idempotencyKey: key, kind: "supplement_intake", familyId: "family",
                pathSuffix: "supplements/\(regimen)/log", bodyJson: entry().bodyJson, capturedAtEpochMs: 0)
        }
        let state = DoseLogState()
        state.configure("user", "family")
        var sent: Set<String> = []
        var done: XCTestExpectation?
        func arm() {
            for (index, (key, regimen)) in [("a", "one"), ("b", "one"), ("c", "two")].enumerated() {
                state.deferCapture(dose(key, regimen), regimenId: regimen, name: regimen, joining: index > 0) { frozen in
                    sent.insert(frozen.key); done?.fulfill(); return Self.captured
                }
            }
        }
        arm()
        XCTAssertEqual(state.message, "3 doses marked taken")
        state.undo()
        XCTAssertTrue(state.provisional.isEmpty)
        XCTAssertTrue(state.blockedIds.isEmpty)
        done = expectation(description: "All three are sent")
        done?.expectedFulfillmentCount = 3
        arm()
        state.flush()
        await fulfillment(of: [done!], timeout: 30)
        XCTAssertEqual(sent, ["a", "b", "c"])
        state.reset()
    }

    func testReadAfterLocalCaptureReleasesTheOfflineGuard() async throws {
        let state = DoseLogState()
        state.configure("user", "family")
        let committed = expectation(description: "Local capture")
        state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D") { _ in committed.fulfill(); return Self.captured }
        // A read while the Undo window is armed must not release it.
        _ = try await state.readIntakes { [] as [SupplementIntakeOut] }
        XCTAssertTrue(state.blockedIds.contains("regimen"))
        state.flush()
        await fulfillment(of: [committed], timeout: 30)
        state.handoff([entry()], [])
        XCTAssertTrue(state.blockedIds.contains("regimen"))
        _ = try await state.readIntakes { [] as [SupplementIntakeOut] }
        XCTAssertFalse(state.blockedIds.contains("regimen"))
        state.reset()
    }

    func testOldReceiptAndOldSettleCannotReleaseANewerUndoGuard() async throws {
        let state = DoseLogState()
        state.configure("user", "family")
        let committed = expectation(description: "First capture")
        state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D") { _ in committed.fulfill(); return Self.captured }
        state.flush()
        await fulfillment(of: [committed], timeout: 30)
        var oldReceipt = entry(); oldReceipt.confirmedId = "server-dose"
        state.handoff([oldReceipt], ["server-dose"])
        let newer = OfflineQueue.PendingWrite(idempotencyKey: "new-dose", kind: "supplement_intake", familyId: "family",
            pathSuffix: "supplements/regimen/log", bodyJson: entry().bodyJson, capturedAtEpochMs: 1)
        state.deferCapture(newer, regimenId: "regimen", name: "Vitamin D") { _ in XCTFail("Undo must prevent the write"); return Self.captured }
        state.handoff([oldReceipt], ["server-dose"])
        XCTAssertTrue(state.blockedIds.contains("regimen"))
        _ = try await state.readIntakes { [] as [SupplementIntakeOut] }
        XCTAssertTrue(state.blockedIds.contains("regimen"))
        state.undo(); state.reset()
    }

    func testLateCompletionCannotInstallASettleForANewerUndoGuard() async throws {
        let state = DoseLogState()
        state.configure("user", "family")
        let began = expectation(description: "First writer began")
        let finished = expectation(description: "Old writer finished")
        let gate = DoseWriterGate()
        state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D") { _ in
            began.fulfill(); await gate.wait(); finished.fulfill(); return Self.captured
        }
        state.flush()
        await fulfillment(of: [began], timeout: 30)
        var oldReceipt = entry(); oldReceipt.confirmedId = "server-dose"
        state.handoff([oldReceipt], ["server-dose"])
        let newer = OfflineQueue.PendingWrite(idempotencyKey: "new-dose", kind: "supplement_intake", familyId: "family",
            pathSuffix: "supplements/regimen/log", bodyJson: entry().bodyJson, capturedAtEpochMs: 1)
        state.deferCapture(newer, regimenId: "regimen", name: "Vitamin D") { _ in XCTFail("Undo must prevent the write"); return Self.captured }
        await gate.open()
        await fulfillment(of: [finished], timeout: 30)
        _ = try await state.readIntakes { [] as [SupplementIntakeOut] }
        XCTAssertTrue(state.blockedIds.contains("regimen"))
        state.undo(); state.reset()
    }

    /// TWIN: Android aTickIsStoredBeforeTheWindowClosesAndSentUnderTheSameKey.
    func testATickIsStoredBeforeTheWindowClosesAndSentUnderTheSameKey() async {
        let state = DoseLogState()
        state.configure("user", "family")
        let gate = DoseWriterGate()
        var sent: [WriteSnapshot] = [], undone = 0
        state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D",
            onTick: { await gate.wait(); return true }, onUndo: { undone += 1 }) { sent.append($0); return Self.captured }
        state.flush()
        for _ in 0..<20 { await Task.yield() }
        XCTAssertTrue(sent.isEmpty, "nothing is sent before the tick is on disk")
        XCTAssertTrue(state.blockedIds.contains("regimen"))
        await gate.open()
        for _ in 0..<100 where sent.isEmpty { await Task.yield() }
        XCTAssertEqual(sent.map(\.key), ["capture-dose"]); XCTAssertEqual(sent.first?.bodyJson, entry().bodyJson)
        XCTAssertEqual(undone, 0)
        state.reset()
    }

    /// TWIN: Android undoTakesTheStoredDoseOffAgainOnlyOnceItIsThere. A reset (sign-out, another
    /// family) is no Undo: the stored dose stays and sends itself.
    func testUndoTakesTheStoredDoseOffAgainOnlyOnceItIsThere() async {
        for (stores, undo) in [(true, true), (false, true), (true, false)] {
            let state = DoseLogState()
            state.configure("user", "family")
            let gate = DoseWriterGate()
            var undone = 0
            state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D",
                onTick: { await gate.wait(); return stores }, onUndo: { undone += 1 }) { _ in XCTFail("sent"); return Self.captured }
            if undo { state.undo() } else { state.reset() }
            for _ in 0..<20 { await Task.yield() }
            XCTAssertEqual(undone, 0)
            await gate.open()
            for _ in 0..<100 where undone == 0 { await Task.yield() }
            XCTAssertEqual(undone, stores && undo ? 1 : 0)
        }
    }

    /// TWIN: Android aStoredDoseItsSendNeverTookIsLeftToTheQueue. A lock can cut the dose's own save off.
    func testAStoredDoseItsSendNeverTookIsLeftToTheQueue() async {
        for queued in [true, false] {
            let state = DoseLogState()
            state.configure("user", "family")
            var releases = 0
            state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D", onTick: { true },
                onRelease: { releases += 1; return queued }) { _ in FormWriteResult(outcome: nil, error: CancellationError()) }
            state.flush()
            for _ in 0..<100 where releases == 0 { await Task.yield() }
            for _ in 0..<20 { await Task.yield() }
            XCTAssertEqual(releases, 1)
            XCTAssertEqual(state.held.count, queued ? 0 : 1)
            XCTAssertTrue(state.blockedIds.contains("regimen"))
            state.reset()
        }
    }

    func testReadForAnotherPersonCannotReleaseAnOfflineDose() async throws {
        let state = DoseLogState()
        state.configure("user", "family")
        let committed = expectation(description: "Local capture")
        state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D", memberId: "person-a") { _ in committed.fulfill(); return Self.captured }
        state.flush()
        await fulfillment(of: [committed], timeout: 30)
        _ = try await state.readIntakes(memberId: "person-b") { [] as [SupplementIntakeOut] }
        XCTAssertTrue(state.blockedIds.contains("regimen"))
        _ = try await state.readIntakes(memberId: "person-a") { [] as [SupplementIntakeOut] }
        XCTAssertFalse(state.blockedIds.contains("regimen"))
        state.reset()
    }

    func testDuplicateTapAndFlushCannotWriteTwiceAndHandoffKeepsTheGuard() async {
        let state = DoseLogState()
        state.configure("user", "family")
        var writes = 0
        let committed = expectation(description: "One commit")
        state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D") { _ in writes += 1; committed.fulfill(); return Self.captured }
        state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D") { _ in writes += 1; return Self.captured }
        state.flush(); state.flush()
        await fulfillment(of: [committed], timeout: 30)
        XCTAssertEqual(writes, 1)
        var receipt = entry()
        state.handoff([receipt], [])
        XCTAssertTrue(state.provisional.isEmpty)
        XCTAssertTrue(state.blockedIds.contains("regimen"))
        receipt.confirmedId = "server-dose"
        state.handoff([receipt], ["server-dose"])
        XCTAssertFalse(state.blockedIds.contains("regimen"))
        state.reset()
    }

    /// A committed dose whose answer was lost is HELD as its own keyed
    /// attempt — never counted as failed and never re-keyed. Its regimen stays guarded and Retry
    /// resends the identical key and frozen bytes. TWIN: Android DoseLogStateTest
    /// aLostAnswerIsHeldAndRetryResendsTheSameKeyAndBytes.
    func testALostDoseAnswerIsHeldAndRetriedWithItsOwnKey() async throws {
        let state = DoseLogState()
        state.configure("user", "family")
        var sent: [WriteSnapshot] = []
        var lose = true
        state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D") { frozen in
            sent.append(frozen)
            if lose { lose = false; return FormWriteResult(outcome: nil, error: URLError(.networkConnectionLost)) }
            return FormWriteResult(outcome: .SYNCED, error: nil)
        }
        state.flush()
        for _ in 0..<100 where state.held.isEmpty { await Task.yield() }
        let held = try XCTUnwrap(state.held.first)
        XCTAssertEqual(held.submit.error, KEYED_WRITE_UNKNOWN)
        XCTAssertTrue(held.submit.canRetry)
        XCTAssertTrue(state.blockedIds.contains("regimen"), "held: the same regimen cannot be ticked again")
        state.retryHeld(held.id)
        for _ in 0..<100 where !state.held.isEmpty { await Task.yield() }
        XCTAssertEqual(sent.count, 2)
        XCTAssertEqual(sent[0], sent[1], "Retry is the same key, owner and bytes")
        XCTAssertEqual(sent[1].key, "capture-dose")
        XCTAssertEqual(sent[1].bodyJson, entry().bodyJson)
        XCTAssertTrue(state.held.isEmpty)
        XCTAssertTrue(state.blockedIds.contains("regimen"), "settled, then guarded until a read shows it")
        _ = try await state.readIntakes { [] as [SupplementIntakeOut] }
        XCTAssertFalse(state.blockedIds.contains("regimen"))
        state.reset()
    }

    /// An appliance's non-JSON 403 never reached DossierMD: unreachable, so the dose is HELD, not
    /// reported as refused. TWIN: Android DoseLogState.ended (FormWriteState classifies it UNKNOWN).
    func testAnApplianceHtml403IsHeldNotRefused() async {
        let html = ApiError.http(status: 403, body: "<html>captive portal</html>", contentType: "text/html")
        XCTAssertTrue(OfflinePolicy.isUnreachable(html))
        XCTAssertFalse(DoseLogState.definiteRefusal(html))
        XCTAssertTrue(DoseLogState.definiteRefusal(ApiError.http(status: 422, body: #"{"detail":"x"}"#, contentType: "application/json")))
    }

    /// A definite refusal filed nothing: the dose is released and reported, never held.
    func testARefusedDoseIsReleasedNotHeld() async {
        let state = DoseLogState()
        state.configure("user", "family")
        let answered = expectation(description: "Refused")
        state.deferCapture(entry(), regimenId: "regimen", name: "Vitamin D") { _ in
            answered.fulfill()
            return FormWriteResult(outcome: nil, error: ApiError.http(status: 422, body: #"{"detail":"Fictional refusal"}"#))
        }
        state.flush()
        await fulfillment(of: [answered], timeout: 30)
        for _ in 0..<100 where state.blockedIds.contains("regimen") { await Task.yield() }
        XCTAssertTrue(state.held.isEmpty)
        XCTAssertFalse(state.blockedIds.contains("regimen"))
        state.reset()
    }
}

private actor DoseWriterGate {
    private var continuation: CheckedContinuation<Void, Never>?
    private var opened = false
    func wait() async {
        if opened { return }
        await withCheckedContinuation { continuation = $0 }
    }
    func open() { opened = true; continuation?.resume(); continuation = nil }
}
