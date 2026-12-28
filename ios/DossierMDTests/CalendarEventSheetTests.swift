import XCTest
@testable import DossierMD

@MainActor final class CalendarEventSheetTests: XCTestCase {
    /// The screen redraws when a slow read lands. The open Reschedule form and its date must stay.
    func testTheRescheduleFormStaysOpenWhenASlowReadLands() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        let fixture = VMFixture.make()
        let gate = RecoveryResponseGate()
        defer { gate.release(); fixture.tearDown() }
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        RecoveryURLProtocol.route("/events", .init(body: "[\(CreateRetryFixtures.event)]"))
        RecoveryURLProtocol.route("/members", .init(body: #"[{"id":"m","display_name":"Maya","is_self":true,"journal_visibility":"private"}]"#))
        RecoveryURLProtocol.route("/usage", .init(body: #"{"hide_past_reminders":true}"#, gate: gate))
        let session = Session(me: Me(id: "user-1", email: "fixture@example.com", display_name: "Maya", units: []),
                              activeFamilyId: "family-1", selfMemberId: "m", role: "owner")
        let host = DecimalFormHost(CalendarScreen(repo: fixture.repository, session: session, preselectMemberId: "m",
                                                  initialEventId: "event-1", onOpenReminders: {}))
        defer { host.close() }
        func date() -> String? { host.accessibleObjects.first { $0.accessibilityLabel == "New date" }?.accessibilityValue }
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Reschedule" } }
        try await host.activate("Reschedule")
        try await host.waitFor { date() == "No date" }
        try await host.activate("New date")
        try await host.activate("OK")
        try await host.waitFor { date().map { $0 != "No date" } ?? false }
        let picked = date()
        XCTAssertTrue(gate.isPending, "The slow read must still be waiting")
        gate.release()
        for _ in 0..<25 { try await host.settle() }
        XCTAssertEqual(date(), picked)
    }
}
