import Foundation

// Timed doses handed to the system ahead of time, so they arrive with the app closed. After each
// successful regimen read the poll schedules the coming doses and reconciles what is pending.
// The server feed stays the authority: a dose it lists after the system showed it is not shown twice.
// TWIN of the slot rules: Android notify/DoseAlarms.kt `upcomingDoseSlots` (which wakes the app and
// reads the feed instead, because Android allows that).

/// How far ahead doses are scheduled, and how many. The system keeps 64 pending requests per app.
let DOSE_NOTICE_DAYS = 7
let DOSE_NOTICE_LIMIT = 48

/// How far ahead a notice names the item. Its text is fixed when it is scheduled, so while the app stays
/// closed it can't follow a "Keep private" set on another device. Each poll names the next day's again.
let DOSE_NAMED_AHEAD: TimeInterval = 24 * 3600

/// The server lists a dose on a five-minute tick, so one just shown may not be in the feed yet.
let DOSE_FEED_GRACE: TimeInterval = 10 * 60

private let DOSE_NOTICE_PREFIX = "dose:"

/// What the reconcile needs from the server: the regimen, its reminders in the calendar, and the
/// living people's names by id.
struct DoseRegimen {
    var supplements: [SupplementOut]
    var reminders: [EventOut]
    var living: [String: String]
}

/// One timed dose. `day` is its date in the schedule's own `zone`; `cover` is how many more doses logged
/// that day would make it unnecessary.
struct DoseSlot: Equatable, Sendable {
    let supplementId: String
    let memberId: String
    let memberName: String
    let title: String
    let day: String
    let time: String
    let zone: String
    let at: Date
    let cover: Int
    var skips = 0
    var id: String { doseNoticeId(supplementId, day, time) }
    func scheduled(neutral: Bool) -> ScheduledDose {
        ScheduledDose(atMs: Int64(at.timeIntervalSince1970 * 1000), neutral: neutral, cover: cover, zone: zone, skips: skips)
    }
}

/// A dose handed to the system: when it fires, whether its text is the neutral app-lock copy, and
/// [DoseSlot]'s `cover` and `zone`, so a dose logged offline can take it down. `takenDown`: one did, and
/// the feed's row stays held back until a poll finds the dose still due.
struct ScheduledDose: Equatable, Sendable {
    let atMs: Int64
    let neutral: Bool
    let cover: Int
    let zone: String
    /// The doses skipped that day that one logged later may still replace.
    var skips = 0
    var takenDown = false
}

/// Stable per item, day and time, so scheduling again replaces.
func doseNoticeId(_ supplementId: String, _ day: String, _ time: String) -> String {
    "\(DOSE_NOTICE_PREFIX)\(supplementId):\(day):\(time)"
}

/// The item and day in a [doseNoticeId].
func doseNoticeParts(_ id: String) -> (item: String, day: String)? {
    let parts = id.split(separator: ":").map(String.init) // dose:<item>:<day>:<hh>:<mm>
    guard isDoseNoticeId(id), parts.count == 5 else { return nil }
    return (parts[1], parts[2])
}

func isDoseNoticeId(_ id: String) -> Bool { id.hasPrefix(DOSE_NOTICE_PREFIX) }

/// The scheduled notice a feed row stands for; nil unless it is a timed dose reminder.
func doseNoticeId(_ n: NotificationOut) -> String? {
    guard n.kind == "reminder", n.event_type == "supplement", let item = n.supplement_id,
          let day = n.due_on, let time = n.scheduled_time else { return nil }
    return doseNoticeId(item, day, time)
}

/// The title the server gives a dose reminder (`app/services/supplement.py reminder_title`): a
/// "Keep private" item is never named, and here neither is a dose more than [DOSE_NAMED_AHEAD] away.
func doseReminderTitle(_ item: SupplementOut, named: Bool = true) -> String {
    guard item.exclude_from_processing || !named else { return "Take \(item.name)" }
    return item.kind == "supplement" ? "Supplement reminder" : "Medication reminder"
}

/// How many doses `day` asks for. A reminder moved to a day without doses still asks for one.
func doseTarget(_ item: SupplementOut, day: String) -> Int {
    let schedule = scheduleOf(item, day)
    return isDoseDay(schedule, day) ? max(1, schedule.slots.count) : 1
}

/// The clock times of the reminders on `day`. TWIN: Android notify/DoseAlarms.kt.
func reminderTimesOn(_ item: SupplementOut, day: String) -> [String] {
    Set(item.reminder_times_by_day?[day] ?? item.reminder_times).sorted()
}

/// How many more doses logged on `day` would make the reminder at `time` unnecessary, with `logged`
/// recorded already; 0 or less when it is covered. `answered`: the times of the reminders some of
/// those were logged from, each covering its own. The rest use up the day's earliest, after any slots
/// that have none.
/// TWIN: server `covered_dose_reminders` (app/services/supplement.py), Android notify/DoseAlarms.kt.
func doseCover(_ item: SupplementOut, day: String, time: String, logged: Int, answered: [String] = []) -> Int {
    let target = doseTarget(item, day: day)
    let times = reminderTimesOn(item, day: day)
    guard logged < target, times.contains(time) else { return target - logged }
    guard let index = times.filter({ !answered.contains($0) }).firstIndex(of: time) else { return 0 }
    // A reminder a dose answered still has its time here, even moved to another day since.
    let untimed = max(0, target - Set(times + answered).count)
    return index + 1 + untimed - (logged - answered.count)
}

/// Every timed dose from `from` on, soonest first, by the server's own rules: an active item with
/// reminders on and a zoned schedule, for a living person, inside its course, on a day whose target
/// is not met yet. The days and times are the item's reminders in the calendar, not its schedule's
/// slots: one moved, cancelled or deleted there changes only the reminder.
func upcomingDoseSlots(_ regimen: DoseRegimen, now: Date, from: Date) -> [DoseSlot] {
    var out: [DoseSlot] = []
    for item in regimen.supplements {
        guard item.active, !item.course_complete, let memberName = regimen.living[item.member_id],
              let stored = item.schedule, stored.remind, let zone = stored.tz, !zone.isEmpty,
              let today = LocalDate.parse(todayIn(zone, now: now)) else { continue }
        let reminders = regimen.reminders.filter {
            $0.supplement_id == item.id && $0.status == "scheduled" && $0.reminder_days_before == 0
        }
        for offset in 0..<DOSE_NOTICE_DAYS {
            let date = today.plusDays(offset), day = date.description
            if let start = item.started_on, day < start { continue }
            if let end = item.ended_on, day > end { continue }
            let due = Set(reminders.filter { !occurrencesInRange($0, date, date).isEmpty }.compactMap(\.scheduled_time))
            for time in reminderTimesOn(item, day: day) where due.contains(time) {
                let answered = offset == 0 ? item.answered_times ?? [] : []
                let cover = doseCover(item, day: day, time: time, logged: offset == 0 ? item.answeredToday : 0, answered: answered)
                let at = doseDueAt(day, time, zone)
                guard cover > 0, at >= from else { continue }
                let skips = offset == 0 ? min(item.skipped_today, item.answeredToday - answered.filter { $0 > time }.count) : 0
                out.append(DoseSlot(supplementId: item.id, memberId: item.member_id, memberName: memberName,
                                    title: doseReminderTitle(item, named: at <= now.addingTimeInterval(DOSE_NAMED_AHEAD)),
                                    day: day, time: time, zone: zone, at: at, cover: cover, skips: skips))
            }
        }
    }
    return out.sorted { ($0.at, $0.id) < ($1.at, $1.id) }
}

/// The doses that should be pending: still to come, not already in the feed (this phone's clock may
/// run behind the server's), soonest first, within the system's limit.
func dosesToSchedule(_ slots: [DoseSlot], listed: Set<String>, now: Date) -> [DoseSlot] {
    Array(slots.filter { $0.at > now && !listed.contains($0.id) }.prefix(DOSE_NOTICE_LIMIT))
}

/// Whether the system has already shown this dose: it was scheduled, its time has come and it is
/// no longer waiting.
func doseWasShown(_ id: String, scheduled: [String: ScheduledDose], pending: Set<String>, now: Date) -> Bool {
    guard let dose = scheduled[id], !pending.contains(id) else { return false }
    return dose.atMs <= Int64(now.timeIntervalSince1970 * 1000)
}

/// A dose logged this long before a reminder is due is that reminder's.
/// TWIN: server `DOSE_TAKEN_EARLY` (app/services/supplement.py), Android notify/DoseAlarms.kt.
private let DOSE_TAKEN_EARLY: TimeInterval = 3600

/// Whether doses logged on this phone and not sent yet make this notice unnecessary. Each counts for
/// the day the server will file it on. One that answers this reminder covers it; one that answers a
/// later reminder doesn't count. A dose taken well before this one is due may be a skipped one after
/// all, which the server then replaces: the two count once together. TWIN: Android notify/DoseAlarms.kt `coveredByQueue`.
func doseCovered(_ id: String, _ dose: ScheduledDose, by queued: [OfflineQueue.PendingWrite], familyId: String) -> Bool {
    let parts = id.split(separator: ":").map(String.init) // dose:<item>:<day>:<hh>:<mm>
    guard parts.count == 5 else { return false }
    let time = "\(parts[3]):\(parts[4])"
    let answers = queued.compactMap { write -> (time: String?, skipped: Bool, atMs: Int64)? in
        guard write.willReplay, write.kind == "supplement_intake", write.familyId == familyId,
              write.pathSuffix == "supplements/\(parts[1])/log",
              let body = try? JSONDecoder().decode(SupplementIntakeCreate.self, from: Data(write.bodyJson.utf8))
        else { return nil }
        let atMs = body.taken_at.flatMap { isoMillis($0) } ?? write.capturedAtEpochMs
        let filed = body.taken_on ?? todayIn(dose.zone, now: Date(timeIntervalSince1970: TimeInterval(atMs) / 1000))
        guard filed == parts[2] else { return nil }
        let named = body.reminder_on == nil || body.reminder_on == parts[2]
        return (time: named ? body.reminder_time : nil, skipped: body.status == "skipped", atMs: atMs)
    }
    if answers.contains(where: { $0.time == time }) { return true }
    let earlier = answers.filter { $0.time.map { $0 < time } ?? true }
    let taken = earlier.filter { !$0.skipped }, skips = earlier.filter { $0.skipped }
    let skipped = skips.filter { $0.time == nil }.count
        + Set(skips.compactMap { $0.time }).subtracting(taken.compactMap { $0.time }).count
    let wellBefore = Int64(doseDueAt(parts[2], time, dose.zone).addingTimeInterval(-DOSE_TAKEN_EARLY).timeIntervalSince1970 * 1000)
    let early = taken.filter { $0.time == nil && $0.atMs < wellBefore }.count
    return taken.count + skipped - min(early, dose.skips + skipped) >= dose.cover
}

/// Dose notices on screen whose dose is no longer due: the feed lists neither the row nor the slot,
/// and the slot isn't one the server may still be about to list (`recent`).
func staleDoseNotices(_ onScreen: [String], feed: [NotificationOut], recent: Set<String>) -> [String] {
    let listed = Set(feed.map(\.id)).union(feed.compactMap { doseNoticeId($0) }).union(recent)
    return onScreen.filter { !listed.contains($0) }
}

/// The day and time a "✓ Taken" tap records. The dose is filed on the day the notice was for, so a tap
/// on yesterday's is not one more today; when it was taken is then not known. A notice shown ahead
/// of its day is a dose taken now. TWIN: Android notify/SupplementActionReceiver.kt.
func takenIntake(dueOn: String?, reminderTime: String? = nil, now: Date, zone: TimeZone) -> SupplementIntakeCreate {
    let today = isoDate(now, in: zone)
    let day = dueOn.flatMap { $0 <= today ? $0 : nil }
    let past = day.map { $0 < today } ?? false
    return SupplementIntakeCreate(taken_on: day, source: "manual",
                                  taken_at: past ? nil : ISO8601DateFormatter().string(from: now),
                                  reminder_time: reminderTime, reminder_on: reminderTime == nil ? nil : dueOn)
}
