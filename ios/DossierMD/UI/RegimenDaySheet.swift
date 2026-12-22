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
func regimenRemovalDescription(time: String, person: String, item: String, date: String, amount: String?, position: Int, count: Int, duplicate: Bool) -> String {
    (time == "Time not recorded" ? "Remove the dose with time not recorded" : "Remove the \(time) dose")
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
            duplicate: rows.filter { regimenInspectionTime($0.taken_at) == time }.count > 1)
    }
    private var summary: String {
        let expected = doseTarget(supplement, scheduleOf(supplement, date), date)
        let first = supplement.started_on ?? history.value?.map(\.taken_on).min() ?? date
        let outside = date < first || supplement.ended_on.map { date > $0 } == true
        let status = outside ? "outside active period" : (expected.map { $0 == 0 ? "not scheduled" : "\($0) expected" } ?? "as needed")
        return "\(rows.count) taken · \(status)"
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
                                Text(regimenInspectionTime(row.taken_at))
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
