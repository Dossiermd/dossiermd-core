import SwiftUI
import UniformTypeIdentifiers

// Port of the Exercise hub in android ui/ExerciseScreen.kt (the screen half — the summary/analytics
// cards + workout twin-math live in ExerciseCards.swift; the session editor in WorkoutEditor.swift;
// the GPS-route renderers in RouteMap.swift; the body heat map in MuscleBodyMap.swift). Exercise is
// a nav HUB: one component + a `view` prop routes each activity family to its own sub-page
// (Overview / Strength / Cardio / Classes / Sport), filtering sessions & routines by `activityView`
// and composing only the relevant cards.
//
// Feed-first IA: (1) action row, (2) resume-draft banner, (3) today's sessions behind a
// compact day navigator, (4) the recent-workouts feed, (5) this-week ring, (6) analytics (never
// day-gated), (7) a collapsed "Manage" section (routines / plans / goal / copy-from-family).
// Performance numbers are Tier-1 — decrypted server-side.
//
// Parity note: Android's on-device GPS *recorder* card (foreground LocationManager service) is NOT
// ported — iOS is import + viewer only, like web (a recorded parity exception), so the
// PendingTrackStore retry flow has no iOS counterpart either.

struct ExerciseScreen: View {
    let repo: DossierMDRepository
    let session: Session
    // The nav-hub sub-page ("overview" or one activity family). Deep-links pass a memberId instead.
    var view: String? = nil
    var preselectMemberId: String? = nil

    @ObservedObject private var activePerson = ActivePerson.shared
    @ObservedObject private var offlineState = OfflineState.shared
    // Twin: Android ExerciseScreen.createOnly — connection changes must not remount an editor.
    @State private var createOnly = OfflineState.shared.offline

    @State private var day = today()
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    // The shared range selector drives both the volume trend and how far back the workout fetch
    // reaches (presets → days; 1Y/All → 365; Custom → its span).
    @State private var trendRange = TimeRangeSel(preset: "30d")
    @State private var goalsOpen = false
    @State private var goalSaving = false
    @State private var goalError: String?
    @State private var addOpen = false
    @State private var liveMode = false // addOpen as an interactive (timed) session
    @State private var bookClassOpen = false
    @State private var bookClassOpenRevision = 0
    // Several-people class booking: the create keys already answered, so a retry after a partial
    // failure re-sends only the bookings with no answer (twin of Android ClassBookingDialog).
    @State private var bookedClassKeys: Set<String> = []
    // "Attended" (`event_resolve`): one key per class, minted by the Calendar's
    // `beginResolve` and kept by a failure so the retry replays instead of logging the class
    // twice; the key on the wire (one resolve at a time); and each class's failure line.
    @State private var attendWrites: [String: CreateSubmit] = [:]
    @State private var pendingClassEvents: [String: EventOut] = [:]
    @State private var createPlanOpen = false
    @State private var routeImportOpen = false
    @State private var importing = false
    // Each create here is one canonical keyed attempt — the training plan, the GPS
    // route import (its bytes read once) and a family member's routine copy. A lost answer keeps
    // the input locked with Retry of the same key and bytes. TWIN: Android ExerciseScreen
    // planWrite / RouteImportState / copyWrite; web ExercisePage createPlan / ImportRouteButton / copyRoutine.
    @State private var planSubmit = CreateSubmit()
    @State private var routeSubmit = CreateSubmit()
    @State private var routeReadError: String?
    @State private var copySubmit = CreateSubmit()
    @State private var copyConnection: String?
    @State private var datePickerOpen = false
    @State private var editor: WorkoutSessionOut? = nil // session being edited
    @State private var routineEdit: RoutineOut? = nil // routine being edited in place
    @State private var deleteSession: WorkoutSessionOut? = nil
    @State private var deleteRoutine: RoutineOut? = nil
    @State private var deletePlan: WorkoutPlanOut? = nil
    // Prefill for a new workout (from a routine "Start" or "Repeat last"); nil = blank.
    @State private var prefillEx: [WorkoutExerciseDto]? = nil
    @State private var prefillTitle = ""
    @State private var prefillActivity = "strength_training"
    // The routine the logger was started from ("Update routine <name>" offer).
    @State private var startedFromRoutine: RoutineOut? = nil
    // Persisted in-progress draft: offered as a "Resume workout?" banner; the
    // editor rehydrates from it when resumed. Bumped whenever the editor closes.
    @State private var draftTick = 0
    @State private var resumeDraft: WorkoutDraftData? = nil
    // Focus return for the three workout covers and three sheets. Each launcher is
    // captured BEFORE its presentation state changes; the host's onDismiss finishes after the
    // presentation has actually gone. A deleted session row falls back to the Exercise heading; a
    // routed quick-add "Workout" claims the shell's Add launch.
    @Environment(\.focusHandoff) private var focusHost
    @Environment(\.focusRoute) private var focusRoute
    @StateObject private var startAnchor = FocusAnchor()
    @StateObject private var logAnchor = FocusAnchor()
    @StateObject private var resumeAnchor = FocusAnchor()
    @StateObject private var goalAnchor = FocusAnchor()
    @StateObject private var bookClassAnchor = FocusAnchor()
    @StateObject private var planAnchor = FocusAnchor()
    @StateObject private var sessionAnchors = FocusAnchorSet()
    @StateObject private var routineAnchors = FocusAnchorSet()
    @StateObject private var addCover = FocusPresentation()
    @StateObject private var editCover = FocusPresentation()
    @StateObject private var routineCover = FocusPresentation()
    @StateObject private var goalSheet = FocusPresentation()
    @StateObject private var bookClassSheet = FocusPresentation()
    @StateObject private var planSheet = FocusPresentation()

    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var membersRetry = 0
    @State private var sessions: LoadState<[WorkoutSessionOut]> = .loading
    @State private var prSessions: LoadState<[WorkoutSessionOut]> = .loading
    /// Where the paged all-time history stopped: records and statistics wait for the end.
    @State private var prMore = HistoryContinuationState()
    @State private var goal: LoadState<WorkoutGoalOut> = .loading
    @State private var routines: LoadState<[RoutineOut]> = .loading
    @State private var plans: LoadState<[WorkoutPlanOut]> = .loading
    @State private var connections: LoadState<[ConnectionOut]> = .loading
    @State private var catalog: LoadState<[ExerciseCatalogItemOut]> = .loading
    @State private var classEvents: LoadState<[EventOut]> = .loading
    // ONE measurements fetch feeds both the wearables tiles and the HR-zone card.
    @State private var wearRows: LoadState<[MeasurementOut]> = .loading

    var body: some View {
        let fid = session.activeFamilyId
        let memberList = members.value ?? []
        // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
        let memberId = preselectMemberId ?? activePerson.memberId ?? session.selfMemberId ?? memberList.first?.id

        Group {
            if !session.flag("exercise") || (view == "classes" && !session.flag("exercise_classes")) {
                MutedText("This exercise view is hidden.")
            } else if let memberId, createOnly {
                if memberList.contains(where: { $0.id == memberId && $0.linked_unit_name == nil }) {
                    OfflineWorkoutEntry(repo: repo, session: session, memberId: memberId, view: view ?? "overview",
                        onShowHistory: { createOnly = false })
                        .id("\(session.me.id)|\(fid)|\(memberId)")
                } else { MutedText("Loading your exercise profile…") }
            } else if let memberId {
                content(fid: fid, memberId: memberId, memberList: memberList)
            } else {
                ScreenColumn("Exercise") {
                    ListState(state: members, empty: "Add a person first.", onRetry: { membersRetry += 1 }) { (_: [MemberDto]) in
                        CenteredLoader()
                    }
                }
            }
        }
        .loadTask(id: "\(fid)|\(membersRetry)", into: $members) { [repo] in try await repo.api.members(fid) }
        .onChange(of: fid) { _, _ in clearClassAttempts() }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in clearClassAttempts() }
    }

    private func clearClassAttempts() {
        attendWrites.removeAll(); pendingClassEvents.removeAll(); bookedClassKeys.removeAll()
        bookClassOpen = false; bookClassOpenRevision += 1
    }

    // MARK: - main content

    private func content(fid: String, memberId: String, memberList: [MemberDto]) -> some View {
        let currentView = view ?? "overview"
        let isOverview = currentView == "overview"
        let showStrengthCards = isOverview || currentView == "strength"
        let viewLabel = EXERCISE_VIEWS.first { $0.0 == currentView }?.1 ?? "Exercise"
        let editable = canEdit(session)
        let trendDays = trendDaysFor(trendRange)
        let trendStart = addDaysW(day, -Int64(trendDays - 1))
        let defaultActivity = defaultActivityForView(currentView)
        let wearableDay = today()
        let wearableStart = addDaysW(wearableDay,-89)
        let wearableWindow = measurementFetchBounds(TimeRangeSel(preset: "custom", start: wearableStart, end: wearableDay))

        // Scope to this sub-page's activity family (overview = all). Everything below reads `window`.
        let rawWindow = sessions.value ?? []
        let window = isOverview ? rawWindow : rawWindow.filter { activityView($0.activity_type) == currentView }
        let daySessions = window.filter { $0.performed_on == day }
        // Personal-record / consistency boards need the FULL history (a separate all-time fetch).
        let prAll = prSessions.value ?? []
        let prWindow = isOverview ? prAll : prAll.filter { activityView($0.activity_type) == currentView }
        let allRoutines = routines.value ?? []
        let viewRoutines = isOverview ? allRoutines : allRoutines.filter { activityView($0.activity_type) == currentView }
        // Booked classes live on the shared calendar (event_type="class").
        let upcoming = (classEvents.value ?? [])
            .filter { $0.event_type == "class" && $0.status == "scheduled" && $0.scheduled_for >= today() }
            .sorted { $0.scheduled_for < $1.scheduled_for }
        // In-progress draft on disk → "Resume workout in progress?" banner. Reloaded
        // whenever the editor closes (draftTick bump; save / discard clears the store).
        let savedDraft = draftTick >= 0 && !addOpen
            ? WorkoutDraftStore.load().flatMap { $0.familyId == fid && $0.memberId == memberId &&
                ($0.ownerUserId == nil || $0.ownerUserId == session.me.id) ? $0 : nil }
            : nil
        // Weekly-ring before→after in the finish summary. Computed over the
        // VIEW-SCOPED ALL-TIME set — the windowed fetch ends at the navigated `day`, so it can
        // exclude the current week entirely after stepping the day picker into the past.
        let weekMinutesBefore = prWindow.filter { $0.performed_on >= startOfWeekW(today()) }
            .reduce(0.0) { $0 + sessionMinutes($1) }
        let weekMinutesTarget = (goal.value?.weekly_active_minutes_target) ?? 150

        let c = ExContext(
            fid: fid, memberId: memberId, memberList: memberList,
            currentView: currentView, isOverview: isOverview, showStrengthCards: showStrengthCards,
            editable: editable, trendDays: trendDays,
            window: window, daySessions: daySessions, prAll: prAll, prWindow: prWindow,
            goal: goal.value, allRoutines: allRoutines, viewRoutines: viewRoutines,
            catalog: catalog.value ?? [], connections: connections.value ?? [],
            upcoming: upcoming, defaultActivity: defaultActivity, savedDraft: savedDraft
        )

        return ScreenColumn(isOverview ? "Exercise" : viewLabel) {
            PendingWorkouts(repo: repo, familyId: fid, memberId: memberId, editable: editable)
                .id("\(session.me.id)|\(fid)|\(memberId)")
            if offlineState.offline {
                MutedText("Changing saved workouts, routes, routines, goals and class bookings needs a connection. You can still log new workouts.")
            }
            // Feed-first IA.
            actionButtons(c)
            resumeDraftBanner(c)
            dayStepper()
            daySessionsList(c)
            if prMore.complete { RecentWorkoutsCard(window: c.window, history: c.prWindow) { picked in day = picked } }
            WeekSummaryCard(window: c.window, goal: c.goal, view: c.currentView)
            analytics(c)
            manageSection(c)
        }
        .actionWriteErrors(actions)
        .consumeQuickAdd("workout") { openFreshEditor(liveSession: false, exActivity: defaultActivity, from: nil) }
        .loadTask(id: "\(fid)|\(memberId)|\(day)|\(trendDays)|\(refresh)", into: $sessions) { [repo] in
            // The trend window's volume/day cards are sums: the whole window or a failed read.
            try await repo.api.workoutSessionHistory(fid, memberId: memberId, start: trendStart, end: day).completeOrThrow()
        }
        .loadTask(id: "\(memberId)|\(refresh)|pr", into: $prSessions) { [repo] in
            // Every page up to the collector's budget; the rest behind "Load more".
            let window = try await repo.api.workoutSessionHistory(fid, memberId: memberId, start: "1900-01-01", end: today())
            await MainActor.run { if !Task.isCancelled { prMore = HistoryContinuationState(window) } }
            return window.items
        }
        .loadTask(id: "\(memberId)|\(refresh)", into: $goal) { [repo] in
            try await repo.api.workoutGoal(fid, memberId: memberId)
        }
        .loadTask(id: "\(fid)|\(refresh)|routines", into: $routines) { [repo] in try await repo.api.workoutRoutines(fid) }
        .loadTask(id: "\(fid)|\(refresh)|plans", into: $plans) { [repo] in try await repo.api.workoutPlans(fid) }
        .loadTask(id: "\(fid)|\(refresh)|conn", into: $connections) { [repo] in try await repo.api.connections(fid) }
        .loadTask(id: fid, into: $catalog) { [repo] in try await repo.api.exerciseCatalog(fid, q: "").items }
        .loadTask(id: "\(memberId)|\(refresh)|\(currentView)", into: $classEvents) { [repo] in
            if currentView == "classes" { return try await repo.api.events(fid, memberId: memberId) }
            return []
        }
        .loadTask(id: "\(session.me.id)|\(fid)|\(memberId)|\(wearableWindow.start)|\(wearableWindow.end)|\(wearableWindow.tz)|\(currentView)|\(refresh)|wearhr", into: $wearRows) { [repo] in
            if isOverview || currentView == "cardio" {
                return try await repo.rawApi.measurements(fid, memberId: memberId, start: wearableWindow.start, end: wearableWindow.end, tz: wearableWindow.tz)
            }
            return []
        }
        .sheet(isPresented: $goalsOpen, onDismiss: { focusHost?.dismissed(goalSheet) }) {
            if let g = goal.value {
                ExerciseGoalDialog(goal: g, onDismiss: { if !goalSaving { goalsOpen = false } }, onSave: { upd in
                    guard !offlineState.offline, !goalSaving else { return }
                    goalSaving = true
                    goalError = nil
                    Task { @MainActor in
                        let failure = await runFormWrite(key: "workout-goal", failure: "Could not save your goal. Your changes are still here. Try again.") { _ in
                            _ = try await repo.api.setWorkoutGoal(fid, memberId: memberId, upd)
                        }
                        goalSaving = false
                        goalError = failure
                        if failure == nil { goalsOpen = false; refresh += 1 }
                    }
                }, saving: goalSaving, error: goalError)
                .focusPresented(goalSheet)
            }
        }
        // The logger is a FULL-SCREEN surface — closing while dirty confirms inside.
        .fullScreenCover(isPresented: $addOpen, onDismiss: { focusHost?.dismissed(addCover) }) {
            AddWorkoutDialog(
                repo: repo,
                familyId: fid,
                memberId: resumeDraft?.memberId ?? memberId,
                day: resumeDraft?.day ?? day,
                existing: nil,
                priorSessions: c.window,
                prefill: prefillEx,
                prefillTitle: prefillTitle,
                prefillActivity: prefillActivity,
                live: resumeDraft?.live ?? liveMode,
                initialDraft: resumeDraft,
                startedFromRoutine: startedFromRoutine,
                weekMinutesBefore: weekMinutesBefore,
                weekMinutesTarget: weekMinutesTarget,
                onDismiss: { addOpen = false; resumeDraft = nil; draftTick += 1 },
                onSaved: { addOpen = false; resumeDraft = nil; draftTick += 1; if !offlineState.offline { refresh += 1 } },
                onRoutineSaved: { refresh += 1 }
            )
            .focusPresented(addCover)
        }
        .fullScreenCover(item: $editor, onDismiss: { focusHost?.dismissed(editCover) }) { s in
            AddWorkoutDialog(
                repo: repo, familyId: fid, memberId: memberId, day: s.performed_on,
                existing: s, priorSessions: c.window.filter { $0.id != s.id },
                weekMinutesBefore: weekMinutesBefore,
                weekMinutesTarget: weekMinutesTarget,
                onDismiss: { editor = nil },
                onSaved: { editor = nil; refresh += 1 },
                onRoutineSaved: { refresh += 1 }
            )
            .focusPresented(editCover)
        }
        // Routine-edit mode: the same editor, prefilled from the routine; its
        // primary action replaces the routine's contents instead of logging a session.
        .fullScreenCover(item: $routineEdit, onDismiss: { focusHost?.dismissed(routineCover) }) { r in
            AddWorkoutDialog(
                repo: repo, familyId: fid, memberId: memberId, day: day,
                existing: nil, priorSessions: c.window,
                prefill: routineToExercises(r),
                prefillTitle: r.name,
                prefillActivity: r.activity_type,
                routineEdit: r,
                onDismiss: { routineEdit = nil },
                onSaved: { routineEdit = nil; refresh += 1 },
                onRoutineSaved: { refresh += 1 }
            )
            .focusPresented(routineCover)
        }
        .background {
            AddEventDialog(
                members: c.memberList,
                defaultMemberId: memberId,
                onDismiss: { bookClassOpen = false },
                onSave: { create, key in
                    _ = try await repo.api.createEvent(fid, idempotencyKey: key, bodyJson: try formWriteBody(create))
                    try formWriteCheckCurrent(repo)
                    bookClassOpen = false; refresh += 1
                },
                defaultType: "class",
                allowMultipleMembers: true,
                // Book the class for each selected person — one independent event + reminder each,
                // under that person's own key. A failure stops here and keeps the sheet open; the
                // retry skips the bookings already answered.
                onSaveMembers: { keys, base in
                    do {
                        for (id, key) in keys where !bookedClassKeys.contains(key) {
                            var b = base; b.member_id = id
                            _ = try await repo.api.createEvent(fid, idempotencyKey: key, bodyJson: try formWriteBody(b))
                            try formWriteCheckCurrent(repo)
                            bookedClassKeys.insert(key)
                        }
                    } catch {
                        refresh += 1 // the bookings that did land show on the list behind the sheet
                        throw error
                    }
                    refresh += 1
                },
                writeOwner: formWriteOwner(repo, fid, memberId, "events", userId: session.me.id),
                isPresented: $bookClassOpen,
                onAcknowledged: { bookClassOpenRevision += 1; bookedClassKeys.removeAll() }, tokens: repo.tokens)
            // The dialog presents itself (formPresentation); its sheet's onDismiss is this.
            .focusPresented(bookClassSheet)
            .environment(\.formSheetOnDismiss, { focusHost?.dismissed(bookClassSheet) })
            .id("\(session.me.id)|\(fid)|bookClassOpen|\(bookClassOpenRevision)")
        }
        .sheet(isPresented: $createPlanOpen, onDismiss: { focusHost?.dismissed(planSheet) }) {
            CreatePlanDialog(
                routines: routines.value ?? [],
                submit: $planSubmit,
                onDismiss: {
                    // A send still on the wire becomes UNKNOWN (the canonical in-flight rule).
                    planSubmit.parkForPersonSwitch()
                    createPlanOpen = false
                },
                onCreate: { body in
                    let proposal = body.flatMap { try? formWriteSnapshot($0, owner: formWriteOwner(repo, fid, memberId, "workout-plans"), submit: planSubmit) }
                        ?? planSubmit.snapshot
                    guard let proposal, let frozen = planSubmit.begin(snapshot: proposal) else { return }
                    let attempt = planSubmit.attempt
                    Task { @MainActor in
                        let result = await runFormWrite(snapshot: frozen) { [repo] snapshot in
                            _ = try await repo.api.createWorkoutPlan(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                            return .SYNCED
                        }
                        guard planSubmit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
                        if result.outcome != nil && result.error == nil { createPlanOpen = false; refresh += 1 }
                    }
                }
            )
            .focusPresented(planSheet)
        }
        .fileImporter(isPresented: $routeImportOpen, allowedContentTypes: [.item]) { result in
            guard case .success(let url) = result, !routeSubmit.editsLocked else { return }
            importing = true
            routeReadError = nil
            Task { @MainActor in
                // The file is read ONCE into the frozen attempt; Retry resends these bytes.
                let part = try? await Task.detached(priority: .userInitiated) { try readUploadPart(url, field: "file") }.value
                importing = false
                guard let part, let body = try? JSONEncoder().encode(["member_id": memberId]) else {
                    routeReadError = "Could not read this route file. Choose it again."
                    return
                }
                routeSubmit.clear()
                dispatchRoute(WriteSnapshot(owner: formWriteOwner(repo, fid, memberId, "workout-sessions/import"),
                    bodyJson: String(decoding: body, as: UTF8.self), key: routeSubmit.key,
                    capturedAtEpochMs: RetryClock.system.wallMs(), upload: WriteUpload(parts: [part])))
            }
        }
        .alert("Delete workout", isPresented: presenting($deleteSession), presenting: deleteSession) { s in
            Button("Delete", role: .destructive) {
                actions.run("workout|\(s.id)", "Could not delete workout. Try again.", deleting: true) {
                    try await repo.api.deleteWorkout(fid, s.id)
                } onDone: { refresh += 1 }
            }
            Button("Cancel", role: .cancel) {}
        } message: { s in
            Text("Delete \"\(s.title ?? activityLabelW(s.activity_type))\"?")
        }
        .alert("Delete routine", isPresented: presenting($deleteRoutine), presenting: deleteRoutine) { r in
            Button("Delete", role: .destructive) {
                actions.run("routine|\(r.id)", "Could not delete routine. Try again.", deleting: true) {
                    try await repo.api.deleteRoutine(fid, r.id)
                } onDone: { refresh += 1 }
            }
            Button("Cancel", role: .cancel) {}
        } message: { r in
            Text("Delete the routine \"\(r.name)\"? Logged workouts stay.")
        }
        .alert("Delete plan", isPresented: presenting($deletePlan), presenting: deletePlan) { p in
            Button("Delete", role: .destructive) {
                actions.run("plan|\(p.id)", "Could not delete plan. Try again.", deleting: true) {
                    try await repo.api.deleteWorkoutPlan(fid, p.id)
                } onDone: { refresh += 1 }
            }
            Button("Cancel", role: .cancel) {}
        } message: { p in
            Text("Delete the plan \"\(p.name)\"? Routines and logged workouts stay.")
        }
    }

    // MARK: - section builders

    /// (1) The action row: Start (filled), Log + the cardio-only route import.
    @ViewBuilder
    private func actionButtons(_ c: ExContext) -> some View {
        if c.editable {
            Button { openFreshEditor(liveSession: true, exActivity: c.defaultActivity, from: startAnchor) } label: {
                Text(c.currentView == "classes" ? "Start class" : "Start workout").frame(maxWidth: .infinity)
            }
            .buttonStyle(.brandProminent)
            .focusReturnTarget(startAnchor)
            HStack(spacing: 8) {
                Button { openFreshEditor(liveSession: false, exActivity: c.defaultActivity, from: logAnchor) } label: {
                    Text(c.currentView == "classes" ? "Log class" : "Log").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .focusReturnTarget(logAnchor)
                .accessibilityIdentifier("workout-log")
                // GPS route import is cardio-only (a view-specific extra on the action row).
                if c.isOverview || c.currentView == "cardio" {
                    Button { routeImportOpen = true } label: {
                        Text(importing || routeSubmit.saving ? "Importing route…" : "Import route").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .disabled(importing || routeSubmit.editsLocked || offlineState.offline)
                }
            }
            if let routeReadError {
                Text(routeReadError).font(.footnote).foregroundStyle(Color.brandDestructive)
            }
            FormActionMessage(error: routeSubmit.error.map { routeSubmit.phase == .FAILED ? "Could not import this route. \($0)" : $0 },
                onRetry: routeSubmit.canReplay ? { if let snapshot = routeSubmit.snapshot { dispatchRoute(snapshot) } } : nil,
                retryEnabled: !routeSubmit.saving, failureRevision: routeSubmit.failureRevision,
                onStartNewAfterReview: routeSubmit.phase == .PARKED ? { routeSubmit.startNewAfterReview() } : nil)
        }
    }

    /// Sends (or resends) the frozen route import: the same bytes under the same key, so the server
    /// replays the imported workout after a lost answer. TWIN: Android RouteImportState.retry.
    private func dispatchRoute(_ proposal: WriteSnapshot) {
        guard formWriteCurrent(proposal, repo: repo), let frozen = routeSubmit.begin(snapshot: proposal) else { return }
        let attempt = routeSubmit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { [repo] sending in
                guard let part = sending.upload?.parts.first else { throw LocalWriteRefusal(message: "Could not read this route file. Choose it again.") }
                _ = try await repo.api.importWorkoutRoute(sending.owner.familyId, sending.owner.subjectId, idempotencyKey: sending.key,
                    MultipartPart(name: part.fieldName, filename: part.filename, contentType: part.contentType, data: part.bytes))
                return .SYNCED
            }
            guard routeSubmit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil { refresh += 1 }
        }
    }

    /// Sends (or resends) one family member's routine copy under its frozen key; the server replays
    /// the destination routine after a lost answer. TWIN: Android ExerciseScreen copyWrite.
    private func dispatchCopy(_ proposal: WriteSnapshot, connection: String) {
        guard formWriteCurrent(proposal, repo: repo), let frozen = copySubmit.begin(snapshot: proposal) else { return }
        let attempt = copySubmit.attempt
        copyConnection = connection
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { [repo] sending in
                _ = try await repo.api.copyRoutine(connection, familyId: sending.owner.familyId, idempotencyKey: sending.key, bodyJson: sending.bodyJson)
                return .SYNCED
            }
            guard copySubmit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil { copyConnection = nil; refresh += 1 }
        }
    }

    /// (2) Unfinished draft found on disk → offer to resume it. Shown until the
    /// draft is saved or explicitly discarded.
    @ViewBuilder
    private func resumeDraftBanner(_ c: ExContext) -> some View {
        if c.editable, !addOpen, let savedDraft = c.savedDraft {
            SectionCard("Workout in progress") {
                MutedText(
                    savedDraft.live
                        ? "You have an unfinished live workout — resume where you left off."
                        : "You have an unsaved workout log."
                )
                HStack(spacing: 8) {
                    Button {
                        resumeDraft = savedDraft
                        prefillEx = nil
                        prefillTitle = ""
                        prefillActivity = savedDraft.activity
                        startedFromRoutine = nil
                        liveMode = savedDraft.live
                        focusHost?.open(addCover, from: resumeAnchor.target, route: focusRoute)
                        addOpen = true
                    } label: {
                        Text("Resume").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.brandProminent)
                    .focusReturnTarget(resumeAnchor)
                    Button {
                        WorkoutDraftStore.clear()
                        draftTick += 1
                    } label: {
                        Text("Discard").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                }
            }
        }
    }

    /// (3) A compact day navigator — the date field hides behind the calendar icon.
    @ViewBuilder
    private func dayStepper() -> some View {
        HStack {
            Button { day = addDaysW(day, -1) } label: { Text("‹ Prev") }
            Spacer(minLength: 0)
            Text(day == today() ? "Today" : fmtDate(day)).font(.headline).fontWeight(.semibold)
            Button { datePickerOpen.toggle() } label: {
                Image(systemName: "calendar")
            }
            .accessibilityLabel("Jump to a date")
            Spacer(minLength: 0)
            Button { day = addDaysW(day, 1) } label: { Text("Next ›") }.disabled(day >= today())
        }
        if datePickerOpen {
            DateField("Jump to date", value: day) { picked in
                if !picked.isEmpty {
                    day = picked
                    datePickerOpen = false
                }
            }
        }
        if day != today() {
            Button { day = today() } label: { Text("Jump to today") }
        }
    }

    @ViewBuilder
    private func daySessionsList(_ c: ExContext) -> some View {
        if c.daySessions.isEmpty {
            if c.window.isEmpty && c.prAll.isEmpty {
                // True first run — the page-level empty state.
                BlurredPreview(
                    title: "No workouts logged yet",
                    description: "Log a workout to start tracking your training — sessions, volume and progress appear like the preview behind this.",
                    sample: .LIST
                )
            } else {
                // Non-blocking: the feed + analytics below still render.
                MutedText(day == today() ? "Nothing logged today yet." : "No workout logged this day.")
            }
        } else {
            ForEach(c.daySessions) { s in
                SessionCard(
                    s: s, repo: repo, familyId: c.fid,
                    onEdit: c.editable ? {
                        focusHost?.open(editCover, from: sessionAnchors(s.id).target, route: focusRoute)
                        editor = s
                    } : nil,
                    onDelete: c.editable && !offlineState.offline ? { deleteSession = s } : nil,
                    editAnchor: sessionAnchors(s.id)
                )
            }
        }
    }

    /// (6) Analytics — rendered whenever ANY history exists in the window, never gated on the
    /// navigated day (each card self-hides when it has nothing to show).
    @ViewBuilder
    private func analytics(_ c: ExContext) -> some View {
        // All-time records and statistics are never computed from a prefix.
        let prComplete = prMore.complete
        if !prComplete {
            MutedText(HISTORY_TOTALS_INCOMPLETE)
            HistoryContinuation(rows: $prSessions, state: $prMore, idOf: { $0.id }) { [repo, fid = c.fid, memberId = c.memberId] cursor in
                try await repo.api.workoutSessionHistory(fid, memberId: memberId, start: "1900-01-01", end: today(), cursor: cursor)
            }
        }
        if c.showStrengthCards {
            MuscleSetsCard(sessions: c.window, catalog: c.catalog)
            // Training load (sRPE ACWR) reads the all-time set so the baseline gate is honest.
            if prComplete { TrainingLoadCard(sessions: c.prWindow) }
        }
        if c.isOverview && prComplete {
            // Consistency/streak is a full-history concept — feed the all-time set.
            TrainingCalendarCard(sessions: c.prAll, goal: c.goal)
        }
        if (c.isOverview || c.currentView == "cardio") && prComplete {
            // PRs are all-time bests — feed the full history, not the trend window.
            CardioPRCard(sessions: c.prWindow)
        }
        if c.currentView == "sport" {
            SportBreakdownCard(sessions: c.window)
        }
        if c.currentView == "classes" {
            ClassStatsCard(window: c.window)
            upcomingClassesSection(c)
        }
        if c.currentView != "classes" && c.currentView != "sport" && prComplete {
            ExerciseProgressCard(sessions: c.prWindow)
        }
        if c.showStrengthCards || c.currentView == "cardio" {
            VolumeTrendCard(window: c.window, day: day, trendDays: c.trendDays, range: trendRange, view: c.currentView) { trendRange = $0 }
        }
        if c.showStrengthCards {
            MuscleVolumeCard(sessions: c.window, catalog: c.catalog, days: c.trendDays)
        }
        if c.isOverview || c.currentView == "cardio" {
            let rows = wearRows.value ?? []
            WearablesCard(rows: rows)
            HrZonesCard(
                rows: rows,
                sessions: c.prAll,
                goal: c.goal,
                birthYear: c.memberList.first { $0.id == c.memberId }?.birth_year
            )
        }
    }

    /// (7) Manage — routines, plans, the weekly goal and copy-from-family, collapsed so the
    /// feed stays first.
    @ViewBuilder
    private func manageSection(_ c: ExContext) -> some View {
        if c.editable && !offlineState.offline {
            ExpandSection("Manage routines, plans & goal") {
                Button {
                    focusHost?.open(goalSheet, from: goalAnchor.target, route: focusRoute)
                    goalsOpen = true
                } label: { Text("Weekly goal").frame(maxWidth: .infinity) }
                    .buttonStyle(.bordered)
                    .focusReturnTarget(goalAnchor)
                RoutinesCard(
                    routines: c.viewRoutines,
                    lastSession: c.window.max { $0.performed_on < $1.performed_on },
                    onStartRoutine: { r in
                        openFreshEditor(
                            liveSession: true,
                            exs: routineToExercises(r),
                            exTitle: r.name,
                            exActivity: r.activity_type,
                            fromRoutine: r
                        )
                    },
                    onRepeatLast: { s in
                        openFreshEditor(
                            liveSession: true,
                            exs: sessionToExercisesW(s),
                            exTitle: s.title ?? "",
                            exActivity: s.activity_type
                        )
                    },
                    onEditRoutine: { r in
                        focusHost?.open(routineCover, from: routineAnchors(r.id).target, route: focusRoute)
                        routineEdit = r
                    },
                    onDeleteRoutine: { deleteRoutine = $0 },
                    onToggleShare: { r, v in
                        actions.run("share|\(r.id)", "Could not change routine sharing. Try again.") {
                            _ = try await repo.api.updateRoutine(c.fid, r.id, RoutineUpdate(shared: v, name: nil))
                        } onDone: { refresh += 1 }
                    },
                    editAnchors: routineAnchors
                )
                // Multi-day programs are a strength concept — Overview + Strength only.
                if c.showStrengthCards {
                    PlansCard(
                        plans: plans.value ?? [],
                        routines: c.allRoutines,
                        lastSession: c.window.max { $0.performed_on < $1.performed_on },
                        onStartDay: { r in
                            openFreshEditor(
                                liveSession: true,
                                exs: routineToExercises(r),
                                exTitle: r.name,
                                exActivity: r.activity_type,
                                fromRoutine: r
                            )
                        },
                        onCreate: {
                            focusHost?.open(planSheet, from: planAnchor.target, route: focusRoute)
                            createPlanOpen = true
                        },
                        onDeletePlan: { deletePlan = $0 },
                        createAnchor: planAnchor
                    )
                }
                // Self-hides unless an accepted connection exists.
                CopyFromFamilyCard(
                    repo: repo,
                    fid: c.fid,
                    connections: c.connections,
                    refreshKey: refresh,
                    locked: copySubmit.editsLocked,
                    busy: copySubmit.saving,
                    onCopy: { connId, routineId in
                        // One keyed attempt per copy: a definite refusal of an earlier copy is
                        // spent, so another Copy starts afresh.
                        guard !copySubmit.editsLocked else { return }
                        copySubmit.clear()
                        guard let proposal = try? formWriteSnapshot(RoutineCopy(routine_id: routineId),
                            owner: formWriteOwner(repo, c.fid, c.memberId, "connections/copy-routine"), submit: copySubmit) else { return }
                        dispatchCopy(proposal, connection: connId)
                    }
                )
                FormActionMessage(error: copySubmit.error,
                    onRetry: copySubmit.canRetry ? { if let snapshot = copySubmit.snapshot, let connection = copyConnection { dispatchCopy(snapshot, connection: connection) } } : nil,
                    retryEnabled: !copySubmit.saving, failureRevision: copySubmit.failureRevision,
                    onStartNewAfterReview: copySubmit.phase == .PARKED ? { copySubmit.startNewAfterReview() } : nil)
            }
        }
    }

    @ViewBuilder
    private func upcomingClassesSection(_ c: ExContext) -> some View {
        let shown = (c.upcoming.filter { pendingClassEvents[$0.id] == nil } + Array(pendingClassEvents.values))
            .filter { $0.member_id == c.memberId }
            .sorted { $0.scheduled_for < $1.scheduled_for }
        return SectionCard("Upcoming classes") {
            if c.editable && !offlineState.offline {
                Button {
                    focusHost?.open(bookClassSheet, from: bookClassAnchor.target, route: focusRoute)
                    bookClassOpen = true
                } label: { Text("Book a class").frame(maxWidth: .infinity) }
                    .buttonStyle(.bordered)
                    .focusReturnTarget(bookClassAnchor)
            }
            if shown.isEmpty {
                MutedText("No classes booked. Book one — you'll get a reminder, and it can repeat weekly.")
            } else {
                ForEach(shown) { e in
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(e.title).font(.subheadline).fontWeight(.medium)
                            MutedText([fmtDate(e.scheduled_for), e.location.flatMap { $0.isEmpty ? nil : $0 }].compactMap { $0 }.joined(separator: " · "))
                        }
                        Spacer(minLength: 0)
                        if c.editable && !offlineState.offline {
                            Button(attendWrites[e.id]?.saving == true ? "Saving…" : "Attended") {
                                attend(c.fid, e)
                            }
                            .disabled(attendWrites[e.id]?.editsLocked == true)
                        }
                    }
                    if let write = attendWrites[e.id] {
                        FormActionMessage(error: write.error,
                            onRetry: write.canRetry ? { if let snapshot = write.snapshot { dispatchAttend(snapshot) } } : nil,
                            retryEnabled: !write.saving, failureRevision: write.failureRevision,
                    onStartNewAfterReview: write.phase == .PARKED ? { attendWrites[e.id]?.startNewAfterReview(); pendingClassEvents[e.id] = nil; refresh += 1 } : nil)
                    }
                }
            }
        }
    }

    // MARK: - actions

    /// "Attended": the class's resolve under its own key (the Calendar's `beginResolve`, twin of
    /// Android ExerciseScreen's per-class `resolveKeys`). A failure is said under the row and keeps
    /// the key, so the retry replays; the key goes once the resolve has landed.
    private func attend(_ fid: String, _ e: EventOut) {
        do {
            pendingClassEvents[e.id] = e
            let owner = formWriteOwner(repo, fid, e.id, "events/\(e.id)/resolve", userId: session.me.id)
            dispatchAttend(try formWriteSnapshot(EventResolve(status: "completed", scheduled_for: e.scheduled_for), owner: owner, submit: attendWrites[e.id] ?? CreateSubmit()))
        } catch { }
    }
    private func dispatchAttend(_ proposal: WriteSnapshot) {
        let id = proposal.owner.subjectId
        var write = attendWrites[id] ?? CreateSubmit()
        let started = write.begin(snapshot: proposal)
        attendWrites[id] = write
        guard let frozen = started else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                _ = try await repo.api.resolveEvent(snapshot.owner.familyId, snapshot.owner.subjectId,
                    idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                return .SYNCED
            }
            guard attendWrites[id]?.snapshot == frozen, session.activeFamilyId == frozen.owner.familyId,
                  formWriteCurrent(frozen, repo: repo) else { return }
            attendWrites[id]?.end(outcome: result.outcome, error: result.error)
            if result.outcome != nil && result.error == nil { attendWrites[id] = nil; pendingClassEvents[id] = nil; refresh += 1 }
        }
    }

    /// EVERY explicit fresh open of the logger (Start / Log / quick-add / routine Start /
    /// Repeat last / plan day) goes through here. A fresh start must NEVER be hijacked by a
    /// stale on-disk draft — only the Resume banner resumes one — so the disk draft is
    /// cleared up-front.
    /// `from` is the control that opened it (Start / Log), captured before the cover's state changes;
    /// nil for a routed quick add, which claims the shell's Add launch, and for the
    /// routine/plan starts, whose final close falls back to the Exercise heading.
    private func openFreshEditor(
        liveSession: Bool,
        exs: [WorkoutExerciseDto]? = nil,
        exTitle: String = "",
        exActivity: String,
        fromRoutine: RoutineOut? = nil,
        from launcher: FocusAnchor? = nil
    ) {
        focusHost?.open(addCover, from: launcher?.target, route: focusRoute)
        prefillEx = exs
        prefillTitle = exTitle
        prefillActivity = exActivity
        startedFromRoutine = fromRoutine
        resumeDraft = nil
        liveMode = liveSession
        WorkoutDraftStore.clear()
        draftTick += 1
        addOpen = true
    }
}

/// Everything the section builders read, computed once per content() evaluation.
private struct ExContext {
    let fid: String
    let memberId: String
    let memberList: [MemberDto]
    let currentView: String
    let isOverview: Bool
    let showStrengthCards: Bool
    let editable: Bool
    let trendDays: Int
    let window: [WorkoutSessionOut]
    let daySessions: [WorkoutSessionOut]
    let prAll: [WorkoutSessionOut]
    let prWindow: [WorkoutSessionOut]
    let goal: WorkoutGoalOut?
    let allRoutines: [RoutineOut]
    let viewRoutines: [RoutineOut]
    let catalog: [ExerciseCatalogItemOut]
    let connections: [ConnectionOut]
    let upcoming: [EventOut]
    let defaultActivity: String
    let savedDraft: WorkoutDraftData?
}

/// A Binding<Bool> that mirrors "is this optional non-nil" and clears it on dismiss — for `.alert`.
private func presenting<T>(_ target: Binding<T?>) -> Binding<Bool> {
    Binding(get: { target.wrappedValue != nil }, set: { if !$0 { target.wrappedValue = nil } })
}

// MARK: - prefill helpers (twin of the Android routineToExercises / sessionToExercisesW)

private func routineToExercises(_ r: RoutineOut) -> [WorkoutExerciseDto] {
    r.exercises.map { ex in
        WorkoutExerciseDto(
            id: nil, catalog_item_id: ex.catalog_item_id, name: ex.name,
            measurement_type: ex.measurement_type, superset_group: ex.superset_group,
            rest_seconds: ex.rest_seconds, note: nil,
            sets: ex.sets.map {
                WorkoutSetDto(
                    id: nil, set_type: $0.set_type, completed: false,
                    weight: $0.weight, reps: $0.reps, distance_m: $0.distance_m,
                    duration_seconds: $0.duration_seconds, rpe: nil, rir: nil, note: nil
                )
            }
        )
    }
}

private func sessionToExercisesW(_ s: WorkoutSessionOut) -> [WorkoutExerciseDto] {
    s.exercises.map { ex in
        var e = ex
        e.sets = ex.sets.map { var st = $0; st.id = nil; st.completed = false; return st }
        return e
    }
}

// MARK: - wearables context (from synced measurements, not manual logs)

/// "From your wearables" — read-only context in the exercise hub, sourced from measurements a
/// watch / health app synced (source device|health_app), NOT manually logged. Twin of the web
/// ExercisePage WearablesCard. Renders nothing for a member with no wearable ever connected.
/// The parent fetches the measurement rows once and shares them with HrZonesCard.
struct WearablesCard: View {
    let rows: [MeasurementOut]

    var body: some View {
        // Only readings that genuinely came off a device / health app — that's what "wearable" means.
        let synced = rows.filter { $0.source == "device" || $0.source == "health_app" }
        if !synced.isEmpty {
            let day = today()
            let weekWindow = measurementFetchBounds(TimeRangeSel(preset: "custom", start: startOfWeekW(day), end: day))
            let week = synced.filter { measurementContains($0.measured_at, weekWindow) }
            let totals=wearableMeasurementTotals(week, TimeZone(identifier: weekWindow.tz) ?? displayZone())
            let steps=totals.steps
            let calories=totals.calories
            let avgHr=totals.averageHr.map { Int($0.rounded()) }
            let tiles: [(String, String)] = {
                var out: [(String, String)] = []
                if let steps { out.append(("Steps", String(Int(steps)))) }
                if let calories { out.append(("Active kcal", String(Int(calories)))) }
                if let avgHr { out.append(("Avg heart rate", "\(avgHr) bpm")) }
                return out
            }()
            let lastSync = synced.map { $0.measured_at }.max() ?? ""
            SectionCard("From your wearables") {
                if !tiles.isEmpty {
                    HStack(spacing: 8) {
                        ForEach(tiles, id: \.0) { label, value in
                            VStack(spacing: 2) {
                                Text(value).font(.subheadline).fontWeight(.semibold)
                                MutedText(label)
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 10)
                            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.brandBorder, lineWidth: 1))
                        }
                    }
                } else {
                    MutedText("No synced activity yet this week.")
                }
                if totals.excluded > 0 { MutedText("\(totals.excluded) excluded from calculations — Unit needs review.") }
            if steps == nil && week.contains(where: { $0.metric_type == "steps" }) { MutedText("Steps unavailable") }
            MutedText("Custom calories are subtotalled in kcal; other units remain separate.")
            MutedText("Synced from your connected devices · last sync \(fmtDate(lastSync))")
            }
        }
    }
}

/// Heart-rate training zones — where the person's heart_rate readings sit across the five
/// Karvonen zones. HR-zone honesty: only readings whose timestamp falls inside a
/// logged session window (started_at..ended_at) count as TRAINING zones; with none, the card
/// stays but retitles "All-day heart rate" with a hint. TWIN: web ExercisePage.tsx HrZonesCard
/// / Android HrZonesCard.
private struct HrZonesCard: View {
    let rows: [MeasurementOut]
    let sessions: [WorkoutSessionOut]
    let goal: WorkoutGoalOut?
    let birthYear: Int?

    private let zoneTones: [Tone] = [.STEEL, .TEAL, .SAGE, .OCHRE, .CLAY]

    var body: some View {
        let hrRows = checkedHeartRateRows(rows)
        if !hrRows.isEmpty {
            // Session windows (a route's moving window is bracketed by started/ended too).
            let windows: [(Int64, Int64)] = sessions.compactMap { s in
                guard let started = s.started_at, let ended = s.ended_at else { return nil }
                let a = measuredMillis(started)
                let b = measuredMillis(ended)
                return (a >= 1 && a < b) ? (a, b) : nil
            }
            let inSession = hrRows.filter { m in
                let t = measuredMillis(m.measured_at)
                return windows.contains { t >= $0.0 && t <= $0.1 }
            }
            let training = !inSession.isEmpty
            let hr = (training ? inSession : hrRows).map { $0.value }
            let currentYear = Calendar.current.component(.year, from: Date())
            let maxHr = resolveMaxHr(goal?.max_hr_override, birthYear, currentYear)
            SectionCard(training ? "Heart-rate zones" : "All-day heart rate") {
                if !training {
                    MutedText("Use live sessions (or a watch workout import) to see training zones.")
                }
                if let maxHr {
                    let bounds = hrZoneBounds(maxHr, goal?.resting_hr)
                    let dist = zoneDistribution(hr, bounds)
                    let total = max(dist.reduce(0, +), 1)
                    let summary = bounds.enumerated().map { i, b in
                        "Zone \(b.zone) \(b.name) \(b.low)-\(b.high) bpm \(zonePct(dist[i], total))%"
                    }.joined(separator: "; ")
                    VStack(spacing: 6) {
                        ForEach(Array(bounds.enumerated()), id: \.element.zone) { i, b in
                            let pct = zonePct(dist[i], total)
                            HStack(spacing: 6) {
                                Text("Z\(b.zone) · \(b.name)").font(.caption).frame(width: 96, alignment: .leading)
                                WorkoutBar(fraction: Double(pct) / 100.0, color: toneColor(zoneTones[i]), height: 14)
                                Text("\(b.low)–\(b.high) · \(pct)%").font(.caption).frame(width: 96, alignment: .trailing)
                            }
                        }
                    }
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel("Heart-rate zone distribution. \(summary)")
                    MutedText(
                        "Across \(total) \(training ? "in-workout " : "")heart-rate readings · max HR \(maxHr) bpm"
                            + (goal?.resting_hr != nil ? " · resting \(goal!.resting_hr!) bpm (Karvonen)" : "")
                    )
                } else {
                    MutedText("Set your max heart rate (or a birth year) to see training zones — open the goal above to add it.")
                }
            }
        }
    }

    /// Round-to-nearest (not truncation) — matches the web twin's Math.round.
    private func zonePct(_ count: Int, _ total: Int) -> Int {
        Int((Double(count) * 100.0 / Double(total)).rounded())
    }
}

// MARK: - routines / plans / copy-from-family

private struct RoutinesCard: View {
    let routines: [RoutineOut]
    let lastSession: WorkoutSessionOut?
    let onStartRoutine: (RoutineOut) -> Void
    let onRepeatLast: (WorkoutSessionOut) -> Void
    let onEditRoutine: (RoutineOut) -> Void
    let onDeleteRoutine: (RoutineOut) -> Void
    let onToggleShare: (RoutineOut, Bool) -> Void
    /// Each routine's Edit is the routine editor's launcher (focus return).
    let editAnchors: FocusAnchorSet

    var body: some View {
        if !(routines.isEmpty && lastSession == nil) {
            SectionCard("Routines") {
                if let s = lastSession {
                    Button { onRepeatLast(s) } label: { Text("Repeat last workout").frame(maxWidth: .infinity) }
                        .buttonStyle(.bordered)
                }
                if routines.isEmpty {
                    MutedText("No saved routines yet — log a workout and tap “Save as routine”.")
                } else {
                    ForEach(routines) { r in
                        VStack(alignment: .leading, spacing: 6) {
                            HStack(spacing: 8) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(r.name).font(.subheadline).fontWeight(.medium)
                                    MutedText("\(activityLabelW(r.activity_type)) · \(r.exercises.count) exercise\(r.exercises.count == 1 ? "" : "s")")
                                }
                                Spacer(minLength: 0)
                                Button("Start") { onStartRoutine(r) }
                                Button("Edit") { onEditRoutine(r) }
                                    .focusReturnTarget(editAnchors(r.id))
                                    .accessibilityIdentifier("workout-routine-edit")
                                Button("Delete") { onDeleteRoutine(r) }
                            }
                            // Opt-in: let connected family copy this routine.
                            ToggleRow(label: "Share with connected family", checked: r.shared) { onToggleShare(r, $0) }
                            Divider().overlay(Color.brandBorder)
                        }
                    }
                }
            }
        }
    }
}

/// "Copy from family": each accepted connection's shared routines, with a Copy button.
/// Mirrors the web/Android CopyFromFamilyCard.
private struct CopyFromFamilyCard: View {
    let repo: DossierMDRepository
    let fid: String
    let connections: [ConnectionOut]
    let refreshKey: Int
    /// An unresolved copy locks every Copy button (TWIN: Android CopyFromFamilyCard `locked`).
    var locked = false
    /// The frozen copy is on the wire: the button says so in text (TWIN: Android CopyFromFamilyCard `busy`).
    var busy = false
    let onCopy: (_ connectionId: String, _ routineId: String) -> Void

    var body: some View {
        let accepted = connections.filter { $0.status == "accepted" }
        if !accepted.isEmpty {
            SectionCard("Copy from family") {
                ForEach(accepted) { c in
                    ConnectionSharedRoutines(repo: repo, fid: fid, connection: c, refreshKey: refreshKey, busy: busy, onCopy: onCopy)
                        .disabled(locked)
                }
            }
        }
    }
}

private struct ConnectionSharedRoutines: View {
    let repo: DossierMDRepository
    let fid: String
    let connection: ConnectionOut
    let refreshKey: Int
    let busy: Bool
    let onCopy: (_ connectionId: String, _ routineId: String) -> Void

    @State private var shared: LoadState<[RoutineOut]> = .loading

    var body: some View {
        let routines = shared.value ?? []
        // A stack, not a Group: a Group with no rows yet holds no view, so its load never ran and
        // the shared routines never appeared. The card's own spacing keeps the layout unchanged.
        VStack(alignment: .leading, spacing: 8) {
            if !routines.isEmpty {
                MutedText(connection.other_family_name)
                ForEach(routines) { r in
                    HStack(spacing: 8) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(r.name).font(.subheadline)
                            MutedText("\(activityLabelW(r.activity_type)) · \(r.exercises.count) exercise\(r.exercises.count == 1 ? "" : "s")")
                        }
                        Spacer(minLength: 0)
                        Button(busy ? "Copying…" : "Copy") { onCopy(connection.id, r.id) }
                    }
                    Divider().overlay(Color.brandBorder)
                }
            }
        }
        .loadTask(id: "\(fid)|\(connection.id)|\(refreshKey)", into: $shared) { [repo] in
            try await repo.api.sharedRoutines(connection.id, familyId: fid)
        }
    }
}

/// Multi-day training plans (Push/Pull/Legs…). Mirrors the web/Android PlansCard: list plans with an
/// "Up next" highlight, start a day (pre-fills the editor from its routine), create + delete.
private struct PlansCard: View {
    let plans: [WorkoutPlanOut]
    let routines: [RoutineOut]
    let lastSession: WorkoutSessionOut?
    let onStartDay: (RoutineOut) -> Void
    let onCreate: () -> Void
    let onDeletePlan: (WorkoutPlanOut) -> Void
    /// "New plan" is the create-plan sheet's launcher (focus return).
    let createAnchor: FocusAnchor

    private func routineById(_ id: String?) -> RoutineOut? {
        guard let id else { return nil }
        return routines.first { $0.id == id }
    }

    /// "Up next" = the day after the one whose routine matches the most recent session title.
    private func nextIndex(_ plan: WorkoutPlanOut) -> Int {
        guard let lastTitle = lastSession?.title, !lastTitle.isEmpty, !plan.days.isEmpty else { return 0 }
        let i = plan.days.firstIndex { routineById($0.routine_id)?.name == lastTitle }
        return i.map { ($0 + 1) % plan.days.count } ?? 0
    }

    var body: some View {
        if !(plans.isEmpty && routines.isEmpty) {
            SectionCard("Training plans") {
                Button { onCreate() } label: { Text("New plan").frame(maxWidth: .infinity) }
                    .buttonStyle(.bordered)
                    .disabled(routines.isEmpty)
                    .focusReturnTarget(createAnchor, enabled: !routines.isEmpty)
                if plans.isEmpty {
                    MutedText("No plans yet — build a multi-day program (Push/Pull/Legs) from your routines.")
                } else {
                    ForEach(plans) { plan in
                        planRow(plan)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func planRow(_ plan: WorkoutPlanOut) -> some View {
        let upNext = nextIndex(plan)
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(plan.name).font(.subheadline).fontWeight(.semibold)
                Spacer(minLength: 0)
                Button("Delete") { onDeletePlan(plan) }
            }
            if let notes = plan.notes, !notes.isEmpty { MutedText(notes) }
            ForEach(Array(plan.days.enumerated()), id: \.offset) { i, d in
                let r = routineById(d.routine_id)
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(d.label + (i == upNext ? "  · Up next" : ""))
                            .font(.subheadline)
                            .fontWeight(i == upNext ? .semibold : .regular)
                        MutedText(r?.name ?? "Rest / no routine")
                    }
                    Spacer(minLength: 0)
                    if let r { Button("Start") { onStartDay(r) } }
                }
            }
            Divider().overlay(Color.brandBorder)
        }
    }
}

/// One canonical keyed attempt held by the screen ([submit]). Create freezes the
/// plan; a lost answer keeps every field locked with Retry of the same key (`onCreate(nil)`); only a
/// verified answer closes the sheet. TWIN: web ExercisePage CreatePlanDialog / Android CreatePlanDialog.
private struct CreatePlanDialog: View {
    let routines: [RoutineOut]
    @Binding var submit: CreateSubmit
    let onDismiss: () -> Void
    /// A new plan to freeze and send, or nil to resend the frozen attempt (Retry).
    let onCreate: (WorkoutPlanCreate?) -> Void

    @State private var name = ""
    @State private var notes = ""
    @State private var days: [WorkoutPlanDayDto] = [WorkoutPlanDayDto(label: "Day 1", routine_id: nil)]

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        VStack(alignment: .leading, spacing: 12) {
                            Field("Plan name (e.g. PPL)", text: $name)
                            Field("Notes (optional)", text: $notes)
                            ForEach(days.indices, id: \.self) { i in
                                VStack(alignment: .leading, spacing: 4) {
                                    Field("Day \(i + 1) label", text: Binding(
                                        get: { days[i].label },
                                        set: { days[i].label = $0 }
                                    ))
                                    ChipRow(
                                        options: [("", "Rest")] + routines.map { ($0.id, $0.name) },
                                        selected: days[i].routine_id ?? ""
                                    ) { rid in days[i].routine_id = rid.isEmpty ? nil : rid }
                                }
                            }
                            Button {
                                days.append(WorkoutPlanDayDto(label: "Day \(days.count + 1)", routine_id: nil))
                            } label: {
                                Text("Add day")
                            }
                        }
                        .disabled(submit.editsLocked)
                        FormActionMessage(error: submit.error,
                            onRetry: submit.canRetry ? { onCreate(nil) } : nil,
                            retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("New training plan")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: onDismiss) }
                ToolbarItem(placement: .confirmationAction) {
                    Button(submit.saving ? "Creating…" : "Create") {
                        let cleaned = days.filter { !$0.label.trimmingCharacters(in: .whitespaces).isEmpty }
                        if !name.trimmingCharacters(in: .whitespaces).isEmpty && !cleaned.isEmpty {
                            let trimmedNotes = notes.trimmingCharacters(in: .whitespacesAndNewlines)
                            onCreate(WorkoutPlanCreate(
                                name: name.trimmingCharacters(in: .whitespaces),
                                notes: trimmedNotes.isEmpty ? nil : trimmedNotes,
                                days: cleaned
                            ))
                        }
                    }
                    .fontWeight(.semibold)
                    .disabled(name.trimmingCharacters(in: .whitespaces).isEmpty || submit.editsLocked)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

// MARK: - goal dialog

private struct ExerciseGoalDialog: View {
    let goal: WorkoutGoalOut
    let onDismiss: () -> Void
    let onSave: (WorkoutGoalUpdate) -> Void
    var saving: Bool = false
    var error: String? = nil
    @ObservedObject private var offline = OfflineState.shared

    @State private var sessions: String
    @State private var minutes: String
    @State private var maxHr: String
    @State private var restingHr: String

    init(goal: WorkoutGoalOut, onDismiss: @escaping () -> Void, onSave: @escaping (WorkoutGoalUpdate) -> Void,
         saving: Bool = false, error: String? = nil) {
        self.goal = goal
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.saving = saving
        self.error = error
        _sessions = State(initialValue: String(goal.weekly_sessions_target))
        _minutes = State(initialValue: String(goal.weekly_active_minutes_target))
        _maxHr = State(initialValue: goal.max_hr_override.map(String.init) ?? "")
        _restingHr = State(initialValue: goal.resting_hr.map(String.init) ?? "")
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        MutedText("The WHO recommends at least 150 active minutes a week.")
                        Field("Workouts per week", text: $sessions, keyboard: .numberPad)
                        Field("Active minutes per week", text: $minutes, keyboard: .numberPad)
                        Field("Max heart rate (optional)", text: $maxHr, keyboard: .numberPad)
                        Field("Resting heart rate (optional)", text: $restingHr, keyboard: .numberPad)
                    }
                    .disabled(saving)
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Weekly training goal")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: onDismiss).disabled(saving) }
            }
            // Twin: Android WorkoutGoalDialog's pinned, announced Save reason.
            .safeAreaInset(edge: .bottom) {
                VStack(alignment: .leading, spacing: 8) {
                    FormActionMessage(error: offline.offline ? nil : error, blockedReason: networkFormBlockReason(offline: offline.offline))
                    HStack {
                        Spacer()
                        Button(saving ? "Saving…" : "Save") {
                            guard !offline.offline, !saving else { return }
                            onSave(WorkoutGoalUpdate(
                                weekly_sessions_target: Int(sessions) ?? goal.weekly_sessions_target,
                                weekly_active_minutes_target: Int(minutes) ?? goal.weekly_active_minutes_target,
                                weekly_sets_target: goal.weekly_sets_target,
                                weekly_distance_m_target: goal.weekly_distance_m_target,
                                max_hr_override: Int(maxHr),
                                resting_hr: Int(restingHr)
                            ))
                        }
                        .fontWeight(.semibold)
                        .disabled(saving || offline.offline)
                    }
                }
                .padding(16)
                .background(Color.brandBackground)
            }
        }
        .interactiveDismissDisabled(saving)
        .presentationDetents([.medium])
    }
}

/// TWIN: Android ExerciseScreen.kt / web ExercisePage checked wearable inputs.
struct WearableMeasurementTotals { var steps: Double?; var calories: Double?; var averageHr: Double?; var hrSamples: [Double]; var excluded: Int }
func checkedHeartRateRows(_ rows: [MeasurementOut]) -> [MeasurementOut] {
    rows.filter { $0.metric_type == "heart_rate" }.compactMap { measurementForComputation($0) }
}
func wearableMeasurementTotals(_ rows: [MeasurementOut], _ zone: TimeZone = displayZone()) -> WearableMeasurementTotals {
    let checked=rows.compactMap { measurementForComputation($0) }
    // One source per day: the phone and a cloud wearable both report the same steps.
    let dayOf = { (m: MeasurementOut) in measuredDay(m, in: zone) }
    let steps=countedInDayTotal(checked.filter { $0.metric_type == "steps" }, dayOf).map { $0.value }
    // Total calories already include activity; keep active_calories separate, as on web.
    let calorieRows=checked.filter { $0.metric_type == "calories_burned" || ($0.metric_type == "other" && $0.custom_metric == "calories_burned" && $0.unit == "kcal") }
    let calories=countedInDayTotal(calorieRows, dayOf).map { $0.value }
    let hr=checked.filter { $0.metric_type == "heart_rate" }.map { $0.value }
    return WearableMeasurementTotals(steps:steps.isEmpty ? nil : steps.reduce(0,+),calories:calories.isEmpty ? nil : calories.reduce(0,+),averageHr:hr.isEmpty ? nil : hr.reduce(0,+)/Double(hr.count),hrSamples:hr,excluded:rows.count-checked.count)
}
