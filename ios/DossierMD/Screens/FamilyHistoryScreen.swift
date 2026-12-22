import SwiftUI

// Port of the Family-history slice of android ui/Screens.kt — FamilyHistoryScreen +
// HereditaryRow + its file-local helpers (toHereditaryRow / rowSubtitle /
// HereditaryDetailDialog). The rest of Screens.kt is ported in its own files.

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
    @State private var records: LoadState<[RecordOut]> = .loading
    // The opened row's full detail (inheritance pattern + notes); inline rows stay terse.
    @State private var detail: HereditaryRow?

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

    private var nameById: [String: String] {
        Dictionary(
            (members.value ?? []).map { ($0.id, $0.display_name) },
            uniquingKeysWith: { _, b in b }
        )
    }

    private var degreeById: [String: Int] {
        Dictionary(
            (tree.value?.nodes ?? []).compactMap { n in n.degree.map { (n.id, $0) } },
            uniquingKeysWith: { _, b in b }
        )
    }

    /// Every hereditary condition in your blood relatives (degree ≥ 1), from shared
    /// family-history plus locally-recorded hereditary records.
    private var exposures: [HereditaryRow] {
        var rows: [HereditaryRow] = []
        for h in history.value ?? [] where h.inheritance_pattern != nil {
            rows.append(h.toHereditaryRow())
        }
        let names = nameById
        let degrees = degreeById
        // Local records keep their own identity (two relatives called Alex stay two rows).
        let local = (records.value ?? []).compactMap { r -> HereditaryRow? in
            guard r.is_hereditary, let deg = degrees[r.member_id], deg >= 1 else { return nil }
            return recordHereditaryRow(r, who: names[r.member_id] ?? "Relative", degree: deg)
        }
        rows = local + rows
        // Local rows first, so a duplicate keeps the local row and its onset; identity, never a name.
        var seen = Set<String>()
        return rows.filter { seen.insert($0.id).inserted }
            .enumerated()
            .sorted { a, b in
                let da = a.element.degree ?? 99, db = b.element.degree ?? 99
                return da != db ? da < db : a.offset < b.offset
            }
            .map { $0.element }
    }

    var body: some View {
        ScreenColumn("Family history") {
            if let subjectName { MutedText(subjectName.uppercased()) }
            if canEdit(session) {
                Button { captureRoster = members.value } label: { Text(FamilyHistoryCopy.addRelative).frame(maxWidth: .infinity) }
                    .buttonStyle(.borderedProminent)
                    .disabled(members.value == nil)
            }
            if !session.flag("family_history") || history.isLoading || records.isLoading || tree.isLoading {
                MutedText("Checking family history…")
            } else if history.error != nil || records.error != nil || tree.error != nil {
                ReadFactSectionError(message: emergencySectionError("family history"), retryLabel: "Try again", onRetry: { refresh += 1 })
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
                    let exposures = self.exposures
                    if exposures.isEmpty {
                        MutedText("No hereditary conditions among your blood relatives yet.")
                    } else {
                        ForEach(exposures) { row in
                            FamilyHistoryConditionRow(row: row, onClick: { detail = row })
                        }
                    }
                }

                if let resp = tree.value {
                    let relatives = TreeResponse(root_member_id: resp.root_member_id, nodes: resp.nodes.filter { $0.id != resp.root_member_id }, edges: resp.edges)
                    TreeList(repo: repo, familyId: fid, resp: relatives, onOpenPerson: { onOpenRelative($0, subjectId) })
                }

                // The shared-history feed as a dated timeline (newest first; dates in the gutter).
                SectionCard("Shared family history") {
                    ListState(state: history, empty: "No shared family history yet.", onRetry: { refresh += 1 }) { list in
                        // Newest first (stable, like Kotlin sortedByDescending).
                        let sorted = list.enumerated()
                            .sorted { a, b in
                                let ka = a.element.sortKey
                                let kb = b.element.sortKey
                                return ka != kb ? ka > kb : a.offset < b.offset
                            }
                            .map { $0.element }
                        ForEach(sorted) { h in
                            let row = h.toHereditaryRow()
                            HStack(alignment: .top, spacing: 8) {
                                Text(h.toHereditaryRow().dateLabel ?? "")
                                    .font(.caption2)
                                    .foregroundStyle(Color.brandMutedFg)
                                    .frame(width: 60, alignment: .trailing)
                                    .padding(.top, 12)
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
                let entries = try await repo.api.familyHistory(fid, rootMemberId: root).entries
                // A copied detail must never outlive the current recipient read.
                await MainActor.run { detail = nil }
                return entries
            } catch {
                await MainActor.run { detail = nil }
                throw error
            }
        }
        .loadTask(id: "\(fid)|\(refresh)", session: session, flags: ["family_history"], into: $members) { try await repo.api.members(fid) }
        .loadTask(id: "\(fid)|\(refresh)|\(subjectKey)", session: session, flags: ["family_history"], into: $tree) {
            guard case .resolved(let root) = subject else { try await Task.sleep(nanoseconds: .max); throw CancellationError() }
            return try await repo.api.tree(fid, rootMemberId: root)
        }
        .loadTask(id: "\(fid)|\(refresh)|\(sharingRefresh.version)", session: session, flags: ["family_history"], into: $records) { try await repo.api.records(fid) }
    }
}

/// A hereditary-condition row, shared by both Family-history sections. The inline row
/// stays terse (who · degree · date); the inheritance pattern and notes only surface in
/// the expanded detail dialog.
struct HereditaryRow: Hashable, Identifiable {
    let title: String
    let who: String
    let degree: Int?
    let dateLabel: String? // the formatted canonical record date (UI/Records.swift), else the shared date
    let inheritancePattern: String?
    let body: String?
    // Identity, never a display name (Android HereditaryRow.memberIdentity/recordIdentity).
    var memberIdentity: String? = nil
    var recordIdentity: String? = nil
    // Typed age at onset, independent of the date (never derived from it or from a DOB).
    var onsetYears: Int? = nil
    var onsetPrecision: String? = nil

    var id: String { "\(title.lowercased())|\(memberIdentity ?? recordIdentity ?? who)" }
}

/// A local hereditary record as a row. Twin: Android `recordHereditaryRow`.
func recordHereditaryRow(_ record: RecordOut, who: String, degree: Int?) -> HereditaryRow {
    HereditaryRow(
        title: record.title, who: who, degree: degree,
        dateLabel: recordDateGroup(record) == .unknown ? nil : recordDateLabel(record),
        inheritancePattern: record.inheritance_pattern, body: record.body,
        memberIdentity: "local/\(record.member_id)", recordIdentity: record.id,
        onsetYears: record.onset_age_years, onsetPrecision: record.onset_age_precision
    )
}

/// The one condition row both Family-history sections render (title + who · degree · date · onset).
struct FamilyHistoryConditionRow: View {
    let row: HereditaryRow
    let onClick: () -> Void
    var body: some View { RowItem(title: row.title, subtitle: row.rowSubtitle(), onClick: onClick) }
}

extension FamilyHistoryEntry {
    /// Newest first across precisions: a day, a bare "YYYY" for a year, else the shared date.
    var sortKey: String {
        switch recordDateGroup(precision: date_precision, year: occurred_year, day: occurred_on) {
        case .day(let day): return day
        case .year(let year): return String(format: "%04d", year)
        case .unknown: return shared_at ?? ""
        }
    }
    func toHereditaryRow() -> HereditaryRow {
        HereditaryRow(
            title: title,
            who: source_member_name ?? "Relative",
            degree: degree,
            dateLabel: recordDateGroup(precision: date_precision, year: occurred_year, day: occurred_on) == .unknown
                ? shared_at.map { fmtDate($0) }
                : recordDateLabel(precision: date_precision, year: occurred_year, day: occurred_on, approximate: occurred_on_approximate),
            inheritancePattern: inheritance_pattern,
            body: body,
            memberIdentity: owner_family_id.flatMap { o in source_member_id.map { "\(o)/\($0)" } },
            recordIdentity: shared_id,
            onsetYears: onset_age_years,
            onsetPrecision: onset_age_precision
        )
    }
}

extension HereditaryRow {
    /// Row subtitle: who, degree, a DATE and the onset age — never the inheritance-pattern pill.
    func rowSubtitle() -> String {
        [
            who.isEmpty ? "Relative" : who,
            degree.map { "\($0)° relative" },
            (dateLabel?.isEmpty == false) ? dateLabel : nil,
            onsetAgeLabel(onsetYears, onsetPrecision),
        ].compactMap { $0 }.joined(separator: " · ")
    }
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
                        MutedText({
                            let joined = [
                                row.who.isEmpty ? nil : row.who,
                                row.degree.map { "\($0)° relative" },
                            ].compactMap { $0 }.joined(separator: " · ")
                            return joined.isEmpty ? "Relative" : joined
                        }())
                        if let label = row.dateLabel, !label.isEmpty {
                            MutedText("Date: \(label)")
                        }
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
