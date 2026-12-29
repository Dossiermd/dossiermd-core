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
    @State private var retry = 0
    @State private var entries: LoadState<[AuditEntryOut]> = .loading
    @State private var more = HistoryContinuationState()
    /// The filters the entries on screen were read with: an older page has to use the same ones.
    @State private var loadedFilter = AuditFilter()
    @State private var exportTask: Task<Void, Never>?
    @State private var exportError: String?

    var body: some View {
        let fid = session.activeFamilyId

        // A single top-level lazy column so a long audit history renders only its visible rows.
        LazyScreenColumn("Activity log") {
            MutedText(
                "Every action in this family — by you, co-members, connected families, and background services — newest first."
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
                Button(exportTask == nil ? "Export JSON" : "Preparing export…") { startExport(fid) }
                    .buttonStyle(.bordered)
                    .disabled(exportTask != nil)
                MutedText(
                    "Exports all entries matching these filters, including older pages. The file includes actor names, resource references and recorded reasons."
                )
                if let exportError { WriteErrorText(message: exportError) }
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
                    HistoryContinuation(rows: $entries, state: $more, idOf: { $0.id }) { [repo, loadedFilter] cursor in
                        try await repo.api.auditHistory(fid, filter: loadedFilter, cursor: cursor)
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
        .loadTask(
            id: "\(fid)|\(actor)|\(q)|\(range.preset)|\(range.start ?? "")|\(range.end ?? "")|\(retry)",
            into: $entries
        ) {
            let filter = auditFilter(actor: actor, query: q, range: range)
            let window = try await repo.api.auditHistory(fid, filter: filter)
            try Task.checkCancellation()
            loadedFilter = filter
            more = HistoryContinuationState(window)
            return window.items
        }
        // Leaving the page or switching family stops an export, so no file arrives afterwards.
        .onChange(of: fid) { _, _ in stopExport() }
        .onDisappear { stopExport() }
    }

    @MainActor
    private func stopExport() {
        exportTask?.cancel()
        exportTask = nil
        exportError = nil
    }

    @MainActor
    private func startExport(_ familyId: String) {
        exportError = nil
        var filter = auditFilter(actor: actor, query: search.trimmingCharacters(in: .whitespacesAndNewlines), range: range)
        filter.end = filter.end ?? auditInstant(Date())
        let generation = repo.tokens.displayGeneration()
        exportTask = Task { @MainActor [repo, filter] in
            var failure: String?
            do {
                try await downloadZip(
                    fileId: UUID().uuidString, format: .json, tokens: repo.tokens,
                    ownerValid: { !Task.isCancelled && repo.tokens.displayGeneration() == generation }
                ) {
                    let file = try await OfflinePolicy.withDeadline(OfflinePolicy.longRequestDeadline, {
                        try await readAuditExport(familyId: familyId, filter: filter) { cursor, limit in
                            try await repo.api.auditLog(familyId, limit: limit, cursor: cursor, actor: filter.actor,
                                                        q: filter.query, start: filter.start, end: filter.end)
                        }
                    })
                    guard let file else { throw URLError(.timedOut) }
                    return file
                }
            } catch {
                failure = error is AuditExportTooLarge ? AUDIT_EXPORT_TOO_LARGE : AUDIT_EXPORT_FAILED
            }
            // A stopped export has already been cleared, and another may be running.
            guard !Task.isCancelled else { return }
            exportTask = nil
            exportError = failure
        }
    }
}
