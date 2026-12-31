import Foundation

// Twin: web/src/lib/schedule.ts ↔ android ui/CalendarOrdering.kt, on the vectors in
// tests/fixtures/reminder_due_v1.json. Month's same-day occurrences use this clock order.
// Untimed events follow timed events; the id makes equal times deterministic.
func eventTimeOrder(_ lhs: EventOut, _ rhs: EventOut) -> Bool {
    let left = lhs.scheduled_time.flatMap { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0 } ?? "99:99"
    let right = rhs.scheduled_time.flatMap { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0 } ?? "99:99"
    if left != right { return left < right }
    return lhs.id < rhs.id
}

// Agenda spans dates; Month's Today panel already selected one day's occurrences.
func eventChronologicalOrder(_ lhs: EventOut, _ rhs: EventOut) -> Bool {
    if lhs.scheduled_for != rhs.scheduled_for { return lhs.scheduled_for < rhs.scheduled_for }
    return eventTimeOrder(lhs, rhs)
}

/// A reminder by its type, or a custom one (type "other") the person made as a reminder.
/// TWIN: web/src/lib/schedule.ts ↔ Android ui/CalendarOrdering.kt.
func isReminderEvent(_ event: EventOut) -> Bool {
    event.is_reminder || REMINDER_EVENT_TYPES.contains(event.event_type)
}

/// What the Reminders page lists: every reminder, and each appointment still to come. A custom
/// appointment stays on the calendar. TWIN: as `isReminderEvent`.
func showsInReminders(_ event: EventOut, _ todayIso: String) -> Bool {
    isReminderEvent(event)
        || (event.status == "scheduled" && event.event_type != "other" && event.scheduled_for >= todayIso)
}

/// A reminder whose unanswered day is over once it passes ("hide past reminders"). A one-off custom
/// reminder stays until someone answers it. TWIN: as `isReminderEvent`.
func reminderLapses(_ event: EventOut) -> Bool {
    isReminderEvent(event) && (event.event_type != "other" || event.recurrence_interval != nil)
}

/// A reminder that is turned off. An appointment stays planned when its reminder is off.
/// TWIN: as `isReminderEvent`; the server leaves these out of `GET /events` by default.
func isReminderOff(_ event: EventOut) -> Bool {
    !event.remind && event.status == "scheduled" && isReminderEvent(event)
}

// The server resolved the instant (`reminder_due_at`); without one, the start of its day (UTC).
private func dueInstant(_ event: EventOut) -> Date {
    let raw = event.reminder_due_at ?? "\(event.scheduled_for)T00:00:00Z"
    return (try? Date(raw, strategy: .iso8601)) ?? .distantFuture
}

/// Reminders by the instant they are due, then id.
func reminderDueOrder(_ lhs: EventOut, _ rhs: EventOut) -> Bool {
    let left = dueInstant(lhs), right = dueInstant(rhs)
    return left != right ? left < right : lhs.id < rhs.id
}

/// Due now: it is on, its instant has come and nobody has resolved it.
func isReminderDue(_ event: EventOut, _ now: Date) -> Bool {
    event.remind && event.status == "scheduled" && dueInstant(event) <= now
}

let ANY_TIME_TODAY = "Any time today"
let REMINDER_ZONE_MISSING = "Time zone not set — review reminder"

private func isBlank(_ value: String?) -> Bool {
    (value ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
}

/// A timed reminder that never named its zone, so its time is a guess. A regimen's reminder takes
/// its zone from the regimen's own schedule and is not reviewed here.
func reminderZoneMissing(_ event: EventOut) -> Bool {
    isReminderEvent(event) && !isBlank(event.scheduled_time)
        && (event.timezone ?? "").isEmpty && event.supplement_id == nil
}

/// What a reminder's row adds about its time; nil when the clock time says it all.
func reminderTimeNote(_ event: EventOut, _ todayIso: String) -> String? {
    guard event.status == "scheduled", isReminderEvent(event) else { return nil }
    if reminderZoneMissing(event) { return REMINDER_ZONE_MISSING }
    return isBlank(event.scheduled_time) && event.scheduled_for == todayIso ? ANY_TIME_TODAY : nil
}
