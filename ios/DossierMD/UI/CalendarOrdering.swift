import Foundation

// Twin: android ui/CalendarOrdering.kt. Month's same-day occurrences use this clock order.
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
