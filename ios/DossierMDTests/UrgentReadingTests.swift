import SwiftUI
import XCTest
@testable import DossierMD

// Twins: web urgentReading.test.ts ↔ Android UrgentReadingTest.kt, the same fixture. The view tests
// pair with Android TodayScreenTest.kt.
@MainActor final class UrgentReadingTests: XCTestCase {
    private struct Fixture: Decodable {
        struct Copy: Decodable { let trigger: String; let glucose_unit: String; let text: String? }
        struct Fresh: Decodable { let id: String; let observed_at: String; let now: String; let fresh: Bool }
        struct Evidence: Decodable {
            let id: String; let trigger: String; let value: Double; let value2: Double?; let glucose_unit: String; let text: String
        }
        struct Summary: Decodable { let member_id: String; let complete: Bool; let trigger: String?; let observed_at: String? }
        struct Prompts: Decodable { let now: String; let eligible: [String]; let summaries: [Summary]; let expected: [String] }
        let max_age_hours: Int
        let copy: [Copy]
        let check_failed: String
        let fresh: [Fresh]
        let evidence: [Evidence]
        let prompts: Prompts
    }

    private func load() throws -> Fixture {
        let url = try XCTUnwrap(Bundle(for: UrgentReadingTests.self).url(forResource: "urgent_reading_v1", withExtension: "json"))
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
    }

    private func urgency(_ trigger: String, at: String = "2026-12-20T07:00:00Z", _ value: Double = 2.5, _ value2: Double? = nil) -> MeasurementUrgencyOut {
        var u = MeasurementUrgencyOut(observation_id: "m", observed_at: at, trigger: trigger)
        u.value = value
        u.value2 = value2
        return u
    }

    func testTheAgeLimitTheFailureLineAndEveryWording() throws {
        let fixture = try load()
        XCTAssertEqual(URGENT_MAX_AGE_HOURS, fixture.max_age_hours)
        XCTAssertEqual(URGENT_CHECK_FAILED, fixture.check_failed)
        XCTAssertFalse(fixture.copy.isEmpty)
        for row in fixture.copy {
            XCTAssertEqual(urgentReadingCopy(row.trigger, glucoseUnit: row.glucose_unit), row.text)
        }
    }

    func testAReadingPromptsFor48Hours() throws {
        let rows = try load().fresh
        XCTAssertFalse(rows.isEmpty)
        for row in rows {
            XCTAssertEqual(urgentReadingIsFresh(row.observed_at, nowMs: measuredMillis(row.now)), row.fresh, row.id)
        }
    }

    func testTheEvidenceNeverContradictsTheLimit() throws {
        let rows = try load().evidence
        XCTAssertFalse(rows.isEmpty)
        for row in rows {
            XCTAssertEqual(urgentEvidence(urgency(row.trigger, row.value, row.value2), glucoseUnit: row.glucose_unit, at: "WHEN"),
                           row.text, row.id)
        }
    }

    func testOnlyLivingPeoplesFreshCompleteKnownPromptsNewestFirst() throws {
        let prompts = try load().prompts
        let summaries = prompts.summaries.map { row -> SeriesSummaryOut in
            var s = SeriesSummaryOut(metric_type: "blood_glucose")
            s.member_id = row.member_id
            s.complete = row.complete
            s.urgency = row.trigger.map { urgency($0, at: row.observed_at ?? "") }
            return s
        }
        XCTAssertEqual(urgentPrompts(summaries, eligible: Set(prompts.eligible), nowMs: measuredMillis(prompts.now)).map(\.id),
                       prompts.expected)
    }

    // MARK: - The card on Me and the family dashboard

    private var fixture: VMFixture!
    private var opened: [String] = []

    override func setUp() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        RecoveryURLProtocol.route("/members", .init(body: #"""
        [{"id":"ana","display_name":"Ana","journal_visibility":"private"},
         {"id":"ben","display_name":"Ben","is_deceased":true,"journal_visibility":"private"}]
        """#))
    }

    override func tearDown() async throws {
        fixture?.tearDown()
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
    }

    private func summary(_ member: String) -> String {
        let urgency = #"{"observation_id":"m","observed_at":"2026-12-20T07:00:00Z","trigger":"glucose_very_low","value":2.5}"#
        return #"{"metric_type":"blood_glucose","member_id":"\#(member)","complete":true,"urgency":\#(urgency)}"#
    }

    private func host() -> DecimalFormHost<AnyView> {
        DecimalFormHost(AnyView(ScreenColumn("Me", eyebrow: "Today") {
            UrgentReadings(
                repo: self.fixture.repository, familyId: "family-1", country: "US",
                now: { Date(timeIntervalSince1970: Double(measuredMillis("2026-12-20T08:00:00Z")) / 1000) },
                onOpen: { self.opened.append($0) }
            )
        }))
    }

    private func has(_ host: DecimalFormHost<AnyView>, _ text: String) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) }
    }

    /// One answer per check: a check asks for blood pressure and for glucose, in either order.
    private func answer(_ checks: String?...) {
        func reply(_ body: String?) -> RecoveryURLProtocol.Reply {
            body.map { .init(body: "[\($0)]") } ?? .init(status: 500, body: #"{"detail":"x"}"#)
        }
        let r = checks.flatMap { [reply($0), reply($0 == nil ? nil : "")] }
        switch r.count {
        case 2: RecoveryURLProtocol.route("/measurements/summary", r[0], r[1])
        default: RecoveryURLProtocol.route("/measurements/summary", r[0], r[1], r[2], r[3])
        }
    }

    func testAnUrgentReadingNamesThePersonAndOpensTheirChart() async throws {
        answer("\(summary("ana")),\(summary("ben"))")
        let host = host()
        defer { host.close() }
        try await host.waitFor {
            self.has(host, "Very low reading (54 mg/dL or below). If you feel unwell, get medical help.") && self.has(host, "latest 45 mg/dL")
        }
        XCTAssertFalse(has(host, "Ben"), "someone who has died is never prompted about")
        try await host.activate("See the chart for Ana")
        XCTAssertEqual(opened, ["measurements/ana?metric=blood_glucose"])
        XCTAssertEqual(pendingNavDestination(opened.first), opened.first)
    }

    func testASavedReadingIsCheckedAtOnceAndANormalOneClearsThePrompt() async throws {
        answer(summary("ana"), "")
        let host = host()
        defer { host.close() }
        try await host.waitFor { self.has(host, "Very low reading") }
        applyMainShellRealtimeResource("measurements", notifications: {}, reloadSession: {}, measurements: {})
        try await host.waitFor { !self.has(host, "Very low reading") }
        XCTAssertFalse(has(host, URGENT_CHECK_FAILED))
    }

    func testAFailedRecheckKeepsThePromptItCouldNotReplace() async throws {
        answer(summary("ana"), nil)
        let host = host()
        defer { host.close() }
        try await host.waitFor { self.has(host, "Very low reading") }
        MeasurementsRefresh.shared.bump()
        try await host.waitFor { self.has(host, URGENT_CHECK_FAILED) }
        XCTAssertTrue(has(host, "Very low reading"))
    }

    func testAFailedCheckSaysSoAndTriesAgain() async throws {
        answer(nil, summary("ana"))
        let host = host()
        defer { host.close() }
        try await host.waitFor { self.has(host, URGENT_CHECK_FAILED) }
        try await host.activate("Try again")
        try await host.waitFor { self.has(host, "Very low reading") && !self.has(host, URGENT_CHECK_FAILED) }
    }
}
