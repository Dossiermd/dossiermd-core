import Foundation
import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

// Twins: Android ui/RetainedReadTest.kt ↔ web/src/lib/readState.test.ts.
final class RetainedReadTests: XCTestCase {
    let at: Int64 = 1_792_152_000_000 // 2026-10-16T12:00:00Z
    func http(_ status: Int, _ type: String = "application/json") -> ApiError {
        .http(status: status, body: #"{"detail":"PRIVATE NOTE"}"#, contentType: type,
              requestId: "c2959ed8-d071-45dd-970b-ad3570aeeae6", retryAfterSeconds: nil)
    }

    func testRefreshNoticeRequiresAKnownDisplayBaseline() {
        var state = RetainedRead<[Int]>()
        state.accept(.failed(http(503)), at: at)
        XCTAssertNotNil(state.failure)
        XCTAssertNil(state.refreshError)
        state.accept(.loaded([]), at: at + 1000)
        state.accept(.failed(http(503)), at: at + 2000)
        XCTAssertNotNil(state.refreshError, "A known empty list is still a saved baseline")
        state.accept(.failed(http(403)), at: at + 3000)
        XCTAssertNotNil(state.failure)
        XCTAssertNil(state.refreshError)
        state.accept(.loaded([136]), at: at + 4000)
        XCTAssertNil(state.failure)
        XCTAssertNil(state.refreshError)
    }

    func testCachedReadAndInitialServerFailureRemainDistinct() {
        var cached = RetainedRead<[Int]>()
        cached.accept(.loaded([136]), at: at)
        cached.begin(at: at + 1000)
        XCTAssertTrue(cached.current.isLoading)
        cached.accept(.failed(URLError(.timedOut)), at: at + 1000)
        XCTAssertEqual(cached.result.value, [136])
        XCTAssertNotNil(cached.current.error)
        XCTAssertEqual(cached.succeededAt, at)
        XCTAssertEqual(cached.failure?.kind, .connection)
        cached.begin(at: at + 2000)
        XCTAssertNotNil(cached.failure)
        cached.accept(.loaded([]), at: at + 2000)
        XCTAssertEqual(cached.result.value, [])
        XCTAssertNil(cached.failure)
        XCTAssertEqual(cached.succeededAt, at + 2000)
        var initial = RetainedRead<[Int]>()
        initial.accept(.failed(http(500)), at: at)
        XCTAssertNil(initial.result.value)
        XCTAssertNil(initial.succeededAt)
        XCTAssertEqual(initial.failure?.kind, .server)
        XCTAssertEqual(initial.failure?.requestId, "c2959ed8-d071-45dd-970b-ad3570aeeae6")
        XCTAssertFalse(OfflinePolicy.isApiRejection(http(500)))
        XCTAssertTrue(OfflinePolicy.isUnreachable(http(500)))
    }

    func testEmptyAndNullableSuccessesCannotAuthorizeWritesDuringOrAfterFailedRefresh() {
        for subject in ["intakes", "events", "privacy defaults"] {
            var state = RetainedRead<[Int]>()
            state.accept(.loaded([]), at: at)
            state.begin(at: at + 1000)
            XCTAssertTrue(state.current.isLoading, subject)
            state.accept(.failed(http(500)), at: at + 1000)
            XCTAssertEqual(state.result.value, [])
            XCTAssertNotNil(state.current.error)
            XCTAssertNotNil(state.failure)
        }
        var optional = RetainedRead<Int?>()
        optional.accept(.loaded(nil), at: at)
        optional.accept(.failed(URLError(.timedOut)), at: at + 1000)
        guard case .loaded(nil) = optional.result else { return XCTFail("nil is a known answer") }
        XCTAssertEqual(optional.succeededAt, at)
    }

    func testOnlyJsonDenialAndRemovalClearKnownData() {
        let decode = DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "PRIVATE NOTE"))
        for error in [http(500), http(409), http(403, "text/html"), decode] as [Error] {
            var state = RetainedRead<[Int]>()
            state.accept(.loaded([136]), at: at)
            state.accept(.failed(error), at: at + 1000)
            XCTAssertEqual(state.result.value, [136])
            XCTAssertEqual(state.succeededAt, at)
        }
        for status in [403, 404, 410] {
            var state = RetainedRead<[Int]>()
            state.accept(.loaded([]), at: at)
            state.accept(.failed(http(status)), at: at + 1000)
            XCTAssertNotNil(state.result.error)
            XCTAssertNil(state.succeededAt)
        }
    }

    func testVaultStampAndNewerBaselineArePreservedWithoutCurrentAuthority() {
        let observation = ReadObservation()
        observation.record(failure: ReadFailure(kind: .server), syncedAt: at - 1000)
        var state = RetainedRead<[Int]>()
        state.accept(.loaded([]), at: at, observation: observation)
        XCTAssertEqual(state.result.value, [])
        XCTAssertNotNil(state.current.error)
        XCTAssertEqual(state.succeededAt, at - 1000)
        state.accept(.loaded([136]), at: at + 1000)
        state.accept(.loaded([]), at: at + 2000, observation: observation)
        XCTAssertEqual(state.result.value, [136])
        XCTAssertEqual(state.succeededAt, at + 1000)
    }

    func testCancellationAndReplacementOwnerCannotExposePreviousData() {
        var state = RetainedRead<[Int]>()
        state.owner = "old"
        state.accept(.loaded([136]), at: at)
        state.accept(.cancelled, at: at + 1000)
        XCTAssertEqual(state.result.value, [136])
        XCTAssertNil(state.failure)
        XCTAssertNil(state.visible(for: "same-user-new-session").result.value)
        XCTAssertNil(state.visible(for: "other-person").result.value)
    }

    // Twins: Android RetainedReadTest ↔ web ReadSection.test.tsx.
    func testRevocationStaysLatchedThroughFailedRetriesAndVaultFallbackUntilLiveSuccess() {
        for status in [401, 403, 404, 410] {
            var state = RetainedRead<[Int]>()
            state.accept(.loaded([136]), at: at)
            state.accept(.failed(http(status)), at: at + 1000)
            let decode = DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "PRIVATE NOTE"))
            for error in [http(500), URLError(.timedOut), decode] as [Error] {
                state.begin(at: at + 2000)
                XCTAssertNil(state.result.value)
                state.accept(.failed(error), at: at + 2000)
                XCTAssertNil(state.result.value)
                XCTAssertNotNil(state.current.error)
                XCTAssertNil(state.succeededAt)
                let observation = ReadObservation()
                observation.record(failure: readFailure(error), syncedAt: at)
                state.begin(at: at + 3000)
                state.accept(.loaded([136]), at: at + 3000, observation: observation)
                XCTAssertNil(state.result.value, "\(status) must not admit saved rows")
                XCTAssertNotNil(state.current.error)
                XCTAssertNil(state.succeededAt)
                XCTAssertEqual(state.failure?.kind, readFailure(error).kind)
            }
            state.accept(.loaded([140]), at: at + 4000)
            XCTAssertEqual(state.result.value, [140])
            XCTAssertEqual(state.current.value, [140])
            XCTAssertNil(state.failure)
            XCTAssertEqual(state.succeededAt, at + 4000)
            state.accept(.failed(http(500)), at: at + 5000)
            XCTAssertEqual(state.result.value, [140])
        }
    }

    @MainActor
    func testHostedOwnerResetAndLateCompletionCannotPublishIntoReplacement() async {
        let probe = RetainedReadProbe()
        let box = RetainedReadBox()
        let host = UIHostingController(rootView: RetainedReadHarness(box: box, probe: probe))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 320, height: 640))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true; window.rootViewController = nil }
        await waitForRead { await probe.started("old|0") }
        await probe.release("old|0", [136])
        await waitForRead { box.read.result.value == [136] }
        box.refresh = 1
        await waitForRead { await probe.started("old|1") }
        box.identity = "same-user-new-session"
        XCTAssertNil(box.read.visible(for: box.identity).result.value)
        await waitForRead { await probe.started("same-user-new-session|1") }
        await probe.release("old|1", [999])
        XCTAssertNil(box.read.visible(for: box.identity).result.value)
        await probe.release("same-user-new-session|1", [140])
        await waitForRead { box.read.visible(for: box.identity).result.value == [140] }
        XCTAssertEqual(box.read.result.value, [140])
        box.refresh = 2
        await waitForRead { await probe.started("same-user-new-session|2") }
        box.refresh = 3
        await waitForRead { await probe.started("same-user-new-session|3") }
        await probe.release("same-user-new-session|3", [160])
        await waitForRead { box.read.result.value == [160] }
        await probe.release("same-user-new-session|2", [150])
        await waitForRead { await probe.completed("same-user-new-session|2") }
        await Task.yield()
        XCTAssertEqual(box.read.result.value, [160])
    }

    @MainActor
    private func waitForRead(_ ready: () async -> Bool) async {
        for _ in 0..<3000 {
            if await ready() { return }
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTFail("Retained read did not reach the expected state")
    }

    func testFixedCopy() {
        XCTAssertEqual(emergencySectionError("your readings"), "We can't tell you about your readings yet — this didn't load. Nothing has been lost.")
        XCTAssertEqual(readFailureMessage(ReadFailure(kind: .server)), "DossierMD couldn't load this information. Try again.")
        XCTAssertEqual(retainedReadMessage("your readings"), "Couldn't refresh your readings. Showing the last information that loaded.")
    }
}

// Hosted modifier regression: abandoned work deliberately ignores cancellation until released.
// Twin: ScopedReadStateTest.newIdentityClearsAlreadyVisibleDataBeforeItsReadAndLateRefreshCannotPublish.
private actor RetainedReadProbe {
    private var pending: [String: CheckedContinuation<[Int], Never>] = [:]
    private var finished: Set<String> = []
    func read(_ key: String) async -> [Int] {
        let value: [Int] = await withCheckedContinuation { pending[key] = $0 }
        finished.insert(key)
        return value
    }
    func completed(_ key: String) -> Bool { finished.contains(key) }
    func started(_ key: String) -> Bool { pending[key] != nil }
    func release(_ key: String, _ value: [Int]) { pending.removeValue(forKey: key)?.resume(returning: value) }
}

@MainActor
private final class RetainedReadBox: ObservableObject {
    @Published var identity = "old"
    @Published var refresh = 0
    @Published var read = RetainedRead<[Int]>()
}
private struct RetainedReadHarness: View {
    @ObservedObject var box: RetainedReadBox
    let probe: RetainedReadProbe
    var body: some View {
        let identity = box.identity
        let key = "\(identity)|\(box.refresh)"
        Text(box.read.visible(for: identity).result.value?.description ?? "unknown")
            .retainedLoadTask(identity: identity, id: box.refresh, into: $box.read,
                now: { 1_792_152_000_000 }) { await probe.read(key) }
    }
}
