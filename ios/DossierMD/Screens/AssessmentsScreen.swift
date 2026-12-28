import SwiftUI

// Port of android ui/AssessmentsScreen.kt — keep in lockstep (see ios/PORTING.md).
// Shared presentation logic (severityColors / bandForScore / previewScore / allAnswered /
// audienceHint) lives in UI/Questionnaires.swift — never redefined here.

private struct RetakeCadence {
    let label: String
    let interval: Int
    let unit: String
    let months: Int
}

private let RETAKE_CADENCES = [
    RetakeCadence(label: "Every month", interval: 1, unit: "month", months: 1),
    RetakeCadence(label: "Every 3 months", interval: 3, unit: "month", months: 3),
    RetakeCadence(label: "Every 6 months", interval: 6, unit: "month", months: 6),
    RetakeCadence(label: "Every year", interval: 1, unit: "year", months: 12),
]

/// ISO date `months` calendar months from today (in the display zone).
private func retakeDate(_ months: Int) -> String {
    let parts = today().split(separator: "-").compactMap { Int($0) }
    var comps = DateComponents()
    if parts.count == 3 {
        comps.year = parts[0]
        comps.month = parts[1]
        comps.day = parts[2]
    }
    let cal = Calendar.current
    let base = cal.date(from: comps) ?? Date()
    let d = cal.date(byAdding: .month, value: months, to: base) ?? base
    return isoDate(d)
}

/// The post-save "track this over time?" prompt payload (questionnaire key + short name).
private struct RetakePrompt: Identifiable {
    let memberId: String
    let qkey: String
    let shortName: String

    var id: String { "\(memberId)|\(qkey)" }
}

/// One gate for protected reads, write affordances and the consumed notification intent.
/// Twin: Android AssessmentsScreen's roster gate and takeConsumed effect.
struct AssessmentEntryPolicy: Equatable {
    let rosterResolved: Bool
    let canRead: Bool
    let canTake: Bool
    let requestedKey: String?
    let catalogKeys: [String]?
    let unavailableKeys: [String]

    init(memberId: String?, members: [MemberDto]?, editable: Bool, featureEnabled: Bool,
         requestedKey: String?, catalogKeys: [String]?, unavailableKeys: [String] = []) {
        rosterResolved = members != nil
        canRead = featureEnabled && members?.contains { $0.id == memberId && $0.linked_unit_name == nil } == true
        canTake = canRead && editable
        self.requestedKey = requestedKey
        self.catalogKeys = catalogKeys
        self.unavailableKeys = unavailableKeys
    }

    func consumeTake(consumed: inout Bool) -> String? {
        var notice: String?
        return consumeTake(consumed: &consumed, notice: &notice)
    }

    func consumeTake(consumed: inout Bool, notice: inout String?) -> String? {
        guard !consumed, let requestedKey, rosterResolved else { return nil }
        guard canTake else { consumed = true; return nil }
        guard let catalogKeys else { return nil }
        consumed = true
        if unavailableKeys.contains(requestedKey) || !catalogKeys.contains(requestedKey) {
            notice = "This questionnaire isn't available for new assessments."
            return nil
        }
        return catalogKeys.contains(requestedKey) ? requestedKey : nil
    }
}

// Keep a mounted questionnaire's definition through a failed same-scope refresh.
// Twin: Android AssessmentCatalogState; the route identity owns this state.
// The retained read gate mirrors Android loadedCatalog and web readState.
struct AssessmentCatalogState {
    private(set) var state: LoadState<QuestionnaireCatalogOut> = .loading
    private(set) var value: QuestionnaireCatalogOut? = nil

    var read: LoadState<QuestionnaireCatalogOut> {
        if let value { return .loaded(value) }
        return state
    }

    mutating func accept(_ next: LoadState<QuestionnaireCatalogOut>) {
        state = next
        if let loaded = next.value { value = loaded }
    }
}

// Keep the people gate stable through a failed same-scope refresh.
// Twin: Android AssessmentMembersState; the route identity owns this state.
struct AssessmentMembersState {
    private(set) var state: LoadState<[MemberDto]> = .loading
    private(set) var value: [MemberDto]? = nil

    mutating func accept(_ next: LoadState<[MemberDto]>) {
        state = next
        if let loaded = next.value { value = loaded }
    }
}

// Same-person history retention. Twins: Android AssessmentHistoryState and web readState.
struct AssessmentHistoryState {
    private(set) var owner: String? = nil
    private(set) var state: LoadState<[AssessmentOut]> = .loading
    private(set) var value: [AssessmentOut]? = nil

    var read: LoadState<[AssessmentOut]> {
        if let value { return .loaded(value) }
        return state
    }

    mutating func accept(_ next: LoadState<[AssessmentOut]>, owner: String) {
        if self.owner != owner { value = nil }
        self.owner = owner
        state = next
        if let loaded = next.value { value = loaded }
    }
}

// These reads decide a write: only current successes can offer a new reminder series.
// Twins: web AssessmentReminderDialog currentRead; Android AssessmentReminderDialog gates.
func assessmentReminderRead(_ catalog: LoadState<QuestionnaireCatalogOut>, _ events: LoadState<[EventOut]>, inFlight: Bool = false)
    -> LoadState<(QuestionnaireCatalogOut, [EventOut])> {
    if inFlight { return .loading }
    if catalog.error != nil { return .failed(emergencySectionError("questionnaires")) }
    if events.error != nil { return .failed(emergencySectionError("this person's events")) }
    guard let catalog = catalog.value, let events = events.value else { return .loading }
    return .loaded((catalog, events))
}

// Twin: Android PersistedAssessmentDialog/onSuccess and reminder FormWriteState.onSuccess.
// A timeout or refusal keeps the mounted sheet, its fields and its retry key.
func assessmentSheetWriteConfirmed(_ failure: String?) -> Bool {
    failure == nil
}

// Twins: Android PersistedAssessmentDialog and ScheduleRetakeDialog use fixed copy for every failure.
func assessmentSheetFailureMessage(_ result: String?, _ failure: String) -> String? {
    result == nil ? nil : failure
}

// Twin: Android AssessmentReminderDialog keeps its view-only and unconfirmed outcomes.
func assessmentReminderFailureMessage(_ result: String?, _ failure: String) -> String? {
    guard let result else { return nil }
    if result == VIEW_ONLY_MESSAGE || result == UNCONFIRMED_WRITE_MESSAGE { return result }
    return failure
}

/**
 Clinical assessments — completed standardized questionnaires (whatever the server
 catalog offers, e.g. PHQ-9, GAD-7). Renders the *actual* instrument from
 the Tier-0 catalog; scoring is authoritative server-side. Mirrors the web
 AssessmentsPage / AssessmentsCard. Shared logic in Questionnaires.swift (twin).
 */
struct AssessmentsScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var preselectMemberId: String? = nil
    var initialTakeKey: String? = nil
    var onOpenMeasurements: (String, String) -> Void = { _, _ in }

    @ObservedObject private var activePerson = ActivePerson.shared
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0

    @State private var membersState = AssessmentMembersState()
    @State private var catalogState = AssessmentCatalogState()
    @State private var assessmentsState = AssessmentHistoryState()
    @State private var eventsState: LoadState<[EventOut]> = .loading
    @State private var catalogInFlight = false
    @State private var eventsInFlight = false

    @State private var showTake = false
    @State private var takeKey: String? = nil
    @State private var takeConsumed = false
    @State private var notice: String?
    @State private var toDelete: AssessmentOut? = nil
    // Set after a save to offer a recurring re-take.
    @State private var scheduleRetake: RetakePrompt? = nil
    @State private var retakeOpen = true
    @State private var pendingRetake: RetakePrompt? = nil
    @State private var promptGeneration = 0
    // Standalone "set up a recurring reminder" flow (the Reminders button) — no take required.
    @State private var showReminder = false
    // Per-instrument "History" disclosure (default closed — mirrors web AssessmentsPage).
    @State private var historyOpen: Set<String> = []

    init(
        repo: DossierMDRepository,
        session: Session,
        preselectMemberId: String? = nil,
        initialTakeKey: String? = nil,
        onOpenMeasurements: @escaping (String, String) -> Void = { _, _ in }
    ) {
        self.repo = repo
        self.session = session
        self.preselectMemberId = preselectMemberId
        self.initialTakeKey = initialTakeKey
        self.onOpenMeasurements = onOpenMeasurements
    }

    var body: some View {
        let fid = session.activeFamilyId
        let editable = canEdit(session) // read-only viewers see results only
        let members = membersState.value ?? []
        // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
        let memberId = preselectMemberId
            ?? activePerson.memberId
            ?? session.selfMemberId
            ?? members.first?.id
        let catalog = catalogState.value?.questionnaires ?? []
        let entry = AssessmentEntryPolicy(memberId: memberId, members: membersState.value,
            editable: editable, featureEnabled: session.flag("assessments"), requestedKey: initialTakeKey,
            catalogKeys: catalogState.value?.questionnaires.filter(canStartQuestionnaire).map(\.key),
            unavailableKeys: catalog.filter { !canStartQuestionnaire($0) }.map(\.key))
        let canTake = entry.canTake
        // Where to actually get help, keyed on the account country — served with the catalog
        // so the table stays correctable without a client release.
        let crisis = catalogState.value?.crisis_resources
        let promptOwner = formWriteOwner(repo, fid, memberId ?? "", "events")
        let currentPromptGeneration = promptGeneration
        let historyOwner = "\(fid)|\(memberId ?? "")"
        let history = scopedRead(assessmentsState.read, readScope: assessmentsState.owner, owner: historyOwner)
        let historyState = scopedRead(assessmentsState.state, readScope: assessmentsState.owner, owner: historyOwner)

        ScreenColumn("Assessments") {
            if let notice {
                Text(notice)
                    .onAppear { announce(notice) }
                    .onChange(of: notice) { _, new in announce(new) }
            }
            if membersState.state.error != nil {
                ReadFactSection(membersState.state, subject: "people", onRetry: { retryRead { refresh += 1 } }) { _ in }
            }
            if !entry.canRead {
                if membersState.value == nil && membersState.state.isLoading { CenteredLoader() }
                else if membersState.state.error == nil { MutedText("Assessments are unavailable for this person.") }
            } else {
            if let memberId {
                MoodCheckinCard(
                    repo: repo,
                    fid: fid,
                    memberId: memberId,
                    editable: canTake,
                    onOpenTrend: onOpenMeasurements,
                    onLogged: { refresh += 1 }
                )
            }
            MutedText(
                "Standardised screening questionnaires — depression, anxiety, prostate symptoms, " +
                    "cognition, daily function, and fall risk. Screening aids, not diagnoses."
            )
            Spacer().frame(height: 8)

            if canTake {
                HStack(spacing: 8) {
                    Button {
                        if scheduleRetake != nil && !retakeOpen { retakeOpen = true } else { showReminder = true }
                    } label: {
                        Text("Reminders").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .disabled(memberId == nil || !catalog.contains(where: canStartQuestionnaire))
                    Button {
                        takeKey = nil
                        showTake = true
                    } label: {
                        Text("Take questionnaire").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.brandProminent)
                    .disabled(memberId == nil || !catalog.contains(where: canStartQuestionnaire))
                }
            }
            Spacer().frame(height: 12)

            if catalogState.value == nil {
                if catalogState.state.isLoading { CenteredLoader() }
                else {
                    ReadFactSection(catalogState.state, subject: "questionnaires", onRetry: { retryRead { refresh += 1 } }) { _ in }
                }
            } else {
                if catalogState.state.error != nil {
                    ReadFactSection(catalogState.state, subject: "questionnaires", onRetry: { retryRead { refresh += 1 } }) { _ in }
                }
                if historyState.error != nil, history.value != nil {
                    ReadFactSection(historyState, subject: "this person's assessments", onRetry: { retryRead { refresh += 1 } }) { _ in }
                }
                ReadFactSection(history, subject: "this person's assessments", onRetry: { retryRead { refresh += 1 } }) { assessments in
                    // Group results by instrument, in catalog order, keeping the API's newest-first order.
                    let byKey = Dictionary(grouping: assessments, by: { $0.questionnaire_key })
                    let sections = catalog.filter { byKey[$0.key] != nil }
                    if assessments.isEmpty {
                        BlurredPreview(
                            title: "No assessments yet",
                            description: "Take a standardised questionnaire — your scores and trends appear like the preview behind this.",
                            sample: .LIST
                        )
                    } else {
                        ForEach(sections, id: \.key) { def in
                            let rows = byKey[def.key] ?? []
                            SectionCard(def.name) {
                                MutedText(def.description + (audienceHint(def).map { " · \($0)" } ?? ""))
                                // What the LATEST take flagged, and where to get help — carried
                                // through from the server so it is on the record, not only in the
                                // moment of answering.
                                if let latest = rows.first {
                                    AssessmentFlagCallout(
                                        flags: latest.flags.map { ($0.question_id, $0.label, $0.advice) },
                                        anyCrisis: latest.flags.contains { $0.crisis },
                                        bandSeverity: latest.band_severity,
                                        category: def.category,
                                        advice: severeAdvice(def, latest.score),
                                        crisis: crisis
                                    )
                                }
                                InstrumentChart(def: def, rows: rows)
                                PerQuestionTrend(def: def, rows: rows)
                                // History is collapsible, closed by default (mirrors web AssessmentsPage).
                                Button(historyOpen.contains(def.key) ? "Hide history" : "History (\(rows.count))") {
                                    if historyOpen.contains(def.key) {
                                        historyOpen.remove(def.key)
                                    } else {
                                        historyOpen.insert(def.key)
                                    }
                                }
                                .font(.subheadline)
                                if historyOpen.contains(def.key) {
                                    ForEach(rows) { a in
                                        AssessmentRow(a: a, onDelete: canTake ? { toDelete = a } : nil)
                                    }
                                }
                                if canTake && canStartQuestionnaire(def) {
                                    Button {
                                        takeKey = def.key
                                        showTake = true
                                    } label: {
                                        Text("Take").frame(maxWidth: .infinity)
                                    }
                                    .buttonStyle(.bordered)
                                    .disabled(memberId == nil)
                                }
                            }
                        }
                    }
                }
            }
            }
        }
        .actionWriteErrors(actions)
        .loadTask(id: "\(fid)|\(refresh)",
                  into: Binding(get: { membersState.state }, set: { membersState.accept($0) })) {
            try await repo.api.members(fid)
        }
        .loadTask(id: "\(fid)|\(entry.canRead)|\(refresh)",
                  into: Binding(get: { catalogState.state }, set: { catalogState.accept($0) }), inFlight: $catalogInFlight) {
            guard entry.canRead else { throw CancellationError() }
            return try await repo.api.questionnaireCatalog(fid)
        }
        .loadTask(id: "\(historyOwner)|\(entry.canRead)|\(refresh)",
                  into: Binding(get: { historyState }, set: { assessmentsState.accept($0, owner: historyOwner) })) {
            guard entry.canRead, let memberId else { throw CancellationError() }
            return try await repo.api.assessments(fid, memberId: memberId)
        }
        .loadTask(id: "events|\(fid)|\(memberId ?? "")|\(entry.canRead)|\(refresh)", into: $eventsState, inFlight: $eventsInFlight) {
            guard entry.canRead, let memberId else { return [] }
            return try await repo.api.events(fid, memberId: memberId)
        }
        // A "re-take this questionnaire" notification deep-links here; open the take flow.
        .onChange(of: entry, initial: true) { _, policy in
            if let k = policy.consumeTake(consumed: &takeConsumed, notice: &notice) {
                takeKey = k
                showTake = true
            }
        }
        .onChange(of: canTake) { _, allowed in
            if !allowed { promptGeneration += 1; showTake = false; showReminder = false; scheduleRetake = nil; pendingRetake = nil; toDelete = nil }
        }
        .onChange(of: promptOwner) { _, _ in
            promptGeneration += 1
            showTake = false; scheduleRetake = nil; pendingRetake = nil; retakeOpen = false
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            promptGeneration += 1
            showTake = false; scheduleRetake = nil; pendingRetake = nil; retakeOpen = false
        }
        .onChange(of: showTake) { _, shown in
            if !shown {
            // A cancelled/new take must never overwrite a retained unresolved reminder.
            guard currentPromptGeneration == promptGeneration else { return }
            if scheduleRetake == nil, pendingRetake?.memberId == memberId {
                scheduleRetake = pendingRetake; retakeOpen = pendingRetake != nil
            }
            if pendingRetake?.memberId == memberId { pendingRetake = nil }
            }
        }
        .background {
            let generation = promptGeneration
            if canTake, let memberId, !catalog.isEmpty {
                TakeAssessmentDialog(repo: repo, familyId: fid, memberId: memberId, isPresented: $showTake,
                    catalog: catalog,
                    defaultKey: takeKey,
                    crisis: crisis,
                    onDismiss: { showTake = false },
                    onSave: { create, createKey in
                        var body = create
                        body.member_id = memberId
                        _ = try await repo.api.createAssessment(fid, idempotencyKey: createKey, bodyJson: formWriteBody(body))
                        try formWriteCheckCurrent(repo)
                    },
                    onSaved: { create in
                        guard generation == promptGeneration, repo.tokens.formEpoch() == promptOwner.epoch else { return }
                        showTake = false
                        let sn = catalog.first { $0.key == create.questionnaire_key }?.short_name
                            ?? create.questionnaire_key
                        pendingRetake = RetakePrompt(memberId: memberId, qkey: create.questionnaire_key, shortName: sn)
                        refresh += 1
                    }
                )
            } else {
                CenteredLoader()
                    .presentationDetents([.medium])
            }
        }
        .background {
            if let prompt = scheduleRetake, prompt.memberId == memberId {
            if canTake {
            ScheduleRetakeDialog(
                isPresented: Binding(get: { retakeOpen }, set: { retakeOpen = $0 }),
                repo: repo, writeOwner: formWriteOwner(repo, fid, prompt.memberId, "events"), qkey: prompt.qkey,
                shortName: prompt.shortName,
                onDismiss: { unresolved in
                    retakeOpen = false
                    if !unresolved { scheduleRetake = nil }
                },
                // Keyed; the sheet closes only once the reminder exists.
                onSchedule: { snapshot in
                    _ = try await repo.api.createEvent(snapshot.owner.familyId,
                        idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                    guard formWriteCurrent(snapshot, repo: repo), currentPromptGeneration == promptGeneration,
                          scheduleRetake?.id == prompt.id else { throw CancellationError() }
                    scheduleRetake = nil
                }
            )
            }
            }
        }
        .background {
            if canTake, let memberId {
                AssessmentReminderDialog(
                    isPresented: $showReminder,
                    repo: repo, writeOwner: formWriteOwner(repo, fid, memberId, "events"),
                    catalogState: catalogState.state,
                    eventsState: eventsState,
                    inFlight: catalogInFlight || eventsInFlight,
                    onRetry: { retryRead { refresh += 1 } },
                    memberName: members.first { $0.id == memberId }?.display_name ?? "this person",
                    onDismiss: { showReminder = false },
                    // Keyed per questionnaire; the dialog acknowledges all three writes.
                    onSchedule: { snapshot in
                        _ = try await repo.api.createEvent(snapshot.owner.familyId,
                            idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                        guard formWriteCurrent(snapshot, repo: repo) else { throw CancellationError() }
                    },
                    onUpdate: { ev, sn, c in
                        _ = try await repo.api.updateEvent(
                            fid,
                            ev.id,
                            EventCreate(
                                member_id: memberId,
                                event_type: "assessment",
                                scheduled_for: retakeDate(c.months),
                                title: "Take \(sn)",
                                recurrence_interval: c.interval,
                                recurrence_unit: c.unit,
                                reminder_days_before: 0,
                                questionnaire_key: ev.questionnaire_key
                            )
                        )
                    },
                    onRemove: { ev in
                        try await repo.api.deleteEvent(fid, ev.id)
                    },
                    onSaved: {
                        showReminder = false
                        refresh += 1
                    }
                )
            }
        }
        .alert(
            "Delete assessment?",
            isPresented: Binding(get: { toDelete != nil }, set: { if !$0 { toDelete = nil } }),
            presenting: toDelete
        ) { a in
            Button("Delete", role: .destructive) {
                actions.run("delete|\(a.id)", "Could not delete assessment. Try again.", deleting: true) {
                    try await repo.api.deleteAssessment(fid, a.id)
                } onDone: { refresh += 1 }
            }
            Button("Cancel", role: .cancel) {}
        } message: { _ in
            Text("This removes the recorded result. This cannot be undone.")
        }
    }
}

private struct InstrumentChart: View {
    let def: QuestionnaireDefOut
    let rows: [AssessmentOut]

    var body: some View {
        // Reversed first (rows are newest-first), so two takes of one day stay in order too.
        let sorted = rows.reversed().sorted { $0.taken_on < $1.taken_on }
        if sorted.count >= 2 {
            let pts = sorted.map { a in
                MeasurementOut(
                    id: a.id,
                    member_id: a.member_id,
                    metric_type: "other",
                    unit: nil,
                    measured_at: "\(a.taken_on)T12:00:00",
                    value: Double(a.score),
                    value2: nil,
                    notes: a.interpretation,
                    source: "manual",
                    custom_metric: def.short_name
                )
            }
            let dir = def.higher_is_worse ? "lower is better" : "higher is better"
            MutedText("Score over time (0–\(def.max_score); \(dir))")
            MeasurementChart(points: pts, refLow: nil, refHigh: nil, yLabel: "\(def.short_name) score", trendCaption: true)
        }
    }
}

/// Map a scheduled assessment event's recurrence back to its cadence label.
private func cadenceLabel(_ e: EventOut) -> String {
    RETAKE_CADENCES.first {
        $0.interval == e.recurrence_interval && $0.unit == e.recurrence_unit
    }?.label ?? "Recurring"
}

/// Standalone "set up a recurring reminder" flow (the Reminders button) — pick a questionnaire,
/// then a cadence; no take required. A questionnaire that ALREADY has a reminder is shown as
/// "Reminder set" (not schedulable again) with an "Edit" that reuses this dialog to change the
/// cadence or remove it. Reuses RETAKE_CADENCES + the createEvent shape (one definition).
/// Twin: web AssessmentReminderDialog.
private struct AssessmentReminderDialog: View {
    @ObservedObject private var offline = OfflineState.shared
    var isPresented: Binding<Bool>? = nil
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let catalogState: LoadState<QuestionnaireCatalogOut>
    let eventsState: LoadState<[EventOut]>
    let inFlight: Bool
    let onRetry: () -> Void
    let memberName: String
    let onDismiss: () -> Void
    /// Writes throw into the dialog's bounded submit; only onSaved closes the sheet.
    let onSchedule: @MainActor (WriteSnapshot) async throws -> Void
    let onUpdate: @MainActor (_ event: EventOut, _ shortName: String, _ cadence: RetakeCadence) async throws -> Void
    let onRemove: @MainActor (_ event: EventOut) async throws -> Void
    let onSaved: @MainActor () -> Void

    @State private var leaving = false
    @State private var picked: QuestionnaireDefOut? = nil
    // One create key per questionnaire (twin of Android's `createKeys.getOrPut(qkey)`): a retry
    // after a lost answer replays, while another questionnaire's reminder is its own create — a
    // shared key would replay the first questionnaire's reminder for the second. Held per person in
    // the session's CreateSubmitStore (a person switch hides them,
    // returning restores them with the same keys).
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private static func row(_ qkey: String) -> String { "reminder|\(qkey)" }
    /// This person's held reminder attempts, by questionnaire key.
    private var writes: [String: CreateSubmit] {
        var out: [String: CreateSubmit] = [:]
        for (row, write) in submitStore.rows(writeOwner) where row.hasPrefix("reminder|") { out[String(row.dropFirst("reminder|".count))] = write }
        return out
    }
    @State private var selectedCadence: String? = nil

    private var saving: Bool { writes.values.contains { $0.saving } }
    private var unconfirmed: Bool { writes.values.contains { $0.unconfirmed } }
    private var locked: Bool { saving || writes.values.contains { $0.editsLocked } }

    private func schedule(_ def: QuestionnaireDefOut, _ cadence: RetakeCadence) {
        guard !locked else { return }
        let body = EventCreate(member_id: writeOwner.subjectId, event_type: "assessment",
            scheduled_for: retakeDate(cadence.months), title: "Take \(def.short_name)",
            recurrence_interval: cadence.interval, recurrence_unit: cadence.unit,
            reminder_days_before: 0, questionnaire_key: def.key)
        do {
            selectedCadence = cadence.label
            dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submitStore[writeOwner, row: Self.row(def.key)]), qkey: def.key)
        } catch {
            submitStore[writeOwner, row: Self.row(def.key)].end(formWriteFailureMessage(error, "Could not prepare this reminder."))
        }
    }
    private func dispatch(_ proposal: WriteSnapshot, qkey: String) {
        var write = submitStore[proposal.owner, row: Self.row(qkey)]
        guard !offline.offline, formWriteCurrent(proposal, repo: repo) else { return }
        let started = write.begin(snapshot: proposal)
        submitStore[proposal.owner, row: Self.row(qkey)] = write
        guard let frozen = started else { return }
        let attempt = write.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await onSchedule(snapshot)
                return .SYNCED
            }
            // A send hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo),
                  submitStore.settle(frozen, row: Self.row(qkey), attempt: attempt, result) else { return }
            if result.outcome != nil && result.error == nil { onSaved() }
        }
    }

    @MainActor
    private func write(_ qkey: String, cadence: String?, failure: String,
                       _ operation: @escaping @MainActor (String) async throws -> Void) {
        guard !saving else { return }
        let owner = writeOwner
        var submit = submitStore[owner, row: Self.row(qkey)]
        guard let createKey = submit.begin() else { return }
        submitStore[owner, row: Self.row(qkey)] = submit
        let attempt = submit.attempt
        selectedCadence = cadence
        Task { @MainActor in
            let result = await runFormWrite(key: createKey, failure: failure) { key in
                try await operation(key)
            }
            // A send hidden by a person switch is ignored (canonical rule): no error, no onSaved.
            guard submitStore.settle(owner, row: Self.row(qkey), attempt: attempt,
                                     error: assessmentReminderFailureMessage(result, failure)) else { return }
            if assessmentSheetWriteConfirmed(result) { onSaved() }
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 6) {
                        switch assessmentReminderRead(catalogState, eventsState, inFlight: inFlight) {
                        case .loading: CenteredLoader()
                        case .failed(let message):
                            PollReadError(message: message, checking: false, retryLabel: "Try again", onRetry: onRetry)
                        case .loaded(let (loadedCatalog, events)):
                            let catalog = loadedCatalog.questionnaires
                            let scheduled = Dictionary(events
                                .filter { $0.event_type == "assessment" && $0.questionnaire_key != nil && $0.status == "scheduled" }
                                .map { ($0.questionnaire_key!, $0) }, uniquingKeysWith: { _, b in b })
                            if let def = catalog.first(where: { $0.key == picked?.key && canStartQuestionnaire($0) }) {
                                let editing = scheduled[def.key]
                                MutedText(
                                    editing != nil
                                        ? "Change how often we remind \(memberName) to take the \(def.short_name)."
                                        : "How often should we remind \(memberName) to take the \(def.short_name)?"
                                )
                                ForEach(RETAKE_CADENCES, id: \.label) { c in
                                    let current = editing != nil &&
                                        editing?.recurrence_interval == c.interval &&
                                        editing?.recurrence_unit == c.unit
                                    Button {
                                        if let editing {
                                            write(def.key, cadence: c.label, failure: "Could not save reminder. Your schedule is still here. Try again.") { _ in
                                                try await onUpdate(editing, def.short_name, c)
                                            }
                                        } else { schedule(def, c) }
                                    } label: {
                                        Text(c.label + (current ? " · current" : ""))
                                            .frame(maxWidth: .infinity)
                                    }
                                    .buttonStyle(.bordered)
                                    .disabled(locked || offline.offline)
                                }
                                if let editing {
                                    Button("Remove reminder", role: .destructive) {
                                        write(def.key, cadence: nil, failure: "Could not remove reminder. Try again.") { _ in
                                            try await onRemove(editing)
                                        }
                                    }
                                    .disabled(locked || offline.offline)
                                }
                                Button("← Choose a different questionnaire") { picked = nil }
                                    .disabled(locked || offline.offline)
                            } else {
                                MutedText(
                                    "Get a recurring reminder to take a questionnaire for \(memberName), so you " +
                                        "can track changes over time."
                                )
                                ForEach(catalog.filter(canStartQuestionnaire), id: \.key) { d in
                                    if let existing = scheduled[d.key] {
                                        HStack {
                                            VStack(alignment: .leading, spacing: 2) {
                                                Text(d.name)
                                                Text("Reminder set · \(cadenceLabel(existing))")
                                                    .font(.caption2)
                                                    .foregroundStyle(Color.brandPrimary)
                                            }
                                            .frame(maxWidth: .infinity, alignment: .leading)
                                            Button("Edit") { picked = d }
                                                .buttonStyle(.bordered)
                                                .disabled(locked || offline.offline)
                                        }
                                    } else {
                                        Button {
                                            picked = d
                                        } label: {
                                            Text(d.name).frame(maxWidth: .infinity)
                                        }
                                        .buttonStyle(.bordered)
                                        .disabled(locked || offline.offline)
                                    }
                                }
                            }
                        }
                        if let selectedCadence { MutedText("Selected schedule: \(selectedCadence)") }
                        if saving { MutedText("Saving…") }
                        if let qkey = picked?.key, let write = writes[qkey] {
                            FormActionMessage(error: write.error, blockedReason: networkFormBlockReason(offline: offline.offline),
                                onRetry: write.canRetry ? { if let snapshot = write.snapshot { dispatch(snapshot, qkey: qkey) } } : nil,
                                failureRevision: write.failureRevision,
                                onStartNewAfterReview: write.phase == .PARKED ? { submitStore[writeOwner, row: Self.row(qkey)].startNewAfterReview() } : nil)
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Assessment reminders")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        if unconfirmed { leaving = true } else { onDismiss() }
                    }
                        .disabled(saving)
                }
            }
        }
        .leaveFormPrompt($leaving, onLeave: onDismiss)
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(saving || unconfirmed)
        .formPresentation(isPresented)
        // A person switch hides this person's reminder attempts (CreateSubmitStore); returning
        // restores them. The session boundary erases them in the store.
        .retainsCreateSubmit(owner: writeOwner, onShow: { _ in picked = nil })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in picked = nil }
    }
}

/// Post-save prompt to schedule a recurring re-take, to track changes over time.
private struct ScheduleRetakeDialog: View {
    @ObservedObject private var offline = OfflineState.shared
    var isPresented: Binding<Bool>? = nil
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let qkey: String
    let shortName: String
    let onDismiss: (_ unresolved: Bool) -> Void
    /// Creates the reminder under this prompt's create key (twin of Android PersistedRetakeDialog's
    /// `rememberCreateKey()`) and closes the sheet itself on success. A throw keeps the sheet open
    /// with the reason, and the retry re-sends the same key, so a lost answer replays.
    let onSchedule: @MainActor (WriteSnapshot) async throws -> Void

    // Held in the session's CreateSubmitStore: a person switch hides an
    // unresolved attempt and returning restores it with the same key; the session boundary erases it.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var submitRow: String { qkey }
    private var submit: CreateSubmit {
        get { submitStore[writeOwner, row: submitRow] }
        nonmutating set { submitStore[writeOwner, row: submitRow] = newValue }
    }
    @State private var leaving = false

    @MainActor private func schedule(_ cadence: RetakeCadence) {
        guard !submit.editsLocked else { return }
        let body = EventCreate(member_id: writeOwner.subjectId, event_type: "assessment",
            scheduled_for: retakeDate(cadence.months), title: "Re-take \(shortName)",
            recurrence_interval: cadence.interval, recurrence_unit: cadence.unit,
            reminder_days_before: 0, questionnaire_key: qkey)
        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this reminder.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await onSchedule(snapshot)
                return .SYNCED
            }
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: submitRow, attempt: attempt, result) else { return }
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 6) {
                        MutedText(
                            "Get a reminder to re-take this on a schedule. Each re-take is charted " +
                                "against this one — overall score and per-question — so you can see changes."
                        )
                        ForEach(RETAKE_CADENCES, id: \.label) { c in
                            Button {
                                schedule(c)
                            } label: {
                                Text(c.label).frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.bordered)
                            .disabled(submit.editsLocked || offline.offline)
                        }
                        if submit.saving { MutedText("Saving…") }
                        FormActionMessage(error: submit.error, blockedReason: networkFormBlockReason(offline: offline.offline),
                            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                            failureRevision: submit.failureRevision,
                            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Track \(shortName) over time?")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("No thanks") {
                        if submit.unconfirmed { leaving = true } else { onDismiss(submit.snapshot != nil) }
                    }
                        .disabled(submit.saving)
                }
            }
        }
        .leaveFormPrompt($leaving) { onDismiss(true) }
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(submit.unconfirmed)
        .formPresentation(isPresented)
        // A person switch hides the attempt (CreateSubmitStore); returning restores it.
        .retainsCreateSubmit(owner: writeOwner, row: submitRow)
    }
}

/// Collapsible per-question trend: each question's answer over takes, with a mini sparkline
/// and a better/worse arrow. Mirrors the web AssessmentsPage per-question trend.
struct PerQuestionTrend: View {
    let def: QuestionnaireDefOut
    let rows: [AssessmentOut]

    @State var expanded = false

    var body: some View {
        if rows.count >= 2 {
            let oldestFirst = rows.reversed().sorted { $0.taken_on < $1.taken_on }
            Button(expanded ? "Hide per-question trend" : "Per-question trend") {
                expanded.toggle()
            }
            .font(.subheadline)
            if expanded {
                QuestionnaireAttribution(attribution: def.attribution)
                ForEach(Array(def.questions.enumerated()), id: \.element.id) { i, q in
                    let series = oldestFirst.compactMap { $0.answers[q.id] }
                    if series.count >= 2 {
                        let latest = series.last!
                        let delta = latest - series[series.count - 2]
                        let maxValue = q.input == "count"
                            ? Swift.max(q.count_max, series.max() ?? 0)
                            : (q.options.map { $0.value }.max() ?? 1)
                        HStack(spacing: 8) {
                            Text("\(i + 1)")
                                .font(.caption2)
                                .foregroundStyle(Color.brandMutedFg)
                            Text(q.text)
                                .font(.footnote)
                                .lineLimit(1)
                                .truncationMode(.tail)
                                .frame(maxWidth: .infinity, alignment: .leading)
                            QuestionSparkline(values: series, max: maxValue)
                            Text("\(latest)")
                                .font(.footnote)
                                .fontWeight(.medium)
                            if delta != 0 {
                                TrendArrow(delta: delta, higherIsWorse: def.higher_is_worse)
                            }
                        }
                        .padding(.vertical, 2)
                    }
                }
            }
        }
    }
}

private struct QuestionSparkline: View {
    let values: [Int]
    let max: Int

    var body: some View {
        Canvas { context, size in
            let n = values.count
            if n < 2 { return }
            let span = CGFloat(Swift.max(max, 1))
            var pts: [CGPoint] = []
            for (i, v) in values.enumerated() {
                let x = CGFloat(i) / CGFloat(n - 1) * size.width
                let y = size.height - CGFloat(Swift.min(Swift.max(v, 0), max)) / span * size.height
                pts.append(CGPoint(x: x, y: y))
            }
            var path = Path()
            path.move(to: pts[0])
            for p in pts.dropFirst() { path.addLine(to: p) }
            context.stroke(path, with: .color(Color.brandPrimary), lineWidth: 1.5)
        }
        .frame(width: 56, height: 16)
        // Decorative: the latest value + trend arrow sit right beside it as text.
        .accessibilityHidden(true)
    }
}

private struct TrendArrow: View {
    let delta: Int
    let higherIsWorse: Bool

    var body: some View {
        let worse = (delta > 0) == higherIsWorse
        Text(delta > 0 ? "▲" : "▼")
            .font(.caption2)
            .foregroundStyle(worse ? Color.brandDestructive : Color(hex: 0xFF16A34A))
    }
}

private struct AssessmentRow: View {
    let a: AssessmentOut
    let onDelete: (() -> Void)?

    var body: some View {
        let subtitle = ([fmtDate(a.taken_on)] + (a.notes.map { [$0] } ?? []))
            .joined(separator: " · ")
        RowItem(
            title: "\(a.score)/\(a.max_score)",
            subtitle: subtitle,
            trailing: {
                if let severity = a.severity {
                    SeverityBadge(severity: severity, label: a.interpretation ?? "")
                }
                if let onDelete {
                    RowDeleteButton(description: "Delete assessment of \(fmtDate(a.taken_on))", action: onDelete)
                }
            }
        )
    }
}

struct SeverityBadge: View {
    let severity: String
    let label: String

    var body: some View {
        if !label.isEmpty {
            let (bg, fg) = severityColors(severity)
            Text(label)
                .font(.caption2)
                .foregroundStyle(fg)
                .padding(.horizontal, 8)
                .padding(.vertical, 2)
                .background(Capsule().fill(bg))
        }
    }
}

/**
 Interactive "Take a questionnaire" flow: instrument picker (when no defaultKey), then
 each question + its options, a live preview score/band, and Save (POSTs raw answers;
 the server computes the authoritative score). Mirrors web TakeAssessmentDialog.
 */
struct TakeAssessmentDialog: View {
    let repo: DossierMDRepository?
    let familyId: String
    let isPresented: Binding<Bool>?
    @ObservedObject private var offline = OfflineState.shared
    @State private var leaving = false
    private var writeOwner: WriteOwner {
        if let repo { return formWriteOwner(repo, familyId, memberId, "assessments") }
        return WriteOwner(epoch: nil, userId: "", familyId: familyId, subjectId: memberId, endpoint: "assessments")
    }
    let memberId: String
    let catalog: [QuestionnaireDefOut]
    let defaultKey: String?
    /// Where to actually get help, when a fired flag or a severe band asks for it.
    var crisis: CrisisResourcesOut? = nil
    let onDismiss: () -> Void
    let onSave: @MainActor (AssessmentCreate, _ createKey: String) async throws -> Void
    let onSaved: @MainActor (AssessmentCreate) -> Void

    @State private var attemptDef: QuestionnaireDefOut?
    @State private var key: String?
    @State private var answers: [String: Int] = [:]
    // Raw text per count-input question; only an in-range value lands in `answers`.
    @State private var rawCounts: [String: String] = [:]
    @State private var takenOn: String = today()
    @State private var notes = ""
    /// Free-text filter over the instrument picker.
    @State private var pickerQuery = ""
    // Held in the session's CreateSubmitStore: a person switch hides an
    // unresolved attempt and returning restores it with the same key; the session boundary erases it.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var submitRow: String { "" }
    private var submit: CreateSubmit {
        get { submitStore[writeOwner, row: submitRow] }
        nonmutating set { submitStore[writeOwner, row: submitRow] = newValue }
    }

    init(
        repo: DossierMDRepository? = nil, familyId: String = "", memberId: String = "", isPresented: Binding<Bool>? = nil,
        catalog: [QuestionnaireDefOut],
        defaultKey: String?,
        crisis: CrisisResourcesOut? = nil,
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (AssessmentCreate, _ createKey: String) async throws -> Void,
        onSaved: @escaping @MainActor (AssessmentCreate) -> Void = { _ in }
    ) {
        self.repo = repo; self.familyId = familyId; self.isPresented = isPresented
        self.memberId = memberId
        self.catalog = catalog
        self.defaultKey = defaultKey
        self.crisis = crisis
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.onSaved = onSaved
        self._key = State(initialValue: defaultKey)
    }

    @MainActor
    private func save(_ def: QuestionnaireDefOut) {
        guard allAnswered(def, answers), !submit.editsLocked else { return }
        attemptDef = def
        let create = AssessmentCreate(
            member_id: memberId,
            questionnaire_key: def.key,
            taken_on: takenOn,
            answers: answers,
            notes: notes.isEmpty ? nil : notes
        )
        do { dispatch(try formWriteSnapshot(create, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this assessment.")) }
    }

    @MainActor
    private func chooseQuestionnaire(_ questionnaireKey: String?) {
        attemptDef = nil
        key = questionnaireKey
        answers = [:]
        rawCounts = [:]
        takenOn = today()
        notes = ""
        pickerQuery = ""
        submit = CreateSubmit()
    }


    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, repo.map({ formWriteCurrent(proposal, repo: $0) }) ?? true,
              let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                let body = try JSONDecoder().decode(AssessmentCreate.self, from: Data(snapshot.bodyJson.utf8))
                try await onSave(body, snapshot.key)
                return .SYNCED
            }
            guard repo.map({ formWriteCurrent(frozen, repo: $0) }) ?? true, submitStore.settle(frozen, row: submitRow, attempt: attempt, result) else { return }
            if result.outcome == .SYNCED, let body = try? JSONDecoder().decode(AssessmentCreate.self, from: Data(frozen.bodyJson.utf8)) { onSaved(body); chooseQuestionnaire(defaultKey) }
        }
    }
    /// A restored attempt (its person shown again, or the form reopened) shows exactly what was sent.
    private func reseed(from snapshot: WriteSnapshot) -> Bool {
        guard let sent = try? snapshot.decoded(AssessmentCreate.self) else { return false }
        key = sent.questionnaire_key; attemptDef = catalog.first { $0.key == sent.questionnaire_key }
        answers = sent.answers; rawCounts = sent.answers.mapValues { String($0) }
        takenOn = sent.taken_on; notes = sent.notes ?? ""
        return true
    }
    private func close() {
        guard !submit.saving else { return }
        if submit.unconfirmed { leaving = true } else { onDismiss() }
    }
    private var recovery: some View {
        FormActionMessage(error: submit.error, blockedReason: networkFormBlockReason(offline: offline.offline),
            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
            failureRevision: submit.failureRevision,
            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil).padding(.horizontal, 16)
    }
    var body: some View {
        let def = (submit.snapshot != nil ? attemptDef : nil) ?? catalog.first { $0.key == key && canStartQuestionnaire($0) }
        NavigationStack {
            Group {
                if let def {
                    questionForm(def)
                } else {
                    pickerList
                }
            }
            // Input controls lock individually; crisis links and scrolling remain available.
            .background(Color.brandBackground)
            .navigationTitle(def?.name ?? "Take a questionnaire")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    if def != nil && defaultKey == nil {
                        Button("Back") { if submit.snapshot != nil { close() } else { chooseQuestionnaire(nil) } }
                            .disabled(submit.saving)
                    } else {
                        Button("Cancel", action: close).disabled(submit.saving)
                    }
                }
                if let def {
                    ToolbarItem(placement: .confirmationAction) {
                        Button(submit.saving ? "Saving…" : "Save") { save(def) }
                        .fontWeight(.semibold)
                        .disabled(submit.editsLocked || offline.offline || !allAnswered(def, answers))
                    }
                }
            }
        }

        .safeAreaInset(edge: .bottom) { recovery }
        .leaveFormPrompt($leaving, onLeave: onDismiss)
        .interactiveDismissDisabled(submit.unconfirmed)
        .formPresentation(isPresented)
        // TWIN: Android TakeAssessmentDialog / web TakeAssessmentDialog's fresh-open generation.
        // The launcher can change while hidden; an unresolved snapshot always keeps its instrument.
        .onChange(of: isPresented?.wrappedValue, initial: true) { _, presented in
            if presented == true && submit.snapshot == nil { chooseQuestionnaire(defaultKey) }
        }
        // A person switch hides the attempt (CreateSubmitStore); the shown person's own attempt
        // reseeds the form, else it starts afresh.
        .retainsCreateSubmit(owner: writeOwner, row: submitRow, onShow: { restored in
            if let restored, reseed(from: restored) { return }
            attemptDef = nil; answers = [:]; rawCounts = [:]; notes = ""; pickerQuery = ""; takenOn = today()
        }, onAppearRestored: { _ = reseed(from: $0) })
        // Handled as posted when on main, not re-queued: the same post clears CreateSubmitStore,
        // which this form observes, and the re-render that follows resubscribed and dropped a
        // queued delivery (the form stayed open with the old entries).
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo?.tokens)) { _ in
            let close = { attemptDef = nil; answers = [:]; rawCounts = [:]; notes = ""; pickerQuery = ""; takenOn = today(); isPresented?.wrappedValue = false }
            if Thread.isMainThread { close() } else { DispatchQueue.main.async(execute: close) }
        }
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(submit.unconfirmed)
    }

    /// Grouped by the catalog's own `category`, with a filter once the list is long enough to
    /// need one. Sixteen identically-weighted rows meant finding a depression screen involved
    /// scrolling past four alcohol screens and a prostate one.
    /// TWIN: web `QuestionnairePicker`, Android `QuestionnaireGroupedList`.
    @MainActor
    private var pickerList: some View {
        let available = catalog.filter(canStartQuestionnaire)
        let filtered = filterQuestionnaires(available, pickerQuery)
        let groups = groupByCategory(filtered)
        return ScrollView {
            ContentColumn {
                VStack(alignment: .leading, spacing: 6) {
                    // Above this many the flat list stops being scannable and earns a filter.
                    if available.count > 6 {
                        Field("Find a questionnaire", text: $pickerQuery)
                    }
                    if filtered.isEmpty {
                        MutedText("No questionnaire matches “\(pickerQuery.trimmingCharacters(in: .whitespaces))”.")
                    }
                    ForEach(groups, id: \.0) { category, defs in
                        Text(categoryLabel(category).uppercased())
                            .font(.caption2)
                            .foregroundStyle(Color.brandMutedFg)
                        ForEach(defs, id: \.key) { d in
                            Button {
                                chooseQuestionnaire(d.key)
                            } label: {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(d.name)
                                        .fontWeight(.medium)
                                        .foregroundStyle(Color.brandForeground)
                                    Text(d.description + (audienceHint(d).map { " · \($0)" } ?? ""))
                                        .font(.footnote)
                                        .foregroundStyle(Color.brandMutedFg)
                                        .multilineTextAlignment(.leading)
                                }
                                .padding(10)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.brandBorder, lineWidth: 1))
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                .padding(16)
            }
        }
    }

    private func questionForm(_ def: QuestionnaireDefOut) -> some View {
        // Live preview — cosmetic; the server's computed score is canonical.
        let score = previewScore(answers)
        let band = bandForScore(def, score)
        let complete = allAnswered(def, answers)
        let fired = firedFlags(def, answers)
        return ScrollView {
            ContentColumn {
                VStack(alignment: .leading, spacing: 10) {
                    MutedText(def.instructions)
                    QuestionnaireAttribution(attribution: def.attribution)
                    ForEach(Array(def.questions.enumerated()), id: \.element.id) { qi, q in
                        Text("\(qi + 1). \(q.text)").fontWeight(.medium)
                        if q.input == "count" {
                            // Bounded integer answer (e.g. "how many days…"); only an
                            // in-range value lands in `answers` (mirrors the web dialog).
                            Field(
                                "\(q.count_min)–\(q.count_max)",
                                text: countBinding(q),
                                keyboard: .numberPad
                            )
                            .disabled(submit.editsLocked)
                        } else {
                            ForEach(Array(q.options.enumerated()), id: \.offset) { _, o in
                                optionRow(q: q, o: o)
                            }
                        }
                        // The warning belongs beside the answer that caused it, including before
                        // the remaining questions are answered (twin of Android and web).
                        itemCallout(fired.filter { $0.question_id == q.id }, category: def.category)
                    }

                    HStack {
                        Text("Score so far: \(score) / \(def.max_score)")
                            .fontWeight(.semibold)
                        Spacer(minLength: 0)
                        if complete, let band {
                            // The badge takes the ESCALATED severity, so a 3/27 PHQ-9 with
                            // item 9 endorsed can never render as a calm green band.
                            SeverityBadge(
                                severity: severityWithFlags(band.severity, fired.map(\.severity)) ?? band.severity,
                                label: band.label
                            )
                        }
                    }
                    // A severe total still brings up where to get help, where that fits, unless a
                    // crisis answer already shows it above.
                    if !fired.contains(where: \.crisis) {
                        AssessmentFlagCallout(
                            flags: [],
                            anyCrisis: false,
                            bandSeverity: band?.severity,
                            category: def.category,
                            crisis: crisis
                        )
                    }
                    if complete, let advice = band?.advice {
                        MutedText(advice)
                    }

                    DateField("Date", value: takenOn) { takenOn = $0 }
                        .disabled(submit.editsLocked)
                    Field("Notes (optional)", text: $notes)
                        .disabled(submit.editsLocked)
                    MutedText(def.disclaimer)
                }
                .padding(16)
            }
        }
        // The warning appears without moving focus, so VoiceOver has to be told.
        .onChange(of: riskAnnouncement(
            fired: fired, bandSeverity: band?.severity, category: def.category,
            advice: complete ? band?.advice : nil
        )) { _, text in
            if !text.isEmpty { announce(text) }
        }
    }

    private func itemCallout(_ flags: [QuestionnaireItemFlagOut], category: String) -> AssessmentFlagCallout {
        AssessmentFlagCallout(
            flags: flags.map { ($0.question_id, $0.label, $0.advice) },
            anyCrisis: flags.contains { $0.crisis },
            bandSeverity: nil,
            category: category,
            crisis: crisis
        )
    }

    private func countBinding(_ q: QuestionnaireQuestionOut) -> Binding<String> {
        Binding(
            get: { rawCounts[q.id] ?? answers[q.id].map(String.init) ?? "" },
            set: { text in
                rawCounts[q.id] = text
                if let v = Int(text.trimmingCharacters(in: .whitespaces)),
                   v >= q.count_min, v <= q.count_max {
                    answers[q.id] = v
                } else {
                    answers.removeValue(forKey: q.id)
                }
            }
        )
    }

    private func optionRow(q: QuestionnaireQuestionOut, o: QuestionnaireOptionOut) -> some View {
        let selected = answers[q.id] == o.value
        return Button {
            answers[q.id] = o.value
        } label: {
            HStack {
                Text(o.label)
                    .font(.subheadline)
                    .foregroundStyle(Color.brandForeground)
                    .multilineTextAlignment(.leading)
                Spacer(minLength: 0)
                Text("\(o.value)")
                    .font(.caption2)
                    .foregroundStyle(Color.brandMutedFg)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
            .background(
                RoundedRectangle(cornerRadius: 8)
                    .fill(selected ? Color.brandPrimary.opacity(0.10) : Color.clear)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 8)
                    .stroke(selected ? Color.brandPrimary : Color.brandBorder, lineWidth: 1)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
        .disabled(submit.editsLocked)
    }
}

/**
 Compact person-screen summary mirroring the web AssessmentsCard: the latest result per
 instrument + a "Take questionnaire" button reusing the shared TakeAssessmentDialog.
 Self-contained so PersonScreen reuses one component (one concept, one home).
 */
struct AssessmentsPersonSection: View {
    let repo: DossierMDRepository
    let fid: String
    let memberId: String
    let editable: Bool

    var body: some View {
        ScopedAssessmentsPersonSection(repo: repo, fid: fid, memberId: memberId, editable: editable)
            .id("\(ObjectIdentifier(repo))|\(fid)|\(memberId)")
    }
}

private struct ScopedAssessmentsPersonSection: View {
    let repo: DossierMDRepository
    let fid: String
    let memberId: String
    let editable: Bool

    @State private var refresh = 0
    @State private var showTake = false
    @State private var scheduleRetake: RetakePrompt? = nil
    @State private var retakeOpen = true
    @State private var pendingRetake: RetakePrompt? = nil
    @State private var promptGeneration = 0
    @State private var catalogState = AssessmentCatalogState()
    @State private var assessmentsState = AssessmentHistoryState()

    var body: some View {
        let promptOwner = formWriteOwner(repo, fid, memberId, "events")
        let currentPromptGeneration = promptGeneration
        let catalog = catalogState.value?.questionnaires ?? []
        // Where to actually get help, keyed on the account country — served with the catalog
        // so the table stays correctable without a client release.
        let crisis = catalogState.value?.crisis_resources
        let historyOwner = "\(fid)|\(memberId)"
        let history = scopedRead(assessmentsState.read, readScope: assessmentsState.owner, owner: historyOwner)
        let historyState = scopedRead(assessmentsState.state, readScope: assessmentsState.owner, owner: historyOwner)
        let shortName = Dictionary(
            catalog.map { ($0.key, $0.short_name) },
            uniquingKeysWith: { _, b in b }
        )
        SectionCard("Assessments") {
            if editable {
                Button {
                    showTake = true
                } label: {
                    Text("Take questionnaire").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(!catalog.contains(where: canStartQuestionnaire))
            }
            if catalogState.value != nil && catalogState.state.error != nil {
                ReadFactSection(catalogState.state, subject: "questionnaires", onRetry: { retryRead { refresh += 1 } }) { _ in }
            }
            ReadFactSection(catalogState.read, subject: "questionnaires", onRetry: { retryRead { refresh += 1 } }) { _ in
                if historyState.error != nil, history.value != nil {
                    ReadFactSection(historyState, subject: "this person's assessments", onRetry: { retryRead { refresh += 1 } }) { _ in }
                }
                ReadFactSection(history, subject: "this person's assessments", onRetry: { retryRead { refresh += 1 } }) { assessments in
                    // Latest per instrument (rows arrive newest-first).
                    let latest = distinctByQuestionnaire(assessments)
                    if latest.isEmpty {
                        MutedText("No assessments yet — record a PHQ-9, GAD-7, fall-risk check, and more.")
                    } else {
                        ForEach(latest) { a in
                            let def = catalog.first { $0.key == a.questionnaire_key }
                            RowItem(
                                title: "\(shortName[a.questionnaire_key] ?? a.questionnaire_key)  \(a.score)/\(a.max_score)",
                                subtitle: fmtDate(a.taken_on),
                                trailing: {
                                    if let severity = a.severity {
                                        SeverityBadge(severity: severity, label: a.interpretation ?? "")
                                    }
                                }
                            )
                            AssessmentFlagCallout(
                                flags: a.flags.map { ($0.question_id, $0.label, $0.advice) },
                                anyCrisis: a.flags.contains { $0.crisis },
                                bandSeverity: a.band_severity,
                                category: def?.category,
                                advice: severeAdvice(def, a.score),
                                crisis: crisis
                            )
                        }
                        MedicalDisclaimer(
                            "Screening scores are a starting point for a conversation with a healthcare " +
                                "professional, not a diagnosis."
                        )
                    }
                }
            }
        }
        .loadTask(id: "\(fid)|\(refresh)",
                  into: Binding(get: { catalogState.state }, set: { catalogState.accept($0) })) {
            try await repo.api.questionnaireCatalog(fid)
        }
        .loadTask(id: "\(historyOwner)|\(refresh)",
                  into: Binding(get: { historyState }, set: { assessmentsState.accept($0, owner: historyOwner) })) {
            try await repo.api.assessments(fid, memberId: memberId)
        }
        .onChange(of: editable) { _, allowed in
            if !allowed { promptGeneration += 1; showTake = false; scheduleRetake = nil; pendingRetake = nil; retakeOpen = false }
        }
        .onChange(of: promptOwner) { _, _ in
            promptGeneration += 1
            showTake = false; scheduleRetake = nil; pendingRetake = nil; retakeOpen = false
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            promptGeneration += 1
            showTake = false; scheduleRetake = nil; pendingRetake = nil; retakeOpen = false
        }
        .onChange(of: showTake) { _, shown in
            if !shown {
            // A cancelled/new take must never overwrite a retained unresolved reminder.
            guard currentPromptGeneration == promptGeneration else { return }
            if scheduleRetake == nil, pendingRetake?.memberId == memberId {
                scheduleRetake = pendingRetake; retakeOpen = pendingRetake != nil
            }
            if pendingRetake?.memberId == memberId { pendingRetake = nil }
            }
        }
        .background {
            let generation = promptGeneration
            if !catalog.isEmpty {
                TakeAssessmentDialog(repo: repo, familyId: fid, memberId: memberId, isPresented: $showTake,
                    catalog: catalog,
                    defaultKey: nil,
                    crisis: crisis,
                    onDismiss: { showTake = false },
                    onSave: { create, createKey in
                        var body = create
                        body.member_id = memberId
                        _ = try await repo.api.createAssessment(fid, idempotencyKey: createKey, bodyJson: formWriteBody(body))
                        try formWriteCheckCurrent(repo)
                    },
                    onSaved: { create in
                        guard generation == promptGeneration, repo.tokens.formEpoch() == promptOwner.epoch else { return }
                        showTake = false
                        let sn = catalog.first { $0.key == create.questionnaire_key }?.short_name
                            ?? create.questionnaire_key
                        pendingRetake = RetakePrompt(memberId: memberId, qkey: create.questionnaire_key, shortName: sn)
                        refresh += 1
                    }
                )
            } else {
                CenteredLoader()
                    .presentationDetents([.medium])
            }
        }
        .safeAreaInset(edge: .bottom) {
            if scheduleRetake != nil && !retakeOpen { Button("Continue reminder") { retakeOpen = true } }
        }
        .background {
            if let prompt = scheduleRetake, prompt.memberId == memberId {
            ScheduleRetakeDialog(
                isPresented: Binding(get: { retakeOpen }, set: { retakeOpen = $0 }),
                repo: repo, writeOwner: formWriteOwner(repo, fid, prompt.memberId, "events"), qkey: prompt.qkey,
                shortName: prompt.shortName,
                onDismiss: { unresolved in
                    retakeOpen = false
                    if !unresolved { scheduleRetake = nil }
                },
                // Keyed; the sheet closes only once the reminder exists.
                onSchedule: { snapshot in
                    _ = try await repo.api.createEvent(snapshot.owner.familyId,
                        idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                    guard formWriteCurrent(snapshot, repo: repo), currentPromptGeneration == promptGeneration,
                          scheduleRetake?.id == prompt.id else { throw CancellationError() }
                    scheduleRetake = nil
                }
            )
            }
        }
    }
}

/// Kotlin `distinctBy { it.questionnaire_key }` — first (newest) row per instrument.
private func distinctByQuestionnaire(_ rows: [AssessmentOut]) -> [AssessmentOut] {
    var seen = Set<String>()
    return rows.filter { seen.insert($0.questionnaire_key).inserted }
}

/**
 Daily mood check-in — one-tap 0–10 scales for mood / stress / energy, stored as
 ordinary custom-metric measurements so they chart, correlate (episode Patterns),
 and ride the archive like any series. TWIN: web AssessmentsPage MoodCheckinCard
 (the cycle-diary mood note is tracked as an issue).
 */
private struct MoodCheckinCard: View {
    let repo: DossierMDRepository
    let fid: String
    let memberId: String
    let editable: Bool
    var onOpenTrend: (String, String) -> Void = { _, _ in }
    let onLogged: () -> Void

    @State private var version = 0
    @State private var readings: LoadState<[MeasurementOut]> = .loading
    /// A second tap before the refetch lands would read a cache with no row for today and
    /// CREATE one — the duplicate this card exists to stop. TWIN: web `log.isPending`,
    /// Android `busy`.
    @State private var busy = false
    // A correction DossierMD refused (a queued one is not an error), said under the scales.
    @State private var saveError: String? = nil
    // Each scale's first rating of the day is a keyed create with its own retained attempt; a lost
    // answer locks that scale and offers Retry of the frozen reading. Corrections PATCH.
    // TWIN: Android AssessmentsScreen.kt MoodCheckinCard createMemory. Held per person, day and
    // scale in the session's CreateSubmitStore (a person switch hides
    // them, returning restores them with the same key).
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var scaleOwner: WriteOwner { formWriteOwner(repo, fid, memberId, "measurements") }
    private static func scaleRow(_ name: String) -> String { "checkin|\(today())|\(name)" }
    private func scaleWrite(_ name: String) -> CreateSubmit? { submitStore.peek(scaleOwner, row: Self.scaleRow(name)) }
    /// The queue wrapper returns no row id, so an acknowledged create keeps its value and that scale
    /// stays locked until a read supplies the row to PATCH (queued ones too).
    @State private var awaitingRows: [String: Int] = [:]
    @State private var queuedScales: Set<String> = []

    init(
        repo: DossierMDRepository,
        fid: String,
        memberId: String,
        editable: Bool,
        onOpenTrend: @escaping (String, String) -> Void = { _, _ in },
        onLogged: @escaping () -> Void
    ) {
        self.repo = repo
        self.fid = fid
        self.memberId = memberId
        self.editable = editable
        self.onOpenTrend = onOpenTrend
        self.onLogged = onLogged
    }

    /// The LATEST reading for the scale, not the first the API happens to return. Tapping 3
    /// then 8 used to leave the card showing 3 — the value the user had just changed their
    /// mind about. TWIN: web/Android MoodCheckinCard.
    private func todayReading(_ name: String) -> MeasurementOut? {
        (readings.value ?? [])
            .filter { ($0.custom_metric ?? "").lowercased() == name }
            .max { $0.measured_at < $1.measured_at }
    }

    private func todayValue(_ name: String) -> Int? {
        awaitingRows[name] ?? todayReading(name).map { Int($0.value) }
    }

    private func scaleLocked(_ name: String) -> Bool {
        busy || scaleWrite(name)?.editsLocked == true || awaitingRows[name] != nil
    }

    private func log(_ i: Int, name: String, todayStr: String) {
        // Taken before the Task, so a second tap cannot slip in ahead of it.
        guard !scaleLocked(name), readings.value != nil else { return }
        saveError = nil
        // Upsert per (member, metric, day): a check-in is ONE answer for one day, so a
        // second tap CORRECTS it rather than appending a conflicting point to a series
        // the trend chart and the Patterns engine both read.
        if let existing = todayReading(name) {
            busy = true
            Task {
                defer { busy = false }
                do {
                    _ = try await repo.api.updateMeasurement(
                        fid,
                        existing.id,
                        MeasurementUpdate(value: Double(i))
                    )
                    // Acknowledged edits need the same protection as creates: a failed refetch
                    // must not discard the value just accepted.
                    awaitingRows[name] = i; queuedScales.remove(name)
                    version += 1
                    onLogged()
                } catch {
                    saveError = friendlyWriteError(error, "Couldn't save this rating. Try again.")
                }
            }
            return
        }
        // Offline-capable quick-log (queued + replayed on transport failure), frozen once so
        // Retry resends this exact reading.
        let reading = MeasurementCreate(
            member_id: memberId,
            metric_type: "other",
            value: Double(i),
            unit: "",
            // Midday anchor keeps the reading inside this day's window, CLAMPED to now so a
            // morning check-in isn't stamped in the future (the server's no-future rule
            // 422'd it — the "could not save check-in" bug). Shared helper (TWIN: web/Android).
            measured_at: hydrationMeasuredAt(todayStr),
            source: "manual",
            custom_metric: name
        )
        var write = submitStore[scaleOwner, row: Self.scaleRow(name)]
        do { sendScale(name, try formWriteSnapshot(reading, owner: scaleOwner, submit: write)) }
        catch { write.end(formWriteFailureMessage(error, "Couldn't save this rating. Try again.")); submitStore[scaleOwner, row: Self.scaleRow(name)] = write }
    }

    /// The ONE sender for a scale's first rating and its Retry (a closure, so both resend this
    /// exact frozen reading through the keyed wrapper).
    private var sendScale: (String, WriteSnapshot) -> Void { { name, proposal in
        let row = Self.scaleRow(name)
        var write = submitStore[proposal.owner, row: row]
        guard formWriteCurrent(proposal, repo: repo), let frozen = write.begin(snapshot: proposal) else { submitStore[proposal.owner, row: row] = write; return }
        submitStore[proposal.owner, row: row] = write
        let attempt = write.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                // The scale says "Queued — available to edit after sync" in place, so the
                // headless toast would be a second receipt.
                try await repo.logMeasurement(snapshot.owner.familyId, try snapshot.decoded(MeasurementCreate.self),
                    frozenBodyJson: snapshot.bodyJson, confirmOffline: false, idempotencyKey: snapshot.key)
            }
            // A rating hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: row, attempt: attempt, result) else { return }
            if let outcome = result.outcome, let reading = try? frozen.decoded(MeasurementCreate.self) {
                // Acknowledged creates keep the value while the refetch lands.
                awaitingRows[name] = Int(reading.value)
                if outcome == .SAVED_OFFLINE { queuedScales.insert(name) } else { queuedScales.remove(name) }
                version += 1
                onLogged()
            }
        }
    } }

    /// Anchors matter: without them "Mood 8" and "Stress 8" read as two good things. Stress
    /// runs the other way, so it carries the inverse wording.
    private static let SCALES: [(name: String, label: String, low: String, high: String)] = [
        ("mood", "Mood", "Low", "Great"),
        ("stress", "Stress", "Calm", "Stressed"),
        ("energy", "Energy", "Drained", "Energised"),
    ]

    var body: some View {
        let todayStr = today()
        SectionCard("Daily mood check-in") {
            MutedText(
                "A quick 0–10 self-rating. Each rating is saved as its own measurement series " +
                    "(mood, stress, energy), so you can chart it over time and the episode Patterns " +
                    "view can test it as a day-before factor."
            )
            ForEach(Self.SCALES, id: \.name) { scale in
                let name = scale.name
                let v = todayValue(name)
                HStack {
                    Text(scale.label + (v.map { "  ·  today: \($0)/10" } ?? ""))
                        .font(.subheadline)
                        .fontWeight(.medium)
                    Spacer(minLength: 0)
                    Button("View trend →") { onOpenTrend(memberId, "other:\(name)") }
                        .font(.subheadline)
                }
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(0...10, id: \.self) { i in
                            Chip(label: "\(i)", selected: v == i) {
                                log(i, name: name, todayStr: todayStr)
                            }
                            .disabled(!editable || scaleLocked(name) || readings.value == nil)
                            .accessibilityLabel("\(scale.label) \(i) of 10")
                        }
                    }
                }
                if let write = scaleWrite(name) {
                    FormActionMessage(error: write.error,
                        onRetry: write.canRetry ? { if let snapshot = scaleWrite(name)?.snapshot { sendScale(name, snapshot) } } : nil,
                        retryEnabled: !write.saving, failureRevision: write.failureRevision,
                        onStartNewAfterReview: write.phase == .PARKED ? { submitStore[scaleOwner, row: Self.scaleRow(name)].startNewAfterReview() } : nil)
                }
                if awaitingRows[name] != nil {
                    MutedText(queuedScales.contains(name) ? "Queued — available to edit after sync" : "Saved — refreshing before another edit")
                    Button("Refresh \(scale.label)") { version += 1 }
                        .font(.subheadline)
                }
                HStack {
                    MutedText(scale.low)
                    Spacer(minLength: 0)
                    MutedText(scale.high)
                }
            }
            if let saveError { WriteErrorText(message: saveError) }
        }
        .loadTask(id: ("\(memberId)|\(todayStr)|\(version)") + "|\(displayZone().identifier)", into: $readings) {
            try await repo.api.measurements(
                fid,
                memberId: memberId,
                metricType: "other",
                start: todayStr,
                end: todayStr
            )
        }
        // A read that carries the scale's row unlocks it for a correction.
        .onChange(of: readings.value) { _, _ in
            for name in Array(awaitingRows.keys) where todayReading(name) != nil {
                awaitingRows[name] = nil; queuedScales.remove(name)
            }
        }
        // Another person, unit or day shows its own scale attempts (each row names its person and
        // day); a person switch hides the shown person's and returning restores them; the session
        // boundary erases them (CreateSubmitStore).
        .onChange(of: "\(fid)|\(memberId)|\(todayStr)") { _, _ in
            awaitingRows = [:]; queuedScales = []
        }
        .retainsCreateSubmit(owner: scaleOwner)
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            awaitingRows = [:]; queuedScales = []
        }
    }
}
