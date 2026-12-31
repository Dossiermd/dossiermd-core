import SwiftUI
import XCTest
@testable import DossierMD

/// "Add reminder" asks what it is for. TWIN: web AddReminderDialog.test.tsx ↔ Android AddReminderDialogTest.kt.
@MainActor final class AddReminderDialogTests: XCTestCase {
    private let tokens = TokenStore()
    private let session = Session(me: Me(id: "user-1", email: "fixture@example.com", display_name: "Maya"),
                                  activeFamilyId: "family-1", selfMemberId: "mem-1",
                                  featureFlags: ["medications": true, "supplements": true, "sleep": true], role: "owner", flagResolution: .resolved)
    private let people = #"[{"id":"mem-1","display_name":"Maya","is_self":true,"journal_visibility":"private"},{"id":"mem-2","display_name":"Tom","journal_visibility":"private"}]"#

    override func setUp() async throws {
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        RepoStubURLProtocol.reset()
        RepoStubURLProtocol.respond { [people] request in
            let path = request.url?.path ?? ""
            let body: String
            if path.hasSuffix("/members") { body = people }
            else if path.hasSuffix("/supplements") {
                body = #"[{"id":"s1","member_id":"mem-2","kind":"medication","name":"Metformin","frequency":"daily","active":true}]"#
            } else if path.hasSuffix("/events") && request.httpMethod == "POST" {
                body = #"{"id":"e1","member_id":"mem-2","event_type":"other","title":"Water filter","scheduled_for":"2026-06-22","status":"scheduled"}"#
            } else { body = path.hasSuffix("/usage") ? "{}" : "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }
    override func tearDown() async throws {
        ActivePerson.shared.memberId = nil
        CreateSubmitStore.shared.clearAll()
        tokens.clear()
        RepoStubURLProtocol.reset()
    }

    private func repo() -> DossierMDRepository {
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        return DossierMDRepository(api: api, rawApi: api, tokens: tokens)
    }
    private func says<V: View>(_ host: DecimalFormHost<V>, _ text: String) -> Bool {
        host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) }
    }
    private func chooser(onEvent: @escaping (String, ReminderKind) -> Void = { _, _ in }) throws -> AddReminderDialog {
        AddReminderDialog(repo: repo(), session: session,
                          members: try JSONDecoder().decode([MemberDto].self, from: Data(people.utf8)),
                          defaultMemberId: "mem-1", onEvent: onEvent, onRegimenSaved: {}, onDismiss: {})
    }
    private let medication = "Medication, Set when each dose is due"

    func testEachChoiceKeepsThePerson() async throws {
        var chosen: [String] = []
        let host = DecimalFormHost(try chooser { chosen.append("\($0) \($1.eventType)") })
        defer { host.close() }
        try await host.activate("Tom")
        try await host.activate("Appointment, A visit, test or vaccination")
        try await host.activate("Measurement, Log a reading, such as weight")
        try await host.activate("Sleep, Log how you slept")
        try await host.activate("Custom, Anything else, in your own words")
        XCTAssertEqual(chosen, ["mem-2 appointment", "mem-2 measurement", "mem-2 sleep", "mem-2 other"])
    }

    func testACustomReminderRepeatsDailyFromTheRemindersScreen() async throws {
        let host = DecimalFormHost(RemindersScreen(repo: repo(), session: session), inScene: true)
        defer { host.close() }
        try await host.waitFor { !RepoStubURLProtocol.requests(pathSuffix: "/members").isEmpty }
        try await host.activate("Add reminder")
        try await host.activate("Tom")
        try await host.activate("Custom, Anything else, in your own words")
        try await host.waitFor { self.says(host, "Without a time, it shows all day.") }
        XCTAssertFalse(says(host, "Remind days before"))
        try await host.reveal("Title")
        try await host.paste("Water filter", into: host.field("Title"))
        try await host.activate("Save")
        try await host.waitFor { !RepoStubURLProtocol.requests(pathSuffix: "/events", method: "POST").isEmpty }
        let sent = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/events", method: "POST").first?.body)
        let body = try JSONDecoder().decode(EventCreate.self, from: sent)
        XCTAssertEqual(body.member_id, "mem-2")
        XCTAssertEqual(body.event_type, "other")
        XCTAssertEqual(body.is_reminder, true)
        XCTAssertEqual(body.scheduled_for, today())
        XCTAssertEqual(body.recurrence_interval, 1)
        XCTAssertEqual(body.recurrence_unit, "day")
        XCTAssertEqual(body.reminder_days_before, 0)
    }

    func testASleepReminderStartsAtBedtimeEveryDay() async throws {
        var saved: EventCreate?
        let host = DecimalFormHost(AddEventDialog(
            members: try JSONDecoder().decode([MemberDto].self, from: Data(people.utf8)),
            defaultMemberId: "mem-2", onDismiss: {}, onSave: { body, _ in saved = body }, defaultType: "sleep", tokens: tokens))
        defer { host.close() }
        try await host.waitFor { self.says(host, "Add a reminder") }
        try await host.activate("Save")
        try await host.waitFor { saved != nil }
        XCTAssertEqual(saved?.event_type, "sleep")
        XCTAssertEqual(saved?.title, "Log your sleep")
        XCTAssertEqual(saved?.scheduled_time, "22:00")
        XCTAssertEqual(saved?.recurrence_unit, "day")
        XCTAssertEqual(saved?.recurrence_interval, 1)
        XCTAssertEqual(saved?.reminder_days_before, 0)
    }

    func testASupplementIsChosenFromItsOwnList() async throws {
        let host = DecimalFormHost(try chooser())
        defer { host.close() }
        try await host.activate("Supplement, Set when to take it")
        try await host.waitFor { self.says(host, "Which supplement?") && self.says(host, "Add supplement") }
        // The page shows before its list has been asked for.
        try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/supplements").contains {
            $0.request.url?.query?.contains("kind=supplement") == true
        } }
        XCTAssertFalse(RepoStubURLProtocol.requests.contains { $0.request.httpMethod == "POST" })
    }

    func testAnAppointmentIsNotAReminder() async throws {
        var saved: EventCreate?
        let host = DecimalFormHost(AddEventDialog(
            members: try JSONDecoder().decode([MemberDto].self, from: Data(people.utf8)),
            defaultMemberId: "mem-2", onDismiss: {}, onSave: { body, _ in saved = body }, tokens: tokens))
        defer { host.close() }
        try await host.waitFor { self.says(host, "Add event") }
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Medication" })
        try await host.reveal("Title")
        try await host.paste("Eye test", into: host.field("Title"))
        try await host.activate("Save")
        try await host.waitFor { saved != nil }
        XCTAssertEqual(saved?.event_type, "appointment")
        XCTAssertNil(saved?.is_reminder)
        XCTAssertNil(saved?.recurrence_interval)
    }

    func testAMedicationOpensItsOwnScheduleAndMakesNoEvent() async throws {
        let host = DecimalFormHost(try chooser())
        defer { host.close() }
        try await host.activate("Tom")
        try await host.activate(medication)
        try await host.waitFor { self.says(host, "These are Tom’s.") && self.says(host, "Metformin") }
        let row = try XCTUnwrap(host.accessibleObjects.compactMap(\.accessibilityLabel).first { $0.hasPrefix("Metformin, ") })
        try await host.activate(row)
        try await host.waitFor { self.says(host, "Edit medication") }
        XCTAssertFalse(RepoStubURLProtocol.requests.contains { $0.request.httpMethod == "POST" })
    }

    func testAFailedMedicationReadIsNotAnEmptyList() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "application/json", body: "{}") }
        let host = DecimalFormHost(try chooser())
        defer { host.close() }
        try await host.activate(medication)
        try await host.waitFor { self.says(host, "Couldn’t load medications.") && self.says(host, "Try again") }
        XCTAssertFalse(says(host, "No medications yet."))
    }
}
