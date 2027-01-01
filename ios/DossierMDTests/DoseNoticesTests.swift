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

    /// The calendar events the server keeps for an item: one per time, repeating as the schedule does.
    private static func reminders(_ item: SupplementOut) -> [EventOut] {
        let weekly = item.schedule?.pattern == "weekdays"
        return item.reminder_times.map { time in
            event(item.id, weekly ? "2026-12-17" : "2026-01-01", time, unit: weekly ? "week" : "day", weekdays: weekly ? "3" : nil)
        }
    }
    private static func event(_ supplement: String, _ day: String, _ time: String, unit: String = "day",
                              weekdays: String? = nil, status: String = "scheduled") -> EventOut {
        var json: [String: Any] = ["id": "e-\(supplement)-\(time)", "member_id": "m", "supplement_id": supplement,
                                   "event_type": "supplement", "scheduled_for": day, "scheduled_time": time, "status": status,
                                   "recurrence_interval": 1, "recurrence_unit": unit, "reminder_days_before": 0, "title": "Take it"]
        json["recurrence_weekdays"] = weekdays
        return try! JSONDecoder().decode(EventOut.self, from: JSONSerialization.data(withJSONObject: json))
    }

    private func slots(_ items: [SupplementOut], living: [String: String] = ["m": "Ada"], now: Date? = nil,
                       reminders: [EventOut]? = nil) -> [DoseSlot] {
        let now = now ?? morning
        let regimen = DoseRegimen(supplements: items, reminders: reminders ?? items.flatMap(Self.reminders), living: living)
        return upcomingDoseSlots(regimen, now: now, from: now)
    }

    private func queuedDose(_ body: String, supplement: String = "s", family: String = "family-1",
                            capturedAt: String = "2026-12-22T06:30:00Z") -> OfflineQueue.PendingWrite {
        OfflineQueue.PendingWrite(idempotencyKey: UUID().uuidString, kind: "supplement_intake", familyId: family,
                                  pathSuffix: "supplements/\(supplement)/log", bodyJson: body,
                                  capturedAtEpochMs: Int64(Self.at(capturedAt).timeIntervalSince1970 * 1000))
    }

    private func row(_ id: String, _ day: String = "2026-12-22", _ time: String = "08:00", supplement: String = "s") -> NotificationOut {
        NotificationOut(id: id, member_id: "m", member_name: "Ada", due_on: day, event_type: "supplement", supplement_id: supplement,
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

    func testTheCalendarDecidesTheDays() {
        // Today's 20:00 was cancelled: the server moved that reminder to tomorrow.
        let two = item(times: ["08:00", "20:00"])
        let cancelled = slots([two], reminders: [Self.event("s", "2026-12-22", "08:00"), Self.event("s", "2026-12-23", "20:00")])
        XCTAssertEqual(cancelled.prefix(3).map(\.id),
                       ["dose:s:2026-12-22:08:00", "dose:s:2026-12-23:08:00", "dose:s:2026-12-23:20:00"])
        // One dose logged and today's 20:00 cancelled: the dose is the morning's, unless it was logged from the 20:00.
        let later = [Self.event("s", "2026-12-22", "08:00"), Self.event("s", "2026-12-23", "20:00")]
        XCTAssertEqual(slots([item(times: ["08:00", "20:00"], today: 1)], reminders: later).first?.day, "2026-12-23")
        let early = item(times: ["08:00", "20:00"], today: 1, extra: ["answered_times": ["20:00"]])
        XCTAssertEqual(slots([early], reminders: later).first?.id, "dose:s:2026-12-22:08:00")
        // A Thursday dose moved to Wednesday reminds on Wednesday, then on Thursdays.
        let weekly = item(schedule: ["pattern": "weekdays", "weekdays": [3]])
        let moved = slots([weekly], reminders: [Self.event("s", "2026-12-23", "08:00", unit: "week", weekdays: "3")])
        XCTAssertEqual(moved.map(\.day), ["2026-12-23", "2026-12-24"])
        XCTAssertTrue(slots([two], reminders: [Self.event("s", "2026-12-22", "08:00", status: "cancelled")]).isEmpty)
    }

    func testACycleDayHasItsOwnReminderTimes() {
        // Tomorrow's evening reminder was moved to 06:00: today keeps its two.
        let moved: [String: Any] = ["reminder_times_by_day": ["2026-12-22": ["08:00", "20:00"], "2026-12-23": ["06:00", "08:00"]]]
        let all = ["06:00", "08:00", "20:00"], own = ["08:00", "20:00"]
        let reminders = [Self.event("s", "2026-12-22", "08:00"), Self.event("s", "2026-12-22", "20:00")]
        let found = slots([item(times: all, slots: own, today: 1, extra: moved)], reminders: reminders)
        XCTAssertEqual(found.first?.id, "dose:s:2026-12-22:20:00", "the first dose covers the morning")
        XCTAssertEqual(found.first?.cover, 1)
        let cycle = item(times: all, slots: own, extra: moved)
        XCTAssertEqual(["06:00", "08:00"].map { doseCover(cycle, day: "2026-12-23", time: $0, logged: 0) }, [1, 2])
        // The morning's was moved to another day after its dose was logged: one more dose is enough.
        let answered = item(times: all, slots: own, extra: ["reminder_times_by_day": ["2026-12-22": ["20:00"]]])
        XCTAssertEqual(doseCover(answered, day: "2026-12-22", time: "20:00", logged: 1, answered: ["08:00"]), 1)
    }

    func testDosesWaitingInTheQueueCoverTheEarliestReminders() {
        let found = slots([item(times: ["08:00", "20:00"])]).prefix(3).map { ($0.id, $0.scheduled(neutral: false)) }
        func covered(_ queued: [OfflineQueue.PendingWrite]) -> [Bool] {
            found.map { doseCovered($0.0, $0.1, by: queued, familyId: "family-1") }
        }
        let now = queuedDose(#"{"taken_at":"2026-12-22T06:30:00Z"}"#)
        XCTAssertEqual(covered([now]), [true, false, false])
        XCTAssertEqual(covered([now, queuedDose(#"{"taken_on":"2026-12-22"}"#)]), [true, true, false])
        XCTAssertEqual(covered([queuedDose(#"{"taken_on":"2026-12-21"}"#)]), [false, false, false])
        XCTAssertEqual(covered([queuedDose("{}", supplement: "other"), queuedDose("{}", family: "family-2")]), [false, false, false])
        // 23:30 UTC is already the next day in the schedule's zone.
        XCTAssertEqual(covered([queuedDose(#"{"taken_at":"2026-12-22T23:30:00Z"}"#)]), [false, false, true])
        // A dose logged from the evening reminder covers that one, not the missed morning one.
        XCTAssertEqual(covered([queuedDose(#"{"taken_on":"2026-12-22","reminder_time":"20:00"}"#)]), [false, true, false])
        XCTAssertEqual(covered([queuedDose(#"{"taken_on":"2026-12-22","reminder_time":"20:00","reminder_on":"2026-12-21"}"#)]),
                       [true, false, false], "for yesterday's reminder, so it names none of today's")
        // One dose is on the server already, so one more covers the evening.
        let evening = slots([item(times: ["08:00", "20:00"], today: 1)])[0]
        XCTAssertTrue(doseCovered(evening.id, evening.scheduled(neutral: false), by: [now], familyId: "family-1"))
    }

    /// TWIN: Android DoseAlarmsTest `a skipped dose taken after all leaves the next reminder standing`.
    func testASkippedDoseTakenAfterAllLeavesTheNextReminderStanding() {
        let twice = ["08:00", "20:00"], evening = "dose:s:2026-12-22:20:00"
        func covered(_ item: SupplementOut, _ queued: [OfflineQueue.PendingWrite]) -> Bool? {
            slots([item]).first { $0.id == evening }.map {
                doseCovered($0.id, $0.scheduled(neutral: false), by: queued, familyId: "family-1")
            }
        }
        let taken = queuedDose(#"{"taken_at":"2026-12-22T06:30:00Z"}"#)
        let morning = queuedDose(#"{"taken_on":"2026-12-22","reminder_time":"08:00"}"#)
        let skip = queuedDose(#"{"taken_on":"2026-12-22","reminder_time":"08:00","status":"skipped"}"#)
        // The skip is on the server, the dose still on the phone.
        XCTAssertEqual(covered(item(times: twice, extra: ["skipped_today": 1, "answered_times": ["08:00"]]), [taken]), false)
        // Both still on the phone, in either order.
        for queue in [[skip, taken], [taken, skip], [skip, morning], [skip, skip]] {
            XCTAssertEqual(covered(item(times: twice), queue), false)
        }
        XCTAssertEqual(covered(item(times: twice), [morning, taken]), true, "two doses taken")
        // Taken shortly before the evening dose is due, or after: it is that one.
        for at in ["18:50", "19:10"] {
            let late = queuedDose(#"{"taken_at":"2026-12-22T\#(at):00Z"}"#)
            XCTAssertEqual(covered(item(times: twice, extra: ["skipped_today": 1, "answered_times": ["08:00"]]), [late]), true, at)
            XCTAssertEqual(covered(item(times: twice), [skip, late]), true, at)
        }
        let unnamed = queuedDose(#"{"taken_on":"2026-12-22","status":"skipped"}"#)
        XCTAssertEqual(covered(item(times: twice), [unnamed, unnamed]), true, "both skipped")
    }

    /// TWIN: Android DoseSlotsTest `each logged dose covers the day's earliest reminder`.
    func testEachLoggedDoseCoversTheDaysEarliestReminder() {
        func covers(_ item: SupplementOut, _ logged: Int) -> [Int] {
            item.reminder_times.map { doseCover(item, day: "2026-12-22", time: $0, logged: logged) }
        }
        let twice = item(times: ["08:00", "20:00"])
        XCTAssertEqual(covers(twice, 0), [1, 2])
        XCTAssertEqual(covers(twice, 1), [0, 1], "one dose covers the morning only")
        XCTAssertEqual(covers(twice, 2), [0, 0])
        XCTAssertEqual(covers(item(times: ["20:00"], slots: [nil, "20:00"]), 1), [1], "the slot without a time comes first")
        let weekdays = item(schedule: ["pattern": "weekdays", "weekdays": [4]])
        XCTAssertEqual(covers(weekdays, 0), [1], "a reminder moved to a day without doses asks for one")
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

    /// Fixed text can't follow a "Keep private" set elsewhere, so only the next day's doses are named.
    @MainActor
    func testOnlyTheNextDaysDosesAreNamed() async {
        let f = fixture([item()])
        await f.start().value
        func title(_ day: String) -> String? {
            f.fake.pendingRequests.first { $0.identifier == "dose:s:\(day):08:00" }?.content.title
        }
        XCTAssertEqual(title("2026-12-22"), "Take Metformin")
        XCTAssertEqual(title("2026-12-23"), "Medication reminder", "25 hours away")
        XCTAssertEqual(title("2026-12-28"), "Medication reminder")
        f.clock = Self.at("2026-12-22T07:30:00Z")
        await f.start().value
        XCTAssertEqual(title("2026-12-23"), "Take Metformin", "named once it is a day away")
        f.regimen?.supplements = [item(extra: ["exclude_from_processing": true])]
        await f.start().value
        XCTAssertEqual(title("2026-12-23"), "Medication reminder")
    }

    func testTakenIsFiledOnTheNoticesDay() {
        let zone = TimeZone(identifier: "Europe/Zurich")!
        let past = takenIntake(dueOn: "2026-12-21", reminderTime: "20:00", now: morning, zone: zone)
        XCTAssertEqual(past.reminder_time, "20:00")
        XCTAssertEqual(past.taken_on, "2026-12-21")
        XCTAssertNil(past.taken_at, "when it was taken is not known")
        let today = takenIntake(dueOn: "2026-12-22", now: morning, zone: zone)
        XCTAssertEqual(today.taken_on, "2026-12-22")
        XCTAssertNotNil(today.taken_at)
        for dueOn in ["2026-12-23", nil] {
            let now = takenIntake(dueOn: dueOn, reminderTime: "20:00", now: morning, zone: zone)
            XCTAssertEqual(now.reminder_on, dueOn, "the server compares it with the day it files the dose on")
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
        f.regimen = DoseRegimen(supplements: items, reminders: items.flatMap(Self.reminders), living: ["m": "Ada"])
        return f
    }
    private let first = "dose:s:2026-12-22:08:00"

    func testTheReminderDialogFilesALateDoseOnItsOwnDay() {
        let dose = item(times: ["23:59"])
        let late = Self.at("2026-12-22T23:05:00Z") // 00:05 on the 23rd in Zurich
        XCTAssertEqual(lateDoseDay(dose, dueOn: "2026-12-22", now: late), "2026-12-22")
        XCTAssertNil(lateDoseDay(dose, dueOn: "2026-12-22", now: Self.at("2026-12-22T22:59:30Z")), "its day still lasts")
        XCTAssertNil(lateDoseDay(dose, dueOn: "2026-12-23", now: late))
        XCTAssertNil(lateDoseDay(item(schedule: ["tz": NSNull()]), dueOn: "2026-12-22", now: late), "no zone, no day to compare")
        XCTAssertNil(lateDoseDay(nil, dueOn: "2026-12-22", now: late))
    }

    func testATypedTimeOverAnHourAheadIsYesterdaysForALateDose() {
        let now = Self.at("2026-12-22T12:00:00Z")
        let zone = displayZone()
        let today = isoDate(now, in: zone), yesterday = isoDate(now.addingTimeInterval(-86_400), in: zone)
        func clock(_ offset: TimeInterval) -> String {
            let f = DateFormatter()
            f.locale = Locale(identifier: "en_US_POSIX"); f.timeZone = zone; f.dateFormat = "HH:mm"
            return f.string(from: now.addingTimeInterval(offset))
        }
        XCTAssertEqual(takenAt(clock(-60), lateDay: yesterday, now: now), isoAtLocal(today, clock(-60)))
        XCTAssertEqual(takenAt(clock(300), lateDay: yesterday, now: now), isoAtLocal(today, clock(300)))
        XCTAssertEqual(takenAt(clock(7200), lateDay: yesterday, now: now), isoAtLocal(yesterday, clock(7200)))
        XCTAssertEqual(takenAt(clock(7200), lateDay: nil, now: now), isoAtLocal(today, clock(7200)))
    }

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
        XCTAssertEqual(request.content.userInfo["reminder_time"] as? String, "08:00")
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
    }

    @MainActor
    func testASnoozedDoseComesBackWhenTheFeedListsItAgain() async {
        let f = fixture([item()])
        f.notes = [row("fed", supplement: "other")]
        await f.start().value
        f.fake.fire(first)
        f.clock = Self.at("2026-12-22T07:20:00Z")
        f.notes = [] // Both snoozed on the Notifications screen.
        await f.start().value
        XCTAssertTrue(f.deliveredIds.isEmpty)
        f.clock = Self.at("2026-12-22T08:20:00Z")
        f.notes = [row("fed", supplement: "other"), row("n1")]
        await f.start().value
        XCTAssertEqual(f.deliveredIds, ["fed", "n1"])
    }

    @MainActor
    func testADoseLoggedOfflineTakesItsNoticeDownAtOnce() async throws {
        let f = fixture([item(times: ["08:00", "20:00"])])
        await f.start().value
        let queue = try XCTUnwrap(f.repo.offlineQueue())
        try await queue.enqueue(queuedDose(#"{"taken_at":"2026-12-22T06:30:00Z"}"#))
        await Reminders.doseLogged(f.repo)
        XCTAssertFalse(f.pendingIds.contains(first))
        XCTAssertTrue(f.pendingIds.contains("dose:s:2026-12-22:20:00"))
        f.clock = Self.at("2026-12-22T07:06:00Z")
        f.notes = [row("n1")] // The server doesn't have the dose yet.
        await f.start().value
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertFalse(f.pendingIds.contains(first))
        XCTAssertTrue(f.pendingIds.contains("dose:s:2026-12-22:20:00"))
    }

    /// The queue sends the dose after this poll read the regimen: neither read has it, yet it is logged.
    @MainActor
    func testADoseSentWhileThePollReadsIsNotRemindedAgain() async throws {
        let f = fixture([item()])
        await f.start().value
        let queue = try XCTUnwrap(f.repo.offlineQueue())
        let log = queuedDose(#"{"taken_at":"2026-12-22T06:30:00Z"}"#)
        try await queue.enqueue(log)
        await Reminders.doseLogged(f.repo)
        f.clock = Self.at("2026-12-22T07:06:00Z")
        f.notes = [row("n1")]
        f.duringRegimen = { try await queue.acknowledge(log.idempotencyKey, "intake-1") }
        await f.start().value
        XCTAssertTrue(f.deliveredIds.isEmpty)
    }

    /// Logged and sent while the poll reads, after it looked at the queue.
    @MainActor
    func testADoseLoggedWhileThePollReadsIsNotRemindedAgain() async throws {
        let f = fixture([item(times: ["08:00", "20:00"])])
        await f.start().value
        f.fake.fire(first)
        f.clock = Self.at("2026-12-22T07:05:00Z")
        f.notes = [row("n1")]
        let queue = try XCTUnwrap(f.repo.offlineQueue())
        let log = queuedDose(#"{"taken_at":"2026-12-22T07:05:00Z"}"#)
        f.duringRegimen = {
            try await queue.enqueue(log)
            await Reminders.doseLogged(f.repo)
            try await queue.acknowledge(log.idempotencyKey, "intake-1")
        }
        await f.start().value
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertTrue(f.pendingIds.contains("dose:s:2026-12-22:20:00"))
    }

    /// Logged while its notice is being scheduled again.
    @MainActor
    func testADoseLoggedWhileItIsBeingScheduledStaysDown() async throws {
        let f = fixture([item()])
        await f.start().value
        let lease = try XCTUnwrap(f.publication.capture())
        let request = try XCTUnwrap(f.fake.pendingRequests.first { $0.identifier == first })
        let dose = try XCTUnwrap(f.tokens.scheduledDoses()[first])
        let gate = Parked<Void>("the add is in flight")
        f.fake.parkAdd(gate)
        let publication = f.publication
        let add = Task { await publication.publish(request, lease: lease, recordShown: false, dose: dose) }
        await fulfillment(of: [gate.entered], timeout: 30)
        publication.takeDown([first], lease: lease)
        gate.release(())
        _ = await add.value
        XCTAssertFalse(f.pendingIds.contains(first))
        XCTAssertEqual(f.tokens.scheduledDoses()[first]?.takenDown, true)
        let again = await publication.publish(request, lease: lease, recordShown: false, dose: dose)
        XCTAssertFalse(again)
        XCTAssertFalse(f.pendingIds.contains(first))
    }

    /// Logged offline, then the app locks: the unlock must not remind of it.
    @MainActor
    func testAnAppLockKeepsALoggedDoseHeldBack() async throws {
        let f = fixture([item()])
        f.tokens.setMemoryTokens(f.tokens.accessToken(), f.tokens.refreshToken())
        try f.tokens.enablePinLock(PinLock.seal("246810", Data("sealed.refresh.token".utf8)), PinLock.sealFillerDuress())
        await f.start().value
        f.publication.takeDown([first], lease: try XCTUnwrap(f.publication.capture()))
        f.publication.clock = { Self.at("2026-12-22T07:05:00Z") }
        await f.publication.retire(keepingNeutralDoses: true).finish()
        XCTAssertEqual(f.pendingIds.count, 6)
        XCTAssertEqual(f.tokens.scheduledDoses()[first]?.takenDown, true)
    }

    /// Snoozed minutes after it went out: the system shows it again an hour later, without a poll.
    @MainActor
    func testADoseSnoozedAtOnceComesBackOnItsOwn() async throws {
        let f = fixture([item()])
        await f.start().value
        f.fake.fire(first)
        f.clock = Self.at("2026-12-22T07:03:00Z")
        await Reminders.snoozed(f.repo, row("n1"), now: f.clock)?.value
        XCTAssertTrue(f.deliveredIds.isEmpty)
        let again = try XCTUnwrap(f.fake.pendingRequests.first { $0.identifier == first })
        let trigger = try XCTUnwrap(again.trigger as? UNCalendarNotificationTrigger)
        XCTAssertEqual([trigger.dateComponents.hour, trigger.dateComponents.minute], [8, 3])
        XCTAssertEqual(again.content.title, "Take Metformin")
        // A poll in between leaves it waiting.
        await f.start().value
        XCTAssertTrue(f.pendingIds.contains(first))
        // Shown once: the feed that lists the reminder again adds no second notice.
        f.fake.fire(first)
        f.clock = Self.at("2026-12-22T08:05:00Z")
        f.notes = [row("n1")]
        await f.start().value
        XCTAssertEqual(f.deliveredIds, [first])
    }

    @MainActor
    func testASnoozedDoseLoggedMeanwhileDoesNotComeBack() async throws {
        let f = fixture([item()])
        await f.start().value
        f.fake.fire(first)
        f.clock = Self.at("2026-12-22T07:03:00Z")
        await Reminders.snoozed(f.repo, row("n1"), now: f.clock)?.value
        let queue = try XCTUnwrap(f.repo.offlineQueue())
        try await queue.enqueue(queuedDose(#"{"taken_at":"2026-12-22T07:10:00Z"}"#))
        await Reminders.doseLogged(f.repo)
        XCTAssertFalse(f.pendingIds.contains(first))
    }

    /// Paused or deleted on another device while it was snoozed.
    @MainActor
    func testASnoozedDoseThatIsNoLongerDueDoesNotComeBack() async {
        let f = fixture([item()])
        await f.start().value
        f.fake.fire(first)
        f.clock = Self.at("2026-12-22T07:03:00Z")
        await Reminders.snoozed(f.repo, row("n1"), now: f.clock)?.value
        f.regimen?.supplements = []
        await f.start().value
        XCTAssertFalse(f.pendingIds.contains(first))
    }

    /// Snoozed past midnight: the regimen no longer counts that day's doses, so they are asked for.
    @MainActor
    func testADoseSnoozedPastMidnightComesBackOnlyWhileUnanswered() async {
        let late = "dose:s:2026-12-22:23:30"
        // Two doses that day and one answered: it can't tell which, so the reminder stays.
        for (times, doses, paused, waits) in [
            (["23:30"], 0, false, true), (["23:30"], nil, false, true), (["23:30"], 1, false, false), (["23:30"], 0, true, false),
            (["22:00", "23:30"], 1, false, true), (["22:00", "23:30"], 2, false, false),
        ] as [([String], Int?, Bool, Bool)] {
            let f = fixture([item(times: times)])
            await f.start().value
            f.fake.fire(late)
            f.clock = Self.at("2026-12-22T22:35:00Z") // 23:35 in Zurich
            await Reminders.snoozed(f.repo, row("n1", "2026-12-22", "23:30"), now: f.clock)?.value
            f.clock = Self.at("2026-12-22T23:05:00Z")
            f.earlierDoses = doses
            if paused { f.regimen?.supplements = [] }
            await f.start().value
            XCTAssertEqual(f.pendingIds.contains(late), waits, "\(times), doses \(String(describing: doses)), paused \(paused)")
        }
    }

    /// Logged by mistake and removed again, or refused by the server: the system never showed that dose.
    @MainActor
    func testADoseTakenDownForALogThatFellThroughStillReminds() async throws {
        let f = fixture([item()])
        await f.start().value
        let queue = try XCTUnwrap(f.repo.offlineQueue())
        let log = queuedDose(#"{"taken_at":"2026-12-22T06:30:00Z"}"#)
        try await queue.enqueue(log)
        await Reminders.doseLogged(f.repo)
        XCTAssertFalse(f.pendingIds.contains(first))
        try await queue.setFailure(log.idempotencyKey, 422, failureBody: nil)
        await f.start().value
        XCTAssertTrue(f.pendingIds.contains(first), "still to come, so it waits again")

        f.publication.takeDown([first], lease: try XCTUnwrap(f.publication.capture()))
        f.clock = Self.at("2026-12-22T07:30:00Z")
        f.notes = [row("n1")]
        await f.start().value
        XCTAssertEqual(f.deliveredIds, ["n1"])
    }

    /// The feed was read before the server had the dose.
    @MainActor
    func testLoggingOneOfTwoDosesDoesNotBringItsNoticeBack() async throws {
        let twice = ["08:00", "20:00"]
        let f = fixture([item(times: twice)])
        await f.start().value
        f.fake.fire(first)
        f.publication.takeDown([first], lease: try XCTUnwrap(f.publication.capture()))
        f.clock = Self.at("2026-12-22T07:10:00Z")
        f.notes = [row("n1")]
        f.regimen?.supplements = [item(times: twice, today: 1)]
        await f.start().value
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertTrue(f.pendingIds.contains("dose:s:2026-12-22:20:00"))
    }

    // MARK: - ticked on a widget

    @MainActor
    private func tick(_ item: String = "s", at iso: String = "2026-12-22T06:30:00Z") -> PendingWidgetAction {
        WidgetActionQueue.clear()
        addTeardownBlock { WidgetActionQueue.clear() }
        let tap = PendingWidgetAction(kind: .dose, supplementId: item, at: Self.at(iso))
        XCTAssertTrue(WidgetActionQueue.enqueue(tap))
        return tap
    }

    /// The tap waits in the widget's queue until the app next runs: its notice must not.
    @MainActor
    func testADoseWaitingInTheWidgetQueueTakesItsNoticeDown() async {
        let f = fixture([item(times: ["08:00", "20:00"])])
        await f.start().value
        _ = tick()
        await Reminders.doseLogged(f.repo)
        XCTAssertFalse(f.pendingIds.contains(first))
        XCTAssertTrue(f.pendingIds.contains("dose:s:2026-12-22:20:00"))
        f.clock = Self.at("2026-12-22T07:06:00Z")
        f.notes = [row("n1")] // The server doesn't have the dose yet.
        await f.start().value
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertFalse(f.pendingIds.contains(first))
        XCTAssertTrue(f.pendingIds.contains("dose:s:2026-12-22:20:00"))
    }

    /// Handed to the offline queue but not off the widget's yet, one tap is one dose.
    @MainActor
    func testATapInBothQueuesCountsOnce() async throws {
        let f = fixture([item(times: ["08:00", "20:00"])])
        await f.start().value
        let tap = tick()
        try await XCTUnwrap(f.repo.offlineQueue()).enqueue(OfflineQueue.PendingWrite(
            idempotencyKey: tap.idempotencyKey, kind: "supplement_intake", familyId: "family-1",
            pathSuffix: "supplements/s/log", bodyJson: "{}", capturedAtEpochMs: widgetEpochMs(tap.at)))
        await Reminders.doseLogged(f.repo)
        XCTAssertFalse(f.pendingIds.contains(first))
        XCTAssertTrue(f.pendingIds.contains("dose:s:2026-12-22:20:00"))
    }

    /// A tap that keeps failing, or that was discarded, is no dose: its reminder comes back.
    @MainActor
    func testATapThatNeverArrivesBringsTheReminderBack() async {
        for discarded in [false, true] {
            let f = fixture([item()])
            await f.start().value
            let tap = tick()
            await Reminders.doseLogged(f.repo)
            XCTAssertFalse(f.pendingIds.contains(first))
            if discarded { WidgetActionQueue.remove(tap) }
            else { for _ in 0 ..< WidgetActionQueue.STUCK_AFTER { WidgetActionQueue.recordUndelivered(tap) } }
            await f.start().value
            XCTAssertTrue(f.pendingIds.contains(first), "discarded: \(discarded)")
            await f.close()
        }
    }

    /// The tap itself launches the app: no session is bound yet, and none will be soon. With an app lock
    /// the login can't even be read until the unlock.
    @MainActor
    func testATapInAJustLaunchedAppTakesTheNoticeDown() async throws {
        for locked in [false, true] {
            let f = fixture([item()])
            if locked {
                f.tokens.setMemoryTokens(f.tokens.accessToken(), f.tokens.refreshToken())
                try f.tokens.enablePinLock(PinLock.seal("246810", Data("sealed.refresh.token".utf8)), PinLock.sealFillerDuress())
            }
            await f.start().value
            _ = tick()
            let restarted = TokenStore(reminderDelivery: f.fake.delivery)
            let api = ApiService(tokens: restarted, session: ReminderLifecycleURLProtocol.session())
            let repo = DossierMDRepository(api: api, rawApi: api, tokens: restarted)
            XCTAssertNil(restarted.reminderPublication.capture())
            await Reminders.doseLogged(repo)
            XCTAssertFalse(f.pendingIds.contains(first))
            XCTAssertEqual(restarted.scheduledDoses()[first]?.takenDown, true)
            XCTAssertEqual(f.pendingIds.count, 6)
            await f.close()
        }
    }

    /// The system runs the intent in the app's process, where the launch has told it what to do.
    @MainActor
    func testTheWidgetsTickReachesTheReminders() async throws {
        let f = fixture([item(times: ["23:59"], schedule: ["tz": "UTC"])])
        f.clock = Date()
        await f.start().value
        let now = Date(), id = "dose:s:\(todayIn("UTC", now: now)):23:59"
        try XCTSkipIf(!f.pendingIds.contains(id), "the last minute of the day")
        WidgetActionQueue.clear()
        addTeardownBlock { WidgetSnapshotStore.clear() }
        WidgetSnapshotStore.setLockState(lockArmed: false, hasSession: true)
        XCTAssertNotNil(LogDoseIntent.queued, "set when the app launches")
        _ = try await LogDoseIntent(supplementId: "s").perform()
        XCTAssertEqual(WidgetActionQueue.pending().map(\.supplementId), ["s"])
        XCTAssertFalse(f.pendingIds.contains(id))
    }

    // MARK: - after midnight

    /// Logged offline late in the evening and refused after midnight: yesterday's dose is still open.
    @MainActor
    func testALateDoseRefusedAfterMidnightRemindsAgain() async throws {
        // How many doses the server has for that day, and whether the refused log leaves one open.
        // In the last one, that dose was logged from the later reminder.
        for (times, time, sent, open) in [
            (["23:59"], "23:59", 0, true), (["23:59"], "23:59", 1, false),
            (["08:00", "23:59"], "23:59", 1, true), (["08:00", "23:59"], "23:59", 2, false),
            (["23:30", "23:59"], "23:30", 1, true),
        ] {
            let late = "dose:s:2026-12-22:\(time)"
            let f = fixture([item(times: times)])
            f.clock = Self.at("2026-12-22T12:00:00Z")
            f.regimen?.supplements = [item(times: times, today: times.count - 1,
                                               extra: ["answered_times": times.filter { $0 != time }])]
            await f.start().value
            let queue = try XCTUnwrap(f.repo.offlineQueue())
            let log = queuedDose(#"{"taken_at":"2026-12-22T22:30:00Z"}"#)
            try await queue.enqueue(log)
            await Reminders.doseLogged(f.repo)
            XCTAssertFalse(f.pendingIds.contains(late))
            f.clock = Self.at("2026-12-22T23:05:00Z") // 00:05 on the 23rd in Zurich
            f.regimen?.supplements = [item(times: times)]
            f.notes = [row("n1", "2026-12-22", time)]
            f.earlierDoses = times.count - 1
            await f.start().value
            XCTAssertTrue(f.deliveredIds.isEmpty, "the log is still waiting")
            try await queue.setFailure(log.idempotencyKey, 422, failureBody: nil)
            f.earlierDoses = nil
            await f.start().value
            XCTAssertTrue(f.deliveredIds.isEmpty, "that day could not be read, so nothing is known yet")
            f.earlierDoses = sent
            await f.start().value
            XCTAssertEqual(f.deliveredIds, open ? ["n1"] : [], "\(time) of \(times), \(sent) on the server")
            XCTAssertEqual(Set(f.askedDays), ["2026-12-22"])
            await f.close()
        }
    }

    /// The notice goes out while a poll that read the clock just before it is still running.
    @MainActor
    func testADoseThatFallsDueDuringAPollIsNeitherRemovedNorRepeated() async {
        let f = fixture([item()])
        await f.start().value
        f.fake.fire(first)
        f.clock = Self.at("2026-12-22T06:59:59Z")
        await f.start().value
        XCTAssertEqual(f.deliveredIds, [first])
        XCTAssertFalse(f.pendingIds.contains(first))
        XCTAssertEqual(f.addAttempts.filter { $0 == first }.count, 1)
    }

    @MainActor
    func testADoseTakenDownDoesNotCostTheOthersAtAnAppLock() async throws {
        let f = fixture([item()])
        await f.start().value
        f.publication.takeDown([first], lease: try XCTUnwrap(f.publication.capture()))
        f.tokens.setMemoryTokens(f.tokens.accessToken(), f.tokens.refreshToken())
        try f.tokens.enablePinLock(PinLock.seal("246810", Data("sealed.refresh.token".utf8)), PinLock.sealFillerDuress())
        await f.neutralize()?.value
        await f.publication.retire(keepingNeutralDoses: true).finish()
        XCTAssertEqual(f.pendingIds.count, 6)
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
        f.regimen = DoseRegimen(supplements: [], reminders: [], living: [:])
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
        // The morning's dose was shown by name before the lock was armed; it holds nothing back.
        var shown = f.tokens.scheduledDoses()
        shown[first] = ScheduledDose(atMs: Int64(morning.timeIntervalSince1970 * 1000) - 1, neutral: false, cover: 1, zone: "Europe/Zurich")
        f.tokens.setScheduledDoses(shown)
        f.fake.fire(first)
        f.fake.seed(UNNotificationRequest(identifier: "on-screen", content: UNMutableNotificationContent(), trigger: nil))
        await f.publication.retire(keepingNeutralDoses: true).finish()
        XCTAssertEqual(f.pendingIds.count, 6)
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertNil(f.tokens.scheduledDoses()[first], "so the feed may post it again after the unlock")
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
    func testAnAppLockDuringAnAddKeepsThatDoseToo() async throws {
        let f = fixture([item()])
        f.tokens.setMemoryTokens(f.tokens.accessToken(), f.tokens.refreshToken())
        try f.tokens.enablePinLock(PinLock.seal("246810", Data("sealed.refresh.token".utf8)), PinLock.sealFillerDuress())
        await f.start().value
        XCTAssertEqual(f.pendingIds.count, 7)
        let lease = try XCTUnwrap(f.publication.capture())
        let request = try XCTUnwrap(f.fake.pendingRequests.first { $0.identifier == first })
        let dose = try XCTUnwrap(f.tokens.scheduledDoses()[first])
        let gate = Parked<Void>("the add is in flight")
        f.fake.parkAdd(gate)
        let publication = f.publication
        let add = Task { await publication.publish(request, lease: lease, recordShown: false, dose: dose) }
        await fulfillment(of: [gate.entered], timeout: 30)
        let retirement = f.publication.retire(keepingNeutralDoses: true)
        gate.release(())
        _ = await add.value
        await retirement.finish()
        XCTAssertEqual(f.pendingIds.count, 7)
        XCTAssertEqual(f.tokens.scheduledDoses()[first], dose)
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
