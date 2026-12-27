import SwiftUI
import XCTest
@testable import DossierMD

private final class PhaseBox: ObservableObject { @Published var phase: ScenePhase = .active }
private struct PhasedView: View {
    @ObservedObject var box: PhaseBox
    let content: ConnectionsScreen
    var body: some View { content.environment(\.scenePhase, box.phase) }
}

/// Ending a connection from the Connections page. Twins: web DisconnectDialog.test.tsx ↔ Android
/// ConnectionsScreenTest.kt. The Sharing overview's side is in StarterNavigationTests.
@MainActor final class DisconnectDialogTests: XCTestCase {
    private var fixture: VMFixture!
    private let box = PhaseBox()

    override func setUp() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        for path in ["/members", "/links", "/candidate-members"] { RecoveryURLProtocol.route(path, .init(body: "[]")) }
        RecoveryURLProtocol.route("/connection-code", .init(body: #"{"exists":false}"#))
    }

    override func tearDown() async throws {
        fixture?.tearDown()
        // A page still reloading must not ask in the next test's name.
        await RecoveryURLProtocol.cancelAll()
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
    }

    private func row(_ status: String, _ direction: String = "outgoing") -> String {
        #"{"id":"con-1","status":"\#(status)","direction":"\#(direction)","other_family_id":"family-2","other_family_name":"The Lowes"}"#
    }

    private func refusal(_ code: String, _ message: String) -> RecoveryURLProtocol.Reply {
        .init(status: 409, body: #"{"detail":{"code":"\#(code)","message":"\#(message)"}}"#)
    }

    private func open(_ status: String, _ direction: String = "outgoing", role: String = "owner") throws -> DecimalFormHost<AnyView> {
        RecoveryURLProtocol.route("/connections", .init(body: "[\(row(status, direction))]"))
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Robert Ellison").utf8))
        let session = Session(me: me, activeFamilyId: "family-1", selfMemberId: "member-1",
                              featureFlags: ["break_glass": false], role: role, flagResolution: .resolved)
        return DecimalFormHost(AnyView(PhasedView(box: box, content: ConnectionsScreen(repo: fixture.repository, session: session))))
    }

    private func has(_ host: DecimalFormHost<AnyView>, _ text: String) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) }
    }

    private var posts: [URLRequest] { RecoveryURLProtocol.requests().filter { $0.httpMethod == "POST" } }

    func testAReceivedRequestIsDeclinedOnlyAfterAConfirmAndNeverRevoked() async throws {
        let host = try open("pending", "incoming")
        defer { host.close() }
        RecoveryURLProtocol.route("/reject", .init(body: row("rejected", "incoming")))
        try await host.activate("Decline")
        try await host.waitFor { self.has(host, "Decline this connection request?") }
        XCTAssertTrue(posts.isEmpty)
        // The row behind the dialog has a Decline too; the dialog is drawn last.
        let confirm = try XCTUnwrap(host.accessibleObjects.last {
            $0.accessibilityLabel == "Decline" && $0.accessibilityTraits.contains(.button)
        })
        XCTAssertTrue(confirm.accessibilityActivate())
        try await host.waitFor { self.posts.count == 1 }
        XCTAssertEqual(posts.first?.url?.path, "/connections/con-1/reject")
        try await host.waitFor { !self.has(host, "Decline this connection request?") }
    }

    func testAConnectionThatChangedClosesTheDialogAndIsReadAgain() async throws {
        let host = try open("pending")
        defer { host.close() }
        RecoveryURLProtocol.route("/revoke", refusal("connection_changed", "This connection changed. Review it again."))
        try await host.activate("Cancel")
        try await host.waitFor { self.has(host, "Cancel this connection request?") }
        // The other family accepted it in the meantime.
        RecoveryURLProtocol.route("/connections", .init(body: "[\(row("accepted"))]"))
        try await host.activate("Cancel request")
        try await host.waitFor { self.has(host, "This connection changed. Review it again.") && !self.has(host, "Cancel this connection request?") }
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Disconnect" } }
        XCTAssertEqual(posts.count, 1)
    }

    func testAnotherRefusalKeepsTheDialogAndSaysWhy() async throws {
        let host = try open("accepted")
        defer { host.close() }
        RecoveryURLProtocol.route("/revoke", refusal("person_limit", "Your family has no room for these people."))
        try await host.activate("Disconnect")
        try await host.waitFor { self.has(host, "Disconnect from The Lowes?") }
        try await host.activate("Keep & disconnect")
        try await host.waitFor { self.has(host, "Your family has no room for these people.") }
        XCTAssertTrue(has(host, "Disconnect from The Lowes?"))
        XCTAssertEqual(posts.count, 1)
    }

    func testALostAnswerClosesTheDialogAndIsNeverSentAgain() async throws {
        let host = try open("accepted")
        defer { host.close() }
        RecoveryURLProtocol.route("/revoke", .init(failure: .networkConnectionLost))
        try await host.activate("Disconnect")
        try await host.waitFor { self.has(host, "Disconnect from The Lowes?") }
        try await host.activate("Keep & disconnect")
        try await host.waitFor { self.has(host, UNCONFIRMED_WRITE_MESSAGE) && !self.has(host, "Disconnect from The Lowes?") }
        XCTAssertEqual(posts.count, 1)
    }

    func testLeavingTheAppWhileItIsSentSaysTheOutcomeIsUnknownAndReadsTheListOnReturn() async throws {
        let host = try open("accepted")
        let gate = RecoveryResponseGate()
        defer { gate.release(); host.close() }
        RecoveryURLProtocol.route("/revoke", .init(body: row("revoked"), gate: gate))
        try await host.activate("Disconnect")
        try await host.waitFor { self.has(host, "Disconnect from The Lowes?") }
        // Leaving with nothing sent keeps the question.
        box.phase = .background
        try await host.settle()
        box.phase = .active
        try await host.settle()
        XCTAssertTrue(has(host, "Disconnect from The Lowes?"))
        try await host.activate("Keep & disconnect")
        try await host.waitFor { gate.isPending }
        box.phase = .background
        try await host.waitFor { self.has(host, UNCONFIRMED_WRITE_MESSAGE) && !self.has(host, "Disconnect from The Lowes?") }
        let reads = RecoveryURLProtocol.count("/connections")
        box.phase = .active
        try await host.waitFor { RecoveryURLProtocol.count("/connections") > reads }
        XCTAssertEqual(posts.count, 1)
    }

    func testAViewerNeitherEndsAConnectionNorReadsTheOtherFamilysPeople() async throws {
        let host = try open("accepted", role: "viewer")
        defer { host.close() }
        try await host.waitFor { self.has(host, "No people linked yet.") }
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Disconnect" })
        XCTAssertEqual(RecoveryURLProtocol.count("/candidate-members"), 0)
    }
}
