import UserNotifications
import XCTest
@testable import DossierMD

/// Timed doses scheduled ahead: which ones, and what each poll does with them.
final class DoseNoticesTests: XCTestCase {
    // 2026-12-22 is a Tuesday. 07:00 in Zurich is 06:00 UTC.
    private static func at(_ iso: String) -> Date { ISO8601DateFormatter().date(from: iso)! }
    private let morning = DoseNoticesTests.at("2026-12-22T06:00:00Z")

    private func item(_ id: String = "s", times: [String] = ["08:00"], slots: [String?]? = nil, today: Int = 0,
                      extra: [String: Any] = [:], schedule: [String: Any] = [:]) -> SupplementOut {
        var plan: [String: Any] = ["pattern": "daily", "every": 1, "remind": true, "tz": "Europe/Zurich",
                                   "anchor_date": "2026-01-01",
                                   "slots": (slots ?? times).map { $0.map { ["time": $0] } ?? [:] as [String: String] }]
        plan.merge(schedule) { _, new in new }
        var json: [String: Any] = ["id": id, "member_id": "m", "kind": "medication", "active": true, "name": "Metformin",
                                   "started_on": "2026-01-01", "reminder_times": times, "doses_today": today, "schedule": plan]
        json.merge(extra) { _, new in new }
        return try! JSONDecoder().decode(SupplementOut.self, from: JSONSerialization.data(withJSONObject: json))
    }

    private func slots(_ items: [SupplementOut], living: [String: String] = ["m": "Ada"], now: Date? = nil) -> [DoseSlot] {
        let now = now ?? morning
        return upcomingDoseSlots(DoseRegimen(supplements: items, living: living), now: now, from: now)
    }

    private func row(_ id: String, _ day: String = "2026-12-22", _ time: String = "08:00", supplement: String = "s") -> NotificationOut {
        NotificationOut(id: id, member_name: "Ada", due_on: day, event_type: "supplement", supplement_id: supplement,
                        title: "Take Metformin", scheduled_for: day, scheduled_time: time)
    }

    // MARK: - which doses

    func testAWeekOfDosesSoonestFirstInTheSchedulesOwnZone() {
        let found = slots([item(times: ["20:00", "08:00"])])
        XCTAssertEqual(found.count, 14)
        XCTAssertEqual(found.prefix(3).map(\.id),
                       ["dose:s:2026-12-22:08:00", "dose:s:2026-12-22:20:00", "dose:s:2026-12-23:08:00"])
        XCTAssertEqual(found[0].at, Self.at("2026-12-22T07:00:00Z"))
        // The zone decides the day: in Auckland it is already 19:00.
        let auckland = slots([item(schedule: ["tz": "Pacific/Auckland"])])
        XCTAssertEqual(auckland.first?.id, "dose:s:2026-12-23:08:00")
        XCTAssertEqual(auckland.first?.at, Self.at("2026-12-22T19:00:00Z"))
    }

    func testClockChangeKeepsTheWallTime() {
        let found = slots([item()], now: Self.at("2026-03-27T12:00:00Z"))
        XCTAssertEqual(found.prefix(2).map(\.at), [Self.at("2026-03-28T07:00:00Z"), Self.at("2026-03-29T06:00:00Z")])
        XCTAssertEqual(found.map(\.day).prefix(3), ["2026-03-28", "2026-03-29", "2026-03-30"])
    }

    func testOnlyLiveItemsWithZonedReminders() {
        XCTAssertTrue(slots([item(schedule: ["remind": false])]).isEmpty, "reminders off")
        XCTAssertTrue(slots([item(schedule: ["tz": NSNull()])]).isEmpty, "no zone")
        XCTAssertTrue(slots([item(extra: ["active": false])]).isEmpty, "paused")
        XCTAssertTrue(slots([item(extra: ["course_complete": true])]).isEmpty, "finished")
        XCTAssertTrue(slots([item(times: [], slots: ["08:00"])]).isEmpty, "its reminder was deleted in the calendar")
        XCTAssertTrue(slots([item()], living: [:]).isEmpty, "a person who has died")
        XCTAssertEqual(slots([item(extra: ["ended_on": "2026-12-23"])]).map(\.day), ["2026-12-22", "2026-12-23"])
        XCTAssertEqual(slots([item(schedule: ["pattern": "weekdays", "weekdays": [3]])]).map(\.day), ["2026-12-24"])
    }

    func testLoggedDosesUseUpTodaysEarliestReminders() {
        XCTAssertEqual(slots([item(today: 1)]).first?.day, "2026-12-23")
        XCTAssertEqual(slots([item(times: ["08:00", "20:00"], today: 1)]).first?.id, "dose:s:2026-12-22:20:00")
        // One slot has no time: the logged dose may be that one, so both reminders stand.
        XCTAssertEqual(slots([item(times: ["08:00", "20:00"], slots: ["08:00", "20:00", nil], today: 1)]).first?.id,
                       "dose:s:2026-12-22:08:00")
    }

    func testNoMoreThanTheLimitAndNeverADoseTheFeedLists() {
        let many = slots((0..<20).map { item("s\($0)") })
        let kept = dosesToSchedule(many, listed: ["dose:s0:2026-12-22:08:00"], now: morning)
        XCTAssertEqual(kept.count, DOSE_NOTICE_LIMIT)
        XCTAssertLessThan(DOSE_NOTICE_LIMIT, 64)
        XCTAssertFalse(kept.contains { $0.id == "dose:s0:2026-12-22:08:00" })
        XCTAssertEqual(kept.last?.day, "2026-12-24", "the soonest are kept")
    }

    func testPrivateItemsAreNeverNamed() {
        XCTAssertEqual(doseReminderTitle(item()), "Take Metformin")
        XCTAssertEqual(doseReminderTitle(item(extra: ["exclude_from_processing": true])), "Medication reminder")
        XCTAssertEqual(doseReminderTitle(item(extra: ["exclude_from_processing": true, "kind": "supplement"])), "Supplement reminder")
    }

    func testTakenIsFiledOnTheNoticesDay() {
        let zone = TimeZone(identifier: "Europe/Zurich")!
        let past = takenIntake(dueOn: "2026-12-21", now: morning, zone: zone)
        XCTAssertEqual(past.taken_on, "2026-12-21")
        XCTAssertNil(past.taken_at, "when it was taken is not known")
        let today = takenIntake(dueOn: "2026-12-22", now: morning, zone: zone)
        XCTAssertEqual(today.taken_on, "2026-12-22")
        XCTAssertNotNil(today.taken_at)
        for dueOn in ["2026-12-23", nil] {
            let now = takenIntake(dueOn: dueOn, now: morning, zone: zone)
            XCTAssertNil(now.taken_on)
            XCTAssertNotNil(now.taken_at)
        }
    }

    // MARK: - what each poll does

    @MainActor
    private func fixture(_ items: [SupplementOut]) -> ReminderPollFixture {
        let f = ReminderPollFixture()
        addTeardownBlock { await f.close() }
        f.notes = []
        f.clock = morning
        f.regimen = DoseRegimen(supplements: items, living: ["m": "Ada"])
        return f
    }
    private let first = "dose:s:2026-12-22:08:00"

    @MainActor
    func testScheduledNoticeReadsAndActsLikeTheFeeds() async throws {
        let f = fixture([item()])
        await f.start().value
        XCTAssertEqual(f.pendingIds.count, 7)
        let request = try XCTUnwrap(f.fake.pendingRequests.first { $0.identifier == first })
        let stamp = try XCTUnwrap(f.publication.capture()).requestOwnerStamp
        let feed = Reminders.notificationRequest(row("n1"), familyId: "family-1", lockArmed: false, ownerStamp: stamp)
        XCTAssertEqual(request.content.title, feed.content.title)
        XCTAssertEqual(request.content.body, feed.content.body)
        XCTAssertEqual(request.content.categoryIdentifier, Reminders.supplementCategoryId)
        XCTAssertEqual(request.content.userInfo as NSDictionary, feed.content.userInfo as NSDictionary)
        XCTAssertEqual(request.content.userInfo["due_on"] as? String, "2026-12-22")
        let trigger = try XCTUnwrap(request.trigger as? UNCalendarNotificationTrigger)
        XCTAssertFalse(trigger.repeats)
        XCTAssertEqual(trigger.dateComponents.date, Self.at("2026-12-22T07:00:00Z"))
        await f.start().value
        XCTAssertEqual(f.addAttempts.count, 7, "an unchanged dose is not scheduled again")
    }

    @MainActor
    func testTheFeedNeverRepeatsAShownDose() async {
        let f = fixture([item()])
        await f.start().value
        f.fake.fire(first)
        f.fake.dismiss(first)
        f.clock = Self.at("2026-12-22T07:06:00Z")
        f.notes = [row("n1")]
        await f.start().value
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertFalse(f.addAttempts.contains("n1"))
        XCTAssertTrue(f.tokens.shownNotificationIds().contains("n1"))
    }

    @MainActor
    func testARowListedEarlyReplacesThePendingNotice() async {
        let f = fixture([item()])
        await f.start().value
        f.notes = [row("n1")] // The server's clock is ahead of this phone's.
        await f.start().value
        XCTAssertEqual(f.deliveredIds, ["n1"])
        XCTAssertFalse(f.pendingIds.contains(first))
        await f.start().value
        XCTAssertFalse(f.pendingIds.contains(first), "still listed, so not scheduled again")
    }

    @MainActor
    func testLoggingEarlyPausingOrDeletingTakesThePendingNoticesDown() async {
        let f = fixture([item()])
        await f.start().value
        f.regimen?.supplements = [item(today: 1)]
        await f.start().value
        XCTAssertFalse(f.pendingIds.contains(first))
        XCTAssertEqual(f.pendingIds.count, 6)
        f.regimen = nil
        await f.start().value
        XCTAssertEqual(f.pendingIds.count, 6, "an unreadable regimen changes nothing")
        f.regimen = DoseRegimen(supplements: [], living: [:])
        await f.start().value
        XCTAssertTrue(f.pendingIds.isEmpty)
        XCTAssertTrue(f.tokens.scheduledDoses().isEmpty)
    }

    @MainActor
    func testStaleDoseNoticesLeaveTheScreen() async {
        let f = fixture([item()])
        f.notes = [row("fed", supplement: "other"), ReminderPollFixture.note("appointment")]
        await f.start().value
        f.fake.fire(first)
        f.clock = Self.at("2026-12-22T07:04:00Z")
        f.notes = []
        await f.start().value
        XCTAssertEqual(f.deliveredIds, [first, "appointment"],
                       "the server may not list the new dose yet; other reminders are not this rule's")
        f.regimen?.supplements = [item(today: 1)]
        await f.start().value
        XCTAssertEqual(f.deliveredIds, ["appointment"], "logged elsewhere")
    }

    @MainActor
    func testEverySessionEndTakesThePendingDosesDown() async {
        for exit in [Exit.signOut, .familySwitch, .duress] {
            let f = fixture([item()])
            await f.start().value
            XCTAssertFalse(f.pendingIds.isEmpty)
            await f.begin(exit).finish()
            XCTAssertTrue(f.pendingIds.isEmpty, "\(exit)")
            XCTAssertTrue(f.tokens.scheduledDoses().isEmpty)
            await f.close()
        }
    }

    @MainActor
    func testAppLockKeepsOnlyNeutralDosesAndASessionEndRemovesThem() async throws {
        let f = fixture([item()])
        await f.start().value
        // Named notices never outlive the unlocked app.
        await f.publication.retire(keepingNeutralDoses: true).finish()
        XCTAssertTrue(f.pendingIds.isEmpty)

        await f.adopt(userId: "user-1", familyId: "family-1")
        await f.start().value
        f.tokens.setMemoryTokens(f.tokens.accessToken(), f.tokens.refreshToken())
        try f.tokens.enablePinLock(PinLock.seal("246810", Data("sealed.refresh.token".utf8)), PinLock.sealFillerDuress())
        await f.neutralize()?.value // Arming the lock is enough; no poll has to follow.
        f.fake.seed(UNNotificationRequest(identifier: "on-screen", content: UNMutableNotificationContent(), trigger: nil))
        await f.publication.retire(keepingNeutralDoses: true).finish()
        XCTAssertEqual(f.pendingIds.count, 7)
        XCTAssertTrue(f.deliveredIds.isEmpty)
        for request in f.fake.pendingRequests {
            XCTAssertEqual(request.content.title, "DossierMD")
            XCTAssertEqual(request.content.body, "1 reminder due")
            XCTAssertEqual(request.content.categoryIdentifier, "", "a locked app can't log the dose")
            XCTAssertNotNil(request.content.sound)
        }
        _ = f.publication.retire()
        XCTAssertTrue(f.pendingIds.isEmpty)
        XCTAssertTrue(f.tokens.scheduledDoses().isEmpty)
    }

    @MainActor
    func testTakenStillWorksOnAnEarlierProcesssNotice() async throws {
        let f = fixture([item()])
        await f.start().value
        let request = try XCTUnwrap(f.fake.pendingRequests.first { $0.identifier == first })
        let restarted = TokenStore(reminderDelivery: f.fake.delivery)
        let api = ApiService(tokens: restarted, session: ReminderLifecycleURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: restarted)
        let publication = restarted.reminderPublication
        XCTAssertTrue(publication.bind(ReminderScope(userId: "user-1", familyId: "family-1"),
                                       identity: try XCTUnwrap(restarted.reminderIdentity())))
        await withCheckedContinuation { continuation in
            NotificationDelegate().handleTakenTap(request, familyId: "family-1", supplementId: "s", repository: repo) {
                continuation.resume()
            }
        }
        XCTAssertEqual(f.intakeRequests.count, 1)
        // The stub refuses the dose: the notice comes back as this process's own.
        let back = try XCTUnwrap(f.fake.deliveredRequests.first { $0.identifier == first })
        XCTAssertEqual(back.content.userInfo["mm_reminder_owner"] as? String, publication.capture()?.requestOwnerStamp)
        XCTAssertFalse(publication.isCurrent(publication.captureActionOwner(familyId: "family-1", ownerStamp: nil)))
        _ = publication.retire()
        let old = request.content.userInfo["mm_reminder_owner"] as? String
        XCTAssertFalse(publication.isCurrent(publication.captureActionOwner(familyId: "family-1", ownerStamp: old)))
    }
}
