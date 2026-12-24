import SwiftUI
import XCTest
@testable import DossierMD

/// The Immunisations page for someone who has died, and its first-run card.
/// TWIN: Android ImmunizationsReadStateTest.kt, web ImmunizationsPage.test.tsx.
@MainActor final class ImmunizationsScreenTests: XCTestCase {
    private var fixture: VMFixture!

    override func setUp() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
    }

    override func tearDown() async throws {
        fixture?.tearDown()
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
    }

    /// Born in 2019: alive, this person has overdue vaccines.
    private func open(deceased: Bool, doses: String, onMark: @escaping (String) -> Void = { _ in }) throws -> DecimalFormHost<AnyView> {
        RecoveryURLProtocol.route("/members", .init(body: #"""
        [{"id":"member-1","display_name":"Robert","birth_date":"2019-01-01","is_deceased":\#(deceased),"journal_visibility":"private"}]
        """#))
        RecoveryURLProtocol.route("/immunizations", .init(body: doses))
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Robert").utf8))
        let session = Session(me: me, activeFamilyId: "family-1", selfMemberId: "member-1",
                              featureFlags: ["immunizations": true], role: "owner", flagResolution: .resolved)
        return DecimalFormHost(AnyView(ImmunizationsScreen(
            repo: fixture.repository, session: session, preselectMemberId: "member-1", onMarkOnboarding: onMark)))
    }

    private func has(_ host: DecimalFormHost<AnyView>, _ text: String) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) }
    }

    func testSomeoneWhoHasDiedShowsRecordedDosesAndNoSchedule() async throws {
        let host = try open(deceased: true, doses: #"[{"id":"d1","member_id":"member-1","vaccine_code":"hepb","dose_number":1,"given_on":"2019-01-02"}]"#)
        defer { host.close() }
        try await host.waitFor { self.has(host, "Robert has died.") && self.has(host, "Hepatitis B · dose 1") }
        for gone in ["Overdue", "Due now", "Upcoming", "Needs attention", "Full schedule", "as given", "Next:", "general routine guide"] {
            XCTAssertFalse(has(host, gone), gone)
        }
    }

    func testAScheduledDoseSaysWhenItIsDueAndARecordedOneWhoGaveIt() async throws {
        let host = try open(deceased: false, doses: #"[{"id":"d1","member_id":"member-1","vaccine_code":"hepb","dose_number":1,"given_on":"2019-01-02","provider":"City Clinic","lot":"A12","site":"left arm"}]"#)
        defer { host.close() }
        let due = fmtDate("2019-02-01")
        try await host.waitFor { self.has(host, "Next: Hepatitis B dose 2, due \(due)") }
        XCTAssertTrue(has(host, "1–2 months · due \(due)"))
        XCTAssertTrue(has(host, "City Clinic · lot A12 · left arm"))
    }

    func testSomeoneWhoHasDiedIsNeverOfferedTheFirstRunCard() async throws {
        let host = try open(deceased: true, doses: "[]")
        defer { host.close() }
        try await host.waitFor { self.has(host, "Robert has died.") && self.has(host, "No doses recorded yet.") }
        XCTAssertFalse(has(host, "Skip for now"))
    }

    func testSkippingShowsTheScheduleEvenWhenTheAnswerCannotBeSaved() async throws {
        var marked: [String] = []
        // The session never learns of the answer, as when it is given offline.
        let host = try open(deceased: false, doses: "[]") { marked.append($0) }
        defer { host.close() }
        try await host.waitFor { self.has(host, "Skip for now") }
        try await host.activate("Skip for now")
        try await host.waitFor { self.has(host, "Full schedule") && !self.has(host, "Skip for now") }
        XCTAssertEqual(marked, ["skipped"])
    }

    func testTheFirstRunCardOpensTheRecordForm() async throws {
        var marked: [String] = []
        let host = try open(deceased: false, doses: "[]") { marked.append($0) }
        defer { host.close() }
        try await host.waitFor { self.has(host, "Skip for now") }
        XCTAssertFalse(has(host, "Full schedule"))
        try await host.activate("Record a dose")
        try await host.waitFor { self.has(host, "Full schedule") && self.has(host, "Record dose") }
        XCTAssertEqual(marked, ["done"])
    }
}
