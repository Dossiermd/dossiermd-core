import SwiftUI

// Port of android ui/ScreeningScreen.kt — keep in lockstep (see ios/PORTING.md).
// The catalog + coverage math (ScreeningDef/SCREENINGS/GENERAL_SCREENINGS/screeningPlan)
// live in UI/Screening.swift — never redefined here.

/// Screening & prevention planner (mirrors the web ScreeningPage): which routine
/// screenings apply to this person by age/sex, what's done/due/overdue, and one-tap
/// scheduling. Matching is client-side over decrypted events + hereditary risk —
/// no Tier-0 screening kind, no server plan endpoint.
struct ScreeningScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var preselectMemberId: String? = nil

    @ObservedObject private var activePerson = ActivePerson.shared
    @State private var refresh = 0
    @State private var draftRevisions: [String: Int] = [:]
    @State private var scheduling: ScreeningDef? = nil
    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var membersRetry = 0
    @State private var events: LoadState<[EventOut]> = .loading
    @State private var hereditary: LoadState<[HereditaryRiskOut]> = .loading

    var body: some View {
        let fid = session.activeFamilyId
        let memberList = membersState.value ?? []
        let memberId = preselectMemberId ?? activePerson.memberId ?? session.selfMemberId
            ?? memberList.first?.id

        Group {
            if let memberId {
                content(fid: fid, memberId: memberId, memberList: memberList)
            } else {
                ScreenColumn("Screening") {
                    ListState(state: membersState, empty: "Add a person first.", onRetry: { membersRetry += 1 }) { _ in
                        CenteredLoader()
                    }
                }
            }
        }
        .loadTask(id: "members|\(fid)|\(membersRetry)", session: session, flags: ["screening"], into: $membersState) { try await repo.api.members(fid) }
    }

    @ViewBuilder private func content(fid: String, memberId: String, memberList: [MemberDto]) -> some View {
        let editable = canEdit(session)
        let member = memberList.first { $0.id == memberId }

        ScreenColumn("Screening") {
            if let member {
                // An empty appointment list is valid input: preventive recommendations still apply.
                switch events {
                case .loading: CenteredLoader()
                case .failed: PollReadError(message: member.is_deceased
                    ? "Couldn't load this person's appointments, so past screenings can't be shown."
                    : "Couldn't load this person's appointments, so what is due can't be worked out.", checking: false) { refresh += 1 }
                case .loaded(let list) where member.is_deceased: past(member: member, list: list)
                case .loaded(let list): plan(member: member, list: list, editable: editable)
                }
            } else {
                CenteredLoader()
            }
        }
        .loadTask(id: "events|\(memberId)|\(refresh)", session: session, flags: ["screening"], into: $events) {
            try await repo.api.events(fid, memberId: memberId, start: SCREENING_EVENTS_START)
        }
        .loadTask(id: "hereditary|\(memberId)|\(refresh)", session: session, flags: ["screening", "family_history"], into: $hereditary) {
            try await repo.api.hereditaryRisk(fid, memberId)
        }
        .background {
            ForEach(SCREENINGS, id: \.key) { def in
                // Keyed: the sheet closes only once the create landed; a failure stays in it.
                ScheduleScreeningDialog(isPresented: Binding(get: { scheduling?.key == def.key }, set: { if !$0 && scheduling?.key == def.key { scheduling = nil } }), repo: repo, writeOwner: formWriteOwner(repo, fid, memberId, "events"), def: def, onDismiss: { scheduling = nil }) { snapshot in
                    _ = try await repo.api.createEvent(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                    guard formWriteCurrent(snapshot, repo: repo) else { throw CancellationError() }
                    scheduling = nil
                    draftRevisions[def.key, default: 0] += 1
                    refresh += 1
                }
                .id("\(fid)|\(memberId)|\(def.key)|\(draftRevisions[def.key, default: 0])")
            }
        }
    }
    /// Family history only tightens a plan, and someone who has died has none.
    /// Past checks come from the whole catalogue, the ones tied to a condition included.
    @ViewBuilder private func past(member: MemberDto, list: [EventOut]) -> some View {
        let past = screeningPlan(member, list, [], today(), SCREENINGS).filter { $0.state == .PAST }
        MutedText(hasDiedLine(member.display_name))
        SectionCard("Past screenings") {
            if past.isEmpty { MutedText(NO_PAST_SCREENINGS) }
            ForEach(past, id: \.def.key) { p in
                ScreeningRowItem(p: p, editable: false) {}
            }
        }
    }
    @ViewBuilder private func plan(member: MemberDto, list: [EventOut], editable: Bool) -> some View {
        let todayIso = today()
        let plan = hereditary.value.map { screeningPlan(
            member, list, $0, todayIso, GENERAL_SCREENINGS
        ) } ?? []
        let applicable = plan.filter { $0.state != .NOT_APPLICABLE }
        let rest = plan.filter { $0.state == .NOT_APPLICABLE }

        if !session.flag("family_history") || hereditary.value == nil {
            SectionCard("Screening advice") {
                MutedText("Family history is unavailable. Screening advice is incomplete.")
                if hereditary.error != nil { Button("Try again") { refresh += 1 } }
            }
        }
        if session.flag("family_history"), hereditary.value != nil {
            SectionCard("Suggested for \(member.display_name)") {
                if applicable.isEmpty {
                    MutedText(
                        "No routine screenings suggested at this age — add a date of birth " +
                        "and sex so the planner knows what applies."
                    )
                }
                ForEach(applicable, id: \.def.key) { p in
                    ScreeningRowItem(p: p, editable: editable) { scheduling = p.def }
                }
                MedicalDisclaimer(
                    "Typical programme ages and intervals — your local programme (and your own " +
                    "history) may differ. Timing decisions belong with you and your clinician."
                )
            }

            if !rest.isEmpty {
                SectionCard("Not currently suggested") {
                    ForEach(rest, id: \.def.key) { p in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(p.def.label).font(.subheadline)
                            MutedText(
                                [
                                    {
                                        switch p.def.sex {
                                        case "female": return "Women"
                                        case "male": return "Men"
                                        default: return "Everyone"
                                        }
                                    }(),
                                    p.def.maxAge.map { "ages \(p.def.minAge)–\($0)" }
                                        ?? "ages \(p.def.minAge)+",
                                ].joined(separator: " · ")
                            )
                        }
                        .padding(.vertical, 4)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        Divider().overlay(Color.brandBorder)
                    }
                }
            }
        }
    }
}

private func screeningStateLabel(_ state: ScreeningState) -> String {
    switch state {
    case .OVERDUE: return "Overdue"
    case .DUE: return "Due"
    case .SCHEDULED: return "Scheduled"
    case .DONE: return "Up to date"
    case .PAST: return "Done"
    case .NO_RECORD: return "Nothing recorded"
    case .NOT_APPLICABLE: return ""
    }
}

/// One coverage row: label + description + status line + a Schedule button when there is
/// something to book. Shared by the Screening screen AND the condition hub's annual-review card
/// (one concept, one component). TWIN: web `ScreeningRow`.
struct ScreeningRowItem: View {
    let p: ScreeningStatus
    let editable: Bool
    let onSchedule: () -> Void

    var body: some View {
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text(p.def.label).font(.body).fontWeight(.medium)
                MutedText(p.def.description)
                MutedText(
                    ([
                        screeningStateLabel(p.state),
                        p.lastDone.map { "last done \(fmtDate($0))" },
                        p.nextDue.map { "next suggested \(fmtDate($0))" },
                        p.scheduledFor.map { "booked for \(fmtDate($0))" },
                    ] as [String?]).compactMap { $0 }.joined(separator: " · ")
                )
                if let note = p.hereditaryNote { MutedText(note) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            // NO_RECORD is offered too: dropping "Due" removed a claim we could not support, not
            // the invitation to book one.
            if editable && (p.state == .DUE || p.state == .OVERDUE || p.state == .NO_RECORD) {
                Button("Schedule", action: onSchedule)
            }
        }
        .padding(.vertical, 6)
        Divider().overlay(Color.brandBorder)
    }
}

/// Date-picker dialog that schedules a recurring screening event. Shared by the Screening
/// screen + the condition hub. `onConfirm(snapshot)` receives a frozen event with a validated date.
/// TWIN: web `ScheduleScreeningDialog`.
struct ScheduleScreeningDialog: View {
    @ObservedObject private var offline = OfflineState.shared
    var isPresented: Binding<Bool>? = nil
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let def: ScreeningDef
    let onDismiss: () -> Void
    /// Creates the event under this sheet's create key and closes the sheet itself on success.
    /// A throw keeps the sheet open with the date as picked and the reason; the retry re-sends
    /// the same key, so a lost answer replays instead of booking twice (twin of Android's
    /// `scheduleWrite` + `rememberCreateKey()`).
    let onConfirm: @MainActor (WriteSnapshot) async throws -> Void

    @State private var date = ""
    // Held in the session's CreateSubmitStore: a person switch hides an
    // unresolved attempt and returning restores it with the same key; the session boundary erases it.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var submitRow: String { def.key }
    private var submit: CreateSubmit {
        get { submitStore[writeOwner, row: submitRow] }
        nonmutating set { submitStore[writeOwner, row: submitRow] = newValue }
    }
    @State private var leaving = false

    /// A restored attempt (its person shown again, or the form reopened) shows exactly what was sent.
    private func reseed(from snapshot: WriteSnapshot) -> Bool {
        guard let sent = try? snapshot.decoded(EventCreate.self) else { return false }
        date = sent.scheduled_for
        return true
    }
    private func confirm() {
        guard !submit.editsLocked else { return }
        let body = EventCreate(member_id: writeOwner.subjectId, event_type: "screening", scheduled_for: date,
            title: def.label, recurrence_interval: def.intervalYears > 0 ? def.intervalYears : nil,
            recurrence_unit: def.intervalYears > 0 ? "year" : nil, reminder_days_before: 30)
        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this screening.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await onConfirm(snapshot)
                return .SYNCED
            }
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: submitRow, attempt: attempt, result) else { return }
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        FormActionMessage(error: submit.error, blockedReason: networkFormBlockReason(offline: offline.offline),
                            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                            failureRevision: submit.failureRevision,
                    onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                        MutedText(
                            "Adds a calendar event with a 30-day reminder" +
                                (def.intervalYears > 0
                                    ? " that repeats every " +
                                        (def.intervalYears == 1 ? "year." : "\(def.intervalYears) years.")
                                    : " (a one-off).")
                        )
                        DateField("Date", value: date) { date = $0 }.disabled(submit.editsLocked)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Schedule \(def.label.lowercased())")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        if submit.snapshot != nil { leaving = true } else { onDismiss() }
                    }.disabled(submit.saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(submit.saving ? "Saving…" : "Schedule", action: confirm)
                        .fontWeight(.semibold)
                        // No past dates — a past "scheduled" event never counts as booked cover (the
                        // twins filter scheduled_for >= today), so it would be a silent no-op.
                        .disabled(date.isEmpty || date < today() || submit.editsLocked || offline.offline)
                }
            }
        }
        .confirmationDialog("This save hasn't been confirmed. Leave this form?", isPresented: $leaving, titleVisibility: .visible) {
            Button("Leave form", role: .destructive, action: onDismiss)
            Button("Keep editing", role: .cancel) {}
        } message: { Text("Check your saved history before starting a new entry.") }
        .interactiveDismissDisabled(submit.editsLocked)
        .formPresentation(isPresented)
        // A person switch hides the attempt (CreateSubmitStore); the shown person's own attempt
        // reseeds the form, else it starts afresh.
        .retainsCreateSubmit(owner: writeOwner, row: submitRow, onShow: { restored in
            if let restored, reseed(from: restored) { return }
            date = ""
        }, onAppearRestored: { _ = reseed(from: $0) })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in date = ""; isPresented?.wrappedValue = false }
        .presentationDetents([.medium, .large])
    }
}
