import XCTest
@testable import DossierMD

// Twins: web settingsSave.test.ts ↔ Android SettingsSaveStateTest.kt.
final class SettingsSaveStateTests: XCTestCase {
    @MainActor func testReappearanceDropsRetiredJobsAndAllowsNewSelection() async throws {
        var calls: [String] = []
        var finish: CheckedContinuation<Void, Never>?
        let started = expectation(description: "first write")
        let settled = expectation(description: "new mount write")
        let control = SettingsSaveControl(confirmed: "auto", current: { true }) { value in
            calls.append(value)
            if calls.count == 1 { await withCheckedContinuation { finish = $0; started.fulfill() } }
            else { settled.fulfill() }
            return value
        }
        control.select("mdy")
        await fulfillment(of: [started], timeout: 30)
        control.select("ymd")
        control.retire()
        control.activate(confirmed: "auto")
        control.select("dmy")
        finish?.resume()
        await fulfillment(of: [settled], timeout: 30)
        for _ in 0..<20 { if control.phase == .saved { break }; await Task.yield() }
        XCTAssertEqual(calls, ["mdy", "dmy"])
        XCTAssertEqual(control.value, "dmy")
        XCTAssertEqual(control.phase, .saved)
    }
    @MainActor func testObsoleteReceiptAndFailedRetry() {
        let state = SettingsSaveState(confirmed: "metric")
        let old = state.begin("imperial"), latest = state.begin("metric")
        state.succeed(old, confirmed: "imperial")
        XCTAssertEqual(state.phase, .saving)
        state.fail(latest)
        XCTAssertEqual(state.confirmed, "imperial")
        XCTAssertEqual(state.attempted, "metric")
        XCTAssertEqual(state.phase, .failed)
        state.retire(); state.succeed(latest, confirmed: "metric"); state.reconcile("metric")
        XCTAssertEqual(state.phase, .idle); XCTAssertNil(state.attempted)
        XCTAssertEqual(state.confirmed, "imperial")
    }
    @MainActor func testReverseOrderAndFailedFirstQueuedSecond() {
        let state = SettingsSaveState(confirmed: "auto")
        let first = state.begin("mdy"), second = state.begin("ymd")
        state.fail(first); XCTAssertEqual(state.phase, .saving)
        state.succeed(second, confirmed: "ymd"); state.succeed(first, confirmed: "mdy")
        XCTAssertEqual(state.confirmed, "ymd"); XCTAssertEqual(state.phase, .saved)
        _ = state.begin("long"); state.reconcile("dmy"); state.fail(state.revision)
        state.reconcile("auto")
        XCTAssertEqual(state.attempted, "long"); XCTAssertEqual(state.phase, .failed)
    }
    func testPreservesUnknownKeysAndOrder() {
        let hidden = ["cycle", "future_key", "journal"]
        XCTAssertEqual(withFeatureVisibility(hidden, key: "cycle", visible: true), ["future_key", "journal"])
        XCTAssertEqual(withFeatureVisibility(hidden, key: "sleep", visible: false), hidden + ["sleep"])
        XCTAssertEqual(withFeatureVisibility(hidden, key: "cycle", visible: false), hidden)
    }
    @MainActor func testSerializesThroughConfirmedLists() async throws {
        var hidden = ["cycle", "journal", "future_key"]
        var calls: [[String]] = []
        var finish: CheckedContinuation<Void, Never>?
        let dispatched = expectation(description: "first PATCH")
        let queue = FeatureVisibilityQueue(current: { true }, allowed: { _, _ in true }, read: { hidden }, patch: { next, intent in
            try intent.check()
            calls.append(next)
            if calls.count == 1 { await withCheckedContinuation { finish = $0; dispatched.fulfill() } }
            hidden = next; return hidden
        })
        let first = Task { try await queue.set("cycle", visible: true) }
        await fulfillment(of: [dispatched], timeout: 30)
        let second = Task { try await queue.set("journal", visible: true) }
        XCTAssertEqual(calls, [["journal", "future_key"]])
        finish?.resume()
        let a = try await first.value, b = try await second.value
        XCTAssertTrue(a); XCTAssertTrue(b)
        XCTAssertEqual(calls, [["journal", "future_key"], ["future_key"]])
    }
    @MainActor func testFailedReadAndRetirementNeverPatch() async {
        var patches = 0
        var readable = false
        let queue = FeatureVisibilityQueue(current: { true }, allowed: { _, _ in true }, read: {
            guard readable else { throw SettingsQueueError.unconfirmed }; return ["cycle"]
        }, patch: { next, intent in try intent.check(); patches += 1; return next })
        do { _ = try await queue.set("cycle", visible: true); XCTFail("failed read") } catch {}
        readable = true; queue.retire()
        do { _ = try await queue.set("cycle", visible: true); XCTFail("retired") } catch {}
        XCTAssertEqual(patches, 0)
    }
    @MainActor func testCancelledPendingFeatureIntentNeverReadsOrPatches() async throws {
        var hidden = ["cycle", "journal"]
        var reads = 0
        var calls: [[String]] = []
        var finish: CheckedContinuation<Void, Never>?
        let dispatched = expectation(description: "first PATCH")
        let queue = FeatureVisibilityQueue(current: { true }, allowed: { _, _ in true }, read: {
            reads += 1; return hidden
        }, patch: { next, intent in
            try intent.check()
            calls.append(next)
            if calls.count == 1 { await withCheckedContinuation { finish = $0; dispatched.fulfill() } }
            hidden = next; return hidden
        })
        let first = Task { try await queue.set("cycle", visible: true) }
        await fulfillment(of: [dispatched], timeout: 30)
        var queued = false
        let second = Task { queued = true; return try await queue.set("journal", visible: true) }
        try await waitUntil { queued }
        second.cancel()
        finish?.resume()
        let saved = try await first.value
        XCTAssertTrue(saved)
        do { _ = try await second.value; XCTFail("Cancelled pending intent accepted") } catch {}
        XCTAssertEqual(reads, 1)
        XCTAssertEqual(calls, [["journal"]])
        XCTAssertEqual(hidden, ["journal"])
    }
    @MainActor func testFeatureIntentRechecksAuthorityAtDelayedPatchDispatch() async {
        for reason in ["cancelled", "family", "policy"] {
            var current = true, allowed = true, patches = 0
            var finish: CheckedContinuation<Void, Never>?
            let scheduled = expectation(description: "PATCH scheduled: " + reason)
            let queue = FeatureVisibilityQueue(current: { current }, allowed: { _, _ in allowed }, read: { ["cycle"] }, patch: { next, intent in
                await withCheckedContinuation { finish = $0; scheduled.fulfill() }
                try intent.check()
                patches += 1
                return next
            })
            let job = Task { try await queue.set("cycle", visible: true) }
            await fulfillment(of: [scheduled], timeout: 30)
            if reason == "cancelled" { job.cancel() }
            else if reason == "family" { current = false; queue.retire() }
            else { allowed = false }
            finish?.resume()
            do { _ = try await job.value; XCTFail("Retired dispatch accepted: " + reason) } catch {}
            XCTAssertEqual(patches, 0, reason)
        }
    }
}
