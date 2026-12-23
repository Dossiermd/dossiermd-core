import SwiftUI

// DIY hubs — the tile bodies. The condition panels (carbs, stand test, trigger finder) moved here
// VERBATIM from the retired fixed page (the fixed condition page); the glance/panel bodies
// below render what the resolver returned (or, for self-fetching kinds, fetch like the screens they
// come from). TWIN: android ui/HubPanels.kt, web `components/hubs/*`.

/// Where a tile's "Open …" links go (wired to the routes in App/RouteBuilder.swift).
struct HubNav {
    var onOpenDocument: (String) -> Void = { _ in }
    var onOpenMedications: (String) -> Void = { _ in }
    var onOpenEpisodes: (String) -> Void = { _ in }
    var onOpenAssessments: (String) -> Void = { _ in }
    var onOpenLabs: (String) -> Void = { _ in }
}

/// Everything a tile renderer needs from its hub screen.
struct HubTileContext {
    let repo: DossierMDRepository
    let session: Session
    let familyId: String
    let memberId: String
    let recordId: String?
    let window: TimeRangeSel
    let tz: String?
    var openCheckin: Bool = false
    var nav: HubNav = HubNav()
    var memberName: String? = nil
    var memberIsSelf: Bool = false
    var resolvedWindow: ResolvedWindow? = nil
}

/**
 * Daily carbohydrate trend for the diabetes hub — sums each day's logged carbs over the last
 * two weeks and charts it with the shared MeasurementChart. Reuses the food diary the Nutrition
 * screen writes, with separate loading, failure and empty states like the Android twin.
 * TWIN: web `CarbsTrendCard` in pages/ConditionHubPage.tsx.
 */
struct CarbsPanel: View {
    @ObservedObject private var hubsRefresh = HubsRefresh.shared
    let repo: DossierMDRepository
    let fid: String
    let memberId: String

    @State private var entries: LoadState<FoodHistoryRead> = .loading
    @StateObject private var captures = PendingCaptures()
    @State private var refresh = 0

    var body: some View {
        let list = entries.value?.rows ?? []
        let end = LocalDate.now()
        let start = end.minusDays(13)
        let waiting = foodWaiting(captures.current(repo).writes, fid, memberId, start.description...end.description, entries.value)
        let points: [MeasurementOut] = {
            if list.isEmpty { return [] }
            var order: [String] = []
            var byDay: [String: Double] = [:]
            for e in list {
                if byDay[e.logged_on] == nil { order.append(e.logged_on) }
                byDay[e.logged_on] = (byDay[e.logged_on] ?? 0.0) + e.nutrients.carbs_g
            }
            return order.sorted().map { day in
                MeasurementOut(
                    id: day,
                    member_id: memberId,
                    metric_type: "other",
                    unit: "g",
                    measured_at: "\(day)T12:00:00",
                    value: (byDay[day] ?? 0.0).rounded(.toNearestOrEven) // kotlin.math.round
                )
            }
        }()

        Group {
            if entries.isLoading {
                CenteredLoader()
            } else if entries.error != nil {
                MutedText(tileStatusMessage("unavailable", nil, nil) ?? "")
            } else if points.isEmpty {
                MutedText(waiting ? FOOD_WAITING : "Nothing logged in this window yet.")
            } else {
                SectionCard("Carbohydrates") {
                    MutedText("Daily carbs (g) · last 14 days")
                    if waiting { MutedText(FOOD_WAITING) }
                    MeasurementChart(points: points, refLow: nil, refHigh: nil, yLabel: "Carbs (g)")
                }
            }
        }
        .observeCaptures(repo, captures, "\(fid)|\(memberId)")
        .onFoodConfirmed(captures) { refresh += 1 }
        .loadTask(id: "\(memberId)-\(hubsRefresh.data)-\(refresh)-hub-carbs", into: $entries) {
            let end = LocalDate.now()
            let start = end.minusDays(13)
            return try await repo.foodHistory(
                fid, memberId: memberId, start: start.description, end: end.description
            ).requireFrom(start.description)
        }
    }
}

// A guided active-stand test: capture supine HR, then standing HR at these minutes.
private let STAND_MINUTES = [1, 3, 5, 10]

/**
 * The POTS active-stand test panel: the orthostatic-HR-rise evidence pack (count, average/latest
 * delta, % meeting the ≥30 bpm criterion) + a trend chart + a guided stand-test logger. Framed as
 * organising your own measurements for a clinician — never a diagnosis. All stats are server-side.
 * TWIN: web `components/StandTestPanel.tsx`.
 */
struct StandTestPanel: View {
    @ObservedObject private var hubsRefresh = HubsRefresh.shared
    let repo: DossierMDRepository
    let session: Session
    let fid: String
    let memberId: String

    @StateObject private var captures = PendingCaptures()
    @State private var projection = PendingProjection<StandTestOut>()
    @State private var rows: LoadState<[StandTestOut]> = .loading
    @State private var savedCapture: CaptureReceipt?
    @State private var refresh = 0
    @State private var logOpen = false
    @State private var summaryState: LoadState<OrthostaticSummaryOut> = .loading

    var body: some View {
        let s = summaryState.value

        let pending = projection.update(captures.current(repo).writes, Set((rows.value ?? []).map(\.id)), scope: "\(fid)|\(memberId)")
        SectionCard("Active-stand test") {
            CaptureFeedback(repo: repo, writes: pending, familyId: fid, memberId: memberId, kinds: ["stand_test"], includeConfirmed: true)
            if let text = savedCapture?.text(captures.current(repo).writes) { MutedText(text) }
            MutedText(
                "The heart-rate rise from lying to standing, tracked over time — the evidence a " +
                    "clinician can review."
            )
            if canEdit(session) {
                Button {
                    logOpen = true
                } label: {
                    Text("Log a test").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            if summaryState.isLoading {
                CenteredLoader()
            } else if summaryState.error != nil {
                MutedText(tileStatusMessage("unavailable", nil, nil) ?? "")
            } else if s == nil || s?.count == 0 {
                MutedText("No stand tests yet. Log one to start building your orthostatic trend.")
            } else if let s {
                HStack(alignment: .top, spacing: 8) {
                    StandTile(label: "Tests", value: String(s.count))
                    StandTile(label: "Avg rise", value: "+\(trim(s.avg_peak_delta ?? 0.0))", unit: "bpm")
                    StandTile(label: "Latest", value: "+\(trim(s.latest_peak_delta ?? 0.0))", unit: "bpm")
                    StandTile(label: "≥\(s.threshold) bpm", value: "\(trim(s.pct_meeting_threshold ?? 0.0))%")
                }
                let trend = s.trend
                if trend.count >= 2 {
                    let points = trend.map { t in
                        MeasurementOut(
                            id: t.date,
                            member_id: memberId,
                            metric_type: "other",
                            unit: "bpm",
                            measured_at: "\(t.date)T12:00:00",
                            value: t.peak_delta,
                            custom_metric: "Orthostatic ΔHR"
                        )
                    }
                    MutedText("Standing HR rise (Δbpm) per test")
                    MeasurementChart(
                        points: points,
                        refLow: nil,
                        refHigh: Double(s.threshold),
                        yLabel: "Δ HR (bpm)"
                    )
                }
            }
            Divider().overlay(Color.brandBorder)
            MutedText(
                "This organises your own measurements for a clinician — it is not a diagnosis of " +
                    "POTS or any condition."
            )
        }
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)|\(memberId)")
        .onChange(of: captures.confirmations) { _, _ in
            if captures.writes.contains(where: { $0.familyId == fid && ["stand_test", "episode"].contains($0.kind) && $0.confirmedId != nil }) {
                refresh += 1
            }
        }
        .loadTask(id: "stand-rows|\(fid)|\(memberId)|\(refresh)|\(hubsRefresh.data)", into: $rows) {
            try await repo.api.standTests(fid, m: memberId)
        }
        .loadTask(id: "\(fid)-\(memberId)-orthostatic-\(refresh)-\(hubsRefresh.data)", into: $summaryState) {
            try await repo.api.orthostaticSummary(fid, memberId)
        }
        .background {
            StandTestDialog(
                
                repo: repo, writeOwner: formWriteOwner(repo, fid, memberId, "stand-tests", userId: session.me.id),
                isPresented: $logOpen, onDismiss: { logOpen = false },
                onSave: { snapshot in
                    try await repo.logStandTest(snapshot.owner.familyId, try snapshot.decoded(StandTestCreate.self), idempotencyKey: snapshot.key)
                },
                onSaved: { snapshot, outcome in
                    savedCapture = CaptureReceipt(key: snapshot.key, outcome: outcome)
                    if outcome == .SYNCED { refresh += 1 }
                    logOpen = false
                }
            )
        }

    }
}

private struct StandTile: View {
    let label: String
    let value: String
    var unit: String? = nil

    var body: some View {
        VStack(spacing: 2) {
            HStack(alignment: .lastTextBaseline, spacing: 0) {
                Text(value)
                    .font(.subheadline)
                    .fontWeight(.semibold)
                if let unit {
                    Text(" \(unit)")
                        .font(.caption2)
                        .foregroundStyle(Color.brandMutedFg)
                }
            }
            Text(label)
                .font(.caption2)
                .foregroundStyle(Color.brandMutedFg)
        }
        .padding(.vertical, 12)
        .padding(.horizontal, 6)
        .frame(maxWidth: .infinity)
        .background(RoundedRectangle(cornerRadius: 14).fill(Color.brandMuted.opacity(0.4)))
    }
}

/// Guided active-stand test logger — resting/supine HR + standing HR at minutes 1/3/5/10 +
/// salt/fluids switches. Deltas are computed server-side. TWIN: web `StandTestDialog`.
private struct StandTestDialog: View {
    /// Throws when DossierMD refused the test; the dialog then stays open with the readings.
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let isPresented: Binding<Bool>?
    let onDismiss: () -> Void
    let onSave: @MainActor (WriteSnapshot) async throws -> QuickLogOutcome
    let onSaved: (WriteSnapshot, QuickLogOutcome) -> Void

    @State private var supine = ""
    @State private var hrs: [Int: String] = [:]
    @State private var salt = false
    @State private var fluids = false
    // Held in the session's CreateSubmitStore: a person switch hides an
    // unresolved attempt and returning restores it with the same key; the session boundary erases it.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var submitRow: String { "" }
    private var submit: CreateSubmit {
        get { submitStore[writeOwner, row: submitRow] }
        nonmutating set { submitStore[writeOwner, row: submitRow] = newValue }
    }
    @State private var leaving = false

    private var supineHr: Int { Int(supine) ?? 0 }
    private var canSave: Bool {
        supineHr > 0 && STAND_MINUTES.contains { (Int(hrs[$0] ?? "") ?? 0) > 0 }
    }

    private func dispatch(_ proposal: WriteSnapshot) {
        guard formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in try await onSave(snapshot) }
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: submitRow, attempt: attempt, result) else { return }
            if let outcome = result.outcome { supine = ""; hrs = [:]; salt = false; fluids = false; onSaved(frozen, outcome) }
        }
    }
    /// A restored attempt (its person shown again, or the form reopened) shows exactly what was sent.
    private func reseed(from snapshot: WriteSnapshot) -> Bool {
        guard let sent = try? snapshot.decoded(StandTestCreate.self) else { return false }
        supine = String(sent.supine_hr)
        hrs = Dictionary(sent.readings.map { ($0.minute, String($0.hr)) }, uniquingKeysWith: { first, _ in first })
        salt = sent.salt; fluids = sent.fluids
        return true
    }
    private func close() {
        guard !submit.saving else { return }
        if submit.snapshot != nil { leaving = true } else { onDismiss() }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        MutedText(
                            "Rest lying down for ~5 minutes and record your resting heart rate. Then " +
                                "stand and record your heart rate at each interval."
                        )
                        Field("Resting (lying) heart rate", text: $supine, keyboard: .numberPad)
                        Text("Standing heart rate (bpm)")
                            .font(.subheadline)
                            .fontWeight(.medium)
                        HStack(spacing: 8) {
                            ForEach(STAND_MINUTES, id: \.self) { m in
                                Field(
                                    "\(m) min",
                                    text: Binding(
                                        get: { hrs[m] ?? "" },
                                        set: { hrs[m] = $0 }
                                    ),
                                    keyboard: .numberPad
                                )
                            }
                        }
                        ToggleRow(label: "Salt-loaded beforehand", checked: salt) { salt = $0 }
                        ToggleRow(label: "Well-hydrated beforehand", checked: fluids) { fluids = $0 }

                    }
                    .padding(16)
                    .disabled(submit.editsLocked)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Active-stand test")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: close).disabled(submit.saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        let body = StandTestCreate(
                            member_id: writeOwner.subjectId,
                            taken_at: nowInstant(),
                            supine_hr: supineHr,
                            readings: STAND_MINUTES.compactMap { m in
                                Int(hrs[m] ?? "").map { StandTestReading(minute: m, hr: $0) }
                            },
                            salt: salt,
                            fluids: fluids
                        )
                        guard !submit.editsLocked else { return }
                        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
                        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this entry.")) }
                    }
                    .fontWeight(.semibold)
                    .disabled(!canSave || submit.editsLocked)
                }
            }
        }
        .safeAreaInset(edge: .bottom) {
            FormActionMessage(error: submit.error,
                onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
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
            supine = ""; hrs = [:]; salt = false; fluids = false
        }, onAppearRestored: { _ = reseed(from: $0) })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            supine = ""; hrs = [:]; salt = false; fluids = false; isPresented?.wrappedValue = false
        }
        .presentationDetents([.medium, .large])
    }
}

/**
 * Trigger / pattern-finder panel inside a condition hub — the honest "unlock at N attacks"
 * progress, then FDR-corrected, tiered associations (association, never cause) once enough
 * attacks are logged, plus a one-tap daily check-in. All stats are computed server-side; this
 * only renders. TWIN: web `components/TriggersPanel.tsx`.
 */
struct TriggersPanel: View {
    @ObservedObject private var hubsRefresh = HubsRefresh.shared
    let repo: DossierMDRepository
    let session: Session
    let fid: String
    let memberId: String
    let packKey: String
    let recordId: String?
    let openCheckin: Bool

    @StateObject private var captures = PendingCaptures()
    @State private var projection = PendingProjection<DailyCheckinOut>()
    @State private var rows: LoadState<[DailyCheckinOut]> = .loading
    @State private var savedCapture: CaptureReceipt?
    @State private var refresh = 0
    @State private var checkinOpen = false
    @State private var retainedCheckinPack: ConditionPackDef?
    @State private var checkinAutoOpened = false
    // The one-tap attack and the check-in reminder switch keep their attempts in the session's
    // CreateSubmitStore: a person switch hides them, returning restores
    // them with the same key, and a send hidden on the wire becomes UNKNOWN until its Retry.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private static let oneTapRow = "hub-one-tap"
    private static let reminderRow = "checkin-reminder"
    // A one-tap attack DossierMD refused, said on this panel.
    private var episodeSubmit: CreateSubmit {
        get { submitStore[episodeOwner, row: Self.oneTapRow] }
        nonmutating set { submitStore[episodeOwner, row: Self.oneTapRow] = newValue }
    }
    @State private var catalog: LoadState<ConditionPackCatalog> = .loading
    @State private var analysis: LoadState<TriggerAnalysisOut> = .loading
    @State private var events: LoadState<[EventOut]> = .loading
    // The reminder switch is a one-tap create keyed on its target — this person's check-in
    // reminder (twin of Android trigger panel's `reminderKey`). Switching it on again after a
    // failure whose answer was lost replays that reminder instead of adding a second; the entry
    // goes once the switch lands (a landed delete too, so the next reminder is a new one).
    private var reminderOwner: WriteOwner { formWriteOwner(repo, fid, memberId, "events") }
    private var reminderWrite: CreateSubmit {
        get { submitStore[reminderOwner, row: Self.reminderRow] }
        nonmutating set { submitStore[reminderOwner, row: Self.reminderRow] = newValue }
    }

    private var episodeOwner: WriteOwner { formWriteOwner(repo, fid, memberId, "episodes", userId: session.me.id) }
    /// The ONE sender for the one-tap log and its Retry (a closure, so both resend this exact frozen
    /// attack through the keyed wrapper). TWIN: Android HubPanels TriggersPanel episodeWrite.runKeyed.
    private var dispatchEpisode: (WriteSnapshot) -> Void { { proposal in
        guard formWriteCurrent(proposal, repo: repo), let frozen = episodeSubmit.begin(snapshot: proposal) else { return }
        let attempt = episodeSubmit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await repo.logEpisode(snapshot.owner.familyId, try snapshot.decoded(EpisodeCreate.self), idempotencyKey: snapshot.key)
            }
            guard formWriteCurrent(frozen, repo: repo),
                  submitStore.settle(frozen, row: Self.oneTapRow, attempt: attempt, result) else { return }
            if let outcome = result.outcome {
                savedCapture = CaptureReceipt(key: frozen.key, outcome: outcome)
                if outcome == .SYNCED { refresh += 1 }
            }
        }
    } }

    var body: some View {
        // Is a daily "log your check-in" reminder already set for this person? (One per member —
        // the check-in is one shared row per day, so we don't stack a reminder per condition.)
        let reminder = events.value?.first { $0.event_type == "checkin" }
        let pack = catalog.value?.packs.first { $0.key == packKey }
        let a = analysis.value

        SectionCard("Trigger patterns") {
            CaptureFeedback(repo: repo, writes: projection.update(captures.current(repo).writes.filter { $0.kind == "checkin" },
                Set((rows.value ?? []).map(\.id)), scope: "\(fid)|\(memberId)") + captures.current(repo).writes.filter { $0.kind == "episode" && $0.failureStatus != nil }, familyId: fid, memberId: memberId,
                kinds: ["checkin", "episode"], includeConfirmed: true)
            if let text = savedCapture?.text(captures.current(repo).writes) { MutedText(text) }
            MutedText(
                "What tends to precede an attack — found by comparing the days before your attacks " +
                    "to your own typical days."
            )
            FormActionMessage(error: episodeSubmit.error,
                onRetry: episodeSubmit.canRetry ? { if let snapshot = episodeSubmit.snapshot { dispatchEpisode(snapshot) } } : nil,
                retryEnabled: !episodeSubmit.saving, failureRevision: episodeSubmit.failureRevision,
                onStartNewAfterReview: episodeSubmit.phase == .PARKED ? { episodeSubmit.startNewAfterReview() } : nil)
            if canEdit(session), let pack {
                let attackKind = pack.symptom_kinds.first
                HStack(spacing: 8) {
                    if let attackKind {
                        // One-tap "I had one now" — logs an episode of the pack's primary symptom at
                        // now, so unlock progress ticks up without leaving the hub (editable later).
                        Button {
                            guard !episodeSubmit.editsLocked else { return }
                            let body = EpisodeCreate(member_id: memberId, started_at: nowInstant(), kind: attackKind)
                            do { dispatchEpisode(try formWriteSnapshot(body, owner: episodeOwner, submit: episodeSubmit)) }
                            catch { episodeSubmit.end(formWriteFailureMessage(error, "Could not prepare this attack.")) }
                        } label: {
                            Text("Log \(episodeKindLabel(attackKind).lowercased())")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .disabled(episodeSubmit.editsLocked)
                    }
                    Button {
                        checkinOpen = true
                    } label: {
                        Text("Check in").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                }
                HStack(alignment: .center, spacing: 12) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Remind me to check in daily").font(.subheadline)
                        MutedText("A gentle 8pm nudge — logging is what makes the pattern-finder work.")
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    Toggle("", isOn: Binding(
                        get: { reminder != nil },
                        set: { on in setReminder(on, existing: reminder) }
                    ))
                    .labelsHidden()
                    .accessibilityLabel("Remind me to check in daily")
                    .disabled(submitStore.peek(reminderOwner, row: Self.reminderRow)?.editsLocked == true)
                }
                .padding(.top, 4)
                // The switch has no form to carry its outcome, so a failure is said under it.
                if let write = submitStore.peek(reminderOwner, row: Self.reminderRow) {
                    FormActionMessage(error: write.error,
                        onRetry: write.canRetry ? { if let snapshot = write.snapshot { dispatchReminder(snapshot) } } : nil,
                        retryEnabled: !write.saving, failureRevision: write.failureRevision,
                    onStartNewAfterReview: write.phase == .PARKED ? { reminderWrite.startNewAfterReview() } : nil)
                }

            }
            if analysis.isLoading {
                CenteredLoader()
            } else if analysis.error != nil {
                MutedText(tileStatusMessage("unavailable", nil, nil) ?? "")
            } else if let a, a.status == "locked" {
                ConditionUnlockProgress(logged: a.attacks_logged, needed: a.attacks_needed)
            } else if let a, a.status == "ready" {
                let notable = a.findings.filter { isNotable($0.tier) }
                let insufficient = a.findings.filter { $0.tier == "insufficient" }
                if notable.isEmpty {
                    MutedText(
                        "No clear patterns yet across \(a.window_days) days — keep logging attacks " +
                            "and your daily check-in and the analysis will sharpen."
                    )
                } else {
                    ForEach(notable, id: \.feature) { f in TriggerFindingRow(f: f) }
                }
                if !insufficient.isEmpty {
                    MutedText(
                        "Not enough data yet to assess: " +
                            insufficient.map { $0.label }.joined(separator: ", ") + "."
                    )
                }
            }
            if let pack {
                Divider().overlay(Color.brandBorder)
                MutedText(pack.disclaimer)
            }
        }
        .loadTask(id: "checkin-rows|\(fid)|\(memberId)|\(refresh)|\(hubsRefresh.data)", into: $rows) {
            try await repo.api.dailyCheckins(fid, memberId: memberId)
        }
        .loadTask(id: "\(fid)-pack-catalog", into: $catalog) {
            try await repo.api.conditionPackCatalog(fid)
        }
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)|\(memberId)")
        .onChange(of: captures.confirmations) { _, _ in
            if captures.writes.contains(where: { $0.familyId == fid && ["checkin", "episode"].contains($0.kind) && $0.confirmedId != nil }) {
                refresh += 1
            }
        }
        .loadTask(id: "\(fid)-\(memberId)-trig-\(packKey)-\(refresh)-\(hubsRefresh.data)", into: $analysis) {
            try await repo.api.triggerAnalysis(fid, memberId, pack: packKey, days: 180)
        }
        .loadTask(id: "\(fid)-\(memberId)-checkin-rem-\(refresh)-\(hubsRefresh.data)", into: $events) {
            try await repo.api.events(fid, memberId: memberId)
        }
        // The route owns this one-shot action. It is consumed only after the condition hub has
        // navigated and rendered, so unrelated hubs cannot steal a process-global intent.
        .onChange(of: openCheckin, initial: true) { _, shouldOpen in
            if shouldOpen, !checkinAutoOpened {
                checkinAutoOpened = true
                checkinOpen = true
            } else if !shouldOpen {
                checkinAutoOpened = false
            }
        }
        // A person switch hides the one-tap attack and the reminder attempt (CreateSubmitStore);
        // returning restores them. The session boundary erases them in the store.
        .retainsCreateSubmit(owner: episodeOwner, row: Self.oneTapRow, onShow: { _ in retainedCheckinPack = nil; savedCapture = nil })
        .retainsCreateSubmit(owner: reminderOwner, row: Self.reminderRow)
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            retainedCheckinPack = nil; savedCapture = nil; checkinOpen = false
        }
        .onChange(of: pack, initial: true) { _, value in if let value, !checkinOpen { retainedCheckinPack = value } }
        .background {
            if let pack = retainedCheckinPack ?? pack {
            CheckinDialog(
                pack: pack,
                repo: repo, writeOwner: formWriteOwner(repo, fid, memberId, "daily-checkins", userId: session.me.id),
                isPresented: $checkinOpen, onDismiss: { checkinOpen = false },
                onSave: { snapshot in
                    try await repo.logCheckin(snapshot.owner.familyId, try snapshot.decoded(DailyCheckinCreate.self), idempotencyKey: snapshot.key)
                },
                onSaved: { snapshot, outcome in
                    savedCapture = CaptureReceipt(key: snapshot.key, outcome: outcome)
                    if outcome == .SYNCED { refresh += 1 }
                    checkinOpen = false
                }
            )
            }
        }

    }

    private func setReminder(_ on: Bool, existing: EventOut?) {
        let owner = reminderOwner
        if !on, let existing {
            var write = reminderWrite
            guard let key = write.begin() else { return }
            reminderWrite = write
            let attempt = write.attempt
            Task { @MainActor in
                let failure = await runFormWrite(key: key, failure: "Couldn't update the reminder.") { _ in try await repo.api.deleteEvent(fid, existing.id) }
                // A delete hidden by a person switch is ignored (canonical rule).
                guard submitStore.settle(owner, row: Self.reminderRow, attempt: attempt, error: failure) else { return }
                if failure == nil { submitStore.clear(owner, row: Self.reminderRow); refresh += 1 }
            }
            return
        }
        do {
            let create = EventCreate(member_id: memberId, event_type: "checkin", scheduled_for: today(), scheduled_time: "20:00",
                timezone: eventTimezone("20:00"),
                title: "Daily check-in", recurrence_interval: 1, recurrence_unit: "day", reminder_days_before: 0, record_id: recordId)
            let proposal = try formWriteSnapshot(create, owner: owner, submit: reminderWrite)
            dispatchReminder(proposal)
        } catch {
            reminderWrite.end(formWriteFailureMessage(error, "Could not prepare the reminder."))
        }
    }
    private func dispatchReminder(_ proposal: WriteSnapshot) {
        var write = submitStore[proposal.owner, row: Self.reminderRow]
        guard let frozen = write.begin(snapshot: proposal) else { return }
        submitStore[proposal.owner, row: Self.reminderRow] = write
        let attempt = write.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                _ = try await repo.api.createEvent(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                return .SYNCED
            }
            guard fid == frozen.owner.familyId, formWriteCurrent(frozen, repo: repo),
                  submitStore.settle(frozen, row: Self.reminderRow, attempt: attempt, result) else { return }
            if result.outcome != nil && result.error == nil { submitStore.clear(frozen.owner, row: Self.reminderRow); refresh += 1 }
        }
    }
}

private struct ConditionUnlockProgress: View {
    let logged: Int
    let needed: Int

    var body: some View {
        let frac = needed > 0 ? min(max(Double(logged) / Double(needed), 0.0), 1.0) : 0.0
        VStack(alignment: .leading, spacing: 8) {
            Text("Pattern-finding unlocks at \(needed) attacks")
                .font(.body)
                .fontWeight(.medium)
            MutedText(
                "You've logged \(logged). We hold results until there are enough attacks to tell a " +
                    "real pattern from a coincidence."
            )
            ProgressView(value: frac)
                .frame(maxWidth: .infinity)
                .accessibilityLabel("\(logged) of \(needed) attacks logged")
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 14).fill(Color.brandMuted.opacity(0.4)))
    }
}

private struct TriggerFindingRow: View {
    let f: TriggerFindingOut

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(f.label).font(.body).fontWeight(.medium)
                MutedText(associationPhrase(f))
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            VStack(alignment: .trailing, spacing: 2) {
                TierChip(tier: f.tier)
                if let or = f.odds_ratio {
                    let ci: String = {
                        if let lo = f.ci_low, let hi = f.ci_high {
                            return " (\(String(format: "%.1f", lo))–\(String(format: "%.1f", hi)))"
                        }
                        return ""
                    }()
                    MutedText("\(String(format: "%.1f", or))×\(ci)")
                }
            }
        }
        .padding(.vertical, 8)
        Divider().overlay(Color.brandBorder)
    }
}

private struct TierChip: View {
    let tier: String

    var body: some View {
        let color = tierColor(tier)
        Text(TIER_LABEL[tier] ?? tier)
            .font(.caption)
            .fontWeight(.medium)
            .foregroundStyle(color)
            .padding(.horizontal, 8)
            .padding(.vertical, 2)
            .background(Capsule().fill(color.opacity(0.15)))
    }
}

/// Today's check-in — renders the pack's scale (1–5) + toggle fields generically and POSTs a
/// check-in. TWIN: web `CheckinDialog` in components/TriggersPanel.tsx.
private struct CheckinDialog: View {
    let pack: ConditionPackDef
    /// Throws when DossierMD refused the check-in; the dialog then stays open with the answers.
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let isPresented: Binding<Bool>?
    let onDismiss: () -> Void
    let onSave: @MainActor (WriteSnapshot) async throws -> QuickLogOutcome
    let onSaved: (WriteSnapshot, QuickLogOutcome) -> Void

    @State private var scaleVals: [String: Int] = [:]
    @State private var toggles: [String: Bool] = [:]
    // Held in the session's CreateSubmitStore: a person switch hides an
    // unresolved attempt and returning restores it with the same key; the session boundary erases it.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var submitRow: String { "" }
    private var submit: CreateSubmit {
        get { submitStore[writeOwner, row: submitRow] }
        nonmutating set { submitStore[writeOwner, row: submitRow] = newValue }
    }
    @State private var leaving = false

    private func dispatch(_ proposal: WriteSnapshot) {
        guard formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in try await onSave(snapshot) }
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: submitRow, attempt: attempt, result) else { return }
            if let outcome = result.outcome { scaleVals = [:]; toggles = [:]; onSaved(frozen, outcome) }
        }
    }
    /// A restored attempt (its person shown again, or the form reopened) shows exactly what was sent.
    private func reseed(from snapshot: WriteSnapshot) -> Bool {
        guard let sent = try? snapshot.decoded(DailyCheckinCreate.self) else { return false }
        scaleVals = sent.stress.map { ["stress": $0] } ?? [:]; toggles = sent.toggles
        return true
    }
    private func close() {
        guard !submit.saving else { return }
        if submit.snapshot != nil { leaving = true } else { onDismiss() }
    }

    var body: some View {
        let scales = pack.checkin_fields.filter { $0.kind == "scale" }
        let toggleFields = pack.checkin_fields.filter { $0.kind == "toggle" }
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        ForEach(scales, id: \.key) { f in
                            ScaleField(label: f.label, value: scaleVals[f.key]) { scaleVals[f.key] = $0 }
                        }
                        ForEach(toggleFields, id: \.key) { f in
                            ToggleRow(label: f.label, checked: toggles[f.key] == true) {
                                toggles[f.key] = $0
                            }
                        }

                    }
                    .padding(16)
                    .disabled(submit.editsLocked)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Today's check-in")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: close).disabled(submit.saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        let body = DailyCheckinCreate(
                            member_id: writeOwner.subjectId,
                            logged_on: today(),
                            stress: scaleVals["stress"],
                            toggles: toggles
                        )
                        guard !submit.editsLocked else { return }
                        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
                        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this entry.")) }
                    }
                    .fontWeight(.semibold)
                    .disabled(submit.editsLocked)
                }
            }
        }
        .safeAreaInset(edge: .bottom) {
            FormActionMessage(error: submit.error,
                onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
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
            scaleVals = [:]; toggles = [:]
        }, onAppearRestored: { _ = reseed(from: $0) })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            scaleVals = [:]; toggles = [:]; isPresented?.wrappedValue = false
        }
        .presentationDetents([.medium, .large])
    }
}

private struct ScaleField: View {
    let label: String
    let value: Int?
    let onChange: (Int) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(label).font(.subheadline).fontWeight(.medium)
            HStack(spacing: 6) {
                ForEach(1...5, id: \.self) { n in
                    Chip(label: "\(n)", selected: value == n) { onChange(n) }
                }
            }
        }
    }
}

/// Current instant as ISO-8601 UTC (Kotlin `java.time.Instant.now().toString()` parity).
private func nowInstant() -> String {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    return f.string(from: Date())
}


// MARK: - tile bodies

/// Glucose tile: time in range, GMI, CV and the AGP from RAW readings over at most `rawTirDays`
/// (time in range integrates between readings — never from buckets).
struct HubGlucosePanel: View {
    let ctx: HubTileContext

    @ObservedObject private var refresh = HubsRefresh.shared
    @ObservedObject private var offlineState = OfflineState.shared
    @State private var points: LoadState<[MeasurementOut]> = .loading
    @State private var retry = 0

    var body: some View {
        // The hub answer's own zone; without a usable one, the account/device zone — never UTC.
        // TWIN: Android HubGlucosePanel.
        let zone = ctx.tz.flatMap { TimeZone(identifier: $0) } ?? displayZone()
        let dates = ctx.resolvedWindow.map { hubWindowDates($0, zone.identifier) }
        let selected = dates.map { TimeRangeSel(preset: "custom", start: $0.start, end: $0.end) } ?? ctx.window
        let window = clampMeasurementWindow(measurementFetchBounds(selected, zone: zone), maxDays: rawTirDays)
        let start = window.startDate
        let bounds = (end: window.endDate, tz: window.tz)
        // Nil when the hub answer's instants can't be read: the load below then fails its read
        // instead of trapping (twin: Android OffsetDateTime.parse throws inside its load).
        let requestStart: String? = {
            guard let resolved = ctx.resolvedWindow else { return window.start }
            guard let at = measurementInstant(resolved.start) else { return nil }
            return at >= window.startInstant ? resolved.start : window.start
        }()
        let requestEnd: String? = ctx.resolvedWindow.map { measurementExclusiveEnd($0.end) } ?? window.end
        Group {
        if offlineState.offline {
            MutedText("Individual glucose analytics need a connection.")
        } else {
        ListState(
            state: points,
            empty: "",
            onRetry: { retry += 1 },
            emptyContent: { SectionCard(tileKindLabel("glucose")) { MutedText("No glucose readings in this window yet.") } }
        ) { list in
            GlucoseAnalyticsCard(
                points: list.sorted { $0.measured_at < $1.measured_at },
                controlledWindow: TimeRangeSel(preset: "custom", start: start, end: bounds.end),
                windowNote: "Individual readings since \(fmtDate(start)) — time in range needs every " +
                    "reading, so it looks back at most \(rawTirDays) days."
            )
        }
        }
        }
        .loadTask(id: ("\(ctx.familyId)|\(ctx.memberId)|\(requestStart ?? "")|\(requestEnd ?? "")|\(window.tz)|\(refresh.data)|\(offlineState.offline)|\(retry)|hub-glucose") + "|\(displayZone().identifier)", into: $points) {
            let offline = await MainActor.run { OfflineState.shared.offline }
            guard !offline else { throw URLError(.notConnectedToInternet) }
            guard let requestStart, let requestEnd else { throw MeasurementWindowError() }
            let rows = try await ctx.repo.rawApi.measurements(
                ctx.familyId, memberId: ctx.memberId, metricType: "blood_glucose",
                start: requestStart, end: requestEnd, tz: window.tz
            )
            return rows.filter { inMeasurementWindow($0.measured_at, requestStart, requestEnd) }
        }
    }
}

/// Adherence tile: one intake heatmap per item over the resolved window (the same levels as the
/// Supplements history dialog — `intakeLevelOf`).
struct HubAdherenceBody: View {
    let supplements: [SupplementOut]
    let intakes: [SupplementIntakeOut]
    let window: ResolvedWindow
    let tz: String

    var body: some View {
        if supplements.isEmpty {
            // TWIN: Android HubAdherenceBody, web GlanceTileBodies.AdherenceTileBody (also viewer).
            MutedText("No schedule to measure against")
        } else {
            let zone = TimeZone(identifier: tz) ?? TimeZone(secondsFromGMT: 0)!
            let today = isoDate(Date(), in: zone)
            let dates = hubWindowDates(window, tz)
            let start = dates.start
            let end = dates.end
            VStack(alignment: .leading, spacing: 10) {
                ForEach(supplements) { s in
                    let own = intakes.filter { $0.supplement_id == s.id }
                    Text(s.name).font(.body).fontWeight(.medium)
                    IntakeHeatmap(supplement: s, intakes: own, windowStart: start, today: end, statusToday: today)
                        .accessibilityLabel(adherenceSummary(s, own, start, end, today))
                }
            }
        }
    }

    /// "Metformin: 25 full and 3 incomplete days" — the heatmap's text alternative.
    private func adherenceSummary(_ s: SupplementOut, _ own: [SupplementIntakeOut], _ start: String, _ end: String, _ today: String) -> String {
        let levelOf = intakeLevelOf(s, own, today)
        var full = 0
        var incomplete = 0
        if var d = LocalDate.parse(start), let end = LocalDate.parse(end) {
            while d <= end {
                let lvl = levelOf(d.description)
                if lvl == 2 { full += 1 } else if lvl == 1 { incomplete += 1 }
                d = d.plusDays(1)
            }
        }
        return "\(s.name): \(full) full and \(incomplete) incomplete days"
    }
}

/// Mood tile: average mood + what goes with brighter or harder days — the journal's own insight
/// math over mood + tags (journal TEXT never reaches a hub payload).
struct HubMoodBody: View {
    let points: [MoodPoint]

    var body: some View {
        let annotated = points.map { p in
            EntryFactors(mood: p.mood, factors: p.tags.map { FactorRef(key: "tag:\($0)", label: $0, kind: "tag") })
        }
        let impacts = moodInsights(annotated).filter { abs($0.delta) >= 0.25 }
        MoodInsightsBody(
            avg: averageMood(points.map(\.mood)),
            ratedDays: points.filter { $0.mood != nil }.count,
            brighter: Array(impacts.filter { $0.delta > 0 }.prefix(4)),
            harder: Array(impacts.filter { $0.delta < 0 }.prefix(4))
        )
    }
}

struct HubAppointmentsBody: View {
    let events: [EventOut]

    var body: some View {
        let upcoming = events.filter { !isReminderEvent($0) }.sorted { $0.scheduled_for < $1.scheduled_for }
        if upcoming.isEmpty {
            MutedText("Nothing booked in this period.")
        } else {
            ForEach(upcoming) { e in
                VStack(alignment: .leading, spacing: 2) {
                    Text(e.title).font(.body).fontWeight(.medium)
                    MutedText([fmtDate(e.scheduled_for), eventTimeLabel(e)].compactMap { $0 }.joined(separator: " · "))
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.vertical, 4)
                Divider().overlay(Color.brandBorder)
            }
        }
    }
}

struct HubEpisodesBody: View {
    let ctx: HubTileContext
    let kinds: [String]

    @ObservedObject private var refresh = HubsRefresh.shared
    @ObservedObject private var connection = OfflineState.shared
    @StateObject private var captures = PendingCaptures()
    @State private var projection = PendingProjection<EpisodeOut>()
    @State private var episodes: LoadState<[EpisodeOut]> = .loading
    @State private var readScope: String?
    @State private var retry = 0

    var body: some View {
        let bounds = hubRequestBounds(ctx.window, ctx.tz ?? "UTC")
        let scope = "\(ctx.session.me.id)|\(ctx.familyId)|\(ctx.memberId)|\(bounds.start ?? "")|\(bounds.end)"
        let read = scopedRead(episodes, readScope: readScope, owner: scope)
        let captureRead = captures.current(ctx.repo)
        let awaiting = !projectCapturedRows([], captureRead.writes.filter { $0.willReplay }, ctx.familyId, ctx.memberId, "episode", EpisodeOut.self).isEmpty
        let saved = projection.baseline(read.value, !captureRead.ready || (!OfflineState.shared.shortCircuit && awaiting), failed: read.error != nil, scope: scope)
        let pending = projection.update(captureRead.writes, Set((saved ?? []).map(\.id)), scope: scope)
        let rows = projectCapturedRows(saved ?? [], pending, ctx.familyId, ctx.memberId, "episode", EpisodeOut.self, includeRefused: true).filter {
            (bounds.start == nil || hubInstantMs($0.started_at) >= hubInstantMs(bounds.start!)) && hubInstantMs($0.started_at) <= hubInstantMs(bounds.end)
        }
        let displayed: LoadState<[EpisodeOut]> = saved != nil || !rows.isEmpty ? .loaded(rows) : read
        VStack(alignment: .leading, spacing: 4) {
            // Rows held from an earlier read or this device's queue stay under the failure.
            if read.error != nil && displayed.error == nil { SectionReadError("episodes") { retry += 1 } }
            ListState(state: displayed, empty: "", onRetry: { retry += 1 }, emptyContent: { MutedText("No episodes in this window.") }) { list in
                let relevant = list.filter { kinds.isEmpty || kinds.contains($0.kind) }.sorted { $0.started_at > $1.started_at }
                if relevant.isEmpty { MutedText("No episodes in this window.") }
                ForEach(Array(relevant.prefix(5))) { e in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(episodeKindLabel(e.kind)).font(.body).fontWeight(.medium)
                        MutedText([fmtInstant(hubInstantMs(e.started_at), in: TimeZone(identifier: ctx.tz ?? "UTC") ?? TimeZone(secondsFromGMT: 0)!), e.severity.map { "severity \($0)/10" }].compactMap { $0 }.joined(separator: " · "))
                        if let write = pending.first(where: { "pending:\($0.idempotencyKey)" == e.id }) {
                            Text(write.failureStatus != nil ? "Needs review" : "Queued")
                                .font(.caption).foregroundStyle(toneColor(write.failureStatus != nil ? .CLAY : .OCHRE))
                                .accessibilityAddTraits(.updatesFrequently)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 4)
                    Divider().overlay(Color.brandBorder)
                }
            }
            Button("All episodes") { ctx.nav.onOpenEpisodes(ctx.memberId) }
        }
        .observeCaptures(ctx.repo, captures, scope)
        .task(id: "\(scope)|\(refresh.data)|\(retry)|\(captures.confirmations)|\(connection.recoveryVersion)") {
            readScope = scope
            episodes = .loading
            if let settled = await LoadState<[EpisodeOut]>.bounded({
                try await ctx.repo.api.episodeHistory(ctx.familyId, memberId: ctx.memberId, start: bounds.start, end: bounds.end).completeOrThrow()
            }) { episodes = settled }
        }
    }
}

struct HubAssessmentsBody: View {
    let ctx: HubTileContext
    let questionnaireKey: String

    @ObservedObject private var refresh = HubsRefresh.shared
    @State private var assessments: LoadState<[AssessmentOut]> = .loading
    @State private var retry = 0

    var body: some View {
        let zone = TimeZone(identifier: ctx.tz ?? "UTC") ?? TimeZone(secondsFromGMT: 0)!
        let bounds = rangeBounds(ctx.window, today: isoDate(Date(), in: zone))
        VStack(alignment: .leading, spacing: 4) {
            ListState(
                state: assessments,
                empty: "",
                onRetry: { retry += 1 },
                emptyContent: { MutedText("Nothing taken yet — the \(questionnaireKey.uppercased()) fits this hub.") }
            ) { list in
                ForEach(Array(list.sorted { $0.taken_on > $1.taken_on }.prefix(5))) { a in
                    VStack(alignment: .leading, spacing: 2) {
                        Text("\(a.questionnaire_key.uppercased()) — \(a.score)/\(a.max_score)").font(.body).fontWeight(.medium)
                        MutedText([fmtDate(a.taken_on), a.interpretation].compactMap { $0 }.joined(separator: " · "))
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, 4)
                    Divider().overlay(Color.brandBorder)
                }
            }
            Button("Open assessments") { ctx.nav.onOpenAssessments(ctx.memberId) }
        }
        .loadTask(id: "\(ctx.familyId)|\(ctx.memberId)|\(questionnaireKey)|\(ctx.window)|\(refresh.data)|\(retry)|hub-assess", into: $assessments) {
            try await ctx.repo.api.assessments(ctx.familyId, memberId: ctx.memberId, questionnaireKey: questionnaireKey, start: bounds.start, end: bounds.end)
        }
    }
}

struct HubDocumentsBody: View {
    let ctx: HubTileContext

    @ObservedObject private var refresh = HubsRefresh.shared
    @State private var documents: LoadState<[DocumentOut]> = .loading
    @State private var retry = 0

    var body: some View {
        if !ctx.session.flag("documents") {
            EmptyView()
        } else if let recordId = ctx.recordId {
            ListState(state: documents, empty: "", onRetry: { retry += 1 }, emptyContent: { MutedText("No documents linked to this condition yet.") }) { list in
                let linked = list.filter { $0.linked_record_ids.contains(recordId) }
                if linked.isEmpty { MutedText("No documents linked to this condition yet.") }
                ForEach(Array(linked.prefix(6))) { d in
                    VStack(alignment: .leading, spacing: 2) {
                        Button(d.displayName) { ctx.nav.onOpenDocument(d.id) }
                        if let date = d.document_date { MutedText(fmtDate(date)) }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, 4)
                    Divider().overlay(Color.brandBorder)
                }
            }
            .loadTask(id: "\(ctx.familyId)|\(ctx.memberId)|\(recordId)|\(refresh.layout)|\(refresh.data)|\(retry)|hub-docs", session: ctx.session, flags: ["condition_hubs", "documents"], into: $documents) {
                guard ctx.familyId == ctx.session.activeFamilyId else { throw CancellationError() }
                return try await ctx.repo.api.documents(ctx.familyId, memberId: ctx.memberId)
            }
        } else {
            MutedText("Link this hub to a condition to show the documents linked to it.")
        }
    }
}

/// Screening tile: the Screening screen's coverage engine, scoped to this tile's keys.
struct HubScreeningBody: View {
    let ctx: HubTileContext
    let keys: [String]

    @State private var refresh = 0
    @ObservedObject private var hubsRefresh = HubsRefresh.shared
    @State private var draftRevisions: [String: Int] = [:]
    @State private var scheduling: ScreeningDef? = nil
    @State private var member: LoadState<MemberDto> = .loading
    @State private var events: LoadState<[EventOut]> = .loading

    var body: some View {
        let defs = SCREENINGS.filter { keys.contains($0.key) }
        VStack(alignment: .leading, spacing: 4) {
            if defs.isEmpty {
                MutedText("Choose which checks to follow in this tile's settings.")
            } else if member.error != nil || events.error != nil {
                SectionReadError("these checks") { refresh += 1 }
            } else if let m = member.value, let ev = events.value {
                let plan = screeningPlan(m, ev, [], today(), defs)
                // Someone who has died has past checks only: no gaps, and nothing recommended.
                let shown = m.is_deceased ? plan.filter { $0.state == .PAST } : plan
                ForEach(shown, id: \.def.key) { p in
                    ScreeningRowItem(p: p, editable: canEdit(ctx.session)) { scheduling = p.def }
                }
                if !m.is_deceased {
                    MutedText("Recommended checks for this condition — your local programme may differ.")
                } else if shown.isEmpty {
                    MutedText(NO_PAST_SCREENINGS)
                }
            } else {
                ProgressView().controlSize(.small)
            }
        }
        .loadTask(id: "\(ctx.familyId)|\(ctx.memberId)|\(refresh)|hub-scr-member", into: $member) {
            try await ctx.repo.api.member(ctx.familyId, ctx.memberId)
        }
        .loadTask(id: "\(ctx.familyId)|\(ctx.memberId)|\(refresh)|\(hubsRefresh.data)|hub-scr-events", into: $events) {
            try await ctx.repo.api.events(ctx.familyId, memberId: ctx.memberId, start: SCREENING_EVENTS_START)
        }
        .background {
            ForEach(defs, id: \.key) { def in
                ScheduleScreeningDialog(isPresented: Binding(get: { scheduling?.key == def.key }, set: { if !$0 && scheduling?.key == def.key { scheduling = nil } }), repo: ctx.repo, writeOwner: formWriteOwner(ctx.repo, ctx.familyId, ctx.memberId, "events"), def: def, onDismiss: { scheduling = nil }) { snapshot in
                    _ = try await ctx.repo.api.createEvent(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                    guard formWriteCurrent(snapshot, repo: ctx.repo) else { throw CancellationError() }
                    scheduling = nil
                    draftRevisions[def.key, default: 0] += 1
                    refresh += 1
                }
                .id("\(ctx.familyId)|\(ctx.memberId)|\(def.key)|\(draftRevisions[def.key, default: 0])")
            }
        }
    }
}

/// Medications tile: the chosen items, or every active, unfinished medication when none are chosen.
struct HubMedicationsBody: View {
    let ctx: HubTileContext
    let ids: [String]

    @ObservedObject private var suppRefresh = SupplementsRefresh.shared
    @ObservedObject private var hubsRefresh = HubsRefresh.shared
    @State private var meds: LoadState<[SupplementOut]> = .loading
    @State private var retry = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            ListState(state: meds, empty: "", onRetry: { retry += 1 }, emptyContent: { MutedText("No current medications.") }) { list in
                let shown = list.filter { s in ids.isEmpty ? (s.active && !s.course_complete) : ids.contains(s.id) }
                if shown.isEmpty { MutedText("No current medications.") }
                ForEach(shown) { s in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(s.name).font(.body).fontWeight(.medium)
                        MutedText(
                            [s.dose.map { d in "\(trim(d))\(s.dose_unit.map { " \($0)" } ?? "")" }, scheduleSummary(s)]
                                .compactMap { $0 }.joined(separator: " · ")
                        )
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, 4)
                    Divider().overlay(Color.brandBorder)
                }
            }
            Button("Open medications") { ctx.nav.onOpenMedications(ctx.memberId) }
        }
        .loadTask(id: "\(ctx.familyId)|\(ctx.memberId)|\(suppRefresh.version)|\(hubsRefresh.data)|\(ids)|\(retry)|hub-meds", into: $meds) {
            try await ctx.repo.api.supplements(ctx.familyId, memberId: ctx.memberId, includeInactive: !ids.isEmpty, kind: "medication")
        }
    }
}
