import SwiftUI

// Port of android ui/Screens.kt — ImportDataScreen.
// Under the file-vs-connection cadence split this screen owns everything one-off and FILE
// based: all 7 parsers, the dry-run preview, the import history, and the provenance
// inventory. The Apple Health card moved to Integrations (it is a connection, not a file).

/// "Import data" — the single home for file-based ingestion. Mirrors the web ImportDataPage.
struct ImportDataScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session

    @ObservedObject private var activePerson = ActivePerson.shared
    @ObservedObject private var importsRefresh = ImportsRefresh.shared
    @StateObject private var actions = ActionWrites()
    @State private var sourcesRefresh = 0
    @State private var removing: HealthSourceOut?
    @State private var sources: LoadState<[HealthSourceOut]> = .loading
    /// A measurement page's import link names the person (adopted into the header
    /// switcher once, after a roster check) and the series (context only — no metric filter).
    var preselectMemberId: String? = nil
    var preselectMetric: String? = nil
    @State private var adopted = false
    @State private var roster: LoadState<[MemberDto]> = .loading

    /// Never a silent fallback to self: until the linked person is confirmed, nothing uploads.
    /// TWIN: Android ImportDataScreen `uploadBlocked`.
    private var uploadBlocked: String? {
        guard preselectMemberId != nil, !adopted else { return nil }
        switch roster {
        case .loading: return "Checking who these readings are for…"
        case .failed: return "Couldn't check who these readings are for. Choose the person with the switcher at the top."
        default: return "We couldn't find that person in this family. Choose who these readings are for with the switcher at the top."
        }
    }

    var body: some View {
        let repo = vm.repo
        let fid = session.activeFamilyId
        // Sources belong to a specific person — scope to the active person (header switcher).
        let activeMember = activePerson.memberId ?? session.selfMemberId
        let editable = canEdit(session)

        ScreenColumn("Import data") {
            MutedText("Bring readings in from a file you already have.")
            // ONE predicate gates every file-import surface: edit rights AND the operator flag.
            if adopted, let preselectMetric, preselectMemberId == activeMember {
                SectionCard("Importing") {
                    Text(importForPersonBanner((roster.value ?? []).first { $0.id == activeMember }?.display_name ?? "this person"))
                    MutedText("Opened from: \(prettyMetric(preselectMetric.hasPrefix("other:") ? "other" : preselectMetric, preselectMetric.hasPrefix("other:") ? String(preselectMetric.dropFirst(6)) : nil))")
                }
            }
            if fileImportEnabled(session), let blocked = uploadBlocked {
                MutedText(blocked)
            } else if fileImportEnabled(session) {
                ImportFromFileCard(vm: vm, session: session)
            } else if !editable {
                MutedText(VIEW_ONLY_MESSAGE + " — importing is off.")
            } else {
                MutedText("File import is switched off for this account.")
            }
            ImportHistoryCard(vm: vm, session: session, memberId: activeMember)
            SectionCard("Where your readings come from") {
                // "No registered sources" would suggest a user registers one by hand, which the
                // help copy explicitly says is not how this works (twin: web ImportDataPage.tsx).
                ListState(
                    state: sources,
                    empty: "Nothing has fed this record yet. Import a file above, or sync from HealthKit.",
                    onRetry: { sourcesRefresh += 1 }
                ) { list in
                    ForEach(list) { s in
                        VStack(spacing: 0) {
                            HStack(spacing: 12) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(s.label).font(.body)
                                    MutedText(
                                        "\(s.reading_count) reading(s)" +
                                        (s.last_synced_at.map { " · last \(fmtDate($0))" } ?? "")
                                    )
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                if editable {
                                    Button("Remove", role: .destructive) { removing = s }
                                    .buttonStyle(.plain)
                                    .foregroundStyle(Color.brandDestructive)
                                }
                            }
                            Divider().overlay(Color.brandBorder)
                        }
                    }
                }
            }
        }
        .actionWriteErrors(actions)
        .confirmDialog(
            "Remove \(removing?.label ?? "source")?",
            isPresented: Binding(get: { removing != nil }, set: { if !$0 { removing = nil } }),
            message: "This removes it from your sources list. Readings already imported stay in your record.",
            confirmLabel: "Remove source"
        ) {
            guard let source = removing else { return }
            actions.run("remove|\(source.id)", "Couldn't remove \(source.label). Try again.", deleting: true) {
                try await repo.api.deleteHealthSource(fid, source.id)
            } onDone: { sourcesRefresh += 1 }
        }
        .loadTask(id: "\(fid)|import-roster|\(preselectMemberId ?? "")", into: $roster) {
            try await vm.repo.api.members(fid)
        }
        // A person whose health details live in another family is never an import target here.
        // TWIN: Android ImportDataScreen (`linked_unit_name == null`) / web ImportDataPage.
        .onChange(of: roster.value?.filter { $0.linked_unit_name == nil }.map(\.id) ?? []) { _, ids in
            guard !adopted, let preselectMemberId, ids.contains(preselectMemberId) else { return }
            activePerson.memberId = preselectMemberId
            adopted = true
        }
        .loadTask(
            id: "\(fid)|\(activeMember ?? "")|\(sourcesRefresh)|\(importsRefresh.version)",
            into: $sources
        ) {
            try await vm.repo.api.healthSources(fid, memberId: activeMember)
        }
        // Not `sheet(item:)`: a new person means a new run, which would close and reopen the sheet.
        .sheet(isPresented: Binding(get: { vm.importPreview != nil }, set: { if !$0 { vm.clearImportPreview() } })) {
            if let p = vm.importPreview { ImportPreviewDialog(
                preview: p,
                members: roster.value ?? [],
                reading: vm.importing,
                error: vm.importMessage,
                fileBytes: vm.importFileBytes,
                committing: vm.importCommitting,
                onChangePerson: { vm.changeImportPerson(session: session, memberId: $0) },
                onCommit: {
                    vm.commitImport(session: session, runId: p.run_id) {
                        sourcesRefresh += 1
                        ImportsRefresh.shared.bump()
                    }
                },
                onDismiss: { vm.clearImportPreview() }
            )
            .presentationDetents([.medium, .large]) }
        }
    }
}

/// The staged dry run, reviewed before anything is written: the headline, the four-figure row
/// (New / Already there / Unreadable / In file — every addend from the server), the date span,
/// per-metric rows with value ranges AND units so a lb/kg mis-parse is visible before commit,
/// the warnings, an expandable list of row errors, and a primary button carrying the real count.
///
/// The dedup line renders EVEN WHEN nothing was duplicated.
/// Twin: android `ImportPreviewDialog` in ui/ImportSection.kt.
struct ImportPreviewDialog: View {
    let preview: ImportPreviewOut
    var members: [MemberDto] = []
    var reading = false
    var error: String?
    var fileBytes: Int64?
    let committing: Bool
    /// Reads the same file again for the person picked.
    var onChangePerson: (String) -> Void = { _ in }
    let onCommit: () -> Void
    let onDismiss: () -> Void
    @State private var choosing = false
    /// The person picked, held while "Use mobile data?" is open.
    @State private var confirming: String?
    /// A person whose records live in another family is never an import target here.
    private var people: [MemberDto] { members.filter { $0.linked_unit_name == nil } }
    private var issues: [ImportIssue] { importPreviewIssues(preview) }
    private var rowIssues: [ImportIssue] { issues.filter { $0.row != nil && preview.skipped > 0 } }
    private var fileIssues: [ImportIssue] { issues.filter { $0.row == nil || preview.skipped == 0 } }
    private var warnings: [String] { importPreviewWarnings(preview) }

    var body: some View {
        ScreenColumn(importPreviewHeadline(preview)) {
            FormActionMessage(error: error)
            SectionCard {
                Text(importPersonLine(members.first { $0.id == preview.member_id }?.display_name)).font(.headline)
                if people.count > 1 {
                    if choosing {
                        ChipRow(options: people.map { ($0.id, $0.display_name) }, selected: preview.member_id, onSelect: changePerson)
                            .disabled(reading || committing)
                        MutedText(reading ? "Reading the file…" : IMPORT_CHANGE_PERSON_HINT)
                    } else {
                        Button("Change person") { choosing = true }.buttonStyle(.bordered).disabled(committing)
                    }
                }
                MutedText(preview.filename)
                ImportFigures(preview: preview)
                MutedText(importDedupLine(preview.duplicates))
                if let start = preview.span_start, let end = preview.span_end {
                    MutedText("Covers \(fmtDate(start)) – \(fmtDate(end))")
                }
            }
            if !preview.series.isEmpty {
                SectionCard("What's in the file") {
                    ForEach(preview.series.indices, id: \.self) { index in
                        let s = preview.series[index]
                        // Twins: web ImportPreviewCard.tsx ↔ Android ImportSection.kt.
                        VStack(alignment: .leading, spacing: 4) {
                            Text(s.label).font(.headline)
                            MutedText("\(importCount(s.count)) reading(s)")
                            let parts = importSeriesText(s).components(separatedBy: " · ")
                            ForEach(parts.indices, id: \.self) { Text(parts[$0]).fixedSize(horizontal: false, vertical: true) }
                            if let status = importSeriesStatus(s) {
                                Pill(
                                    text: status == "high" ? "High" : status == "low" ? "Low" : "Within reference range",
                                    tone: status == "normal" ? .SAGE : .OCHRE,
                                    foreground: Color.brandForeground
                                )
                                .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                }
            }
            if !preview.normalised_units.isEmpty || !warnings.isEmpty
                || !preview.rejected.isEmpty || !issues.isEmpty {
                SectionCard("Before you import") {
                    ForEach(preview.normalised_units.keys.sorted(), id: \.self) { from in
                        MutedText("Units tidied: \(from) → \(preview.normalised_units[from] ?? "")")
                    }
                    ForEach(warnings.indices, id: \.self) { MutedText(warnings[$0]) }
                    if !preview.rejected.isEmpty {
                        Text("Refused as implausible").font(.subheadline)
                        ForEach(preview.rejected, id: \.reason) { r in
                            MutedText(
                                [r.metric, r.value.map { "\($0)" }, r.unit,
                                 r.measured_at.map { fmtDate($0) }, r.reason]
                                    .compactMap { $0 }.joined(separator: " · ")
                            )
                        }
                    }
                    ForEach(fileIssues.indices, id: \.self) { index in
                        Text("File problem").font(.headline)
                        ImportIssueDetails(issue: fileIssues[index])
                    }
                    if !rowIssues.isEmpty {
                        ExpandSection(importErrorsLabel(preview)) {
                            ForEach(rowIssues.indices, id: \.self) { ImportIssueDetails(issue: rowIssues[$0]) }
                            if let note = importErrorsTruncatedNote(preview) { MutedText(note) }
                        }
                        MutedText(
                            // This view only ever renders the STAGED preview, never a committed
                            // result (twin: web ImportPreviewCard.tsx, which tenses this
                            // "did"/"do" on `committed` — here it is always "do" land, never "did").
                            "Fix these in the file and import it again — the readings that do " +
                            "land won't be duplicated."
                        )
                    }
                }
            }
            Button(action: onCommit) {
                // Twins: Android ImportPreviewDialog and web ImportPreviewCard grow with wrapped text.
                Text(committing ? "Importing…" : importCommitLabel(preview))
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.brandProminent)
            .disabled(committing || reading || preview.staged == 0)
            Button("Cancel", action: onDismiss).buttonStyle(.bordered)
        }
        .onChange(of: preview.run_id) { choosing = false }
        .confirmDialog(
            "Use mobile data?",
            isPresented: Binding(get: { confirming != nil }, set: { if !$0 { confirming = nil } }),
            message: mobileDataConfirmMessage(sizeBytes: fileBytes, verb: "upload"),
            confirmLabel: "Upload now",
            isDestructive: false
        ) {
            if let confirming { onChangePerson(confirming) }
        }
    }

    /// Another person means sending the file again, so a large one asks on mobile data first.
    private func changePerson(_ id: String) {
        guard id != preview.member_id else { return }
        if shouldConfirmLargeTransfer(sizeBytes: fileBytes, wifiOnly: TokenStore().bgWifiOnly(),
                                      isMetered: NetworkStatus.shared.isExpensive) {
            confirming = id
        } else {
            onChangePerson(id)
        }
    }
}

/// Twins: Android ImportSection.kt ImportFigures; web ImportPreviewCard's word-wrapping grid.
struct ImportFigures: View {
    let preview: ImportPreviewOut
    private var figures: [(String, String)] { importFigureRow(preview) }

    var body: some View {
        // ViewThatFits measures the native text at the current Dynamic Type size. Fixed
        // intrinsic labels make an undersized grid fail the fit instead of splitting words.
        ViewThatFits(in: .horizontal) {
            grid(columns: 4)
            grid(columns: 2)
            VStack(spacing: 8) {
                ForEach(figures.indices, id: \.self) { i in
                    ViewThatFits(in: .horizontal) {
                        figureRow(figures[i], wrapLabel: false).fixedSize()
                        figureRow(figures[i], wrapLabel: true)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
        .frame(maxWidth: .infinity)
    }

    private func grid(columns: Int) -> some View {
        Grid(horizontalSpacing: 8, verticalSpacing: 8) {
            ForEach(0..<(figures.count / columns), id: \.self) { row in
                GridRow {
                    ForEach(0..<columns, id: \.self) { column in
                        let figure = figures[row * columns + column]
                        VStack(spacing: 2) {
                            Text(figure.1).font(.title3)
                            MutedText(figure.0)
                        }
                        .fixedSize()
                    }
                }
            }
        }
        .fixedSize()
    }

    private func figureRow(_ figure: (String, String), wrapLabel: Bool) -> some View {
        HStack(spacing: 8) {
            Text(figure.1).font(.title3)
                .frame(maxWidth: .infinity, alignment: .leading)
            // If the complete row cannot fit, break only at the label's spaces. Each
            // word retains its intrinsic width; the remaining space belongs to the value.
            MutedText(wrapLabel ? figure.0.replacingOccurrences(of: " ", with: "\n") : figure.0)
                .fixedSize()
                .accessibilityLabel(figure.0)
        }
    }
}

private struct ImportIssueDetails: View {
    let issue: ImportIssue
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            if let column = issue.column { Text(column).font(.headline) }
            MutedText(issue.message)
            MutedText(importIssueAction(issue.code))
        }
        .fixedSize(horizontal: false, vertical: true)
    }
}

/// "Recent imports" — the persisted history. Never shows `pending` staging rows (the server
/// filters them); "View all" widens the server-side limit rather than opening a second screen.
/// Shares its live-refresh-via-singleton shape ([ImportsRefresh], observed + bumped on the SSE
/// event) with App/AppSignals.swift's [ExportsRefresh] — not its "no limit, show every job"
/// list shape. Twin: android `ImportHistoryCard`.
struct ImportHistoryCard: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let memberId: String?

    @ObservedObject private var importsRefresh = ImportsRefresh.shared
    @State private var showAll = false
    @State private var history: LoadState<ImportRunListOut> = .loading
    @State private var retry = 0

    var body: some View {
        let fid = session.activeFamilyId
        SectionCard("Recent imports", action: {
            Button(showAll ? "Show fewer" : "View all") { showAll.toggle() }
                .buttonStyle(.plain)
                .foregroundStyle(Color.brandPrimary)
        }) {
            switch history {
            case .loading:
                ProgressView().controlSize(.small)
            case .failed:
                SectionReadError("your recent imports") { retry += 1 }
            case .loaded(let list):
                let shown = showAll ? list.runs : Array(list.runs.prefix(3))
                if shown.isEmpty {
                    MutedText("No imports yet.")
                }
                ForEach(shown) { r in
                    RowItem(
                        title: r.filename,
                        subtitle: "\(importRunSummary(r)) · \(fmtDate(r.created_at))"
                    )
                }
                MutedText(
                    "Files up to \(list.limits.max_upload_mb) MB · up to " +
                    "\(importCount(list.limits.max_import_rows)) readings written per import."
                )
            }
        }
        .loadTask(
            id: "\(fid)|\(memberId ?? "")|\(showAll)|\(importsRefresh.version)|\(retry)",
            into: $history
        ) {
            try await vm.repo.listImportRuns(
                familyId: fid, memberId: memberId, limit: showAll ? 100 : 20
            )
        }
    }
}
