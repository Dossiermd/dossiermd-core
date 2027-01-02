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
    var opens: HistoryTarget? = nil
}

/// What a timeline row opens: a record has its own page, an episode a sheet.
private enum HistoryTarget: Hashable {
    case record(String)
    case episode(String)
}

/// The "when" descriptor for a problem-list row: an open condition reads "Since <start>",
/// a closed one a "<start> → <end>" range. "~" marks a best-guess date.
/// TWIN: web `MedicalHistoryPage.tsx` `conditionWhen`.
private func conditionWhen(_ r: RecordOut) -> String {
    let start = recordDateGroup(r) == .unknown ? "" : recordDateLabel(r)
    let end = (r.ended_on?.isEmpty == false) ? fmtDate(r.ended_on) : ""
    if !start.isEmpty && !end.isEmpty { return "\(start) → \(end)" }
    if !end.isEmpty { return end }
    if !start.isEmpty { return "Since \(start)" }
    return ""
}

/// Standalone "Medical history" screen: the person's conditions and allergies, then everything on one chronological, year-grouped timeline with a
/// category-icon spine (conditions/procedures/visits, calendar events, lab panels,
/// immunisations, episodes). Mirrors web `MedicalHistoryPage` / `PersonTimeline`.
struct MedicalHistoryScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    @Environment(\.currentFeatureSession) private var currentSession
    var preselectMemberId: String? = nil
    var onOpenConditionHub: (String) -> Void = { _ in }
    var onOpenAllergies: (String) -> Void = { _ in }
    var onOpenRecord: (String) -> Void = { _ in }

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    @ObservedObject private var activePerson = ActivePerson.shared

    @State private var addOpen = false
    @State private var addOpenRevision = 0
    @State private var refresh = 0
    /// Which card's Add was pressed: nil is the timeline's, for any record.
    @State private var addType: String?
    @State private var showResolved = false
    @State private var category = ""
    @State private var openedEpisode: EpisodeOut?
    @State private var editEpisode: EpisodeOut?
    @State private var hubs: LoadState<[HubSummaryOut]> = .loading
    @ObservedObject private var hubsRefresh = HubsRefresh.shared
    @ObservedObject private var privateOmitted = PrivateOmitted.shared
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
            items.append(HistoryItem(date: recordSortKey(r), title: r.title, kind: recordKindLabel(r.record_type), dateLabel: recordDateLabel(r), opens: .record(r.id)))
        }
        for e in eventsState.value ?? [] {
            // Recurring self-log nudges (supplement doses, measurement/sleep/cycle/check-in/
            // assessment reminders — e.g. "Take Vitamin C") are a living schedule, not medical
            // history — they belong in the Reminders tab, never the history timeline.
            if !e.scheduled_for.isEmpty && !isReminderEvent(e) {
                let kind = recordKindLabel(e.event_type) + (e.status != "scheduled" ? " · \(recordKindLabel(e.status))" : "")
                items.append(
                    HistoryItem(
                        date: e.scheduled_for,
                        title: e.title.isEmpty ? recordKindLabel(e.event_type) : e.title,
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
                        title: p.panel_name.isEmpty ? recordKindLabel(p.panel_type) : p.panel_name,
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
                    kind: "Episode, \(episodeDuration(e))",
                    opens: .episode(e.id)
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

    /// What the person has, newest first. Everything here is also on the timeline below.
    private var conditions: [RecordOut] {
        (recordsState.value?.rows ?? []).filter { $0.record_type == "condition" }.sorted { recordSortKey($0) > recordSortKey($1) }
    }

    private var allergies: [RecordOut] {
        (recordsState.value?.rows ?? []).filter { $0.record_type == "allergy" || $0.record_type == "intolerance" }
    }

    /// The kinds on this timeline, in the order they are offered as filters.
    private var categories: [String] {
        let present = Set(timeline.map { historyCategory($0.kind).label })
        return HISTORY_CATEGORIES.filter(present.contains)
    }

    private func openAdd(_ type: String? = nil) {
        addType = type
        addOpen = true
    }

    /// Group by year (items already newest-first, so years descend), preserving order.
    private func yearGroups(_ shown: [HistoryItem]) -> [(String, [HistoryItem])] {
        var order: [String] = []
        var groups: [String: [HistoryItem]] = [:]
        for item in shown {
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
        page
        .sheet(item: $openedEpisode) { e in
            EpisodeDetailSheet(
                repo: repo, session: session, episode: e, editable: canEdit(session) && !e.id.hasPrefix("pending:"),
                onEdit: {
                    openedEpisode = nil
                    Task { @MainActor in
                        // SwiftUI can't present a sheet while another is dismissing.
                        try? await Task.sleep(nanoseconds: 350_000_000)
                        editEpisode = e
                    }
                },
                onDismiss: { openedEpisode = nil }
            )
        }
        .sheet(item: $editEpisode) { e in
            EditEpisode(repo: repo, session: session, episode: e) { changed in
                editEpisode = nil
                if changed { refresh += 1 }
            }
        }
        .onChange(of: memberId) { _, _ in openedEpisode = nil; editEpisode = nil; showResolved = false; category = "" }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            openedEpisode = nil; editEpisode = nil
        }
    }

    private var page: some View {
        let editable = canEdit(session) // read-only viewers get no write affordances
        let memberId = self.memberId
        let histFirstRun = memberId != nil && recEmpty && onboardingActive(session, "records")

        return LazyScreenColumn("Medical history") {
            if memberId == nil {
                MutedText("Add a person to start tracking.")
            } else if histFirstRun {
                // Fresh + editable account with no records yet → the focused setup takes over.
                PageSetup(
                    session: session,
                    pageKey: "records",
                    title: "Add a condition or diagnosis",
                    description: "Record conditions, procedures, visits and more — your medical timeline builds up here.",
                    primaryLabel: "Add a condition or diagnosis",
                    onPrimary: { openAdd() },
                    onSkip: { vm.markOnboarding("records", "skipped") },
                    icon: "heart"
                )
                // Nothing recorded yet can still be an allergy, which is not a diagnosis to set up.
                allergiesCard(memberId, editable: editable)
            } else {
                if recordsState.value?.complete == false { MutedText(EMERGENCY_INCOMPLETE) }
                // An unfinished read says so above: an empty card must not say "None recorded" then.
                let complete = recordsState.value?.complete == true
                if complete || !conditions.isEmpty { conditionsCard(editable: editable) }
                if complete || !allergies.isEmpty || recordsState.error != nil { allergiesCard(memberId, editable: editable) }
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
                HStack {
                    SectionLabel("Timeline")
                    Spacer(minLength: 0)
                    if editable { AddAction(name: "Add a record") { openAdd() } }
                }
                if timeline.isEmpty {
                    if case .empty = gate {
                        FirstRunCard(
                            title: "No dated history yet",
                            description: "Add records, events, lab panels, episodes or immunisations — your timeline fills in here."
                        )
                    }
                } else {
                    let offered = categories
                    let chosen = offered.contains(category) ? category : ""
                    if offered.count > 1 {
                        ChipRow(options: [("", "All")] + offered.map { ($0, $0) }, selected: chosen) { category = $0 }
                    }
                    // Timeline items carry no stable unique id, so entries use positional keys
                    // (safe for this static, non-reordering list).
                    ForEach(yearGroups(timeline.filter { chosen.isEmpty || historyCategory($0.kind).label == chosen }), id: \.0) { year, yearItems in
                        Text(year.isEmpty ? RecordCopy.yearGroupUnknown : year)
                            .font(.system(.title3, design: .serif))
                            .fontWeight(.semibold)
                            .accessibilityAddTraits(.isHeader)
                            .padding(.top, 6)
                        ForEach(Array(yearItems.enumerated()), id: \.offset) { i, entry in
                            TimelineEntry(item: entry, last: i == yearItems.count - 1, onOpen: open)
                        }
                    }
                    if timeline.count <= 3, historySources.allSatisfy({ $0.landed }) {
                        MutedText("Visits, lab results, vaccines and procedures join this as you add them.")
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
                    defaultType: addType ?? "condition",
                    allowedTypes: addAllowedTypes,
                    memberName: members.first(where: { $0.id == memberId })?.display_name,
                    isPresented: $addOpen
                )
                .id("\(session.me.id)|\(fid)|\(memberId)|addOpen|\(addOpenRevision)|\(addType ?? "")")
            }
        }
        .loadTask(id: "\(fid)|\(memberId ?? "")|\(conditions.isEmpty)|\(hubsRefresh.layout)", session: session, flags: ["condition_hubs"], into: $hubs) {
            guard let memberId = self.memberId, !conditions.isEmpty else { return [] }
            return try await repo.api.memberHubs(fid, memberId)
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
    private var addAllowedTypes: [String] {
        switch addType {
        case "condition": return ["condition"]
        case "allergy": return ["allergy", "intolerance"]
        default: return GENERIC_RECORD_TYPES
        }
    }

    private func open(_ target: HistoryTarget) {
        switch target {
        case .record(let id): onOpenRecord(id)
        case .episode(let id): openedEpisode = episodesState.value?.first { $0.id == id }
        }
    }

    private func noneText(anyResolved: Bool) -> String {
        // A private entry that was left out may be a current one, so that wording comes first.
        let none = noAllergiesText(memberId ?? "")
        return anyResolved && none != PRIVATE_NONE_SHOWN ? "None current." : none
    }

    /// What the person has. Resolved ones open on request. TWIN: Android `medicalHistorySections`;
    /// web `MedicalHistoryPage.tsx` `ConditionsSummary`.
    private func conditionsCard(editable: Bool) -> some View {
        let resolved = conditions.filter { recordStatus($0) == "Resolved" }
        let ongoing = conditions.filter { recordStatus($0) != "Resolved" }
        return SectionCard("Conditions", action: {
            if editable { AddAction(name: "Add a condition") { openAdd("condition") } }
        }) {
            ForEach(showResolved ? ongoing + resolved : ongoing) { r in
                let tag = recordTag(r)
                let hub = hubForRecord(hubs.value ?? [], r.id).flatMap { $0.hidden ? nil : $0 }
                RowItem(title: r.title, subtitle: conditionWhen(r), onClick: { onOpenRecord(r.id) },
                        leading: { KindTile(kind: "condition") },
                        trailing: { if let tag { Pill(text: tag.label, tone: tag.tone, foreground: .brandForeground) } })
                    .below {
                        if let hub { CardLink(text: "Open \(hubPageName(hub, r.title))") { onOpenConditionHub(hub.id) } }
                    }
            }
            if ongoing.isEmpty, recordsState.value?.complete == true { MutedText(noneText(anyResolved: !resolved.isEmpty)) }
            if !resolved.isEmpty {
                Button { showResolved.toggle() } label: {
                    Text(showResolved ? "Hide resolved" : "\(resolved.count) resolved")
                        .font(.subheadline).fontWeight(.semibold).frame(minHeight: 44)
                }
            }
        }
    }

    /// What the person reacts to, worst first. A failed records read keeps the link: that page has its own read.
    private func allergiesCard(_ memberId: String?, editable: Bool) -> some View {
        let current = allergies.filter { recordStatus($0) != "Resolved" }
            .sorted { allergySeverityRank($0.details?["severity"]) > allergySeverityRank($1.details?["severity"]) }
        return SectionCard("Allergies", action: {
            if editable { AddAction(name: "Add an allergy") { openAdd("allergy") } }
        }) {
            ForEach(current) { r in
                let about = [r.details?["reaction"].flatMap { $0.isBlank ? nil : $0 }, severityLabel(r.details?["severity"])].compactMap { $0 }.joined(separator: " · ")
                RowItem(title: r.title, subtitle: about.isEmpty ? recordKindLabel(r.record_type) : about,
                        onClick: { onOpenRecord(r.id) }, leading: { KindTile(kind: "allergy") })
            }
            if current.isEmpty, recordsState.value?.complete == true { MutedText(noneText(anyResolved: !allergies.isEmpty)) }
            CardLink(text: "Open allergies page") { if let memberId { onOpenAllergies(memberId) } }
        }
    }
}

/// One timeline row: its kind's tile on a vertical spine, the title and "date · kind". A record or an
/// episode opens.
private struct TimelineEntry: View {
    let item: HistoryItem
    let last: Bool
    let onOpen: (HistoryTarget) -> Void

    var body: some View {
        if let target = item.opens {
            Button { onOpen(target) } label: { row }.buttonStyle(.plain)
        } else {
            row
        }
    }

    private var row: some View {
        HStack(alignment: .top, spacing: 12) {
            KindTile(kind: item.kind)
            VStack(alignment: .leading, spacing: 2) {
                Text(item.title)
                    .font(.subheadline)
                    .fontWeight(.medium)
                Text("\(item.dateLabel ?? fmtDate(item.date)) · \(item.kind)")
                    .font(.caption)
                    .foregroundStyle(Color.brandMutedFg)
            }
            .padding(.bottom, 18)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .contentShape(Rectangle())
        .background(alignment: .topLeading) {
            // Spine connecting to the next entry (skipped on the last of a year).
            if !last {
                Rectangle()
                    .fill(Color.brandBorder)
                    .frame(width: 2)
                    .padding(.top, 34)
                    .padding(.leading, 16)
                    .accessibilityHidden(true)
            }
        }
    }
}
