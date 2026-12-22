import SwiftUI
import XCTest
@testable import DossierMD

/// One-tap writes (a delete, "End now", a pin) say when they failed and offer the same action again.
@MainActor final class ActionWritesTests: XCTestCase {
    private struct Refused: Error {}

    private func has(_ host: DecimalFormHost<AnyView>, _ label: String) -> Bool {
        host.accessibleObjects.contains { $0.accessibilityLabel?.contains(label) == true }
    }

    private func eventually(_ what: String, _ condition: @MainActor () -> Bool) async throws {
        for _ in 0..<500 where !condition() { try await Task.sleep(nanoseconds: 10_000_000) }
        XCTAssertTrue(condition(), what)
    }

    override func setUp() async throws { ActivePerson.shared.memberId = "person-1" }
    override func tearDown() async throws { ActivePerson.shared.memberId = nil }

    func testAFailureStaysOnScreenAndTryAgainSendsTheSameAction() async throws {
        let writes = ActionWrites()
        let calls = Counter()
        var refreshes = 0
        let host = DecimalFormHost(AnyView(Text("rows").actionWriteErrors(writes)))
        defer { host.close() }
        writes.run("delete|1", "Could not delete entry.") {
            if await calls.next() == 1 { throw Refused() }
        } onDone: { refreshes += 1 }
        try await host.waitFor { self.has(host, "Could not delete entry.") }
        XCTAssertEqual(0, refreshes, "nothing is read again after a failure")
        try await host.activate("Try again")
        try await host.waitFor { refreshes == 1 }
        XCTAssertTrue(writes.failures.isEmpty)
        let sent = await calls.value
        XCTAssertEqual(2, sent)
    }

    func testDismissDropsOnlyThatFailure() async throws {
        let writes = ActionWrites()
        for id in ["a", "b"] { writes.run(id, "Failed \(id)") { throw Refused() } onDone: {} }
        try await eventually("both failures are kept") { writes.failures.count == 2 }
        writes.dismiss("a")
        XCTAssertEqual(["b"], writes.failures.map(\.id))
    }

    func testASecondTapWhileSendingIsIgnoredAndAnotherRowIsNot() async throws {
        let writes = ActionWrites()
        let calls = Counter()
        var done: [String] = []
        for id in ["a", "a", "b"] {
            writes.run(id, "Failed") {
                _ = await calls.next()
                try await Task.sleep(nanoseconds: 50_000_000)
            } onDone: { done.append(id) }
        }
        XCTAssertTrue(writes.busy("a"))
        try await eventually("both rows land") { done.count == 2 }
        XCTAssertEqual(["a", "b"], done.sorted())
        let sent = await calls.value
        XCTAssertEqual(2, sent)
        XCTAssertFalse(writes.busy("a"))
    }

    /// A lost answer to a delete that landed: Try again meets DossierMD's own 404, which is success.
    func testADeleteThatIsAlreadyGoneLandsButAnUpdateDoesNot() async throws {
        let writes = ActionWrites()
        var done = 0
        let gone = ApiError.http(status: 404, body: #"{"detail":"not found"}"#, contentType: "application/json",
                                 requestId: nil, retryAfterSeconds: nil)
        writes.run("delete", "Failed", deleting: true) { throw gone } onDone: { done += 1 }
        try await eventually("the delete lands") { done == 1 }
        writes.run("update", "Failed") { throw gone } onDone: { done += 1 }
        try await eventually("the update is refused") { writes.failures.map(\.id) == ["update"] }
        XCTAssertEqual(1, done)
    }

    func testAnotherPersonNeverSeesTheLastPersonsFailure() async throws {
        let writes = ActionWrites()
        writes.run("shown", "Failed") { throw Refused() } onDone: {}
        try await eventually("the failure is shown") { writes.failures.count == 1 }
        writes.run("late", "Failed") {
            try await Task.sleep(nanoseconds: 100_000_000)
            throw Refused()
        } onDone: {}
        ActivePerson.shared.memberId = "person-2"
        XCTAssertTrue(writes.failures.isEmpty)
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertTrue(writes.failures.isEmpty, "a late answer belongs to the person who left")
    }

    private actor Counter {
        private(set) var value = 0
        func next() -> Int { value += 1; return value }
    }
}
