import SwiftUI

// Port of android ui/MedicalHistoryScreen.kt.

// MARK: - History read gate (Foundation-only: the Linux harness compiles this section alone)

/// What the timeline area says about the five source reads (records, events, lab results,
/// immunisations, episodes). A failed read is not an empty history.
enum HistoryGate: Equatable {
    case loading
    /// Every source landed and none has anything dated: the only time "No dated history yet" is true.
    case empty
    /// These sources failed with nothing to show, in the order the screen lists them.
    case readError([String])
}

/// `landed` is one flag per source (true once its read settled with data); `failed` names the
/// sources whose read failed. A failure outranks a source still loading, so the user learns now
/// what didn't load. TWIN: Android `MedicalHistoryScreen.kt` `timelineFailed`/`allSourcesLanded`.
func historyTimelineGate(landed: [Bool], failed: [String]) -> HistoryGate {
    if !failed.isEmpty { return .readError(failed) }
    return landed.allSatisfy { $0 } ? .empty : .loading
}

/// Names each failed source in plain English ("lab results and immunisations").
/// TWIN: Android `MedicalHistoryScreen.kt` timeline read-error copy; web `PersonTimeline`.
func historyReadErrorMessage(_ names: [String]) -> String {
    let joined = names.count <= 1
        ? (names.first ?? "")
        : names.dropLast().joined(separator: ", ") + " and " + names[names.count - 1]
    return emergencySectionError("this person's \(joined)")
}

// END history read gate

/// One dated item on a person's combined medical-history timeline.
// `date` orders and groups the timeline: an ISO day, a bare "YYYY" for a year-only record (it sorts
// after that year's days) or "" for "Date unknown" (its own last group). `dateLabel` overrides the
// rendered day so a year is never drawn as a made-up day. Twin: Android HistoryItem.
private struct HistoryItem: Hashable {
    let date: String
    let title: String
    let kind: String
    var dateLabel: String? = nil
}

private func prettyType(_ s: String) -> String {
    let spaced = s.replacingOccurrences(of: "_", with: " ")
    guard let first = spaced.first else { return spaced }
    return String(first).uppercased() + String(spaced.dropFirst())
}

/// Category → editorial tone + icon for the timeline spine (mirrors web PersonTimeline).
/// SF Symbol names are the ImageVector platform substitution (PORTING.md).
private func categoryStyle(_ kind: String) -> (Tone, String) {
    let k = kind.lowercased()
    if k.contains("condition") { return (.CLAY, "heart") }
    if k.contains("medication") { return (.PLUM, "pills") }
    if k.contains("allerg") || k.contains("intoleran") { return (.OCHRE, "exclamationmark.triangle") }
    if k.contains("lab") || k.contains("test") { return (.STEEL, "testtube.2") }
    if k.contains("measurement") { return (.SAGE, "chart.xyaxis.line") }
    if k.contains("immunis") || k.contains("immuniz") || k.contains("vaccin") { return (.TEAL, "syringe") }
    if k.contains("procedure") || k.contains("surg") { return (.STEEL, "cross.case") }
    if k.contains("incident") { return (.CLAY, "bandage") }
    if k.contains("episode") { return (.SAGE, "bolt") }
    if k.contains("supplement") { return (.SAGE, "pills") }
    if k.contains("appointment") || k.contains("visit") || k.contains("screening") { return (.TEAL, "calendar") }
    return (.MUTED, "calendar")
}

/// Conditions shown before the pinned summary collapses behind "Show all".
private let conditionsPreview = 6

/// The "when" descriptor for a problem-list row: an open condition reads "since <start>",
/// a closed one a "<start> → <end>" range. "~" marks a best-guess date.
/// TWIN: web `MedicalHistoryPage.tsx` `conditionWhen`.
private func conditionWhen(_ r: RecordOut) -> String {
    let start = recordDateGroup(r) == .unknown ? "" : recordDateLabel(r)
    let end = (r.ended_on?.isEmpty == false) ? fmtDate(r.ended_on) : ""
    if !start.isEmpty && !end.isEmpty { return "\(start) → \(end)" }
    if !end.isEmpty { return end }
    if !start.isEmpty { return "since \(start)" }
    return ""
}

/// Standalone "Medical history" screen: a person picker + a pinned "Conditions & diagnoses"
/// problem list, then everything on one chronological, year-grouped timeline with a
/// category-icon spine (conditions/procedures/visits, calendar events, lab panels,
/// immunisations, episodes). Mirrors web `MedicalHistoryPage` / `PersonTimeline`.
struct MedicalHistoryScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    @Environment(\.currentFeatureSession) private var currentSession
    var preselectMemberId: String? = nil
    var onOpenConditionHub: (String) -> Void = { _ in }
    var onOpenAllergies: (String) -> Void = { _ in }

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    @ObservedObject private var activePerson = ActivePerson.shared

    @State private var addOpen = false
    @State private var addOpenRevision = 0
    @State private var refresh = 0
    @State private var showAllConditions = false
    @State private var membersState: LoadState<[MemberDto]> = .loading
    // Preferred coding vocabulary for the record dialog's coded-concept autocomplete.
    @State private var taxonomyState: LoadState<String> = .loading
    @State private var recordsState: LoadState<RecordsRead> = .loading
    @State private var eventsState: LoadState<[EventOut]> = .loading
    @State private var labsState: LoadState<[LabPanelOut]> = .loading
    /// Where the paged lab and episode histories stopped; "Load more" advances each.
    @State private var labsMore = HistoryContinuationState()
    @State private var episodesMore = HistoryContinuationState()
    @State private var immsState: LoadState<[ImmunizationOut]> = .loading
    @State private var episodesState: LoadState<[EpisodeOut]> = .loading

    private var repo: DossierMDRepository { vm.repo }
    private var fid: String { session.activeFamilyId }
    private var members: [MemberDto] { membersState.value ?? [] }
    private var preferred: String { taxonomyState.value ?? "none" }

    private var memberId: String? {
        preselectMemberId ?? activePerson.memberId ?? session.selfMemberId ?? members.first?.id
    }

    // Assembled before the list so the body is a single top-level lazy column (a decades-long
    // timeline renders only its visible rows). The load states above return emptyList when
    // memberId is nil, so this is safe to compute unconditionally.
    private var timeline: [HistoryItem] {
        var items: [HistoryItem] = []
        for r in recordsState.value?.rows ?? [] {
            items.append(HistoryItem(date: recordSortKey(r), title: r.title, kind: prettyType(r.record_type), dateLabel: recordDateLabel(r)))
        }
        for e in eventsState.value ?? [] {
            // Recurring self-log nudges (supplement doses, measurement/sleep/cycle/check-in/
            // assessment reminders — e.g. "Take Vitamin C") are a living schedule, not medical
            // history — they belong in the Reminders tab, never the history timeline.
            if !e.scheduled_for.isEmpty && !isReminderEvent(e) {
                let kind = prettyType(e.event_type) + (e.status != "scheduled" ? " · \(prettyType(e.status))" : "")
                items.append(
                    HistoryItem(
                        date: e.scheduled_for,
                        title: e.title.isEmpty ? prettyType(e.event_type) : e.title,
                        kind: kind
                    )
                )
            }
        }
        for p in (session.flag("labs") ? labsState.value ?? [] : []) {
            if !p.collected_on.isEmpty {
                items.append(
                    HistoryItem(
                        date: p.collected_on,
                        title: p.panel_name.isEmpty ? prettyType(p.panel_type) : p.panel_name,
                        kind: "Lab panel"
                    )
                )
            }
        }
        for im in immsState.value ?? [] {
            let title = vaccineName(im.vaccine_code) + (im.dose_number.map { " · dose \($0)" } ?? "")
            let day = im.given_on ?? ""
            items.append(HistoryItem(date: day, title: title, kind: "Immunisation", dateLabel: day.isEmpty ? "Date unknown" : nil))
        }
        // Symptom/illness episodes (a week of flu, a migraine) are dated history too — a week
        // logged as an episode must not leave the history looking empty. The duration rides the
        // category word, like an event's status does. Gated by the same "episodes" flag as the
        // nav entry (the load below returns nothing when it's off).
        for e in episodesState.value ?? [] {
            items.append(
                HistoryItem(
                    date: episodeDay(e),
                    title: episodeKindLabel(e.kind),
                    kind: "Episode · \(episodeDuration(e))"
                )
            )
        }
        // Newest first (stable, like Kotlin sortedByDescending).
        return items.enumerated()
            .sorted { a, b in
                a.element.date != b.element.date ? a.element.date > b.element.date : a.offset < b.offset
            }
            .map { $0.element }
    }

    /// The pinned problem list. The stream below is (correctly) EVERYTHING dated, which for an
    /// active person means routine appointments outnumber diagnoses many times over and push the
    /// actual medical history off the bottom — a "Medical history" screen has to open with what a
    /// medical history is FOR. Nothing is hidden: every condition here also appears below.
    /// Ordering is clinical rather than purely chronological — active first (newest first), then
    /// resolved (newest first). TWIN: web `MedicalHistoryPage.tsx` `ConditionsSummary`.
    private var conditions: [RecordOut] {
        (recordsState.value?.rows ?? [])
            .filter { $0.record_type == "condition" }
            .sorted { a, b in
                let ra = a.ended_on != nil ? 1 : 0
                let rb = b.ended_on != nil ? 1 : 0
                if ra != rb { return ra < rb }
                return recordSortKey(a) > recordSortKey(b)
            }
    }

    /// Group by year (items already newest-first, so years descend), preserving order.
    private var yearGroups: [(String, [HistoryItem])] {
        var order: [String] = []
        var groups: [String: [HistoryItem]] = [:]
        for item in timeline {
            let year = String(item.date.prefix(4))
            if groups[year] == nil { order.append(year) }
            groups[year, default: []].append(item)
        }
        return order.map { ($0, groups[$0] ?? []) }
    }

    /// The five source reads, in the order the read-error line names them. TWIN: Android
    /// `MedicalHistoryScreen.kt` (`timelineFailed`), web `PersonTimeline`.
    private var historySources: [(name: String, landed: Bool, failed: Bool, loading: Bool)] {
        [
            ("records", recordsState.value?.complete == true, recordsState.error != nil, recordsState.isLoading),
            ("events", eventsState.value != nil, eventsState.error != nil, eventsState.isLoading),
            ("lab results", labsState.value != nil, labsState.error != nil, labsState.isLoading),
            ("immunisations", immsState.value != nil, immsState.error != nil, immsState.isLoading),
            ("episodes", episodesState.value != nil, episodesState.error != nil, episodesState.isLoading),
        ].filter { $0.name != "lab results" || session.flagResolution != .resolved || session.flag("labs") }
    }

    private var historyGate: HistoryGate {
        let sources = historySources
        return historyTimelineGate(landed: sources.map { $0.landed }, failed: sources.filter { $0.failed }.map { $0.name })
    }

    // First-run setup is keyed on RECORDS being empty (not the whole timeline) and, when shown,
    // takes over the view (hiding the timeline) — parity with the web MedicalHistoryPage.
    private var recEmpty: Bool {
        if case .loaded(let read) = recordsState { return read.complete && read.rows.isEmpty }
        return false
    }

    var body: some View {
        let editable = canEdit(session) // read-only viewers get no write affordances
        let memberId = self.memberId
        let histFirstRun = memberId != nil && recEmpty && onboardingActive(session, "records")

        LazyScreenColumn("Medical history") {
            if let memberId { Button("Allergies") { onOpenAllergies(memberId) } }
            MutedText(
                "Everything on one timeline — conditions, procedures & surgery, visits, episodes, " +
                "immunisations, tests, scans and outcomes."
            )
            // Add a condition/diagnosis straight from the history view (parity with the web page).
            if editable && memberId != nil {
                Button {
                    addOpen = true
                } label: {
                    Text("Add a record").frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
            }
            if memberId == nil {
                MutedText("Add a person to start tracking.")
            } else if histFirstRun {
                // Fresh + editable account with no records yet → the focused setup takes over.
                PageSetup(
                    session: session,
                    pageKey: "records",
                    title: "Add a condition or diagnosis",
                    description: "Record conditions, procedures, visits and more — your medical timeline builds up like the preview behind this.",
                    primaryLabel: "Add a condition or diagnosis",
                    onPrimary: { addOpen = true },
                    onSkip: { vm.markOnboarding("records", "skipped") },
                    icon: "heart"
                )
            } else {
                if recordsState.value?.complete == false { MutedText(EMERGENCY_INCOMPLETE) }
                // Pinned first — a person with no diagnoses recorded (a small history, or a
                // brand-new one) gets no card at all rather than an empty one.
                if !conditions.isEmpty {
                    ConditionsSummaryCard(
                        conditions: conditions,
                        repo: repo, session: session, onOpenHub: onOpenConditionHub,
                        showAll: showAllConditions,
                        onToggleShowAll: { showAllConditions.toggle() }
                    )
                }
                // A failed source read is said where its rows are — above what the other sources
                // showed, or instead of them — never as "No dated history yet".
                let gate = historyGate
                if case .readError(let names) = gate {
                    ReadFactSectionError(
                        message: historyReadErrorMessage(names),
                        checking: historySources.contains { $0.loading },
                        onRetry: { retryRead { refresh += 1 } }
                    )
                }
                if timeline.isEmpty {
                    if case .empty = gate {
                        BlurredPreview(
                            title: "No dated history yet",
                            description: "Add records, events, lab panels, episodes or immunisations — your timeline fills in like the preview behind this.",
                            sample: .LIST
                        )
                    }
                } else {
                    // The label makes it explicit that the summary above is a pin, not a filter:
                    // appointments, tests, scans and immunisations are all still here.
                    SectionLabel("Full timeline")
                    // Timeline items carry no stable unique id, so entries use positional keys
                    // (safe for this static, non-reordering list).
                    ForEach(yearGroups, id: \.0) { year, yearItems in
                        Text(year.isEmpty ? RecordCopy.yearGroupUnknown : year)
                            .font(.subheadline)
                            .fontWeight(.semibold)
                            .foregroundStyle(Color.brandMutedFg)
                            .padding(.top, 6)
                            .padding(.bottom, 4)
                        ForEach(Array(yearItems.enumerated()), id: \.offset) { i, entry in
                            TimelineEntry(item: entry, last: i == yearItems.count - 1)
                        }
                    }
                }
                if let memberId {
                    HistoryContinuation(rows: $labsState, state: $labsMore, idOf: { $0.id }) { cursor in
                        try await repo.api.labPanelHistory(fid, memberId: memberId, cursor: cursor)
                    }
                    HistoryContinuation(rows: $episodesState, state: $episodesMore, idOf: { $0.id }) { cursor in
                        try await repo.api.episodeHistory(fid, memberId: memberId, cursor: cursor)
                    }
                }
            }
        }
        .background {
            if let memberId {
                AddRecordDialog(
                    memberId: memberId,
                    repo: repo,
                    familyId: fid,
                    session: session, currentSession: currentSession,
                    onDismiss: { addOpen = false },
                    onSave: { create, createKey in
                        // A throw keeps the form open with its fields, for a retry under the same
                        // key (a lost response then replays the record instead of filing two).
                        _ = try await repo.api.createRecord(fid, idempotencyKey: createKey, bodyJson: try formWriteBody(create))
                        try formWriteCheckCurrent(repo)
                        addOpen = false
                        addOpenRevision += 1
                        refresh += 1
                        // First record added → the setup step is complete (synced).
                        if session.onboarding["records"] == nil { vm.markOnboarding("records", "done") }
                    },
                    preferredTaxonomy: preferred,
                    memberName: members.first(where: { $0.id == memberId })?.display_name,
                    isPresented: $addOpen
                )
                .id("\(session.me.id)|\(fid)|\(memberId)|addOpen|\(addOpenRevision)")
            }
        }
        .loadTask(id: fid, into: $membersState) { try await repo.api.members(fid) }
        .loadTask(id: fid, into: $taxonomyState) {
            (try? await repo.api.usage(fid).preferred_taxonomy) ?? "none"
        }
        // Every source id carries `refresh`: Try again (and a new record) must re-read the source
        // that failed, not only records.
        .loadTask(id: "\(fid)|\(memberId ?? "")|\(refresh)|rec", session: session, flags: [], into: $recordsState) {
            guard let memberId = self.memberId else {
                return RecordsRead(rows: [], complete: true, observation: ReadObservation())
            }
            return try await readRecordsOrSaved(repo.api, fid, memberId: memberId)
        }
        .loadTask(id: "\(fid)|\(memberId ?? "")|\(refresh)|evt", into: $eventsState) {
            // A history timeline shows past appointments/tests going back years, so it needs an
            // explicit far-past start — events otherwise default to only the last 366 days of past.
            guard let memberId = self.memberId else { return [] }
            return try await repo.api.events(fid, memberId: memberId, start: "1900-01-01")
        }
        .loadTask(id: "\(fid)|\(memberId ?? "")|\(refresh)|lab", session: session, flags: ["labs"], into: $labsState) {
            guard let memberId = self.memberId else { return [] }
            let window = try await repo.api.labPanelHistory(fid, memberId: memberId)
            await MainActor.run { if !Task.isCancelled { labsMore = HistoryContinuationState(window) } }
            return window.items
        }
        .loadTask(id: "\(fid)|\(memberId ?? "")|\(refresh)|imm", into: $immsState) {
            guard let memberId = self.memberId else { return [] }
            return try await repo.immunizations(fid, memberId)
        }
        .loadTask(id: "\(fid)|\(memberId ?? "")|\(refresh)|epi", into: $episodesState) {
            guard let memberId = self.memberId, session.flag("episodes") else { return [] }
            let window = try await repo.api.episodeHistory(fid, memberId: memberId)
            await MainActor.run { if !Task.isCancelled { episodesMore = HistoryContinuationState(window) } }
            return window.items
        }
    }
}

/// The pinned "Conditions & diagnoses" card — the person's problem list, above the
/// chronological stream. TWIN: web `MedicalHistoryPage.tsx` `ConditionsSummary`.
private struct ConditionsSummaryCard: View {
    let conditions: [RecordOut]
    let repo: DossierMDRepository
    let session: Session
    let onOpenHub: (String) -> Void
    @ObservedObject private var refresh = HubsRefresh.shared
    @State private var hubs: LoadState<[HubSummaryOut]> = .loading
    let showAll: Bool
    let onToggleShowAll: () -> Void

    var body: some View {
        let activeCount = conditions.filter { $0.ended_on == nil }.count
        let resolvedCount = conditions.count - activeCount
        let summaryParts: [String?] = [
            activeCount > 0 ? "\(activeCount) active" : nil,
            resolvedCount > 0 ? "\(resolvedCount) resolved" : nil,
        ]
        let summary = summaryParts.compactMap { $0 }.joined(separator: " · ")
        let visible = showAll ? conditions : Array(conditions.prefix(conditionsPreview))
        SectionCard("Conditions & diagnoses") {
            if !summary.isEmpty { MutedText(summary) }
            ForEach(Array(visible.enumerated()), id: \.element.id) { i, r in
                ConditionRow(record: r, last: i == visible.count - 1)
                if session.flag("condition_hubs"), let hub = hubForRecord(hubs.value ?? [], r.id), !hub.hidden {
                    Button("Open \(hub.title) →") { onOpenHub(hub.id) }.font(.subheadline)
                }
            }
            if conditions.count > conditionsPreview {
                Button {
                    onToggleShowAll()
                } label: {
                    Text(showAll ? "Show fewer" : "Show all \(conditions.count)")
                        .font(.caption)
                        .fontWeight(.semibold)
                }
            }
        }
        .loadTask(id: "\(session.me.id)|\(session.activeFamilyId)|\(conditions.first?.member_id ?? "")|\(refresh.layout)|\(session.flag("condition_hubs"))|history-hubs", into: $hubs) {
            guard session.flag("condition_hubs"), let mid = conditions.first?.member_id else { return [] }
            return try await repo.api.memberHubs(session.activeFamilyId, mid)
        }
    }
}

/// One problem-list row: status dot + title + "since <date> · <coded term>" + Active/Resolved.
private struct ConditionRow: View {
    let record: RecordOut
    let last: Bool

    var body: some View {
        let status = recordStatus(record)
        let resolved = status == "Resolved"
        // Hereditary stands out (clay); a resolved condition is muted, an active one sage.
        let tone: Tone = record.is_hereditary ? .CLAY : (resolved ? .MUTED : .SAGE)
        let when = conditionWhen(record)
        let metaParts: [String?] = [
            when.isEmpty ? nil : when,
            codedTermLabel(record.code_system, record.code, record.code_display),
        ]
        let meta = metaParts.compactMap { $0 }.joined(separator: " · ")
        HStack(alignment: .center, spacing: 0) {
            Circle()
                .fill(toneColor(tone))
                .frame(width: 8, height: 8)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(record.title)
                    .font(.subheadline)
                    .fontWeight(.medium)
                if !meta.isEmpty { MutedText(meta) }
            }
            .padding(.leading, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
            VStack(alignment: .trailing, spacing: 2) {
                Text(status)
                    .font(.caption)
                    .foregroundStyle(resolved ? Color.brandMutedFg : toneColor(.SAGE))
                if record.is_hereditary {
                    Text("Hereditary")
                        .font(.caption2)
                        .foregroundStyle(toneColor(.OCHRE))
                }
            }
        }
        .padding(.vertical, 6)
        if !last {
            Rectangle()
                .fill(Color.brandBorder)
                .frame(height: 1)
                .accessibilityHidden(true)
        }
    }
}

/// One timeline row: a tone-coloured category icon on a vertical spine + title + coloured
/// "date · Category" meta line.
private struct TimelineEntry: View {
    let item: HistoryItem
    let last: Bool

    private var tone: Tone { categoryStyle(item.kind).0 }
    private var icon: String { categoryStyle(item.kind).1 }

    var body: some View {
        HStack(alignment: .top, spacing: 0) {
            ZStack {
                RoundedRectangle(cornerRadius: 9)
                    .fill(toneTint(tone))
                    .frame(width: 28, height: 28)
                Image(systemName: icon)
                    .font(.system(size: 14))
                    .foregroundStyle(toneColor(tone))
            }
            .frame(width: 36, alignment: .center)
            .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(item.title)
                    .font(.subheadline)
                    .fontWeight(.medium)
                HStack(spacing: 0) {
                    Text("\(item.dateLabel ?? fmtDate(item.date)) · ")
                        .font(.caption)
                        .foregroundStyle(Color.brandMutedFg)
                    Text(item.kind)
                        .font(.caption)
                        .foregroundStyle(toneColor(tone))
                }
            }
            .padding(.leading, 10)
            .padding(.bottom, 18)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .background(alignment: .topLeading) {
            // Spine connecting to the next entry (skipped on the last of a year).
            if !last {
                Rectangle()
                    .fill(Color.brandBorder)
                    .frame(width: 2)
                    .padding(.top, 28)
                    .padding(.leading, 17)
                    .accessibilityHidden(true)
            }
        }
    }
}
