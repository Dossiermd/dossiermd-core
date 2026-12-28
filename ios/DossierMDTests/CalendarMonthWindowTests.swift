import SwiftUI
import XCTest
@testable import DossierMD

/// Months older than the default event read (366 days). Twin: Android CalendarMonthWindowTest.kt.
@MainActor final class CalendarMonthWindowTests: XCTestCase {
    private let oldMonth = #"[{"id":"old","member_id":"mem-1","title":"Old visit","event_type":"appointment","status":"completed","scheduled_for":"2024-09-10"},{"id":"weekly","member_id":"mem-1","title":"Physio","event_type":"appointment","status":"scheduled","scheduled_for":"2024-09-03","recurrence_interval":1,"recurrence_unit":"week"}]"#

    func testWindowIsTheGridOnlyForMonthsTheDefaultReadMisses() throws {
        let today = try XCTUnwrap(LocalDate.parse("2026-09-09"))
        let cases: [(YearMonth, String?)] = [
            (YearMonth(year: 2024, month: 9), "2024-08-26 2024-10-06"),
            (YearMonth(year: 2025, month: 9), "2025-09-01 2025-10-12"),
            (YearMonth(year: 2025, month: 10), nil),
            (YearMonth(year: 2026, month: 9), nil),
            (YearMonth(year: 2030, month: 1), nil),
        ]
        for (month, expected) in cases {
            let window = calendarGridWindow(month, today)
            XCTAssertEqual(window.map { "\($0.start) \($0.end)" }, expected, "\(month)")
        }
    }

    private func has<V: View>(_ text: String, in host: DecimalFormHost<V>) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) }
    }

    /// A month that fails first says so; its retry then shows the events of two years ago.
    func testAMonthTwoYearsBackLoadsAfterARetry() async throws {
        let reply = RegimenRefreshReply(.init(status: 503, contentType: "application/json", body: #"{"detail":"unavailable"}"#))
        let tokens = TokenStore()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        RepoStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            let query = request.url?.query ?? ""
            if path.hasSuffix("/events"), query.contains("start=2024-08-26"), query.contains("end=2024-10-06") { return reply.get() }
            let body = path.hasSuffix("/members") ? #"[{"id":"mem-1","display_name":"Maya","is_self":true,"journal_visibility":"private"}]"#
                : path.hasSuffix("/usage") ? #"{"hide_past_reminders":true}"# : "[]"
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let session = Session(me: Me(id: "user-1", email: "fixture@example.com", display_name: "Maya", units: []),
                              activeFamilyId: "family-1", selfMemberId: "mem-1", role: "owner")
        let host = DecimalFormHost(CalendarScreen(
            repo: DossierMDRepository(api: api, rawApi: api, tokens: tokens), session: session,
            onOpenReminders: {}, today: try XCTUnwrap(LocalDate.parse("2026-09-09"))))
        defer { host.close(); tokens.clear(); RepoStubURLProtocol.reset() }
        try await host.waitFor { self.has("September 2026", in: host) }
        let agendaQuery = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/events").first?.request.url?.query)
        XCTAssertFalse(agendaQuery.contains("start="), "the agenda's read keeps the default window")
        for _ in 0..<24 { try await host.activate("Previous month") }
        try await host.waitFor { self.has("Couldn't load this month. Try again.", in: host) }
        XCTAssertTrue(has("\(fmtDate("2024-09-10")) — Couldn't load this month. Try again.", in: host),
                      "an unread day is not an empty one")
        reply.set(.init(status: 200, contentType: "application/json", body: oldMonth))
        try await host.activate("Retry month")
        // The weekly event stored on 3 September still repeats into the later weeks.
        try await host.waitFor {
            self.has("\(fmtDate("2024-09-10")) — 2 events", in: host)
                && self.has("\(fmtDate("2024-09-17")) — 1 event", in: host)
        }
        XCTAssertFalse(has("Couldn't load this month. Try again.", in: host))
    }
}
