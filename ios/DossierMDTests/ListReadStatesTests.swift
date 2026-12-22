import SwiftUI
import XCTest
@testable import DossierMD

/// The one failed-read view behind every list. Twin: Android FailedReadEmptyStateTest / ListReadStates.kt.
@MainActor final class ListReadStatesTests: XCTestCase {
    private func has(_ host: DecimalFormHost<AnyView>, _ label: String) -> Bool {
        host.accessibleObjects.contains { $0.accessibilityLabel == label }
    }

    override func tearDown() async throws {
        OfflineState.shared.markOnline()
    }

    func testAFailedListSaysSoAndItsRetryReadsAgain() async throws {
        var retries = 0
        let host = DecimalFormHost(AnyView(ListState(
            state: LoadState<[String]>.failed("raw"), empty: "None recorded.", onRetry: { retries += 1 }
        ) { _ in Text("rows") }))
        defer { host.close() }
        try await host.waitFor { self.has(host, LIST_READ_ERROR) }
        XCTAssertFalse(has(host, "None recorded."), "a failed read is never an empty list")
        XCTAssertFalse(has(host, "raw"))
        try await host.activate("Try again")
        try await host.waitFor { retries == 1 }
    }

    func testAListCanNameWhatDidNotLoad() async throws {
        let host = DecimalFormHost(AnyView(ListState(
            state: LoadState<[String]>.failed("raw"), empty: "", failed: HubCopy.TEMPLATES_READ_ERROR, onRetry: {},
            emptyContent: { Text("first run") }
        ) { _ in Text("rows") }))
        defer { host.close() }
        try await host.waitFor { self.has(host, HubCopy.TEMPLATES_READ_ERROR) }
        XCTAssertFalse(has(host, "first run"))
    }

    func testAnEmptyListOffersNoRetry() async throws {
        let host = DecimalFormHost(AnyView(ListState(
            state: LoadState<[String]>.loaded([]), empty: "None recorded.", onRetry: {}
        ) { _ in Text("rows") }))
        defer { host.close() }
        try await host.waitFor { self.has(host, "None recorded.") }
        XCTAssertFalse(has(host, "Try again"))
    }

    func testASectionUsesTheSharedSentence() async throws {
        var retries = 0
        let host = DecimalFormHost(AnyView(SectionReadError("your tickets") { retries += 1 }))
        defer { host.close() }
        try await host.waitFor {
            self.has(host, "We can't tell you about your tickets yet — this didn't load. Nothing has been lost.")
        }
        try await host.activate("Try again")
        try await host.waitFor { retries == 1 }
    }

    func testARequestWithNoAnswerReadsAsTheConnectionLine() {
        let line = "Couldn't reach DossierMD. Check your connection and try again."
        XCTAssertEqual(friendlyError(URLError(.timedOut)), line)
        XCTAssertEqual(friendlyError(URLError(.notConnectedToInternet)), line)
        XCTAssertEqual(friendlyError(KnownOfflineError()), line)
        XCTAssertEqual(LoadState<Void>.timedOutMessage, line)
        XCTAssertNotEqual(friendlyError(URLError(.cancelled)), line)
        XCTAssertEqual(friendlyError(ApiError.http(status: 422, body: #"{"detail":"Too many tiles"}"#, contentType: nil,
                                                   requestId: nil, retryAfterSeconds: nil)), "Too many tiles")
    }
}
