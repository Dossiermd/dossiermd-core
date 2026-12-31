import SwiftUI

// TWIN: web components/RegimenDaySheet.tsx ↔ Android ui/RegimenDaySheet.kt.
// Empty future windows have no picker. TWIN: Android regimenHistoryDates; web IntakeHistory.
func regimenHistoryDates(_ start: String, _ today: String) -> ClosedRange<String>? {
    guard start <= today else { return nil }
    return start...today
}

struct RegimenDaySheetState {
    private(set) var date: String?
    private(set) var removalId: String?
    mutating func select(_ day: String) { date = day; removalId = nil }
    mutating func requestRemoval(_ id: String) { if date != nil { removalId = id } }
    mutating func dismiss() { date = nil; removalId = nil }
    mutating func confirmRemoval() -> String? {
        guard date != nil else { return nil }
        defer { removalId = nil }
        return removalId
    }
}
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
/// TWIN: Android intakeHistoryLabel; web SupplementsPage IntakeHistory tooltip.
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

struct RegimenDaySheet: View {
    let date: String
    let personName: String
    let supplement: SupplementOut
    let history: LoadState<[SupplementIntakeOut]>
    let editable: Bool
    let busy: Bool
    let error: String?
    let onDismiss: () -> Void
    let onRemove: (String) -> Void
    var onRetry: (() -> Void)? = nil
    @State private var state = RegimenDaySheetState()
    private var rows: [SupplementIntakeOut] { (history.value ?? []).filter { $0.taken_on == date } }
    private var selected: SupplementIntakeOut? { rows.first { $0.id == state.removalId } }
    private func description(_ row: SupplementIntakeOut) -> String {
        let time = regimenInspectionTime(row.taken_at)
        return regimenRemovalDescription(time: time, person: personName, item: supplement.name, date: date, amount: row.dose,
            position: (rows.firstIndex { $0.id == row.id } ?? 0) + 1, count: rows.count,
            duplicate: rows.filter { regimenInspectionTime($0.taken_at) == time }.count > 1,
            skipped: !row.isTaken)
    }
    private var summary: String {
        let expected = doseTargetLabel(supplement, scheduleOf(supplement, date), date)
        let first = supplement.started_on ?? history.value?.filter(\.isTaken).map(\.taken_on).min() ?? date
        let outside = date < first || supplement.ended_on.map { date > $0 } == true
        let status = outside ? "outside active period" : expected
        return "\(takenLabel(rows)) · \(status)"
    }
    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Text("\(personName) · \(supplement.name) · \(fmtDayHeading(date, includeYear: true))")
                    switch history {
                    case .loading: Text("Loading dose history…")
                    case .failed:
                        Text("Dose history is unavailable. Try again.")
                        if let onRetry { Button("Try again", action: onRetry).frame(minHeight: 44) }
                    case .loaded:
                        Text(summary)
                        ForEach(rows) { row in
                            VStack(alignment: .leading, spacing: 8) {
                                Text((row.isTaken ? "" : "Skipped · ") + regimenInspectionTime(row.taken_at))
                                if let dose = row.dose { Text(dose) }
                                if editable {
                                    Button("Remove this entry") { state.requestRemoval(row.id) }
                                        .frame(minHeight: 44).disabled(busy)
                                        .accessibilityHint(description(row))
                                }
                            }
                        }
                    }
                    if let error { Text(error).accessibilityAddTraits(.updatesFrequently) }
                    Button("Go back") { state.dismiss(); onDismiss() }.frame(minHeight: 44)
                }
                .padding(16).frame(maxWidth: .infinity, alignment: .leading)
            }
            .navigationTitle("Dose history").navigationBarTitleDisplayMode(.inline)
            .background(Color.brandBackground)
        }
        .onAppear { state.select(date) }
        .onChange(of: date) { _, day in state.select(day) }
        .onDisappear { state.dismiss() }
        .alert("Remove this entry?", isPresented: Binding(get: { selected != nil }, set: { if !$0 { state.select(date) } }), presenting: selected) { row in
            Button("Remove this entry", role: .destructive) {
                if editable && !busy && rows.contains(where: { $0.id == row.id }) {
                    state.requestRemoval(row.id)
                    if let id = state.confirmRemoval() { onRemove(id) }
                }
            }.disabled(busy || !editable)
            Button("Go back", role: .cancel) { state.select(date) }
        } message: { row in Text(description(row)) }
    }
}
