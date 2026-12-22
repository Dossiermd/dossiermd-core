import Foundation

// Timed doses handed to the system ahead of time, so they arrive with the app closed. After each
// successful regimen read the poll schedules the coming doses and reconciles what is pending.
// The server feed stays the authority: a dose it lists after the system showed it is not shown twice.
// TWIN of the slot rules: Android notify/DoseAlarms.kt `upcomingDoseSlots` (which wakes the app and
// reads the feed instead, because Android allows that).

/// How far ahead doses are scheduled, and how many. The system keeps 64 pending requests per app.
let DOSE_NOTICE_DAYS = 7
let DOSE_NOTICE_LIMIT = 48

/// The server lists a dose on a five-minute tick, so one just shown may not be in the feed yet.
let DOSE_FEED_GRACE: TimeInterval = 10 * 60

private let DOSE_NOTICE_PREFIX = "dose:"

/// What the reconcile needs from the server: the regimen, and the living people's names by id.
struct DoseRegimen {
    var supplements: [SupplementOut]
    var living: [String: String]
}

/// One timed dose. `day` is its date in the schedule's own zone.
struct DoseSlot: Equatable, Sendable {
    let supplementId: String
    let memberId: String
    let memberName: String
    let title: String
    let day: String
    let time: String
    let at: Date
    var id: String { doseNoticeId(supplementId, day, time) }
}

/// A dose handed to the system: when it fires, and whether its text is the neutral app-lock copy.
struct ScheduledDose: Equatable, Sendable {
    let atMs: Int64
    let neutral: Bool
}

/// Stable per item, day and time, so scheduling again replaces.
func doseNoticeId(_ supplementId: String, _ day: String, _ time: String) -> String {
    "\(DOSE_NOTICE_PREFIX)\(supplementId):\(day):\(time)"
}

func isDoseNoticeId(_ id: String) -> Bool { id.hasPrefix(DOSE_NOTICE_PREFIX) }

/// The scheduled notice a feed row stands for; nil unless it is a timed dose reminder.
func doseNoticeId(_ n: NotificationOut) -> String? {
    guard n.kind == "reminder", n.event_type == "supplement", let item = n.supplement_id,
          let day = n.due_on, let time = n.scheduled_time else { return nil }
    return doseNoticeId(item, day, time)
}

/// The title the server gives a dose reminder (`app/services/supplement.py reminder_title`): a
/// "Keep private" item is never named.
func doseReminderTitle(_ item: SupplementOut) -> String {
    guard item.exclude_from_processing else { return "Take \(item.name)" }
    return item.kind == "supplement" ? "Supplement reminder" : "Medication reminder"
}

/// Every timed dose from `from` on, soonest first, by the server's own rules: an active item with
/// reminders on and a zoned schedule, for a living person, inside its course, on a dose day whose
/// target is not met yet. The times are the item's live reminders, not its schedule's slots: one
/// moved or deleted in the calendar changes only the reminder. Doses logged today use up the day's
/// earliest reminders, after any slots that have none.
func upcomingDoseSlots(_ regimen: DoseRegimen, now: Date, from: Date) -> [DoseSlot] {
    var out: [DoseSlot] = []
    for item in regimen.supplements {
        guard item.active, !item.course_complete, let memberName = regimen.living[item.member_id],
              let stored = item.schedule, stored.remind, let zone = stored.tz, !zone.isEmpty else { continue }
        // Noon plus whole days lands on every following date, across clock changes too.
        let noon = doseDueAt(todayIn(zone, now: now), "12:00", zone)
        let times = Set(item.reminder_times).sorted()
        for offset in 0..<DOSE_NOTICE_DAYS {
            let day = todayIn(zone, now: noon.addingTimeInterval(Double(offset) * 86400))
            if let start = item.started_on, day < start { continue }
            if let end = item.ended_on, day > end { continue }
            let schedule = scheduleOf(item, day)
            guard isDoseDay(schedule, day) else { continue }
            let logged = offset == 0 ? item.doses_today : 0
            guard logged < schedule.slots.count else { continue }
            let used = max(0, logged - max(0, schedule.slots.count - times.count))
            for time in times.dropFirst(used) {
                let at = doseDueAt(day, time, zone)
                guard at >= from else { continue }
                out.append(DoseSlot(supplementId: item.id, memberId: item.member_id, memberName: memberName,
                                    title: doseReminderTitle(item), day: day, time: time, at: at))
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

/// Dose notices on screen whose dose is no longer due: the feed lists neither the row nor the slot,
/// and the slot isn't one the server may still be about to list (`recent`).
func staleDoseNotices(_ onScreen: [String], feed: [NotificationOut], recent: Set<String>) -> [String] {
    let listed = Set(feed.map(\.id)).union(feed.compactMap { doseNoticeId($0) }).union(recent)
    return onScreen.filter { !listed.contains($0) }
}

/// The day and time a "✓ Taken" tap records. The dose is filed on the day the notice was for, so a tap
/// on yesterday's is not one more today; when it was taken is then not known. A notice shown ahead
/// of its day is a dose taken now. TWIN: Android notify/SupplementActionReceiver.kt.
func takenIntake(dueOn: String?, now: Date, zone: TimeZone = .current) -> SupplementIntakeCreate {
    let today = isoDate(now, in: zone)
    let day = dueOn.flatMap { $0 <= today ? $0 : nil }
    let past = day.map { $0 < today } ?? false
    return SupplementIntakeCreate(taken_on: day, source: "manual",
                                  taken_at: past ? nil : ISO8601DateFormatter().string(from: now))
}
