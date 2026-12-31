import SwiftUI
import XCTest
@testable import DossierMD

/// Turning a reminder on or off in the list, and when the page may say there are none.
/// TWIN: web ReminderSchedules.test.tsx ↔ Android ReminderSwitchTest.kt.
@MainActor final class ReminderSwitchTests: XCTestCase {
    private let tokens = TokenStore()
    private func session(_ role: String = "owner") -> Session {
        Session(me: Me(id: "user-1", email: "fixture@example.com", display_name: "Maya"),
                activeFamilyId: "family-1", selfMemberId: "mem-1",
                featureFlags: ["medications": true, "supplements": true, "treatments": true], role: role, flagResolution: .resolved)
    }
    private let event = #"[{"id":"e1","member_id":"mem-1","event_type":"measurement","title":"Weigh in","scheduled_for":"2099-09-08","status":"scheduled","remind":false}]"#
    private let dose = #"[{"id":"s1","member_id":"mem-1","kind":"supplement","name":"Vitamin D","frequency":"daily","active":true,"reminder_times":["08:00"],"schedule":{"pattern":"daily","every":1,"anchor_date":"2026-09-01","slots":[{"time":"08:00"}],"remind":true,"tz":"Europe/Zurich"}}]"#

    override func setUp() async throws { try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh")) }
    override func tearDown() async throws { tokens.clear(); RepoStubURLProtocol.reset() }

    private func screen(role: String = "owner", events: String = "[]", supplements: String = "[]", courses: String = "[]", failing: String? = nil,
                        patchStatus: Int = 200) -> DecimalFormHost<RemindersScreen> {
        RepoStubURLProtocol.reset()
        RepoStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            if request.httpMethod == "PATCH" {
                return .init(status: patchStatus, contentType: "application/json",
                             body: patchStatus == 200 ? (path.contains("/supplements/") ? String(supplements.dropFirst().dropLast()) : "{}") : #"{"detail":"Not now"}"#)
            }
            if let failing, path.hasSuffix(failing) { return .init(status: 503, contentType: "application/json", body: "{}") }
            let body = path.hasSuffix("/members") ? #"[{"id":"mem-1","display_name":"Maya","is_self":true}]"#
                : path.hasSuffix("/events") ? events
                : path.hasSuffix("/supplements") ? supplements
                : path.hasSuffix("/treatment-cycles") ? courses
                : path.hasSuffix("/usage") ? "{}" : "[]"
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        return DecimalFormHost(RemindersScreen(repo: DossierMDRepository(api: api, rawApi: api, tokens: tokens), session: session(role)))
    }
    private func says<V: View>(_ host: DecimalFormHost<V>, _ text: String) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) }
    }
    private func patches() -> [String] {
        RepoStubURLProtocol.requests.filter { $0.request.httpMethod == "PATCH" }
            .compactMap { $0.body.map { String(decoding: $0, as: UTF8.self) } }
    }

    func testAnOffReminderIsListedAndTurnsOn() async throws {
        let host = screen(events: event)
        defer { host.close() }
        try await host.waitFor { self.says(host, "Remind about Weigh in") }
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/events").contains {
            $0.request.url?.query?.contains("include_off=true") == true
        })
        XCTAssertFalse(says(host, "No reminders set up."))
        try await host.toggle("Remind about Weigh in")
        try await host.waitFor { !self.patches().isEmpty }
        XCTAssertEqual(patches(), [#"{"remind":true}"#])
    }

    func testADoseReminderTurnsOffInItsOwnSchedule() async throws {
        let host = screen(supplements: dose)
        defer { host.close() }
        try await host.waitFor { self.says(host, "Remind about Vitamin D") }
        try await host.toggle("Remind about Vitamin D")
        try await host.waitFor { !self.patches().isEmpty }
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(patches()[0].utf8)) as? [String: Any])
        let schedule = try XCTUnwrap(body["schedule"] as? [String: Any])
        XCTAssertEqual(schedule["remind"] as? Bool, false)
        XCTAssertEqual((schedule["slots"] as? [[String: Any]])?.first?["time"] as? String, "08:00")
    }

    func testACourseTheServerCantRemindAboutHasNoSwitch() async throws {
        let host = screen(courses: #"[{"id":"t1","member_id":"mem-1","started_on":"2026-01-01","cycle_length_days":21,"status":"paused","regimen":"Infusion course"},{"id":"t2","member_id":"mem-1","started_on":"2020-01-01","cycle_length_days":21,"cycles_planned":2,"status":"active","regimen":"Past course"}]"#)
        defer { host.close() }
        try await host.waitFor { self.says(host, "Paused") && self.says(host, "No upcoming day") }
        XCTAssertFalse(says(host, "Remind about"))
    }

    func testAnOffSleepReminderIsTurnedOnFromItsCard() async throws {
        let off = try JSONDecoder().decode([EventOut].self, from: Data(event.utf8))
        var turned: [String] = []
        let host = DecimalFormHost(SleepReminderCard(existing: off, write: nil, onCreate: { _ in }, onClear: { _ in },
                                                     onTurnOn: { turned.append($0.id) }, memberId: "mem-1"))
        defer { host.close() }
        try await host.waitFor { self.says(host, "Turn on") }
        try await host.activate("Turn on")
        XCTAssertEqual(turned, ["e1"])
    }

    func testARefusedChangeSaysSo() async throws {
        let host = screen(events: event, patchStatus: 422)
        defer { host.close() }
        try await host.waitFor { self.says(host, "Remind about Weigh in") }
        try await host.toggle("Remind about Weigh in")
        try await host.waitFor { self.says(host, "Weigh in: ") }
    }

    func testAViewerSeesTheStateAndNoSwitch() async throws {
        let host = screen(role: "viewer", events: event)
        defer { host.close() }
        try await host.waitFor { self.says(host, "Weigh in") }
        XCTAssertFalse(says(host, "Remind about"))
        XCTAssertTrue(says(host, "Off"))
    }

    func testNoRemindersOnlyWhenEveryListWasRead() async throws {
        let empty = screen()
        try await empty.waitFor { self.says(empty, "No reminders set up.") }
        empty.close()
        for (path, message) in [("/supplements", "Dose schedules couldn't be loaded."),
                                ("/treatment-cycles", "Treatment reminders couldn't be loaded."),
                                ("/events", "Couldn't load this list.")] {
            let host = screen(failing: path)
            defer { host.close() }
            try await host.waitFor { self.says(host, message) && self.says(host, "Try again") }
            XCTAssertFalse(says(host, "No reminders set up."), path)
        }
    }
}
