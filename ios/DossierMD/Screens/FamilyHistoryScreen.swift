import SwiftUI

// Port of the Family-history slice of android ui/Screens.kt — FamilyHistoryScreen and its detail
// dialog; the rows are UI/FamilyHistory.swift. The rest of Screens.kt is ported in its own files.

// --- Family history (read-only) -------------------------------------------

/// Family evidence for one SUBJECT: `subjectMemberId` is the caller's validated selection at
/// entry (nil = self); every read is scoped to family + subject and sends it explicitly
/// (`root_member_id`), and opening a relative goes through `onOpenRelative` with the subject, so
/// inspecting a relative never changes the global person selection. "Add a relative" opens the
/// two-stage `FamilyHistoryCapture`. Twins: Android `ui/FamilyHistoryScreen.kt`, web `FamilyHistoryPage`.
struct FamilyHistoryScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var subjectMemberId: String? = nil
    var onOpenRelative: (_ relativeId: String, _ subjectId: String?) -> Void = { _, _ in }
    // The capture keeps the roster it opened with: its own saves refresh the reads, and a reload must
    // never dismiss a capture holding a saved relative (TWIN: Android captureRoster, TreeScreen addMembers).
    @State private var captureRoster: [MemberDto]?
    // The last answered roster: a refresh (e.g. after a capture save) must not flip a validated
    // subject back to pending; a failed first read resolves to the caller. TWIN: Android knownRoster.
    @State private var knownRosterIds: [String]?

    @State private var refresh = 0
    @ObservedObject private var sharingRefresh = SharingRefresh.shared
    @State private var history: LoadState<[FamilyHistoryEntry]> = .loading
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var tree: LoadState<TreeResponse> = .loading
    @State private var records: LoadState<RecordsRead> = .loading
    // The opened row's full detail (inheritance pattern + notes); inline rows stay terse.
    @State private var detail: HereditaryRow?
    // The server refused one of the reads, so nothing already read stays on screen.
    // TWIN: Android FamilyHistoryAuthorizationOwner.
    @State private var accessRejected = false

    private var fid: String { session.activeFamilyId }

    /// Validated against this family's roster before any subject-rooted read.
    private var subject: FamilyHistorySubject {
        familyHistorySubject(subjectMemberId, selfMemberId: session.selfMemberId, rosterIds: knownRosterIds)
    }
    private var subjectId: String? { if case .resolved(let id) = subject { return id } else { return nil } }
    private var subjectKey: String { if case .resolved(let id) = subject { return "s:\(id ?? "")" } else { return "pending" } }
    private var subjectName: String? {
        guard let id = subjectId, id != session.selfMemberId else { return nil }
        return members.value?.first { $0.id == id }?.display_name
    }

    /// One read of this family's history; a refused one hides everything the others brought. Only
    /// DossierMD's own refusal counts: a captive portal's page must not close an open capture.
    @MainActor private func protected<T>(_ read: () async throws -> T) async throws -> T {
        do { return try await read() } catch {
            if !Task.isCancelled, OfflinePolicy.isSessionRejected(error), OfflinePolicy.isApiRejection(error) {
                accessRejected = true
                detail = nil
                captureRoster = nil
            }
            throw error
        }
    }

    private func retryAfterRejection() {
        history = .loading
        members = .loading
        tree = .loading
        records = .loading
        knownRosterIds = nil // the subject waits for the roster again, never falling back to the caller
        accessRejected = false
        refresh += 1
    }

    /// Names a condition shared about the subject themself.
    private var subjectLabel: String {
        subjectId == nil || subjectId == session.selfMemberId ? "You" : subjectName ?? "This person"
    }

    /// Every hereditary condition in the subject's blood relatives (degree ≥ 1), from shared
    /// family history plus locally recorded hereditary records.
    private var exposures: [HereditaryRow] {
        hereditaryRows(history: history.value ?? [], records: records.value?.rows ?? [], members: members.value ?? [], tree: tree.value)
    }

    @ViewBuilder private var exposureList: some View {
        let exposures = self.exposures
        let failed = history.error != nil || records.error != nil || records.value?.complete == false || tree.error != nil
        if history.isLoading || records.isLoading || tree.isLoading {
            MutedText("Checking family history…")
        } else if failed && exposures.isEmpty {
            // Never "No hereditary conditions" while a read failed: that would be a false all-clear.
            ReadFactSectionError(message: emergencySectionError("the hereditary conditions in this family"), retryLabel: "Try again", onRetry: { refresh += 1 })
        } else {
            if failed {
                ReadFactSectionError(message: "Some family records could not be loaded. The summary may be incomplete.", retryLabel: "Try again", onRetry: { refresh += 1 })
            }
            if exposures.isEmpty {
                MutedText("No hereditary conditions among your blood relatives yet.")
            } else {
                ForEach(exposures) { row in
                    FamilyHistoryConditionRow(row: row, onClick: { detail = row })
                }
            }
        }
    }

    var body: some View {
        ScreenColumn("Family history") {
            if accessRejected {
                ReadFactSectionError(message: "Access to this family history was rejected. Try again before showing protected family records.", retryLabel: "Try again", onRetry: retryAfterRejection)
            } else {
                sections
            }
        }
        .onChange(of: members.value, initial: true) { _, value in
            if let value { knownRosterIds = value.map(\.id) }
            else if members.error != nil, knownRosterIds == nil { knownRosterIds = [] }
        }
        .onChange(of: members.error != nil) { _, failed in if failed, knownRosterIds == nil { knownRosterIds = [] } }
        .sheet(isPresented: Binding(get: { captureRoster != nil && canEdit(session) }, set: { if !$0 { captureRoster = nil } })) {
            if let roster = captureRoster {
                FamilyHistoryCapture(repo: repo, session: session, familyId: fid, subjectId: subjectId, members: roster,
                                     onChanged: { refresh += 1 }, onClose: { captureRoster = nil })
                    .id("\(session.me.id)|\(fid)|\(subjectId ?? "")|capture")
            }
        }
        .sheet(item: $detail) { row in
            HereditaryDetailDialog(row: row) { detail = nil }
        }
        .loadTask(id: "\(fid)|\(refresh)|\(sharingRefresh.version)|\(subjectKey)", session: session, flags: ["family_history"], into: $history) {
            // A non-self subject waits for the roster to validate it; nothing is read before then.
            guard case .resolved(let root) = subject else { try await Task.sleep(nanoseconds: .max); throw CancellationError() }
            do {
                let entries = try await protected { try await repo.api.familyHistory(fid, rootMemberId: root).entries }
                // A copied detail must never outlive the current recipient read.
                await MainActor.run { detail = nil }
                return entries
            } catch {
                await MainActor.run { detail = nil }
                throw error
            }
        }
        .loadTask(id: "\(fid)|\(refresh)", session: session, flags: ["family_history"], into: $members) { try await protected { try await repo.api.members(fid) } }
        .loadTask(id: "\(fid)|\(refresh)|\(subjectKey)", session: session, flags: ["family_history"], into: $tree) {
            guard case .resolved(let root) = subject else { try await Task.sleep(nanoseconds: .max); throw CancellationError() }
            return try await protected { try await repo.api.tree(fid, rootMemberId: root) }
        }
        .loadTask(id: "\(fid)|\(refresh)|\(sharingRefresh.version)", session: session, flags: ["family_history"], into: $records) { try await protected { try await readRecordsOrSaved(repo.api, fid) } }
    }

    @ViewBuilder private var sections: some View {
        if let subjectName { MutedText(subjectName.uppercased()) }
        if canEdit(session) {
            Button { captureRoster = members.value } label: { Text(FamilyHistoryCopy.addRelative).frame(maxWidth: .infinity) }
                .buttonStyle(.brandProminent)
                .disabled(members.value == nil)
        }
        if !session.flag("family_history") {
            MutedText("Checking family history…")
        } else {
            MutedText("Hereditary conditions relatives have shared with this family, for you and your clinicians.")

            // "Your hereditary risk" comes first — the actionable summary. Every hereditary
            // condition in your blood relatives (degree ≥ 1), from shared family-history plus
            // locally-recorded hereditary records. Mirrors the web Family-history page order.
            SectionCard("Your hereditary risk") {
                MutedText(
                    "Every hereditary condition among your blood relatives. Flag a relative's " +
                    "condition as hereditary when you record it, and it appears here."
                )
                exposureList
            }

            if let resp = tree.value {
                let relatives = TreeResponse(root_member_id: resp.root_member_id, nodes: resp.nodes.filter { $0.id != resp.root_member_id }, edges: resp.edges)
                TreeList(repo: repo, familyId: fid, resp: relatives, onOpenPerson: { onOpenRelative($0, subjectId) })
            } else if tree.error != nil {
                ReadFactSectionError(message: emergencySectionError("the family tree"), retryLabel: "Try again", onRetry: { refresh += 1 })
            }

            // The shared-history feed as a dated timeline (newest first; the condition's year in the gutter).
            SectionCard("Shared family history") {
                ListState(state: history, empty: "No shared family history yet.", onRetry: { refresh += 1 }) { list in
                    ForEach(sortSharedTimeline(list)) { h in
                        let row = h.toTimelineRow(subjectLabel: subjectLabel)
                        HStack(alignment: .top, spacing: 8) {
                            Text(timelineYear(h) ?? "—")
                                .font(.caption2)
                                .foregroundStyle(Color.brandMutedFg)
                                .frame(width: 60, alignment: .trailing)
                                .padding(.top, 12)
                                .accessibilityHidden(true) // the row says the date, or that it is unknown
                            FamilyHistoryConditionRow(row: row, onClick: { detail = row })
                                .padding(.leading, 10)
                                .overlay(alignment: .leading) {
                                    Rectangle()
                                        .fill(Color.brandBorder)
                                        .frame(width: 2)
                                        .accessibilityHidden(true)
                                }
                        }
                    }
                }
            }
        }
    }
}

/// The one condition row both Family-history sections render (title + who · relation · source · date · onset).
/// The inheritance pattern and notes only surface in the detail dialog.
struct FamilyHistoryConditionRow: View {
    let row: HereditaryRow
    let onClick: () -> Void
    var body: some View { RowItem(title: row.title, subtitle: row.rowSubtitle(), onClick: onClick) }
}

private func inheritanceLabel(_ value: String) -> String {
    let s = value.replacingOccurrences(of: "_", with: " ")
    guard let first = s.first else { return s }
    return String(first).uppercased() + String(s.dropFirst())
}

/// The full hereditary-condition detail: inheritance pattern + any notes, shown only
/// when a row is opened.
private struct HereditaryDetailDialog: View {
    let row: HereditaryRow
    let onDismiss: () -> Void

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 4) {
                        MutedText([row.who, row.relationLabel ?? row.degree.map(relatedDegreeLabel), row.source]
                            .compactMap { $0 }.joined(separator: " · "))
                        if let also = alsoRecordedAsLabel(row.alsoRecordedAs) { MutedText(also) }
                        if let label = row.dateLabel { MutedText("Date: \(label)") }
                        if let undated = row.undatedLabel { MutedText(undated) }
                        MutedText(onsetAgeLabel(row.onsetYears, row.onsetPrecision))
                        MutedText("Inheritance: " + (row.inheritancePattern.map(inheritanceLabel) ?? "Unknown"))
                        if let body = row.body, !body.isEmpty {
                            MutedText(body)
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(row.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Close", action: onDismiss)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}
