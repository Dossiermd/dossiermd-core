import Foundation

// Twin: web/src/lib/caregiver.ts ↔ Android ui/Caregiver.kt. Keep status/copy/capacity identical.
// The server counts; these helpers only present what it sent.
func caregiverStatus(_ m: CaregiverMemberRow) -> String {
    if m.critical_labs_recent > 0 || m.overdue_reminders > 0 || m.supplements_behind > 0 {
        return "attention"
    }
    if m.abnormal_labs_recent > 0 { return "review" }
    if m.supplements_tracked > 0 && (
        m.supplements_assessed == nil || m.supplements_unassessed == nil || (m.supplements_unassessed ?? 0) > 0
    ) { return "coverage" }
    if m.labs_recent > 0 || m.appointments_tracked > 0 || m.supplements_tracked > 0 { return "clear" }
    return "untracked"
}

func caregiverStatusLabel(_ status: String) -> String {
    switch status {
    case "attention": return "Needs attention"
    case "review": return "Results to review"
    case "coverage": return "Assessment incomplete"
    case "clear": return "No flagged issues"
    default: return "Not enough logged"
    }
}

let caregiverPercentCaption = "Lowest assessed item"

let caregiverUntrackedTitle = "No tracking data yet"
let caregiverUntrackedNote = "No appointments, recent lab results or scheduled regimen on record yet."
let caregiverSoloNote = "Caregiver overview brings together the people you help care for."

// Nobody but the signed-in person in the overview. Decided from the overview alone: the family's
// plan and seats say who could be added, never who is there.
func caregiverIsSolo(_ rows: [CaregiverMemberRow]) -> Bool { rows.allSatisfy(\.is_self) }

// The newest lab result and attended appointment, from dates already formatted for the reader.
// Nil when there is neither: the server never says whether a private one exists.
func caregiverLastRecorded(_ lab: String?, _ appointment: String?) -> String? {
    let parts = [lab.map { "Last lab result \($0)" }, appointment.map { "Last appointment \($0)" }].compactMap { $0 }
    return parts.isEmpty ? nil : parts.joined(separator: " · ")
}

func caregiverCoverageLine(_ m: CaregiverMemberRow) -> String {
    let tracked = m.supplements_tracked
    let items = tracked == 1 ? "item" : "items"
    if tracked == 0 { return "No scheduled regimen to assess" }
    guard let assessed = m.supplements_assessed, let unassessed = m.supplements_unassessed else {
        return "\(tracked) \(items) tracked; assessment coverage unavailable"
    }
    if assessed == 0 { return "\(tracked) \(items) tracked; none assessed yet" }
    let coverage = unassessed > 0 ? "\(unassessed) not yet assessed" : "all assessed"
    return "\(m.supplements_behind) of \(tracked) \(items) behind; \(coverage)"
}

func caregiverWindowLabel(_ days: Int) -> String {
    "Over the last \(days) \(days == 1 ? "day" : "days")"
}

func caregiverAdherenceValue(_ value: Double?) -> String {
    guard let value else { return "—" }
    return "\(Int((value * 100).rounded()))%"
}

// Create capacity only; visibility and the action's demo/offline write gates stay with callers.
func caregiverCanAddPerson(_ usage: UsageOut?, _ canEdit: Bool) -> Bool {
    guard let usage, canEdit else { return false }
    guard let seats = usage.member_seats else { return true }
    return usage.members_used < seats
}

// The function screens the overview lists: whichever questionnaires the server's catalog
// returns in these categories, in catalog order, labelled by their short name. Never a
// fixed list of keys — an edition without an instrument simply has no row for it.
let caregiverScreenCategories = ["cognition", "function", "falls"]

func caregiverScreens(_ catalog: [QuestionnaireDefOut]) -> [(key: String, label: String)] {
    catalog.filter { caregiverScreenCategories.contains($0.category) }.map { (key: $0.key, label: $0.short_name) }
}
