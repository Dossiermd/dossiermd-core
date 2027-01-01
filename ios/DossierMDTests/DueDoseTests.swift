import SwiftUI
import XCTest
@testable import DossierMD

// TWIN: Android ui/DueDoseSheetTest.kt.
final class DueDoseTests: XCTestCase {
    private func item(_ id: String = "x", member: String = "m") -> SupplementOut {
        let json = #"{"id":"\#(id)","member_id":"\#(member)","name":"X","kind":"medication","active":true,"dose":10,"dose_unit":"mg","schedule":{"pattern":"daily","slots":[{"time":"08:00"},{"time":"20:00"}],"remind":true,"tz":"UTC"}}"#
        return try! JSONDecoder().decode(SupplementOut.self, from: Data(json.utf8))
    }
    private func note(_ id: String, _ day: String, _ time: String, member: String = "m") -> NotificationOut {
        NotificationOut(id: id, member_id: member, due_on: day, event_type: "supplement", supplement_id: "x", scheduled_time: time)
    }
    private let now = ISO8601DateFormatter().date(from: "2026-12-23T21:00:00Z")!

    func testTheRowAnswersTodaysEarliestOpenReminder() {
        let doses = dueDoses("m", [item()], [note("late", "2026-12-23", "20:00"), note("old", "2026-12-22", "20:00"),
            note("first", "2026-12-23", "08:00"), note("other", "2026-12-23", "07:00", member: "n")])
        XCTAssertEqual(doses.map(\.id), ["old", "first", "late"])
        XCTAssertEqual(openReminder(item(), doses, now: now)?.id, "first")
    }

    func testYesterdaysDoseIsFiledOnItsOwnDayWithoutAMadeUpTime() {
        let body = DueDose(item: item(), note: note("old", "2026-12-22", "20:00")).intake(now: now)
        XCTAssertEqual(body.taken_on, "2026-12-22")
        XCTAssertNil(body.taken_at)
        XCTAssertEqual([body.reminder_time, body.reminder_on], ["20:00", "2026-12-22"])
    }

    func testOnlyAChangedDoseIsRecorded() {
        let due = DueDose(item: item(), note: note("first", "2026-12-23", "08:00"))
        XCTAssertNil(due.intake(now: now, dose: "10 mg").dose)
        XCTAssertNil(due.intake(now: now, dose: " ").dose)
        XCTAssertEqual(due.intake(now: now, dose: " 5 mg ").dose, "5 mg")
        XCTAssertNil(due.intake(now: now).taken_on)
        XCTAssertEqual(due.intake(now: now).taken_at, "2026-12-23T21:00:00Z")
    }

    func testASkippedDoseIsNeitherTakenNorDueAndCountsAsNotTaken() throws {
        var body = DueDose(item: item(), note: note("first", "2026-12-23", "08:00")).intake(now: now)
        body.status = "skipped"
        let json = try XCTUnwrap(String(data: JSONEncoder().encode(body), encoding: .utf8))
        XCTAssertTrue(json.contains(#""status":"skipped""#))
        // A queued one is projected as skipped too.
        let write = OfflineQueue.PendingWrite(idempotencyKey: "key-0001", kind: "supplement_intake", familyId: "f",
            pathSuffix: "supplements/x/log", bodyJson: json, capturedAtEpochMs: 0)
        let queued = try XCTUnwrap(projectIntakes([], [write], [item()], "f", "2026-12-23").first)
        XCTAssertFalse(queued.isTaken)
        // The day counts as missed.
        XCTAssertEqual(intakeLevelOf(item(), [queued], "2026-12-24")("2026-12-23"), intakeLevelOf(item(), [], "2026-12-24")("2026-12-23"))
        var today = item(); today.doses_today = 1; today.skipped_today = 1
        XCTAssertEqual(today.answeredToday, 2)
    }

    func testATappedDoseNoticeCarriesItsPersonAndNoRoute() {
        let info = notificationUserInfo(note("first", "2026-12-23", "08:00"), familyId: "f")
        XCTAssertNil(info["route"])
        XCTAssertEqual([info["family_id"], info["member_id"]], ["f", "m"])
    }

    /// A refused "Remind me in an hour" says so and keeps the sheet; only one that was set is announced.
    @MainActor
    func testOnlyAReminderThatWasSetIsAnnounced() async throws {
        let tokens = TokenStore()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        defer { tokens.clear(); RepoStubURLProtocol.reset(); OfflineState.shared.toast = nil }
        let notes = String(decoding: try JSONEncoder().encode([note("n1", today(), "08:00")]), as: UTF8.self)
        let items = #"[{"id":"x","member_id":"m","name":"X","kind":"medication","active":true,"schedule":{"pattern":"daily","slots":[{"time":"08:00"}],"remind":true,"tz":"UTC"}}]"#
        for status in [404, 409, 204] {
            OfflineState.shared.toast = nil
            RepoStubURLProtocol.reset()
            RepoStubURLProtocol.respond { request in
                let path = request.url?.path ?? ""
                if path.hasSuffix("/snooze") {
                    return .init(status: status, contentType: "application/json", body: status == 204 ? "" : #"{"detail":"Not now"}"#)
                }
                let body = path.hasSuffix("/notifications") ? notes : path.hasSuffix("/supplements") ? items : "[]"
                return .init(status: 200, contentType: "application/json", body: body)
            }
            let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
            let session = Session(me: Me(id: "user-1", email: "fixture@example.com", display_name: "Maya"),
                                  activeFamilyId: "f", selfMemberId: "m", role: "owner", flagResolution: .resolved)
            var dismissed = false
            let host = DecimalFormHost(DueDoseSheet(
                repo: DossierMDRepository(api: api, rawApi: api, tokens: tokens), session: session,
                target: DueDoseTarget(familyId: "f", memberId: "m"), memberName: nil,
                onOpenItem: { _ in }, onDismiss: { dismissed = true }))
            defer { host.close() }
            func says(_ text: String) -> Bool { host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains(text) } }
            try await host.waitFor { says("Remind me in an hour") }
            try await host.activate("Remind me in an hour")
            if status == 204 {
                try await host.waitFor { dismissed }
                XCTAssertEqual(OfflineState.shared.toast, "You'll be reminded about X in an hour.")
            } else {
                try await host.waitFor { says("Try again") }
                XCTAssertFalse(dismissed, "\(status)")
                XCTAssertNil(OfflineState.shared.toast, "\(status)")
            }
        }
    }
}
