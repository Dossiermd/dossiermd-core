import SwiftUI

// Port of android ui/Screens.kt — AuditScreen (humanizeAction is shared from DashboardScreen.swift).

/**
 * Activity log — the dedicated, filterable view of this unit's append-only audit trail
 * (parity with the web Activity log page). Filters (actor / free-text / date range) and
 * paging are server-side; the compact recent glance stays on the Settings screen.
 */
struct AuditScreen: View {
    let repo: DossierMDRepository
    let session: Session

    @State private var actor = "all" // all | people | system
    @State private var search = ""
    @State private var q = ""
    // Shared date-range picker (same as the Measurements screen); "all" = no date filter.
    @State private var range = TimeRangeSel(preset: "all")
    @State private var limit = 100
    @State private var retry = 0
    @State private var entries: LoadState<[AuditEntryOut]> = .loading

    var body: some View {
        let fid = session.activeFamilyId

        // A single top-level lazy column so a long audit history renders only its visible rows.
        LazyScreenColumn("Activity log") {
            MutedText(
                "Every action in this unit — by you, co-members and background services — newest first."
            )
            SectionCard("Filters") {
                Field("Search actions, resources or reasons", text: $search)
                MutedText("Actor")
                ChipRow(
                    options: [("all", "Everyone"), ("people", "People"), ("system", "System")],
                    selected: actor
                ) { actor = $0 }
                MutedText("Date range")
                TimeRangeChips(value: range) { range = $0 }
            }
            switch entries {
            case .loading:
                ProgressView().controlSize(.small)
            case .failed:
                SectionReadError("this activity log") { retry += 1 }
            case .loaded(let list):
                if list.isEmpty {
                    EmptyState(icon: "tray", title: "No activity matches these filters.")
                } else {
                    ForEach(list) { a in
                        RowItem(
                            title: humanizeAction(a.action),
                            subtitle: "\(a.actor_label) · \(fmtDate(a.created_at))" +
                                (a.reason.map { " · \($0)" } ?? "")
                        )
                    }
                    if list.count >= limit {
                        Button {
                            limit += 100
                        } label: {
                            Text("Load more").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                    }
                }
            }
        }
        // Debounce the free-text search so we don't scan on every keystroke.
        .task(id: search) {
            try? await Task.sleep(nanoseconds: 300_000_000)
            if !Task.isCancelled {
                q = search.trimmingCharacters(in: .whitespacesAndNewlines)
            }
        }
        // Any filter change resets paging back to the first page.
        .onChange(of: actor) { _, _ in limit = 100 }
        .onChange(of: q) { _, _ in limit = 100 }
        .onChange(of: range) { _, _ in limit = 100 }
        .loadTask(
            id: "\(fid)|\(actor)|\(q)|\(range.preset)|\(range.start ?? "")|\(range.end ?? "")|\(limit)|\(retry)",
            into: $entries
        ) {
            let (rangeStart, rangeEnd) = rangeBounds(range)
            return try await repo.api.auditLog(
                fid,
                limit: limit,
                actor: actor == "all" ? nil : actor,
                q: q.isEmpty ? nil : q,
                start: rangeStart.map { "\($0)T00:00:00" },
                end: range.preset == "all" ? nil : "\(rangeEnd)T23:59:59"
            )
        }
    }
}
