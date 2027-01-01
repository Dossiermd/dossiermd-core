import SwiftUI

// How one recorded dose reads. TWIN: Android ui/RegimenDaySheet.kt.
func regimenInspectionTime(_ at: String?) -> String {
    guard let at, let millis = isoMillis(at) else { return "Time not recorded" }
    var cal = Calendar(identifier: .gregorian); cal.timeZone = displayZone()
    let parts = cal.dateComponents([.hour, .minute], from: Date(timeIntervalSince1970: Double(millis) / 1000))
    return fmtTime(String(format: "%02d:%02d", parts.hour ?? 0, parts.minute ?? 0))
}
extension SupplementIntakeOut {
    /// A logged dose that was not skipped. A skipped one answers its reminder and counts as not taken.
    /// TWIN: web lib/supplements.ts, Android ui/RegimenPresentation.kt `isTaken`.
    var isTaken: Bool { status != "skipped" }
}
extension SupplementOut {
    /// Today's doses that are answered, taken or skipped. TWIN: web lib/supplements.ts,
    /// Android ui/RegimenPresentation.kt `answeredToday`.
    var answeredToday: Int { doses_today + skipped_today }
}
/// What follows today's count: " · 1 skipped", or nothing. TWIN: web lib/supplements.ts,
/// Android ui/RegimenPresentation.kt `skippedSuffix`.
func skippedSuffix(_ n: Int) -> String { n > 0 ? " · \(n) skipped" : "" }
/// A day's count in the history: "1 taken · 1 skipped". TWIN: Android takenLabel.
func takenLabel(_ entries: [SupplementIntakeOut]) -> String {
    let taken = entries.filter(\.isTaken).count
    return "\(taken) taken\(skippedSuffix(entries.count - taken))"
}
/// One logged dose in the history: its time, plus the recorded dose when it differed.
/// TWIN: Android intakeHistoryLabel; web DoseHistory day cells.
func intakeHistoryLabel(_ entry: SupplementIntakeOut) -> String {
    let time = regimenInspectionTime(entry.taken_at)
    return doseChipLabel(time == "Time not recorded" ? "time not recorded" : time, entry.dose, !entry.isTaken)
}
/// A day's line in the recent-doses list: every dose, or only the count when none has a time or
/// a recorded dose. TWIN: Android intakeHistoryDetail.
func intakeHistoryDetail(_ entries: [SupplementIntakeOut]) -> String {
    let recorded = entries.contains {
        !$0.isTaken || $0.taken_at != nil || !($0.dose ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
    guard recorded else { return "\(entries.count) dose\(entries.count == 1 ? "" : "s")" }
    return entries.sorted { ($0.taken_at ?? "") < ($1.taken_at ?? "") }.map(intakeHistoryLabel).joined(separator: ", ")
}
func regimenRemovalDescription(time: String, person: String, item: String, date: String, amount: String?, position: Int, count: Int, duplicate: Bool, skipped: Bool = false) -> String {
    "Remove the " + (skipped ? "skipped " : "") + (time == "Time not recorded" ? "dose with time not recorded" : "\(time) dose")
        + " · \(person) · \(item) · \(fmtDate(date))"
        + (duplicate ? " · \(amount ?? "Amount not recorded") · entry \(position) of \(count)" : "")
}
