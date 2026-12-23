import SwiftUI

// Port of android ui/SupplementsScreen.kt (screen half — the Add/Edit/History dialogs live in
// Screens/SupplementDialogs.swift to keep files under ~1500 lines; helpers shared by both
// halves are internal here instead of Kotlin's file-private).
//
// Supplements — the iOS mirror of the web Supplements page. Member selector (the top-bar
// ActivePerson), an "Add supplement" dialog (catalog search or custom + the dose schedule —
// UI/DoseScheduleEditor.swift), and "My stack" of active supplements with the ADDITIVE today
// control (logs/removes today's doses), per-row 30-day adherence, edit/deactivate/delete, and a
// per-supplement intake history heatmap. Names/doses are decrypted server-side.

struct SupplementsScreen: View {
    let vm: MainViewModel
    let session: Session
    var kind = "supplement"
    var preselectMemberId: String? = nil
    var preselectItemId: String? = nil
    var onOpenTreatments: (() -> Void)? = nil
    /// Opens a regimen of the OTHER kind (its "logged today" rows). TWIN: Android `onOpenItem`.
    var onOpenItem: OpenRegimen = { _, _, _ in }
    @ObservedObject private var activePerson = ActivePerson.shared
    @State private var boundary = 0

    var body: some View {
        RegimenScreenContent(vm: vm, session: session, kind: kind,
                             preselectMemberId: preselectMemberId, preselectItemId: preselectItemId,
                             onOpenTreatments: onOpenTreatments,
                             onOpenItem: onOpenItem)
            .id("\(session.me.id)|\(session.activeFamilyId)|\(preselectMemberId ?? activePerson.memberId ?? session.selfMemberId ?? "")|\(kind)|\(preselectItemId ?? "")|\(vm.repo.tokens.displayGeneration())|\(boundary)")
            .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: vm.repo.tokens).receive(on: DispatchQueue.main)) { _ in
                boundary += 1
            }
    }
}

private struct RegimenScreenContent: View {
    let vm: MainViewModel
    let session: Session
    var kind: String // "supplement" | "medication" — same screen, two kinds
    var preselectMemberId: String?
    var preselectItemId: String?
    var onOpenTreatments: (() -> Void)?
    var onOpenItem: OpenRegimen

    @ObservedObject private var activePerson = ActivePerson.shared
    // Include the global SupplementsRefresh signal so a change made elsewhere (e.g. a reminder
    // cancelled/deleted from the Calendar, arriving via the `supplements` realtime event) reloads
    // this stack — mirrors the web ["supplements"] query invalidation.
    @ObservedObject private var suppRefresh = SupplementsRefresh.shared
    @ObservedObject private var doseLog = DoseLogState.shared
    @StateObject private var captures = PendingCaptures()
    @State private var projection = PendingProjection<SupplementIntakeOut>()

    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var addOpen = false
    @State private var editTarget: SupplementOut? = nil
    @State private var historyTarget: SupplementOut? = nil
    @State private var targetHandled = false
    @State private var logEarlierTarget: SupplementOut? = nil
    // Refilled / Count… (UI/SupplyPanel.swift StockDialog) — a screen sheet like the others, so a
    // list re-read never closes it; its keyed attempt lives in the session's CreateSubmitStore.
    @State private var stockTarget: StockTarget? = nil
    // Focus return for the add sheet: the page's Add button, or — via quick add's
    // "Medication" or the dose sheet's "Add a new …" — the shell's Add launch it claims.
    @Environment(\.focusHandoff) private var focusHost
    @Environment(\.focusRoute) private var focusRoute
    @StateObject private var addAnchor = FocusAnchor()
    @StateObject private var addSheet = FocusPresentation()
    // "Log earlier" is a keyed quick log with ONE retained attempt per regimen: a lost answer keeps
    // the frozen day and time, and Retry resends them. TWIN: Android SupplementsScreen
    // RegimenContent LogEarlierDialog. Each lives in the session's CreateSubmitStore under its
    // regimen's own endpoint: a person switch hides it, returning restores it.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private func earlierOwner(_ s: SupplementOut) -> WriteOwner {
        formWriteOwner(vm.repo, session.activeFamilyId, s.member_id, "supplements/\(s.id)/log", userId: session.me.id)
    }

    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var membersRetry = 0
    @State private var supplements: LoadState<[SupplementOut]> = .loading
    @State private var todayIntakes: LoadState<[SupplementIntakeOut]> = .loading
    // The other kind's regimens: the dose sheet logs either kind, so a dose of it logged from here
    // is listed under "… logged today". Read only while that page is on (flag-gated load).
    @State private var otherRegimens: LoadState<[SupplementOut]> = .loading

    init(
        vm: MainViewModel,
        session: Session,
        kind: String = "supplement",
        preselectMemberId: String? = nil,
        preselectItemId: String? = nil,
        onOpenTreatments: (() -> Void)? = nil,
        onOpenItem: @escaping OpenRegimen = { _, _, _ in }
    ) {
        self.vm = vm
        self.session = session
        self.kind = kind
        self.preselectMemberId = preselectMemberId
        self.preselectItemId = preselectItemId
        self.onOpenTreatments = onOpenTreatments
        self.onOpenItem = onOpenItem
    }

    var body: some View {
        let fid = session.activeFamilyId
        let memberList = members.value ?? []
        // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
        let memberId = preselectMemberId ?? activePerson.memberId ?? session.selfMemberId
            ?? memberList.first?.id

        Group {
            if let memberId {
                ScrollViewReader { proxy in
                    content(memberId: memberId)
                        .onChange(of: supplements.value) { _, rows in
                            guard let rows else { return }
                            if let current = historyTarget, !rows.contains(where: { $0.id == current.id && $0.member_id == memberId }) {
                                historyTarget = nil
                            }
                            guard !targetHandled else { return }
                            targetHandled = true
                            historyTarget = rows.first { $0.id == preselectItemId && $0.member_id == memberId && $0.kind == kind }
                            if let target = historyTarget { proxy.scrollTo(target.id, anchor: .center) }
                        }
                }
            } else {
                ScreenColumn("Supplements") {
                    ListState(state: members, empty: "Add a person first.", onRetry: { membersRetry += 1 }) { (_: [MemberDto]) in
                        CenteredLoader()
                    }
                }
            }
        }
        .loadTask(id: "\(fid)|\(membersRetry)", into: $members) { [vm] in
            try await vm.repo.api.members(fid)
        }
    }

    /// The ONE sender for a "Log earlier" dose and its Retry (a closure, so both resend this exact
    /// frozen intake). Offline-capable (queued + replayed on a transport failure).
    private var sendEarlier: (String, WriteSnapshot) -> Void { { regimenId, proposal in
        let repo = vm.repo
        var write = submitStore[proposal.owner]
        let started = formWriteCurrent(proposal, repo: repo) ? write.begin(snapshot: proposal) : nil
        submitStore[proposal.owner] = write
        guard let frozen = started else { return }
        let attempt = write.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await repo.logSupplementIntake(snapshot.owner.familyId, regimenId,
                    try snapshot.decoded(SupplementIntakeCreate.self), idempotencyKey: snapshot.key)
            }
            // A send hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, attempt: attempt, result) else { return }
            if result.outcome != nil {
                if logEarlierTarget?.id == regimenId { logEarlierTarget = nil }
                refresh += 1
            }
        }
    } }

    @ViewBuilder
    private func content(memberId: String) -> some View {
        let repo = vm.repo
        let fid = session.activeFamilyId
        // Onboarding step key — medications and supplements are the same screen but separate steps.
        let isMed = kind == "medication"
        let onboardKey = isMed ? "medications" : "supplements"
        let editable = canEdit(session) // read-only viewers get no write affordances
        let title = isMed ? "Medications" : "Supplements"
        let noun = isMed ? "medication" : "supplement"
        let otherKind = isMed ? "supplement" : "medication"
        let otherPage = isMed ? "supplements" : "medications"
        let otherActive = session.flag(otherPage)
            ? (otherRegimens.value ?? []).filter { $0.member_id == memberId && $0.kind == otherKind && $0.active && !$0.course_complete }
            : []
        // Both kinds project pending doses, so one logged from the sheet shows before it lands.
        let regimens = (supplements.value ?? []) + otherActive

        // Today's logged doses for the whole stack in one query — so each row lists its own
        // doses (with remove) without per-row fetches. Each item's doses are the ones filed on ITS
        // day (`dosesOnScheduleDay`: a schedule in another zone may already be on another date —
        // the read spans the days around today for that).
        let captureRead = captures.current(repo)
        let todayIso = today()
        let captureWrites = captureRead.writes + doseLog.provisional
        let unconfirmed = projectIntakes([], captureWrites.filter { $0.confirmedId == nil }, regimens, fid, todayIso)
        let baseline = projection.baseline(todayIntakes.value, !captureRead.ready || !unconfirmed.isEmpty, failed: todayIntakes.error != nil)
        let projectedWrites = projection.update(captureWrites, Set((baseline ?? []).map(\.id)))
        let projectedIntakes = projectIntakes(baseline ?? [], projectedWrites, regimens, fid, todayIso)
        let dosesBySupp: [String: [SupplementIntakeOut]] = Dictionary(
            (supplements.value ?? []).map { s in
                (s.id, dosesOnScheduleDay(s, projectedIntakes, todayIso)
                    .sorted { ($0.taken_at ?? "") > ($1.taken_at ?? "") })
            },
            uniquingKeysWith: { first, _ in first }
        )
        // Only from a known read of today's doses; never counted in this page's own figures.
        let loggedElsewhere: [LoggedElsewhereRow] = baseline == nil ? [] : otherActive.compactMap { s in
            let doses = dosesOnScheduleDay(s, projectedIntakes, todayIso)
            return doses.isEmpty ? nil : LoggedElsewhereRow(regimen: s, doses: doses)
        }

        ScreenColumn(title) {
            DoseUndoBar(state: doseLog, memberId: memberId)
            RefusedIntakeReceipts(repo: repo, writes: captureRead.writes, regimens: supplements.value ?? [], familyId: fid, memberId: memberId)
            if editable {
                Button {
                    focusHost?.open(addSheet, from: addAnchor.target, route: focusRoute)
                    addOpen = true
                } label: {
                    Text(regimenVocabulary(kind).add).frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .focusReturnTarget(addAnchor)
            }

            if let preselectItemId, let rows = supplements.value,
               !rows.contains(where: { $0.id == preselectItemId && $0.member_id == memberId && $0.kind == kind }) {
                MutedText("This item is no longer available.")
            }
            ListState(
                state: supplements,
                empty: "No \(noun)s yet.",
                onRetry: { refresh += 1 },
                emptyContent: {
                    // First run: the skippable setup card. Once skipped/done (or for a read-only
                    // viewer) PageSetup shows the compact empty state below instead — never a
                    // second blurred preview repeating the first one.
                    PageSetup(
                        session: session,
                        pageKey: onboardKey,
                        title: "No \(noun)s yet",
                        description: isMed
                            ? "Add the medications you take to track doses, adherence and reminders — like the preview behind this."
                            : "Add the supplements you take to build your stack and track adherence — like the preview behind this.",
                        primaryLabel: isMed ? "Add your current medications" : "Add your supplements",
                        onPrimary: { focusHost?.open(addSheet, from: nil, route: focusRoute); addOpen = true },
                        onSkip: { vm.markOnboarding(onboardKey, "skipped") },
                        icon: "pills",
                        emptyDescription: isMed
                            ? "Medications you add appear here with their schedule, doses and reminders."
                            : "Supplements you add appear here with their schedule and adherence."
                    )
                }
            ) { (all: [SupplementOut]) in
                // A finished course leaves the active stack (shown under "Stopped" below).
                let list = all.filter { $0.member_id == memberId && $0.kind == kind && $0.active && !$0.course_complete }
                if list.isEmpty {
                    MutedText("No active \(noun)s.")
                } else {
                    ForEach(list) { s in
                        // One card per supplement (the design's stack layout).
                        SectionCard {
                            SupplementRow(
                                supplement: s,
                                explanationRepo: repo, explanationSession: session,
                                todayDoses: dosesBySupp[s.id] ?? [],
                                dosesKnown: baseline != nil,
                                doseBlocked: doseLog.blockedIds.contains(s.id),
                                editable: editable,
                                // Additive: each tap logs one dose, stamped with the time.
                                // Offline-capable (queued + replayed on a transport failure).
                                onLogDose: {
                                    doseLog.deferDose(repo, session.me.id, fid, s, nowInstantIso())
                                },
                                // Explicit undo of one specific logged dose.
                                onRemoveDose: { intakeId in
                                    actions.run("dose|\(intakeId)", "Couldn't remove this dose.", deleting: true) {
                                        try await repo.api.deleteSupplementIntake(fid, intakeId)
                                    } onDone: { refresh += 1 }
                                },
                                onLogEarlier: { logEarlierTarget = s },
                                onOpen: { editTarget = s },
                                onHistory: { historyTarget = s },
                                // Supply: the line for every role, Refilled / Count… for writers.
                                // The dialog itself is this screen's sheet (stockTarget).
                                supply: AnyView(SupplyPanel(
                                    repo: repo, familyId: fid, supplement: s, editable: editable,
                                    onStock: { stockTarget = StockTarget(regimen: s, kind: $0) },
                                    onChanged: { refresh += 1 }
                                ))
                            )
                        }
                        .id(s.id)
                        .accessibilityIdentifier("regimen-item-\(s.id)")
                        .accessibilityAddTraits(s.id == preselectItemId ? .isSelected : [])
                        .overlay(RoundedRectangle(cornerRadius: 12).stroke(s.id == preselectItemId ? Color.brandPrimary : .clear, lineWidth: 2))
                    }
                    // One explanation region for the list's "Building history" pills: each
                    // distinct sentence once. TWIN: web SupplementsPage, Android.
                    let notes = regimenHistoryNotes(list)
                    if !notes.isEmpty {
                        VStack(alignment: .leading, spacing: 2) {
                            ForEach(notes, id: \.self) { MutedText($0) }
                        }
                        .accessibilityElement(children: .contain)
                        .accessibilityLabel("Why some adherence figures are not shown yet")
                        .accessibilityIdentifier("regimen-history-notes")
                    }
                }
            }

            if !loggedElsewhere.isEmpty {
                LoggedElsewhereSection(
                    label: isMed ? "Supplements logged today" : "Medications logged today",
                    rows: loggedElsewhere,
                    onOpen: { onOpenItem($0.kind, $0.member_id, $0.id) }
                )
            }

            // Titration tracker (medications only) — how outcomes moved after a dose change.
            if isMed && session.flag("trigger_finder") {
                MedChangeCard(repo: repo, session: session, fid: fid, memberId: memberId)
            }

            // Stopped (inactive) items, reactivatable.
            let inactive = (supplements.value ?? []).filter { $0.member_id == memberId && $0.kind == kind && (!$0.active || $0.course_complete) }
            if !inactive.isEmpty {
                StoppedRegimensSection(
                    repo: repo, session: session, familyId: fid, noun: noun,
                    editable: editable, inactive: inactive, onSaved: { refresh += 1 }, selectedItemId: preselectItemId,
                    personOf: { id in members.value?.first { $0.id == id }?.display_name }, onOpenItem: onOpenItem
                )
                .id("\(session.me.id)|\(fid)|\(memberId)|\(kind)")
            }

            // Below the list, in every state: today's doses stay first, and someone with no
            // medications yet is who this line is for.
            if isMed && session.flag("treatments"), let onOpenTreatments {
                Button(TREATMENT_CYCLES_POINTER, action: onOpenTreatments)
                    .font(.footnote)
                    .multilineTextAlignment(.leading)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .actionWriteErrors(actions)
        // Quick add → "Add a medication" / the dose sheet's "Add a new medication|supplement"
        // land here with this page's add dialog open.
        .consumeQuickAdd(isMed ? "medication" : "supplement") {
            if editable {
                focusHost?.open(addSheet, from: nil, route: focusRoute)
                addOpen = true
            }
        }
        .loadTask(
            id: "\(fid)|\(memberId)|\(kind)-\(refresh)-\(suppRefresh.version)",
            into: $supplements
        ) { [vm] in
            try await vm.repo.api.supplements(fid, memberId: memberId, includeInactive: true, kind: kind)
        }
        .loadTask(
            id: "\(fid)|\(memberId)|\(otherKind)-\(refresh)-\(suppRefresh.version)",
            session: session, flags: [otherPage], into: $otherRegimens
        ) { [vm] in
            try await vm.repo.api.supplements(fid, memberId: memberId, includeInactive: false, kind: otherKind)
        }
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)")
        .onAppear { doseLog.configure(session.me.id, fid) }
        .onChange(of: captures.confirmations) { _, _ in refresh += 1 }
        // A saved change here (a new "Keep private" above all) must reach the waiting dose notices now.
        .onChange(of: refresh) { _, _ in Reminders.pollNow() }
        .onChange(of: "\(session.me.id)|\(fid)|\(memberId)|\(todayIso)") { _, _ in projection = PendingProjection<SupplementIntakeOut>() }
        .onReceive(captures.$writes) { writes in doseLog.handoff(writes, Set((todayIntakes.value ?? []).map(\.id))) }
        .onChange(of: Set((todayIntakes.value ?? []).map(\.id))) { _, ids in doseLog.handoff(captureRead.writes, ids) }
        .loadTask(
            id: "today|\(fid)|\(memberId)|\(refresh)-\(suppRefresh.version)",
            into: $todayIntakes
        ) { [vm] in
            // Every item's own day is within two days of the account's (zones differ by up to 26 h).
            let day = today()
            return try await doseLog.readIntakes(memberId: memberId) {
                try await vm.repo.api.supplementIntakes(
                    fid, memberId: memberId, start: addDays(day, -2), end: addDays(day, 2)
                )
            }
        }
        .sheet(isPresented: $addOpen, onDismiss: { focusHost?.dismissed(addSheet) }) {
            AddSupplementDialog(
                repo: repo,
                familyId: fid,
                memberId: memberId,
                kind: kind,
                onDismiss: { addOpen = false },
                onSaved: {
                    addOpen = false
                    refresh += 1
                    // First item added → the setup step is complete (synced, so it never reappears).
                    if session.onboarding[onboardKey] == nil { vm.markOnboarding(onboardKey, "done") }
                },
                personName: members.value?.first { $0.id == memberId }?.display_name,
                onOpenItem: { kind, member, id in
                    addOpen = false
                    onOpenItem(kind, member, id)
                }
            )
            .focusPresented(addSheet)
        }
        .sheet(item: $editTarget) { s in
            RegimenEditor(
                repo: repo, familyId: fid, supplement: s,
                onDismiss: { editTarget = nil },
                onSaved: {
                    editTarget = nil
                    refresh += 1
                },
                personOf: { id in members.value?.first { $0.id == id }?.display_name },
                onOpenItem: { kind, member, id in
                    editTarget = nil
                    onOpenItem(kind, member, id)
                }
            )
        }
        .onChange(of: "\(session.me.id)|\(fid)|\(memberId)") { _, _ in historyTarget = nil }
        .sheet(item: $historyTarget) { s in
            SupplementHistoryDialog(
                repo: repo,
                familyId: fid,
                editable: editable,
                supplement: s,
                personName: members.value?.first { $0.id == s.member_id }?.display_name ?? "Someone",
                onDismiss: { historyTarget = nil },
                onChanged: { refresh += 1 }
            )
            .accessibilityIdentifier("regimen-history-\(s.id)")
        }
        .sheet(item: $logEarlierTarget) { s in
            LogEarlierDialog(
                supplement: s,
                // An unresolved attempt reopens on exactly what was sent: read back from the retained
                // snapshot itself, because this view is re-keyed per person and session.
                initial: logEarlierDraft(submitStore.peek(earlierOwner(s))?.snapshot),
                write: submitStore.peek(earlierOwner(s)),
                onRetry: { if let snapshot = submitStore.peek(earlierOwner(s))?.snapshot { sendEarlier(s.id, snapshot) } },
                onStartNewAfterReview: { submitStore[earlierOwner(s)].startNewAfterReview() },
                onDismiss: { logEarlierTarget = nil },
                onLog: { draft in
                    let owner = earlierOwner(s)
                    guard submitStore.peek(owner)?.editsLocked != true else { return }
                    let body = SupplementIntakeCreate(taken_on: draft.date, taken_at: isoAtLocal(draft.date, draft.time))
                    do { sendEarlier(s.id, try formWriteSnapshot(body, owner: owner, submit: submitStore[owner])) }
                    catch { submitStore[owner].end(formWriteFailureMessage(error, "Couldn't log this dose.")) }
                }
            )
        }
        // Refilled / Count…: online-only keyed stock writes (UI/SupplyPanel.swift). A landed write
        // re-reads the list, which shows the server's new supply.
        .sheet(item: $stockTarget) { target in
            StockDialog(
                repo: repo, session: session, familyId: fid, supplement: target.regimen, kind: target.kind,
                onDismiss: { stockTarget = nil },
                onSaved: { _ in
                    stockTarget = nil
                    refresh += 1
                }
            )
        }
        // Another person never SEES a retained "Log earlier" attempt: a switch hides every one of the
        // person left behind (any regimen) and returning restores them;
        // another unit or the session boundary erases them (CreateSubmitStore).
        .retainsCreateSubmit(owner: formWriteOwner(repo, fid, memberId, "supplements/log", userId: session.me.id), onShow: { _ in
            logEarlierTarget = nil
            stockTarget = nil
        })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            logEarlierTarget = nil
            stockTarget = nil
        }
    }
}

/// The Refilled / Count… dialog's subject: which regimen, and which button opened it.
private struct StockTarget: Identifiable {
    let regimen: SupplementOut
    let kind: String
    var id: String { regimen.id }
}

/// The other kind's doses logged today; a row opens its own regimen. Not loggable here.
/// TWIN: Android SupplementsScreen `loggedElsewhereSection`, web SupplementsPage `LoggedElsewhere`.
struct LoggedElsewhereRow: Identifiable {
    let regimen: SupplementOut
    let doses: [SupplementIntakeOut]
    var id: String { regimen.id }
}

struct LoggedElsewhereSection: View {
    let label: String
    let rows: [LoggedElsewhereRow]
    let onOpen: (SupplementOut) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            SectionLabel(label)
            ForEach(rows) { row in
                let s = row.regimen
                let times = row.doses.map(doseChipTime).sorted().joined(separator: ", ")
                let name = [s.name, doseLine(s)].compactMap { $0 }.joined(separator: " · ")
                Button { onOpen(s) } label: {
                    SectionCard {
                        HStack(spacing: 12) {
                            Image(systemName: "checkmark.circle.fill")
                                .foregroundStyle(Color.brandPrimary)
                                .accessibilityHidden(true)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(name).font(.subheadline.weight(.semibold))
                                Text("Taken \(times)").font(.caption).foregroundStyle(.secondary)
                            }
                            Spacer()
                            Image(systemName: "chevron.right").foregroundStyle(.secondary).accessibilityHidden(true)
                        }
                    }
                }
                .buttonStyle(.plain)
                .accessibilityElement(children: .combine)
                .accessibilityLabel("\(name), taken \(times)")
                .accessibilityHint("Opens this regimen")
            }
        }
    }
}

// The write belongs to this account/family/person/kind, not the screen's next selection.
struct StoppedRegimensSection: View {
    let repo: DossierMDRepository
    let session: Session
    let familyId: String
    let noun: String
    let editable: Bool
    let inactive: [SupplementOut]
    let onSaved: () -> Void
    var selectedItemId: String? = nil
    var personOf: (String) -> String? = { _ in nil }
    var onOpenItem: OpenRegimen? = nil
    // A restart that would make a second active entry of one name asks first; never confirmed by itself.
    @State private var restartReview: RegimenRestartReview?
    @State private var submit = CreateSubmit()
    @State private var writeTask: Task<Void, Never>?

    // Twin: Android reactivateRegimen/detailWrite retains the item and the server's reason.
    @MainActor
    private func reactivateRegimen(_ item: SupplementOut, review: RegimenDuplicateReviewDetail? = nil) {
        guard let createKey = submit.begin() else { return }
        let repo = self.repo
        let fid = familyId, id = item.id
        writeTask = Task { @MainActor in
            let asked = RestartRefusal()
            let failure = await runFormWrite(key: createKey, failure: "Could not reactivate.") { _ in
                let restart = SupplementUpdate(active: true)
                do {
                    _ = try await sendRegimen(confirmingDuplicate(restart, review), unconfirmed: { restart }) { body in
                        try await repo.api.updateSupplement(fid, id, body)
                    }
                } catch {
                    let found = duplicateReview(error, memberId: item.member_id, kind: item.kind)
                    await MainActor.run { asked.review = found }
                    throw error
                }
            }
            guard !Task.isCancelled else { return }
            restartReview = asked.review.map { RegimenRestartReview(item: item, review: $0) }
            submit.end(asked.review == nil ? failure : nil)
            if failure == nil { onSaved() }
        }
    }

    var body: some View {
        SectionCard("Stopped \(noun)s") {
            FormActionMessage(error: submit.error)
            ForEach(inactive) { s in
                VStack(alignment: .leading) {
                    RecordExplanationButton(repo: repo, session: session, source: SourceRef(id: s.id, kind: .supplement))
                    let subtitle = [
                        s.dose.map { d in
                            "\(trimDose(d)) \(s.dose_unit ?? "")"
                                .trimmingCharacters(in: .whitespaces)
                        },
                        s.ended_on.flatMap { $0.isEmpty ? nil : "\(regimenVocabulary(s.kind).stopped) \(fmtDate($0))" },
                    ]
                    .compactMap { $0 }
                    .joined(separator: " · ")
                    if editable {
                        RowItem(
                            title: s.name,
                            subtitle: subtitle,
                            trailing: {
                                Button(regimenVocabulary(s.kind).start) { reactivateRegimen(s) }
                                .disabled(submit.saving)
                                .font(.subheadline)
                            }
                        )
                    } else {
                        RowItem(title: s.name, subtitle: subtitle)
                    }
                }
                .id(s.id)
                .accessibilityIdentifier("regimen-item-\(s.id)")
                .accessibilityAddTraits(s.id == selectedItemId ? .isSelected : [])
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(s.id == selectedItemId ? Color.brandPrimary : .clear, lineWidth: 2))
            }
        }
        .onDisappear {
            writeTask?.cancel()
            submit = CreateSubmit()
            restartReview = nil
        }
        .sheet(isPresented: Binding(get: { restartReview != nil }, set: { if !$0 && !submit.saving { restartReview = nil } })) {
            if let asked = restartReview {
                RegimenDuplicateReview(
                    review: asked.review, person: personOf(asked.review.member_id), restart: true, busy: submit.saving,
                    onConfirm: { reactivateRegimen(asked.item, review: asked.review) },
                    onBack: { restartReview = nil },
                    onView: onOpenItem.map { open -> OpenRegimen in { kind, member, id in restartReview = nil; open(kind, member, id) } }
                )
            }
        }
    }
}

/// What a refused restart asks for, handed out of its bounded write.
@MainActor private final class RestartRefusal { var review: RegimenDuplicateReviewDetail? }

/// A restart waiting for the person's answer, with the entries it would sit beside.
private struct RegimenRestartReview {
    let item: SupplementOut
    let review: RegimenDuplicateReviewDetail
}

/// Pick a past date + time and log a forgotten/backdated dose.
private struct LogEarlierDialog: View {
    let supplement: SupplementOut
    /// The screen's retained keyed attempt for this regimen (nil before the first log).
    let write: CreateSubmit?
    let onRetry: () -> Void
    let onStartNewAfterReview: () -> Void
    let onDismiss: () -> Void
    let onLog: (LogEarlierDraft) -> Void

    @State private var date: String
    @State private var time: String
    @State private var leaving = false
    private var locked: Bool { write?.editsLocked == true }

    init(
        supplement: SupplementOut,
        initial: LogEarlierDraft? = nil,
        write: CreateSubmit? = nil,
        onRetry: @escaping () -> Void = {},
        onStartNewAfterReview: @escaping () -> Void = {},
        onDismiss: @escaping () -> Void,
        onLog: @escaping (LogEarlierDraft) -> Void
    ) {
        self.supplement = supplement
        self.write = write
        self.onRetry = onRetry
        self.onStartNewAfterReview = onStartNewAfterReview
        self.onDismiss = onDismiss
        self.onLog = onLog
        _date = State(initialValue: initial?.date ?? today())
        _time = State(initialValue: initial?.time ?? nowLocalClock())
    }

    private func close() {
        guard write?.saving != true else { return }
        if write?.snapshot != nil { leaving = true } else { onDismiss() }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText(supplement.name)
                        DateField("Date", value: date) { date = $0 }.disabled(locked)
                        TimeField("Time", value: time) { time = $0 }.disabled(locked)
                        if let write {
                            FormActionMessage(error: write.error, onRetry: write.canRetry ? onRetry : nil,
                                retryEnabled: !write.saving, failureRevision: write.failureRevision,
                                onStartNewAfterReview: write.phase == .PARKED ? onStartNewAfterReview : nil)
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Log earlier dose")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: close).disabled(write?.saving == true)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(write?.saving == true ? "Saving…" : "Log") { onLog(LogEarlierDraft(date: date, time: time)) }
                        .fontWeight(.semibold)
                        // A cleared Date or Time has no instant to log (it would read as
                        // midnight) — the quick dose sheet's rule, and android's.
                        .disabled(locked || date.isEmpty || time.isEmpty)
                }
            }
        }
        .confirmationDialog("This save hasn't been confirmed. Leave this form?", isPresented: $leaving, titleVisibility: .visible) {
            Button("Leave form", role: .destructive, action: onDismiss)
            Button("Keep editing", role: .cancel) {}
        } message: { Text("Check your saved history before starting a new entry.") }
        .interactiveDismissDisabled(write?.saving == true || write?.snapshot != nil)
        .presentationDetents([.medium])
    }
}

/// The day and wall-clock time a "Log earlier" dose was entered with.
struct LogEarlierDraft: Equatable {
    let date: String
    let time: String
}

/// "HH:MM" now, in the ACCOUNT's zone. (Internal — the quick-add dose sheet defaults to it too.)
/// A wire value: `String(format:)` has no locale, so the digits are ASCII in every language —
/// android's default-locale "۰۹:۳۰" crashed its "Log dose". Twin: android `clockNow`/`nowClock`.
func nowLocalClock() -> String {
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = displayZone()
    let c = cal.dateComponents([.hour, .minute], from: Date())
    return String(format: "%02d:%02d", c.hour ?? 0, c.minute ?? 0)
}

/// ISO-8601 instant for now (for an additive "log dose").
private func nowInstantIso() -> String {
    ISO8601DateFormatter().string(from: Date())
}

/// ISO-8601 instant for a local date + "HH:MM", interpreted in the ACCOUNT's zone so the
/// chip shows back the same wall-clock time it was logged at, on any device. (Internal — shared
/// with the quick-add dose sheet.)
func isoAtLocal(_ date: String, _ time: String) -> String {
    let dparts = date.split(separator: "-").compactMap { Int($0) }
    let tparts = time.split(separator: ":").compactMap { Int($0) }
    var comps = DateComponents()
    if dparts.count == 3 {
        comps.year = dparts[0]
        comps.month = dparts[1]
        comps.day = dparts[2]
    }
    comps.hour = tparts.count > 0 ? tparts[0] : 0
    comps.minute = tparts.count > 1 ? tparts[1] : 0
    // An ISO date is a Gregorian one: read it in that calendar, never the user's own (a Buddhist
    // or Japanese calendar would take "2026" as its own year and log the dose centuries off).
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = displayZone()
    let d = cal.date(from: comps) ?? Date()
    return ISO8601DateFormatter().string(from: d)
}

/// The day and account-zone wall clock a retained "Log earlier" attempt was SENT with — the inverse
/// of `isoAtLocal`. Read from the frozen snapshot, so a dialog reopened after its re-keyed screen
/// was rebuilt (a person switch and return) shows exactly what Retry sends; nil without one.
func logEarlierDraft(_ snapshot: WriteSnapshot?) -> LogEarlierDraft? {
    guard let snapshot, let body = try? snapshot.decoded(SupplementIntakeCreate.self) else { return nil }
    return logEarlierDraft(body)
}
func logEarlierDraft(_ body: SupplementIntakeCreate) -> LogEarlierDraft? {
    guard let day = body.taken_on, let at = body.taken_at,
          let instant = ISO8601DateFormatter().date(from: at) else { return nil }
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = displayZone()
    let c = cal.dateComponents([.hour, .minute], from: instant)
    guard let hour = c.hour, let minute = c.minute else { return nil }
    return LogEarlierDraft(date: day, time: String(format: "%02d:%02d", hour, minute))
}

/// ↔ web lib/supplements.ts doseChipLabel ↔ Android ui/SupplementsScreen.kt doseChipLabel
func doseChipLabel(_ time: String, _ dose: String?) -> String {
    let d = (dose ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    return d.isEmpty ? time : "\(time) · \(d)"
}

/// ↔ web lib/supplements.ts removeDoseLabel ↔ Android ui/SupplementsScreen.kt removeDoseLabel
func removeDoseLabel(_ time: String) -> String {
    "Remove dose logged \(time == "logged" ? "earlier" : time)"
}

/// A dose chip's label: the local clock time it was logged, or "logged" when older.
/// (Internal — the history dialog in SupplementDialogs.swift lists times through this too.)
func doseChipTime(_ d: SupplementIntakeOut) -> String {
    guard let at = d.taken_at, let millis = isoMillis(at) else { return "logged" }
    let date = Date(timeIntervalSince1970: Double(millis) / 1000.0)
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = displayZone()
    let c = cal.dateComponents([.hour, .minute], from: date)
    return String(format: "%02d:%02d", c.hour ?? 0, c.minute ?? 0)
}

// --- legacy time of day + how to take it (summary labels; the dialogs set "when" per dose) ---

/// Labels for the legacy time-of-day `timing` (from before dose schedules); value === label
/// (lowercase). Empty value = "Any time" (timing unset/null).
let TIME_OF_DAY: [(String, String)] = [
    ("", "Any time"),
    ("morning", "Morning"),
    ("noon", "Noon"),
    ("afternoon", "Afternoon"),
    ("evening", "Evening"),
    ("night", "Night"),
    ("bedtime", "Bedtime"),
]

func timingLabel(_ timing: String) -> String {
    if let match = TIME_OF_DAY.first(where: { $0.0 == timing }) { return match.1 }
    guard let first = timing.first else { return timing }
    return String(first).uppercased() + String(timing.dropFirst())
}

/// Whether any dose carries its own time or label — a legacy `timing` then says nothing more.
/// Twin: android SupplementsScreen.kt `slotsCarryWhen`.
func slotsCarryWhen(_ s: DoseScheduleDto) -> Bool {
    s.slots.contains { $0.time != nil || $0.label != nil }
}

/// The legacy time of day a summary still shows ("Bedtime"), or nil once any dose carries a time
/// or a label: the schedule then says when, and the legacy value would repeat or contradict it
/// ("… · at bedtime · Bedtime"). An item edited since keeps no `timing` (the edit sends an
/// explicit null — `supplementEditUpdate`); this covers the rows nobody has re-saved.
/// Twins: android SupplementsScreen.kt `legacyTimingLabel`, web SupplementsPage/SupplementsCard.
func legacyTimingLabel(_ s: SupplementOut, _ todayIso: String) -> String? {
    guard let timing = s.timing, !timing.isEmpty, !slotsCarryWhen(scheduleOf(s, todayIso)) else { return nil }
    return timingLabel(timing)
}

/// How to take it relative to food/water — the canonical option list + labels, shared by
/// the add/edit dialogs and the row/summary (and WriteDialogs' medication record form).
/// Distinct from [TIME_OF_DAY] ("when"). Empty value = unset (no chip selected; sends null).
let INTAKE_TIMING: [(String, String)] = [
    ("", "Unspecified"),
    ("no_preference", "No preference"),
    ("with_food", "With food"),
    ("empty_stomach", "On an empty stomach"),
    ("before_food", "Before food"),
    ("after_food", "After food"),
    ("with_water", "With water"),
]

func intakeTimingLabel(_ value: String) -> String {
    if let match = INTAKE_TIMING.first(where: { $0.0 == value }) { return match.1 }
    let s = value.replacingOccurrences(of: "_", with: " ")
    guard let first = s.first else { return s }
    return String(first).uppercased() + String(s.dropFirst())
}

/// Common dose units for the picker — a constrained choice rather than free text, with a
/// "custom" escape. Twin: web `web/src/lib/supplements.ts` `DOSE_UNITS`.
let DOSE_UNITS: [String] = [
    "mg", "mcg", "g", "IU", "mL", "drops", "spray", "puff",
    "tablet", "capsule", "gummy", "sachet", "unit", "%",
]

// --- ingredient class (structured facet) -----------------------------------
// A lightweight structured class so a non-micronutrient (Nattokinase → enzyme, fish oil →
// fatty_acid) isn't just free text. Same vocabulary as the backend SUPPLEMENT_CLASSES and the
// catalog's `category`. `classifySupplement` is a TWIN of backend
// `app/services/supplement_classify.py classify_supplement` and web
// `web/src/lib/supplements.ts classifySupplement` — keep the ordered rules + `-ase` fallback
// byte-for-byte in sync (asserted by DossierMDTests/TwinLogicTests.swift).

let SUPPLEMENT_CLASSES: [String] = [
    "vitamin", "mineral", "botanical", "enzyme", "probiotic",
    "amino_acid", "fatty_acid", "protein", "other",
]

private let SUPPLEMENT_CLASS_LABELS: [String: String] = [
    "vitamin": "Vitamin",
    "mineral": "Mineral",
    "botanical": "Botanical / herb",
    "enzyme": "Enzyme",
    "probiotic": "Probiotic",
    "amino_acid": "Amino acid",
    "fatty_acid": "Fatty acid",
    "protein": "Protein",
    "other": "Other",
]

// ↔ backend schemas ↔ web supplements.ts ↔ Android SupplementsScreen.kt.
let MEDICATION_CLASS_LABELS: [String: String] = [
    "analgesic": "Pain relief",
    "nsaid": "Anti-inflammatory medicine",
    "antiplatelet": "Antiplatelet",
    "antibiotic": "Antibiotic",
    "ace_inhibitor": "ACE inhibitor",
    "arb": "Angiotensin receptor blocker",
    "calcium_channel_blocker": "Calcium channel blocker",
    "beta_blocker": "Beta blocker",
    "statin": "Statin",
    "antidiabetic": "Diabetes medicine",
    "insulin": "Insulin",
    "thyroid": "Thyroid medicine",
    "ppi": "Proton pump inhibitor",
    "h2_antagonist": "H2 blocker",
    "bronchodilator": "Bronchodilator",
    "corticosteroid": "Corticosteroid",
    "leukotriene_antagonist": "Leukotriene blocker",
    "antihistamine": "Antihistamine",
    "ssri": "SSRI antidepressant",
    "antidepressant": "Antidepressant",
    "anticonvulsant": "Anticonvulsant",
    "benzodiazepine": "Benzodiazepine",
    "anticoagulant": "Anticoagulant",
    "diuretic": "Diuretic",
    "supplement_rx": "Prescribed vitamin or mineral",
    "other": "Other medicine",
]

func regimenClassLabel(_ kind: String?, _ value: String?) -> String {
    let labels = kind == "medication" ? MEDICATION_CLASS_LABELS : SUPPLEMENT_CLASS_LABELS
    return value.flatMap { labels[$0] } ?? (kind == "medication" ? "Other medicine" : "Other supplement")
}

func supplementClassLabel(_ value: String?) -> String { regimenClassLabel("supplement", value) }

/// ↔ web/Android regimenVocabulary: exact patient and accessible kind copy.
struct RegimenVocabulary {
    let add: String
    let added: String
    let actions: String
    let reminder: String
    let stop = "Stop taking"
    let start = "Start taking again"
    let stopped = "Stopped taking"
    let deleteDescription: String
    let keepTaking = "Keep taking"
    func stopConfirmation(_ name: String) -> String {
        "Stop taking \(name)? Reminders will stop. Your dose history will be kept."
    }
}

func regimenVocabulary(_ kind: String?) -> RegimenVocabulary {
    let noun = kind == "medication" ? "medication" : "supplement"
    let title = kind == "medication" ? "Medication" : "Supplement"
    return RegimenVocabulary(add: "Add \(noun)", added: "\(title) added",
        actions: "\(title) actions", reminder: "\(title) reminder",
        deleteDescription: "This removes the \(noun) and its dose history.")
}

// Ordered (class, keywords) rules — FIRST MATCH WINS; order matters (protein before amino_acid;
// fatty_acid before botanical). Mirrors the web/backend twins exactly.
private let CLASS_KEYWORDS: [(String, [String])] = [
    ("enzyme", ["nattokinase", "serrapeptase", "serratiopeptidase", "lumbrokinase",
                "bromelain", "papain", "lipase", "protease", "amylase", "lactase",
                "digestive enzyme", "enzyme"]),
    ("probiotic", ["probiotic", "lactobacillus", "bifidobacter", "acidophilus",
                   "saccharomyces", "cfu"]),
    ("fatty_acid", ["omega", "fish oil", "krill", "cod liver", "epa", "dha",
                    "flax oil", "flaxseed oil", "evening primrose", "mct", "fatty acid"]),
    ("protein", ["whey", "casein", "collagen", "protein"]),
    ("vitamin", ["vitamin", "multivitamin", "folate", "folic", "biotin", "niacin",
                 "thiamin", "riboflavin", "cobalamin", "ascorbic", "tocopherol", "retinol"]),
    ("mineral", ["magnesium", "zinc", "iron", "calcium", "potassium", "selenium",
                 "iodine", "copper", "manganese", "chromium", "molybdenum", "phosphorus", "boron"]),
    ("amino_acid", ["amino", "creatine", "glutamine", "taurine", "carnitine", "arginine",
                    "citrulline", "lysine", "glycine", "tyrosine", "tryptophan", "theanine",
                    "beta-alanine", "cysteine", "nac ", "n-acetyl"]),
    ("botanical", ["extract", "root", "leaf", "bark", "herb", "botanical", "turmeric",
                   "curcumin", "ashwagandha", "ginkgo", "garlic", "ginseng", "echinacea",
                   "milk thistle", "rhodiola", "ginger", "green tea", "saw palmetto", "valerian",
                   "elderberry", "berberine", "maca"]),
]

/// Best-effort ingredient class from a supplement name (one of SUPPLEMENT_CLASSES), for
/// pre-filling the class chip in the add dialog. Falls back to "other". Mirrors the backend.
func classifySupplement(_ name: String?) -> String {
    let n = (name ?? "").lowercased()
    if n.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return "other" }
    for (cls, keywords) in CLASS_KEYWORDS {
        if keywords.contains(where: { n.contains($0) }) { return cls }
    }
    // A trailing "-ase" token (an enzyme) not caught by the explicit list above.
    let tokens = n.replacingOccurrences(of: "-", with: " ")
        .split(whereSeparator: { $0.isWhitespace })
    if tokens.contains(where: { $0.count > 4 && $0.hasSuffix("ase") }) {
        return "enzyme"
    }
    return "other"
}

/// Drop a trailing ".0" so "5.0 mg" reads "5 mg" but "2.5 mg" stays.
/// Twin: Android ui/SupplementsScreen.kt trimDose. Double(Int64.max) rounds UP to 2^63:
/// use an exclusive upper bound before converting; large/non-finite doses keep their text.
func trimDose(_ d: Double) -> String {
    if d.isFinite && d >= Double(Int64.min) && d < Double(Int64.max)
        && d.truncatingRemainder(dividingBy: 1.0) == 0.0 {
        return String(Int64(d))
    }
    return String(d)
}

/// "{dose} {unit}" (or just the unit). Internal — the quick-add dose sheet prefills with it.
func doseLine(_ supplement: SupplementOut) -> String? {
    doseLine(supplement.dose, supplement.dose_unit)
}

/// The same line for a dose not saved yet — the Inbox's new-medication draft card.
func doseLine(_ dose: Double?, _ unit: String?) -> String? {
    guard let dose else {
        if let unit, !unit.isEmpty { return unit }
        return nil
    }
    var s = trimDose(dose)
    if let unit, !unit.isEmpty { s += " \(unit)" }
    return s
}

/// One-line summary of a supplement (dose · schedule · when · intake timing · brand),
/// shared by the stack row and the read-only person-profile card so they never drift.
func supplementSummary(_ supplement: SupplementOut) -> String {
    var parts: [String] = []
    if let line = doseLine(supplement) { parts.append(line) }
    parts.append(scheduleSummary(supplement))
    if let timing = legacyTimingLabel(supplement, today()) { parts.append(timing) }
    if let it = supplement.intake_timing, !it.isEmpty { parts.append(intakeTimingLabel(it)) }
    if let course = courseLabel(supplement) { parts.append(course) }
    // Ingredient class (skip the noisy "other" bucket).
    if let cls = supplement.supplement_class, !cls.isEmpty, cls != "other" {
        parts.append(regimenClassLabel(supplement.kind, cls))
    }
    if let brand = supplement.brand, !brand.isEmpty { parts.append(brand) }
    return parts.joined(separator: " · ")
}

/// Course status for the summary line, or nil for an ongoing med.
func courseLabel(_ s: SupplementOut) -> String? {
    if !s.is_course { return nil }
    if s.course_complete { return "Course complete" }
    if s.days_remaining == 0 { return "Course · ends today" }
    if let d = s.days_remaining { return "Course · \(d)d left" }
    return "Course"
}

/// The Medications screen's line to Treatment cycles, shown only while `treatments` is on. It
/// settles which page a repeating course belongs on; regular doses stay in Medications.
/// TWIN: web `lib/supplements.ts`, Android `ui/SupplementsScreen.kt`.
let TREATMENT_CYCLES_POINTER = "On a repeating course of chemo, biologics or infusions? Track it in Treatment cycles."

/// What we say instead of a percentage when a regimen that DOES have a schedule has no
/// adherence figure — the server declined to compute one because the regimen has not been
/// active long enough for the ratio to mean anything (`compute_adherence`'s
/// `_MIN_ACTIVE_DAYS`/`_MIN_EXPECTED_DOSES`), or nothing was due in the window yet. One
/// vocabulary for every adherence surface: `as_needed` (`takenAsNeeded`) is "As needed"/"PRN", a
/// null on a scheduled regimen is this. Collapsing the two would call a medication added today
/// "as needed".
/// The sentence says WHY, from the schedule-aware
/// `AdherenceAvailabilityOut`; nil when a figure is available, for as needed and with no
/// availability. A frozen `archiveWindow` states what it covers and never a future promise.
/// TWIN: Android `ui/SupplementsScreen.kt` `ADHERENCE_NO_HISTORY`,
/// web `lib/supplements.ts` `ADHERENCE_NO_HISTORY`.
func ADHERENCE_NO_HISTORY(_ availability: AdherenceAvailabilityOut?, _ archiveWindow: HistoryWindow? = nil) -> String? {
    guard let availability, availability.status != "available" else { return nil }
    if availability.status == "start_unknown" { return "Add a start date to show adherence." }
    if let archiveWindow {
        return "Not enough history at export — this archive covers \(archiveWindow.days) days and \(archiveWindow.expected) expected doses."
    }
    if availability.status == "waiting", let n = availability.minimum_days {
        return "Not enough history yet — adherence appears after \(n) days"
    }
    return "Not enough history yet — fewer than 3 doses are expected in this scoring period."
}

/// The short pill a live regimen list shows for a scheduled item with no figure yet; its full
/// sentence sits once in the list's explanation region and describes it. Also the neutral word
/// for an aggregate with no schedule-specific prediction. TWIN: web/Android `ADHERENCE_BUILDING`.
let ADHERENCE_BUILDING = "Building history"

/// Why a live, scheduled regimen has no adherence figure, or nil when it has one (or is as needed,
/// or an available response came without a ratio — the plain `ADHERENCE_BUILDING` state). Reads
/// the server's `adherence_availability`; a response cached before it existed is worked out with
/// the same pure helper over the live 30-day window. TWIN: web/Android `regimenHistoryMessage`.
func regimenHistoryMessage(_ s: SupplementOut, _ todayIso: String = today(), now: Date = Date()) -> String? {
    let schedule = scheduleOf(s, todayIso)
    if schedule.pattern == "as_needed" || s.adherence_30d != nil { return nil }
    // The fallback scores on the schedule's OWN day, as the server's `schedule_today` does.
    let day = schedule.tz.map { todayIn($0, now: now) } ?? todayIso
    let availability = s.adherence_availability
        ?? adherenceAvailability(schedule, s.started_on, s.ended_on, day, addDaysIso(day, -29))
    return ADHERENCE_NO_HISTORY(availability)
}

/// A list's distinct "why no figure yet" sentences, in row order (each once).
func regimenHistoryNotes(_ rows: [SupplementOut]) -> [String] {
    var notes: [String] = []
    for s in rows { if let n = regimenHistoryMessage(s), !notes.contains(n) { notes.append(n) } }
    return notes
}

/// The list pill: "As needed", "NN% (30d)" or `ADHERENCE_BUILDING`.
func supplementAdherencePill(_ supplement: SupplementOut) -> String {
    if takenAsNeeded(supplement) { return "As needed" }
    guard let adherence = supplement.adherence_30d else { return ADHERENCE_BUILDING }
    return "\(Int(min(max(adherence, 0.0), 1.0) * 100))% (30d)"
}

/// Whether an item is taken as needed — its schedule says so, nothing else. A
/// scheduled item whose 30-day adherence is nil (nothing was due in the window yet: created on a
/// non-dose day, most of an every-12-weeks cycle) is NOT as needed. Twins: android
/// `takenAsNeeded`, web SupplementsPage `AdherencePill` / SupplementsCard.
func takenAsNeeded(_ s: SupplementOut) -> Bool { scheduleOf(s, today()).pattern == "as_needed" }

/// Adherence label as plain text (e.g. "82% (30d)" / "As needed"), for the read-only
/// person card — the FULL `regimenHistoryMessage` for a scheduled item with no figure yet (the
/// card has no list explanation region), never "As needed".
func supplementAdherenceLabel(_ supplement: SupplementOut) -> String {
    if takenAsNeeded(supplement) { return "As needed" }
    guard let adherence = supplement.adherence_30d else {
        return regimenHistoryMessage(supplement) ?? ADHERENCE_BUILDING
    }
    let pct = Int(min(max(adherence, 0.0), 1.0) * 100)
    return "\(pct)% (30d)"
}

// --- stack row ------------------------------------------------------------

struct SupplementRow: View {
    let supplement: SupplementOut
    var presentationAt = Date()
    var explanationRepo: DossierMDRepository? = nil
    var explanationSession: Session? = nil
    let todayDoses: [SupplementIntakeOut]
    let dosesKnown: Bool
    let doseBlocked: Bool
    let editable: Bool
    let onLogDose: () -> Void
    let onRemoveDose: (String) -> Void
    let onLogEarlier: () -> Void
    let onOpen: () -> Void
    let onHistory: () -> Void
    /// The item's supply block ([SupplyPanel]), under the today control as on web.
    /// TWIN: Android SupplementRow's `supply` slot.
    var supply: AnyView? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 12) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(supplement.name)
                        .fixedSize(horizontal: false, vertical: true)
                        .font(.headline)
                        .fontWeight(.semibold)
                    let summary = supplementSummary(supplement)
                    if !summary.isEmpty { MutedText(summary) }
                    if let next = regimenNextDueLabel(supplement, dosesKnown ? todayDoses.count : nil, presentationAt) { MutedText(next) }
                    if let storage = supplement.storage, !storage.isEmpty {
                        MutedText("Storage: \(storage)")
                    }
                    if supplement.exclude_from_processing {
                        HStack(spacing: 4) {
                            Image(systemName: "lock")
                                .font(.system(size: 12))
                                .foregroundStyle(Color.brandMutedFg)
                                .accessibilityHidden(true)
                            MutedText("Kept private")
                        }
                    }
                    if let url = supplement.source_url, !url.isEmpty {
                        SourceUrlLink(url)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                // Circular 30-day adherence ring (the design's per-card gauge).
                AdherenceRing(supplement: supplement)
            }
            // TODAY — additive logging: one "Log dose" per dose, a progress indicator that
            // never caps logging, today's doses listed with their own ✕ to undo, and an
            // "Earlier…" backdate option. Mirrors the web control.
            if supplement.active && editable {
                TodayControl(
                    supplement: supplement,
                    todayDoses: todayDoses,
                    dosesKnown: dosesKnown,
                    doseBlocked: doseBlocked,
                    onLogDose: onLogDose,
                    onRemoveDose: onRemoveDose,
                    onLogEarlier: onLogEarlier
                )
            }
            if let supply { supply }
            FlowLayout(spacing: 8) {
                Button("History", action: onHistory)
                if let explanationRepo { RecordExplanationButton(repo: explanationRepo, session: explanationSession, source: SourceRef(id: supplement.id, kind: .supplement)) }
                if editable {
                    Button("Edit", action: onOpen)
                }
            }
            .font(.subheadline)
        }
    }
}

/// Circular 30-day adherence gauge (web's per-card ring): a teal arc + the % in the
/// centre, "PRN" for as-needed items (`takenAsNeeded`: a prescription is never "PRN"), or
/// [ADHERENCE_NO_HISTORY] for a scheduled regimen with no figure yet (mirrors Android's
/// `AdherenceRing`).
private struct AdherenceRing: View {
    let supplement: SupplementOut

    var body: some View {
        let asNeeded = takenAsNeeded(supplement)
        if asNeeded || supplement.adherence_30d == nil {
            Text(asNeeded ? "PRN" : ADHERENCE_BUILDING)
                .font(.caption2)
                .multilineTextAlignment(.center)
                .foregroundStyle(Color.brandMutedFg)
                .frame(minWidth: 52, idealWidth: 52, maxWidth: 96, minHeight: 52)
                .accessibilityLabel(
                    asNeeded
                        ? "Taken as needed — no adherence tracking"
                        : (regimenHistoryMessage(supplement) ?? ADHERENCE_BUILDING)
                )
        } else {
            let frac = min(max(supplement.adherence_30d ?? 0.0, 0.0), 1.0)
            ZStack {
                Circle()
                    .stroke(Color.brandMuted, lineWidth: 4)
                Circle()
                    .trim(from: 0, to: CGFloat(frac))
                    .stroke(Color.brandPrimary, style: StrokeStyle(lineWidth: 4, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                Text("\(Int(frac * 100))%")
                    .font(.footnote)
                    .fontWeight(.semibold)
            }
            .frame(width: 52, height: 52)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("30-day adherence \(Int(frac * 100)) percent")
        }
    }
}

/// "Today's stack" summary — doses taken vs scheduled today across the active stack, in a
/// teal-tint card with a small bar gauge (the design's header card).
private struct TodayStackCard: View {
    let list: [SupplementOut]
    let dosesBySupp: [String: [SupplementIntakeOut]]

    var body: some View {
        let target = list.reduce(0) { $0 + ($1.target_per_day ?? 0) }
        if target > 0 { // all as-needed — nothing scheduled to total
            let taken = list.reduce(0) { sum, s in
                sum + min(dosesBySupp[s.id]?.count ?? 0, s.target_per_day ?? 0)
            }
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    SectionLabel("Today's stack", tone: .TEAL)
                    HStack(alignment: .lastTextBaseline, spacing: 0) {
                        Text("\(taken)")
                            .font(.system(.title2, design: .serif))
                            .fontWeight(.semibold)
                        Text(" of \(target) doses")
                            .font(.subheadline)
                            .foregroundStyle(Color.brandMutedFg)
                    }
                }
                Spacer(minLength: 0)
                HStack(spacing: 5) {
                    ForEach(0..<min(target, 8), id: \.self) { i in
                        RoundedRectangle(cornerRadius: 3)
                            .fill(i < taken ? Color.brandPrimary : Color.brandPrimary.opacity(0.20))
                            .frame(width: 9, height: 30)
                    }
                }
                .accessibilityHidden(true)
            }
            .padding(18)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 12).fill(toneTint(.TEAL)))
            .accessibilityElement(children: .combine)
        }
    }
}

/// Today's additive logging control: "Log dose" + n/target progress + today's dose
/// chips (each removable) + an "Earlier…" backdate. The per-day target only drives the
/// indicator — it never limits how many doses you can log.
private struct TodayControl: View {
    let supplement: SupplementOut
    let todayDoses: [SupplementIntakeOut]
    let dosesKnown: Bool
    let doseBlocked: Bool
    let onLogDose: () -> Void
    let onRemoveDose: (String) -> Void
    let onLogEarlier: () -> Void

    var body: some View {
        let target = supplement.target_per_day
        let count = todayDoses.count
        // A scheduled item on a day its schedule skips has no target today (as-needed items
        // keep their own "n logged" line).
        let restDay = target != nil && !isDueToday(supplement, today())
        let met = !restDay && (target != nil ? count >= target! : count > 0)
        let progress: String = {
            if restDay { return "Not due today" }
            if !dosesKnown { return count > 0 ? "\(count) pending · saved history unavailable" : QUICK_DOSE_COUNT_UNKNOWN }
            if let target { return "\(count)/\(target) today" }
            if count > 0 { return "\(count) logged today" }
            return "none logged today"
        }()
        VStack(alignment: .leading, spacing: 8) {
            // Progress pill (sage-tint + ✓ when the day's target is met) + today's dose chips.
            // They wrap: a row that scrolled sideways hid the end of the line at large text sizes.
            FlowLayout(spacing: 6) {
                Text((met ? "✓ " : "") + progress)
                    .font(.footnote)
                    .fontWeight(.medium)
                    .foregroundStyle(met ? toneColor(.SAGE) : Color.brandMutedFg)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(Capsule().fill(met ? toneTint(.SAGE) : Color.brandMuted))
                    // As tall as a dose chip, so the two line up in a row.
                    .frame(minHeight: todayDoses.isEmpty ? nil : ACCESSIBLE_TARGET_PT)
                ForEach(todayDoses) { d in
                    DoseChip(label: (d.id.hasPrefix("pending:") ? "Pending · " : "") + doseChipLabel(doseChipTime(d), d.dose), time: doseChipTime(d)) { onRemoveDose(d.id) }
                        .disabled(d.id.hasPrefix("pending:"))
                }
            }
            // Primary "Log dose" filled (design) + a quiet "Earlier…" backdate.
            HStack(spacing: 8) {
                Button("Log dose", action: onLogDose)
                    .buttonStyle(.borderedProminent)
                    .disabled(doseBlocked)
                // A real 44 pt hit frame inside the label, not a thin text target.
                Button(action: onLogEarlier) {
                    Text("Earlier…")
                        .font(.subheadline)
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                }
                .accessibilityIdentifier("dose-earlier")
            }
        }
    }
}

/// A removable "today's dose" pill: the logged time + a ✕ to undo that one dose.
private struct DoseChip: View {
    let label: String
    let time: String
    let onRemove: () -> Void

    var body: some View {
        HStack(spacing: 0) {
            Text(label)
                .font(.footnote)
                .fontWeight(.medium)
                .padding(.leading, 10)
            Button(action: onRemove) {
                // Visually compact, with a full 44 pt hit frame inside the label.
                Text("✕")
                    .font(.footnote)
                    .foregroundStyle(Color.brandMutedFg)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .frame(minWidth: ACCESSIBLE_TARGET_PT, minHeight: ACCESSIBLE_TARGET_PT)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(removeDoseLabel(time))
        }
        .background(Capsule().fill(Color.brandMuted))
    }
}

/// Clickable "Source" link that opens the supplement's reference URL in the browser.
/// Shared by the stack row and the read-only person card.
struct SourceUrlLink: View {
    let url: String

    init(_ url: String) {
        self.url = url
    }

    var body: some View {
        let normalized = (url.hasPrefix("http://") || url.hasPrefix("https://")) ? url : "https://\(url)"
        if let destination = URL(string: normalized) {
            Link("Source", destination: destination)
                .font(.subheadline)
                .foregroundStyle(Color.brandPrimary)
                .accessibilityLabel("Open the source link in the browser")
        }
    }
}

/// A small adherence bar + "NN% (30d)", "As needed" for an as-needed item (`takenAsNeeded`), or
/// [ADHERENCE_NO_HISTORY] for a scheduled item with no figure yet.
private struct AdherenceLine: View {
    let supplement: SupplementOut

    var body: some View {
        if takenAsNeeded(supplement) {
            MutedText("As needed")
        } else if supplement.adherence_30d == nil {
            MutedText(regimenHistoryMessage(supplement) ?? ADHERENCE_BUILDING)
        } else {
            let frac = min(max(supplement.adherence_30d ?? 0.0, 0.0), 1.0)
            HStack(spacing: 8) {
                ProgressView(value: frac)
                    .frame(width: 120)
                MutedText("\(Int(frac * 100))% (30d)")
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("30-day adherence \(Int(frac * 100)) percent")
        }
    }
}

// --- titration tracker (medications only) ----------------------------------

/// Titration tracker on the Medications screen: log a dose change, then see how outcomes
/// (sleep, mood, energy, resting HR/HRV) moved in the ~4 weeks after vs before it — an
/// interrupted-time-series "before → after", never a dose suggestion. Stats are server-side
/// (`pack=med_change`). TWIN: web `components/MedChangeCard.tsx`.
private struct MedChangeCard: View {
    let repo: DossierMDRepository
    let session: Session
    let fid: String
    let memberId: String

    @State private var refresh = 0
    @State private var logOpen = false
    @State private var analysis: LoadState<TriggerAnalysisOut> = .loading
    @StateObject private var captures = PendingCaptures()
    @ObservedObject private var offline = OfflineState.shared
    /// ONE retained keyed attempt for the dose-change log PER PERSON, in the session's
    /// CreateSubmitStore: Retry resends the frozen note and day under the same key, so a lost
    /// answer can't log the change twice. TWIN: Android SupplementsScreen.kt MedChangeCard changeWrite.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    /// The owner names the path the log is sent to: `quickLog` refuses a snapshot frozen for another
    /// one. [changeRow] keeps the attempt apart from the Episodes page's own.
    private var changeOwner: WriteOwner { formWriteOwner(repo, fid, memberId, "episodes", userId: session.me.id) }
    private let changeRow = "dose-change"

    init(repo: DossierMDRepository, session: Session, fid: String, memberId: String) {
        self.repo = repo
        self.session = session
        self.fid = fid
        self.memberId = memberId
    }

    var body: some View {
        let a = analysis.value
        let measured = (a?.findings ?? []).filter { $0.before != nil && $0.after != nil }
        let captureRead = captures.current(repo)
        let changes = doseChangeCaptures(captureRead.writes, fid, memberId)
        let confirmations = Set(changes.filter { $0.confirmedId != nil }.map(\.idempotencyKey))
        SectionCard("Titration tracker") {
            CaptureRefusalNotice(writes: changes, familyId: fid, kinds: ["episode"])
            MutedText("Record a dose change to see how your sleep, mood, energy and heart rate followed.")
            if changes.contains(where: { $0.willReplay }) {
                MutedText("Pending · \(offline.shortCircuit ? OFFLINE_RECEIPT : CAPTURE_RECEIPT)")
            }
            if canEdit(session) {
                Button {
                    logOpen = true
                } label: {
                    Text("Log a change").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            if analysis.isLoading {
                ProgressView()
                    .frame(maxWidth: .infinity)
            } else if a?.status == "locked" {
                MutedText("Log a dose change to start tracking its effect.")
            } else if a?.status == "ready" && !measured.isEmpty {
                if let changeLabel = a?.change_label {
                    Text("Since \(changeLabel):")
                        .font(.body)
                        .fontWeight(.medium)
                }
                ForEach(measured, id: \.feature) { f in
                    VStack(spacing: 0) {
                        HStack(spacing: 8) {
                            Text(f.label)
                                .font(.subheadline)
                                .fontWeight(.medium)
                                .frame(maxWidth: .infinity, alignment: .leading)
                            MutedText("\(trimNum(f.before)) → \(trimNum(f.after))")
                            let d = f.delta
                            Text(d != nil && d! > 0 ? "+\(trimNum(d))" : trimNum(f.delta))
                                .font(.subheadline)
                                .fontWeight(.medium)
                        }
                        .padding(.vertical, 6)
                        Divider().overlay(Color.brandBorder)
                    }
                }
            } else if a?.status == "ready" {
                MutedText(
                    "Not enough daily data around your last change yet — keep logging your daily mood "
                        + "and energy so the before/after comparison can fill in."
                )
            }
            MutedText("Describes what followed your doctor's change — it never suggests a dose.")
        }
        .loadTask(id: "\(fid)|\(memberId)|medchange-\(refresh)", into: $analysis) { [repo] in
            try await repo.api.triggerAnalysis(fid, memberId, pack: "med_change", days: 180)
        }
        // TWIN: Android SupplementsScreen.kt MedChangeCard acknowledgement-driven refresh.
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)|\(memberId)")
        .onChange(of: confirmations) { _, _ in refresh += 1 }
        .sheet(isPresented: $logOpen) {
            let owner = changeOwner
            let write = submitStore[owner, row: changeRow]
            DoseChangeDialog(
                write: write,
                onRetry: { if let snapshot = write.snapshot { sendChange(snapshot) } },
                onStartNewAfterReview: { submitStore[owner, row: changeRow].startNewAfterReview() },
                onDismiss: { if !write.saving { logOpen = false; if write.snapshot == nil { submitStore.clear(owner, row: changeRow) } } },
                onSave: { notes, date in
                    guard !write.editsLocked else { return }
                    let body = EpisodeCreate(member_id: memberId, started_at: "\(date)T09:00:00Z", kind: "dose_change", notes: notes)
                    do { sendChange(try formWriteSnapshot(body, owner: owner, submit: write)) }
                    catch { submitStore[owner, row: changeRow].end(formWriteFailureMessage(error, "Could not save the dose change.")) }
                }
            )
        }
        .retainsCreateSubmit(owner: changeOwner, row: changeRow)
    }

    /// The ONE sender for Save and Retry. Captured offline like every other episode: a dose change
    /// is exactly the note made away from a desk. The sheet closes only once the log is saved or
    /// captured; the repository toasts the offline case. TWIN: Android SupplementsScreen.kt
    /// MedChangeCard's DoseChangeDialog onSave.
    private var sendChange: (WriteSnapshot) -> Void { { proposal in
        guard formWriteCurrent(proposal, repo: repo) else { return }
        var submit = submitStore[proposal.owner, row: changeRow]
        let begun = submit.begin(snapshot: proposal)
        submitStore[proposal.owner, row: changeRow] = submit
        guard let frozen = begun else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await repo.logEpisode(snapshot.owner.familyId, try snapshot.decoded(EpisodeCreate.self), idempotencyKey: snapshot.key)
            }
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: changeRow, attempt: attempt, result) else { return }
            if let outcome = result.outcome {
                logOpen = false
                // Captures refresh when their acknowledgement arrives above.
                if outcome == .SYNCED { refresh += 1 }
            }
        }
    } }
}

/// Log-a-dose-change form. TWIN: web `DoseChangeDialog` in components/MedChangeCard.tsx.
private struct DoseChangeDialog: View {
    /// The keyed attempt: while it is unresolved the typed change stays locked, and Retry resends it.
    let write: CreateSubmit
    let onRetry: () -> Void
    let onStartNewAfterReview: () -> Void
    let onDismiss: () -> Void
    let onSave: (_ notes: String, _ date: String) -> Void
    private var saving: Bool { write.saving }

    @State private var med = ""
    @State private var from = ""
    @State private var to = ""
    @State private var date = today()

    init(
        write: CreateSubmit,
        onRetry: @escaping () -> Void,
        onStartNewAfterReview: @escaping () -> Void,
        onDismiss: @escaping () -> Void,
        onSave: @escaping (_ notes: String, _ date: String) -> Void
    ) {
        self.write = write
        self.onRetry = onRetry
        self.onStartNewAfterReview = onStartNewAfterReview
        self.onDismiss = onDismiss
        self.onSave = onSave
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        Field("Medication", text: $med, placeholder: "e.g. Sertraline")
                        HStack(spacing: 12) {
                            Field("From", text: $from, placeholder: "50 mg")
                            Field("To", text: $to, placeholder: "100 mg")
                        }
                        DateField("Date of change", value: date) { date = $0 }
                    }
                    .padding(16)
                    .disabled(write.editsLocked)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Log a dose change")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: onDismiss).disabled(saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saving ? "Saving…" : "Save") {
                        let change = [from, to]
                            .filter { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
                            .joined(separator: " → ")
                        let notes = [med, change]
                            .filter { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
                            .joined(separator: ": ")
                        onSave(notes.isEmpty ? "Dose change" : notes, date)
                    }
                    .fontWeight(.semibold)
                    .disabled(write.editsLocked || med.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
        }
        .safeAreaInset(edge: .bottom) {
            FormActionMessage(error: write.error,
                onRetry: write.canRetry ? onRetry : nil,
                retryEnabled: !write.saving, failureRevision: write.failureRevision,
                onStartNewAfterReview: write.phase == .PARKED ? onStartNewAfterReview : nil)
        }
        // A form reopened over an unresolved attempt shows exactly what was sent.
        .onAppear {
            if let sent = try? write.snapshot?.decoded(EpisodeCreate.self) {
                med = sent.notes ?? ""; from = ""; to = ""; date = String(sent.started_at.prefix(10))
            }
        }
        .interactiveDismissDisabled(saving || write.snapshot != nil)
        .presentationDetents([.medium, .large])
    }
}

/// Compact number formatting for before/after (drops a trailing .0).
private func trimNum(_ v: Double?) -> String {
    guard let v else { return "–" }
    return v.truncatingRemainder(dividingBy: 1.0) == 0.0 ? String(Int64(v)) : String(format: "%.1f", v)
}

/// One regimen's edit form with its writes: save, stop or start, and delete.
/// TWIN: Android ui/SupplementsScreen.kt RegimenEditor.
struct RegimenEditor: View {
    let repo: DossierMDRepository
    let familyId: String
    let supplement: SupplementOut
    let onDismiss: () -> Void
    let onSaved: () -> Void
    /// The roster's name for a person, and the way to another entry, for the duplicate review.
    var personOf: (String) -> String? = { _ in nil }
    var onOpenItem: OpenRegimen?
    @State private var confirmDelete = false
    @StateObject private var actions = ActionWrites()

    var body: some View {
        EditSupplementDialog(
            supplement: supplement,
            onDismiss: onDismiss,
            // The form awaits the real write and keeps itself open on a failure
            // (a typed timing refusal targets its slot); only a confirmed save closes it. The
            // key names this exact edit, so a resend after a lost answer replays it.
            onSave: { update, idempotencyKey in
                _ = try await repo.api.updateSupplement(familyId, supplement.id, idempotencyKey: idempotencyKey, update)
            },
            onSaved: onSaved,
            onDeactivate: {
                Task {
                    let active = supplement.active, words = regimenVocabulary(supplement.kind)
                    do {
                        // No `ended_on`: the server ends the period on the schedule's own day.
                        _ = try await repo.api.updateSupplement(familyId, supplement.id,
                            SupplementUpdate(active: !active))
                        OfflineState.shared.toast = active ? words.stopped : words.start
                        onSaved()
                    } catch {
                        OfflineState.shared.toast = friendlyWriteError(error, "Could not update.")
                    }
                }
            },
            onDelete: { confirmDelete = true },
            personOf: personOf,
            onOpenItem: onOpenItem
        )
        .actionWriteErrors(actions)
        .alert("Delete \(supplement.name)?", isPresented: $confirmDelete) {
            Button("Delete", role: .destructive) {
                actions.run("delete|\(supplement.id)", "Couldn't delete \(supplement.name). Try again.", deleting: true, {
                    try await repo.api.deleteSupplement(familyId, supplement.id)
                }, onLanded: onSaved, onDone: {})
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(regimenVocabulary(supplement.kind).deleteDescription)
        }
    }
}
