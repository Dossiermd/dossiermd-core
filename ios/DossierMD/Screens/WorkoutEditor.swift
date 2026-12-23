import SwiftUI
import UIKit

// Port of the workout editor in android ui/ExerciseScreen.kt (WorkoutEditorDialog + ExerciseEditor
// + SetRow + the EditSet/EditExercise editor state, WorkoutFinishSummary, CustomExerciseDialog).
// The session→exercise→set editor: favourites/recents + catalog search to add exercises,
// the free-text custom-exercise flow, "previous" auto-fill ghosts, superset grouping
// with edge colours + auto-scroll, a per-exercise rest target with a WALL-CLOCK rest timer
//warmup/working/drop/failure/amrap set-type cycling, the plate calculator + warm-up
// ladder, the double-progression hint, mm:ss duration entry, the persisted
// in-progress draft, routine editing / "Update routine", the readiness check-in chip
//and the pre-save finish summary with weekly before→after + PRs earned. Performance
// numbers are Tier-1 — decrypted server-side; the twin math lives in ExerciseCards.swift.
//
// The surface is a FULL-SCREEN cover (like Android's full-screen Dialog); closing while
// dirty always confirms. Weights are stored canonical kg; the editor holds display-unit strings.
// iOS has no GPS recorder (import + viewer only) — the Android recorder-retry flow
// is not ported (recorded parity exception).

// Set-type tap-cycle order + compact chip letters.
private let SET_TYPE_CYCLE = ["warmup", "working", "drop", "failure", "amrap"]
private let SET_TYPE_LETTERS: [String: String] = [
    "warmup": "WU", "working": "W", "drop": "D", "failure": "F", "amrap": "A",
]

private func nextSetType(_ current: String) -> String {
    let i = SET_TYPE_CYCLE.firstIndex(of: current) ?? -1
    return SET_TYPE_CYCLE[(i + 1 + SET_TYPE_CYCLE.count) % SET_TYPE_CYCLE.count]
}

// Superset edge colours — rotate a small palette per group.
private let SUPERSET_TONES: [Tone] = [.TEAL, .PLUM, .OCHRE, .STEEL]

private func supersetLetter(_ group: Int) -> String {
    String(UnicodeScalar(UInt8(65 + ((group - 1) % 26 + 26) % 26)))
}

/// The compact "80×8" ghost of the same set number last session (weights display-unit).
private func ghostText(_ prev: WorkoutSetDto, _ system: String) -> String {
    var parts: [String] = []
    if let w = prev.weight, w > 0 { parts.append(trimW(kgToDisplayWeight(w, system))) }
    if let r = prev.reps, r > 0 { parts.append(String(r)) }
    if parts.count == 2 { return parts.joined(separator: "×") }
    if let d = prev.distance_m, d > 0 { return formatDistanceW(d) }
    if let secs = prev.duration_seconds, secs > 0 { return formatMmSsW(secs) }
    return parts.first ?? ""
}

// MARK: - editor state (value types + Bindings, the Compose mutableStateOf equivalents)

// TWIN: web LiveWorkoutShell.tsx WorkoutDraftSet / Android ExerciseScreen.kt EditSet.
// Raw inputs belong to the editor/draft, survive field unmounts and never enter API bodies.
private struct EditSet: Identifiable {
    let id = UUID()
    var setType: String = "working"
    var completed: Bool = true
    var weight: String = ""
    var reps: String = ""
    var distanceKm: String = ""
    var durationMin: String = "" // duration-type sets: "mm:ss" or minutes
    var rpe: String = ""
    var rir: String = ""
    // Per-set "…" expander (RPE/RIR, plate maths, delete) — UI state, never serialised.
    var expanded: Bool = false

    /// Read a stored set into editor strings (`WorkoutSetDto.toEdit(system)` — display-unit).
    init(from s: WorkoutSetDto, system: String) {
        setType = s.set_type
        completed = s.completed
        weight = s.weight.map { formatDecimalInput(kgToDisplayWeight($0, system)) } ?? ""
        reps = s.reps.map { String($0) } ?? ""
        distanceKm = s.distance_m.map { formatDecimalInput($0 / 1000) } ?? ""
        durationMin = s.duration_seconds.flatMap { $0 > 0 ? formatMmSsW($0) : nil } ?? ""
        rpe = s.rpe.map { formatDecimalInput($0) } ?? ""
        rir = s.rir.map { String($0) } ?? ""
    }

    init(
        setType: String = "working",
        completed: Bool = true,
        weight: String = "",
        reps: String = "",
        distanceKm: String = "",
        durationMin: String = ""
    ) {
        self.setType = setType
        self.completed = completed
        self.weight = weight
        self.reps = reps
        self.distanceKm = distanceKm
        self.durationMin = durationMin
    }

    /// Draft round-trip — the editor state serialises exactly as typed.
    init(fromDraft d: WorkoutDraftSet) {
        setType = d.setType
        completed = d.completed
        weight = d.weight
        reps = d.reps
        distanceKm = d.distanceKm
        durationMin = d.duration
        rpe = d.rpe
        rir = d.rir
    }

    func toDraft() -> WorkoutDraftSet {
        WorkoutDraftSet(
            setType: setType, completed: completed, weight: weight, reps: reps,
            distanceKm: distanceKm, duration: durationMin, rpe: rpe, rir: rir
        )
    }

    /// Editor strings → the wire DTO (`EditSet.toDto(system)` — canonical kg).
    func toDto(_ system: String) -> WorkoutSetDto {
        WorkoutSetDto(
            id: nil,
            set_type: setType,
            completed: completed,
            // parseNumW: comma-decimal keypads (de/fr/…) emit ',' — never silently drop.
            weight: parseNumW(weight).map { displayWeightToKg($0, system) },
            reps: Int(reps),
            distance_m: parseNumW(distanceKm).map { $0 * 1000 },
            duration_seconds: parseDurationToSecondsW(durationMin),
            rpe: parseNumW(rpe),
            rir: Int(rir),
            note: nil
        )
    }
}

private struct EditExercise: Identifiable {
    let id = UUID()
    var catalogItemId: String?
    var name: String
    var measurementType: String
    var restSeconds: String
    var sets: [EditSet]
    var supersetGroup: Int?
    // The double-progression suggestion chip is dismissible per exercise.
    var hintDismissed: Bool = false

    init(from ex: WorkoutExerciseDto, system: String, emptyCompleted: Bool) {
        catalogItemId = ex.catalog_item_id
        name = ex.name
        measurementType = ex.measurement_type
        restSeconds = ex.rest_seconds.map { String($0) } ?? ""
        var seeded = ex.sets.map { EditSet(from: $0, system: system) }
        if seeded.isEmpty { seeded = [EditSet(completed: emptyCompleted)] }
        sets = seeded
        supersetGroup = ex.superset_group
    }

    init(fromDraft ex: WorkoutDraftExercise, live: Bool) {
        catalogItemId = ex.catalogItemId
        name = ex.name
        measurementType = ex.measurementType
        restSeconds = ex.restSeconds
        var seeded = ex.sets.map { EditSet(fromDraft: $0) }
        if seeded.isEmpty { seeded = [EditSet(completed: !live)] }
        sets = seeded
        supersetGroup = ex.supersetGroup
    }

    init(catalogItemId: String?, name: String, measurementType: String, restSeconds: String, sets: [EditSet], supersetGroup: Int?) {
        self.catalogItemId = catalogItemId
        self.name = name
        self.measurementType = measurementType
        self.restSeconds = restSeconds
        self.sets = sets
        self.supersetGroup = supersetGroup
    }

    func toDraft() -> WorkoutDraftExercise {
        WorkoutDraftExercise(
            catalogItemId: catalogItemId, name: name, measurementType: measurementType,
            restSeconds: restSeconds, supersetGroup: supersetGroup, sets: sets.map { $0.toDraft() }
        )
    }

    func toDto(_ system: String) -> WorkoutExerciseDto {
        WorkoutExerciseDto(
            id: nil,
            catalog_item_id: catalogItemId,
            name: name,
            measurement_type: measurementType,
            superset_group: supersetGroup,
            rest_seconds: Int(restSeconds),
            note: nil,
            sets: sets.map { $0.toDto(system) }
        )
    }
}

/// Identifiable wrapper for the pending free-text exercise name (sheet(item:)).
private struct PendingCustomName: Identifiable {
    let id = UUID()
    let name: String
}

/// The login a workout editor captures for: its offline queue, its session generation and the vault
/// user its draft is filed under. `@unchecked Sendable` so it can be read off the main thread: the
/// queue is thread-safe (OfflineQueue.swift) and is only ever compared by identity here.
private struct WorkoutCaptureIdentity: @unchecked Sendable {
    let queue: OfflineQueue?
    let owner: Int?
    let user: String?
}

// MARK: - the dialog

struct AddWorkoutDialog: View {
    @State private var phiGeneration = LocalPHI.generation
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let day: String
    let existing: WorkoutSessionOut?
    let priorSessions: [WorkoutSessionOut]
    var prefill: [WorkoutExerciseDto]? = nil
    var prefillTitle: String = ""
    var prefillActivity: String = "strength_training"
    var live: Bool = false
    // A persisted draft to rehydrate from (resume).
    var initialDraft: WorkoutDraftData? = nil
    // The routine this session was started from → offers "Update routine <name>".
    var startedFromRoutine: RoutineOut? = nil
    // Routine-edit mode: the primary action replaces this routine, no session is logged.
    var routineEdit: RoutineOut? = nil
    // Weekly-ring before→after in the finish summary.
    var weekMinutesBefore: Double = 0.0
    var weekMinutesTarget: Int = 150
    let onDismiss: () -> Void
    let onSaved: () -> Void
    // Bump the parent's reload when a routine is saved from the editor (without logging the
    // workout / dismissing), so the Routines + Plans cards pick it up immediately.
    var onRoutineSaved: () -> Void = {}
    var historyAvailable: Bool = true

    @State private var title: String
    @State private var activity: String
    @State private var notes: String
    @State private var studio: String
    @State private var instructor: String
    // Retrospective session duration — "27:35" (mm:ss) or plain minutes.
    @State private var durationInput: String
    /// The Duration as the editor opened: a refresh behind it is not something typed here.
    @State private var openedDuration: String
    @State private var exercises: [EditExercise]
    @State private var query = ""
    // In-flight, failed and answered kept apart (UI/CatalogueSearch.swift).
    @State private var catalogueSearch = CatalogueSearch<ExerciseCatalogItemOut>()
    @State private var busy = false
    @State private var saveError: String? = nil
    // Every create here is one canonical keyed attempt — the workout (its draft-held
    // key and frozen body, so a crash/reopen replays rather than duplicates), "Save as routine", the
    // routine replacement and a custom exercise. A lost answer keeps the details locked with Retry
    // of the same key and bytes; only a verified answer moves on. TWIN: Android
    // WorkoutEditorDialog sessionWrite/routineWrite/replaceWrite / web AddWorkoutDialog.
    @State private var sessionSubmit = CreateSubmit()
    @State private var routineSubmit = CreateSubmit()
    @State private var replaceSubmit = CreateSubmit()
    @State private var customSubmit = CreateSubmit()
    @State private var customCreatedId: String?
    @State private var summaryOpen = false
    @State private var confirmDiscard = false
    // The custom-exercise flow — holds the free-text name being added.
    @State private var customName: PendingCustomName? = nil
    // Which effort column (RPE vs RIR) the set expander leads with — device-local.
    @State private var effortMode: String = UserDefaults.standard.string(forKey: "workout_effort") ?? "rpe"
    // Device-local favourites for the picker.
    @State private var favs: [FavouriteExercise] = []
    // Live session: stamp the start and tick an elapsed clock shown in the title.
    @State private var startedAtMs: Int64
    /// When a live workout was first finished: a save that has to be repeated keeps that end.
    @State private var finishedAtMs: Int64?
    @State private var nowMs: Int64
    // Rest timer: WALL-CLOCK end (0 = idle), so backgrounding never loses time.
    // Remaining is derived from `now` on each tick.
    @State private var restEndMs: Int64 = 0
    // Flipped once the draft is saved/discarded so a debounced write can't resurrect it.
    @State private var draftSuppressed = false
    @State private var submissionKey: String
    @State private var submissionBody: String?
    // The capture identity, pinned ONCE when the editor opens and read OFF the main thread, then
    // re-checked (off it too) before every draft write and save. It was read on the main thread in
    // `init` — which SwiftUI re-runs on every parent render, so the pin never held — after every
    // pause in typing (the draft autosave) and up to three times per save, and `draftJson` read the
    // vault scope on every render. `refreshOwner()` takes TokenStore's session lock and reads the
    // Keychain, so each of those put Keychain I/O on the main thread, queued behind whatever token
    // save or sign-out held that lock. Twin of Android `captureIdentity`.
    @State private var capture: WorkoutCaptureIdentity? = nil
    @ObservedObject private var offlineState = OfflineState.shared
    // Skip-first latch: an untouched blank retrospective form shouldn't leave a draft behind.
    @State private var draftArmed = false
    // Today's readiness check-in.
    @State private var qcat: LoadState<[QuestionnaireDefOut]> = .loading
    @State private var readinessToday: LoadState<[AssessmentOut]> = .loading
    @State private var readinessRefresh = 0
    @State private var takeReadiness = false
    // The summary, custom-exercise and readiness sheets are nested children of this editor's cover:
    // each returns to its own launcher or this editor's title, never to the page or the
    // shell, and never finishes the workout's own flow.
    @Environment(\.focusHandoff) private var focusHost
    @Environment(\.focusRoute) private var focusRoute
    @Environment(\.focusPresentation) private var editorPresentation
    @StateObject private var finishAnchor = FocusAnchor()
    @StateObject private var customAnchor = FocusAnchor()
    @StateObject private var readinessAnchor = FocusAnchor()
    @StateObject private var summarySheet = FocusPresentation()
    @StateObject private var customSheet = FocusPresentation()
    @StateObject private var readinessSheet = FocusPresentation()

    private let system = UnitSystemPrefs.system

    // Last logged sets per exercise name, for auto-fill + ghosts + the progression hint.
    private let lastByName: [String: [WorkoutSetDto]]
    // Distinct case-insensitively, most recent first (web recentExercises parity).
    private let recents: [WorkoutExerciseDto]

    init(
        repo: DossierMDRepository,
        familyId: String,
        memberId: String,
        day: String,
        existing: WorkoutSessionOut?,
        priorSessions: [WorkoutSessionOut],
        prefill: [WorkoutExerciseDto]? = nil,
        prefillTitle: String = "",
        prefillActivity: String = "strength_training",
        live: Bool = false,
        initialDraft: WorkoutDraftData? = nil,
        startedFromRoutine: RoutineOut? = nil,
        routineEdit: RoutineOut? = nil,
        weekMinutesBefore: Double = 0.0,
        weekMinutesTarget: Int = 150,
        onDismiss: @escaping () -> Void,
        onSaved: @escaping () -> Void,
        onRoutineSaved: @escaping () -> Void = {},
        historyAvailable: Bool = true
    ) {
        self.repo = repo
        _submissionKey = State(initialValue: initialDraft?.submissionKey ?? UUID().uuidString)
        _submissionBody = State(initialValue: initialDraft?.submissionBody)
        _saveError = State(initialValue: initialDraft?.submissionBody == nil ? nil : "This workout was already captured. Retry to confirm it is saved.")
        self.familyId = familyId
        self.memberId = memberId
        self.day = day
        self.existing = existing
        self.priorSessions = priorSessions
        self.prefill = prefill
        self.prefillTitle = prefillTitle
        self.prefillActivity = prefillActivity
        self.live = live
        self.initialDraft = initialDraft
        self.startedFromRoutine = startedFromRoutine
        self.routineEdit = routineEdit
        self.weekMinutesBefore = weekMinutesBefore
        self.weekMinutesTarget = weekMinutesTarget
        self.onDismiss = onDismiss
        self.onSaved = onSaved
        self.onRoutineSaved = onRoutineSaved
        self.historyAvailable = historyAvailable

        let system = UnitSystemPrefs.system
        _title = State(initialValue: initialDraft?.title ?? existing?.title ?? prefillTitle)
        _activity = State(initialValue: initialDraft?.activity ?? existing?.activity_type ?? prefillActivity)
        _notes = State(initialValue: initialDraft?.notes ?? existing?.notes ?? "")
        _studio = State(initialValue: initialDraft?.studio ?? existing?.studio ?? "")
        _instructor = State(initialValue: initialDraft?.instructor ?? existing?.instructor ?? "")
        // Editing an existing session prefills the length its card shows, so it can be corrected.
        _openedDuration = State(initialValue: Self.existingDuration(existing))
        _durationInput = State(initialValue:
            initialDraft?.durationInput
                ?? Self.existingDuration(existing)
        )
        if let d = initialDraft, !d.exercises.isEmpty {
            // Resuming a persisted draft — restore exactly as typed.
            _exercises = State(initialValue: d.exercises.map { EditExercise(fromDraft: $0, live: d.live) })
        } else {
            // Edit an existing session, else seed from a routine/repeat prefill, else blank.
            let source = existing?.exercises ?? prefill ?? []
            _exercises = State(initialValue: source.map { ex in
                var e = EditExercise(from: ex, system: system, emptyCompleted: existing != nil || !live)
                // Prefilled sets: live sessions start unticked; a retrospective log pre-ticks
                // them. Editing an existing session keeps what was stored.
                if existing == nil {
                    for i in e.sets.indices { e.sets[i].completed = !live }
                }
                return e
            })
        }
        let nowMs = currentMillisW()
        _startedAtMs = State(initialValue: (initialDraft?.startedAtMs).flatMap { $0 > 0 ? $0 : nil } ?? nowMs)
        _finishedAtMs = State(initialValue: initialDraft?.finishedAtMs)
        _nowMs = State(initialValue: nowMs)

        var m: [String: [WorkoutSetDto]] = [:]
        var seen: [String: WorkoutExerciseDto] = [:]
        var order: [String] = []
        for s in priorSessions.sorted(by: { $0.performed_on > $1.performed_on }) {
            for ex in s.exercises {
                if m[ex.name] == nil { m[ex.name] = ex.sets }
                let k = ex.name.trimmingCharacters(in: .whitespaces).lowercased()
                if !k.isEmpty && seen[k] == nil {
                    seen[k] = ex
                    order.append(k)
                }
            }
        }
        lastByName = m
        recents = order.prefix(8).compactMap { seen[$0] }
    }

    private static func existingDuration(_ s: WorkoutSessionOut?) -> String {
        s.map { sessionDurationInputW($0.started_at, $0.ended_at, $0.duration_min, $0.source) } ?? ""
    }
    private func clockSeconds(_ atMs: Int64) -> Int64 { max(((finishedAtMs ?? atMs) - startedAtMs) / 1000, 0) }
    /// A live clock that ran on is not the workout's length, so the summary asks for the real one.
    private func askRealLength(_ atMs: Int64) -> Bool { live && clockSeconds(atMs) > liveClockCheckSeconds }
    private func openSummary() {
        focusHost?.open(summarySheet, from: finishAnchor.target, route: focusRoute, parent: editorPresentation)
        summaryOpen = true
    }
    private var requirementSeconds: Int? {
        if live { return Int(clockSeconds(nowMs)) }
        // A route's length is its own moving time, even a zero one: nothing can be typed for it.
        if existing?.moving_seconds != nil { return 1 }
        return existing == nil ? parseDurationToSecondsW(durationInput) : editedSeconds
    }
    private var editedSeconds: Int? {
        existing.flatMap { editedWorkoutSeconds($0.started_at, $0.ended_at, $0.moving_seconds, durationInput) }
    }
    private var isClass: Bool { activityView(activity) == "classes" }
    private var isDraftable: Bool { existing == nil && routineEdit == nil }
    private var invalidNumbers: Bool {
        (!live && routineEdit == nil && !durationInput.isBlank && parseDurationToSecondsW(durationInput) == nil) || exercises.contains { ex in
            (!ex.restSeconds.isBlank && Int(ex.restSeconds) == nil) || ex.sets.contains { set in
                [set.weight, set.distanceKm, set.rpe].contains { !$0.isBlank && parseNumber($0) == nil } ||
                    [set.reps, set.rir].contains { !$0.isBlank && Int($0) == nil } ||
                    (!set.durationMin.isBlank && parseDurationToSecondsW(set.durationMin) == nil)
            }
        }
    }
    private var saveRequirement: String? {
        if invalidNumbers { return "Correct the highlighted numbers before saving." }
        return workoutSaveRequirement(activity: activity,
            durationSeconds: requirementSeconds,
            setCounts: exercises.map { $0.sets.count }, routine: routineEdit != nil)
    }
    private var networkReason: String? {
        networkFormBlockReason(offline: offlineState.offline, localOnly: existing == nil && routineEdit == nil)
    }
    private var canSave: Bool { saveRequirement == nil && networkReason == nil }
    private var dirty: Bool {
        !exercises.isEmpty
            || !title.trimmingCharacters(in: .whitespaces).isEmpty
            || !notes.trimmingCharacters(in: .whitespaces).isEmpty
            || !durationInput.trimmingCharacters(in: .whitespaces).isEmpty
    }
    private var readinessDef: QuestionnaireDefOut? {
        qcat.value?.first { $0.key == "readiness_checkin" && canStartQuestionnaire($0) }
    }

    private var titleText: String {
        if routineEdit != nil { return "Edit routine" }
        if existing != nil { return "Edit workout" }
        return live ? "Workout in progress" : "Log a workout"
    }

    private var primaryLabel: String {
        if routineEdit != nil { return "Update routine" }
        if existing != nil { return "Save" }
        return live ? "Finish" : "Log"
    }

    private func clock(_ ms: Int64) -> String {
        let s = max(0, ms / 1000)
        return "\(s / 60):" + String(format: "%02d", s % 60)
    }

    private func draftData() -> WorkoutDraftData {
        WorkoutDraftData(
            familyId: familyId,
            memberId: memberId,
            day: day,
            live: live,
            startedAtMs: live ? startedAtMs : 0,
            finishedAtMs: finishedAtMs,
            title: title,
            activity: activity,
            notes: notes,
            studio: studio,
            instructor: instructor,
            durationInput: durationInput,
            exercises: exercises.map { $0.toDraft() },
            submissionKey: submissionKey, submissionBody: submissionBody, ownerUserId: capture?.user
        )
    }

    private var draftJson: String { WorkoutDraftStore.toJson(draftData()) ?? "" }

    /// The pinned capture identity. The first caller reads it off the main thread and every later one
    /// gets that same answer; a save awaits the pin, never skips it.
    @MainActor private func pinnedCapture() async -> WorkoutCaptureIdentity {
        if let capture { return capture }
        let read = await Task.detached { [repo] in
            WorkoutCaptureIdentity(
                queue: repo.offlineQueue(),
                owner: repo.tokens.refreshOwner()?.generation,
                user: repo.offlineScope()?.user
            )
        }.value
        // Another caller may have pinned it while this one was reading: the first pin stands.
        if let capture { return capture }
        capture = read
        return read
    }

    /// This editor still captures for the login it opened under: same queue, same session
    /// generation. Read off the main thread, like the pin.
    @MainActor private func captureStillCurrent() async -> Bool {
        let pinned = await pinnedCapture()
        guard let owner = pinned.owner else { return false }
        return await Task.detached { [repo] in
            repo.offlineQueue() === pinned.queue && repo.tokens.refreshOwner()?.generation == owner
        }.value
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                // Rest timer — PINNED above the scroll content so it never scrolls away.
                // Remaining time derives from the wall clock.
                if restEndMs > 0 {
                    let remaining = max((restEndMs - nowMs + 999) / 1000, 0)
                    HStack {
                        // formatMmSsW renders "" for 0 (input-placeholder semantics) — the
                        // countdown wants an explicit 0:00 on its final tick.
                        Text("Rest \(remaining > 0 ? formatMmSsW(Int(remaining)) : "0:00")")
                            .font(.title3).fontWeight(.semibold).monospacedDigit()
                        Spacer(minLength: 0)
                        Button("+30s") { restEndMs += 30_000 }
                        Button("Skip") { restEndMs = 0 }
                    }
                    .padding(.horizontal, 16)
                    .padding(.vertical, 6)
                    Divider().overlay(Color.brandBorder)
                }
                if writeError != nil || networkReason != nil || saveRequirement != nil {
                    FormActionMessage(error: writeError, blockedReason: networkReason ?? saveRequirement,
                        onRetry: writeRetry, retryEnabled: !writeSaving,
                        failureRevision: sessionSubmit.failureRevision + routineSubmit.failureRevision + replaceSubmit.failureRevision,
                        onStartNewAfterReview: writeStartNew)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 4)
                }
                ScrollViewReader { proxy in
                    ScrollView {
                        ContentColumn {
                            VStack(alignment: .leading, spacing: 12) {
                                editorContent(proxy)
                            }
                            // An unresolved create keeps every captured value as it was sent.
                            .disabled(editorLocked)
                            .padding(16)
                        }
                    }
                }
            }
            .background(Color.brandBackground)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .principal) {
                    VStack(spacing: 0) {
                        Text(titleText).font(.headline)
                            .presentationHeading()
                            .accessibilityIdentifier("presentation-heading")
                        if live {
                            Text(clock(clockSeconds(nowMs) * 1000))
                                .font(.subheadline).monospacedDigit()
                                .foregroundStyle(Color.brandMutedFg)
                        }
                    }
                }
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { requestClose() }
                        .accessibilityLabel("Close the workout editor")
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(primaryLabel) {
                        if let routineEdit {
                            replaceRoutine(routineEdit) { onSaved() }
                        } else if offlineState.offline || !historyAvailable {
                            saveSession()
                        } else {
                            openSummary()
                        }
                    }
                    .fontWeight(.semibold)
                    .disabled(!canSave || busy || writeSaving)
                    .focusReturnTarget(finishAnchor, enabled: canSave && !busy && !writeSaving)
                }
            }
        }
        // Keep the screen awake mid-session.
        .onAppear {
            if live { UIApplication.shared.isIdleTimerDisabled = true }
            favs = ExerciseFavourites.load()
        }
        .onDisappear { UIApplication.shared.isIdleTimerDisabled = false }
        .task { _ = await pinnedCapture() }
        // Live-session elapsed clock + rest countdown — one wall-clock tick loop.
        .task(id: "\(live)|\(restEndMs)") {
            while !Task.isCancelled && (live || restEndMs > 0) {
                nowMs = currentMillisW()
                try? await Task.sleep(nanoseconds: 500_000_000)
            }
        }
        // Rest over — haptic nudge at the wall-clock end.
        .task(id: restEndMs) {
            let end = restEndMs
            if end > 0 {
                let wait = end - currentMillisW()
                if wait > 0 { try? await Task.sleep(nanoseconds: UInt64(wait) * 1_000_000) }
                if !Task.isCancelled {
                    UIImpactFeedbackGenerator(style: .heavy).impactOccurred()
                    restEndMs = 0
                }
            }
        }
        // Persist the draft on every editor mutation (debounced) so a live session survives
        // being killed and can be resumed. Not for edits/routine mode.
        .task(id: draftJson) {
            guard isDraftable else { return }
            if !draftArmed {
                draftArmed = true
                // A live/prefilled session is worth resuming from the first second; an
                // untouched blank retrospective form shouldn't leave a draft behind.
                if !(live || initialDraft != nil || prefill != nil) { return }
            }
            try? await Task.sleep(nanoseconds: 400_000_000)
            guard !Task.isCancelled, !draftSuppressed, live || !exercises.isEmpty || !durationInput.trimmingCharacters(in: .whitespaces).isEmpty else { return }
            // The owner check suspends (it awaits the pin and reads off the main thread), and a save's
            // hand-off or a discard can land meanwhile: writing after them brought back a "Resume
            // workout" for a workout already saved or thrown away. So `draftSuppressed` is read again
            // after it.
            guard await captureStillCurrent(), !Task.isCancelled, !draftSuppressed else { return }
            // Built after the pin, so the draft names the login it belongs to: this run's id may
            // predate the pin, and a draft filed under nobody resumes for whoever signs in next.
            guard let json = WorkoutDraftStore.toJson(draftData()) else { return }
            do { try WorkoutDraftStore.save(json, generation: phiGeneration) }
            catch { saveError = "Could not save your draft on this device. Keep this editor open and retry." }
        }
        // Known offline, the catalogue is not asked at all (an empty query leaves the search idle).
        .catalogueSearch($catalogueSearch, query: offlineState.offline ? "" : query, scope: familyId) { [repo, familyId] q in
            try await repo.api.exerciseCatalog(familyId, q: q)
        }
        .loadTask(id: "\(familyId)|readiness", into: $qcat) { [repo] in
            if offlineState.offline { return [] }
            return (try? await repo.api.questionnaireCatalog(familyId))?.questionnaires ?? []
        }
        .loadTask(id: "\(memberId)|\(readinessRefresh)|rdy", into: $readinessToday) { [repo] in
            if offlineState.offline { return [] }
            return (try? await repo.api.assessments(
                familyId, memberId: memberId, questionnaireKey: "readiness_checkin",
                start: today(), end: today(), limit: 5
            )) ?? []
        }
        // Back/✕ while dirty → keep training, park the draft for later, or discard.
        // A restored capture (crash/reopen) before this editor sent it; once sent, the canonical
        // recovery line owns Retry (TWIN: Android `sessionWrite.snapshot == null`).
        .alert("Retry captured workout", isPresented: Binding(
            get: { submissionBody != nil && saveError != nil && !busy && sessionSubmit.snapshot == nil },
            set: { _ in }
        )) {
            Button("Retry save") { saveSession() }
            Button("Close", role: .cancel) {
                if isDraftable { closeNow(clearDraft: false) } else { onDismiss() }
            }
        } message: {
            Text("\(saveError ?? "") The captured values are kept unchanged so retrying cannot create a duplicate.")
        }
        .confirmationDialog(
            routineEdit != nil ? "Discard changes?" : "Discard workout?",
            isPresented: $confirmDiscard,
            titleVisibility: .visible
        ) {
            Button(routineEdit != nil ? "Discard changes" : "Discard workout", role: .destructive) {
                closeNow(clearDraft: true)
            }
            if isDraftable {
                Button("Resume later") { closeNow(clearDraft: false) }
            }
            Button("Keep training", role: .cancel) {}
        } message: {
            Text(
                isDraftable
                    ? "Leaving keeps a draft you can resume from the Exercise screen."
                    : "Your changes haven't been saved."
            )
        }
        // Finish → summary before anything is written; "Done" saves (retry stays here on
        // failure, with everything intact).
        .sheet(isPresented: $summaryOpen, onDismiss: { focusHost?.dismissed(summarySheet) }) {
            let summaryOn = existing?.performed_on ?? day
            let summaryWeek = startOfWeekW(today())
            WorkoutFinishSummary(
                live: live,
                elapsedSec: live ? clockSeconds(nowMs) : nil,
                durationInput: editedSeconds.map { formatMmSsW($0) } ?? durationInput,
                realLength: askRealLength(nowMs) ? Binding(
                    get: { durationInput },
                    set: { durationInput = filterDurationInput($0) }
                ) : nil,
                captured: submissionBody != nil,
                exercises: exercises,
                system: system,
                priorPRsFor: { exercisePRs(priorSessions, $0) },
                weekMinutesBefore: weekMinutesBefore,
                weekMinutesTarget: weekMinutesTarget,
                // The weekly before→after line only applies when this session lands in the
                // CURRENT ISO week — a backdated log doesn't move this week's ring.
                // An edited workout is already in the week's total, and without history that total is unknown.
                weekCounts: existing == nil && historyAvailable && summaryOn >= summaryWeek && summaryOn <= addDaysW(summaryWeek, 6),
                busy: busy || sessionSubmit.saving,
                error: saveError ?? sessionSubmit.error,
                onDone: { saveSession() },
                onBack: { summaryOpen = false }
            )
            .focusPresented(summarySheet)
        }
        // Free-text exercise: ask the measurement type + muscle, optionally save to the
        // family catalog, then log with the created item.
        .sheet(item: $customName, onDismiss: { focusHost?.dismissed(customSheet) }) { pending in
            CustomExerciseDialog(
                name: pending.name,
                submit: $customSubmit,
                onDismiss: {
                    // A send still on the wire becomes UNKNOWN (the canonical in-flight rule).
                    customSubmit.parkForPersonSwitch()
                    customName = nil
                },
                onAdd: { mt, muscle, save in
                    if offlineState.offline || !save {
                        customName = nil
                        addExercise(nil, pending.name, mt)
                        return
                    }
                    // One keyed catalogue create: Add (or its Retry) freezes this item; a lost
                    // answer resends the same key and the server replays the stored item.
                    let item = ExerciseCatalogItemOut(id: "", name: pending.name, measurement_type: mt, category: "strength",
                        primary_muscles: muscle.map { [$0] } ?? [], is_custom: true)
                    guard let proposal = try? formWriteSnapshot(item, owner: formWriteOwner(repo, familyId, memberId, "exercise-catalog"), submit: customSubmit),
                          let frozen = customSubmit.begin(snapshot: proposal) else { return }
                    let attempt = customSubmit.attempt
                    Task { @MainActor in
                        let result = await runFormWrite(snapshot: frozen) { [repo] sending in
                            let created = try await repo.api.createExercise(sending.owner.familyId, idempotencyKey: sending.key, bodyJson: sending.bodyJson)
                            await MainActor.run { if customSubmit.attempt == attempt && customSubmit.snapshot == frozen { customCreatedId = created.id } }
                            return .SYNCED
                        }
                        guard customSubmit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
                        guard result.outcome != nil && result.error == nil else { return }
                        let sent = (try? frozen.decoded(ExerciseCatalogItemOut.self)) ?? item
                        addExercise(customCreatedId, sent.name, sent.measurement_type)
                        customCreatedId = nil
                        customName = nil
                    }
                }
            )
            .focusPresented(customSheet)
        }
        .background {
            if let def = readinessDef {
                TakeAssessmentDialog(repo: repo, familyId: familyId, memberId: memberId, isPresented: $takeReadiness,
                    catalog: [def],
                    defaultKey: "readiness_checkin",
                    onDismiss: { takeReadiness = false },
                    onSave: { create, createKey in
                        var body = create
                        body.member_id = memberId
                        _ = try await repo.api.createAssessment(familyId, idempotencyKey: createKey, bodyJson: formWriteBody(body))
                        try formWriteCheckCurrent(repo)
                    },
                    onSaved: { _ in
                        takeReadiness = false
                        readinessRefresh += 1
                    }
                )
                // The dialog presents itself (formPresentation); its sheet's onDismiss is this.
                .focusPresented(readinessSheet)
                .environment(\.formSheetOnDismiss, { focusHost?.dismissed(readinessSheet) })
            }
        }
    }

    // MARK: - scroll content

    @ViewBuilder
    private func editorContent(_ proxy: ScrollViewProxy) -> some View {
        // Today's readiness — a chip when taken, an invitation when not.
        if isDraftable && readinessDef != nil {
            let todays = readinessToday.value?.first
            Button {
                focusHost?.open(readinessSheet, from: readinessAnchor.target, route: focusRoute, parent: editorPresentation)
                takeReadiness = true
            } label: {
                Text(
                    todays.map { t in
                        "Readiness \(t.score)/\(t.max_score)" + (t.interpretation.map { " · \($0)" } ?? "")
                    } ?? "How ready are you today?"
                )
                .font(.subheadline)
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
                .background(Capsule().stroke(Color.brandBorder, lineWidth: 1))
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .focusReturnTarget(readinessAnchor)
        }
        Field(isClass ? "Class name" : "Workout name", text: $title)
        ChipRow(options: ACTIVITY_OPTIONS, selected: activity) { activity = $0 }
        if isClass {
            Field("Studio (optional)", text: $studio)
            Field("Instructor (optional)", text: $instructor)
        }
        // Which effort column the set expander leads with (device-local).
        HStack(spacing: 8) {
            MutedText("Effort as")
            ChipRow(options: [("rpe", "RPE"), ("rir", "RIR")], selected: effortMode) {
                effortMode = $0
                UserDefaults.standard.set($0, forKey: "workout_effort")
            }
        }

        ForEach($exercises) { $ex in
            let ei = exercises.firstIndex { $0.id == ex.id } ?? 0
            if ei > 0 {
                Button { toggleSuperset(ei) } label: {
                    Text(ex.supersetGroup != nil ? "⛓ Supersetted with above" : "Superset with above")
                        .font(.subheadline)
                }
            }
            ExerciseEditorRow(
                ex: $ex,
                system: system,
                live: live,
                effortMode: effortMode,
                prevSets: lastByName[ex.name],
                priorPRs: exercisePRs(priorSessions, ex.name),
                defaultCompleted: existing != nil || !live,
                onRemove: {
                    let id = ex.id
                    exercises.removeAll { $0.id == id }
                },
                onSetCompleted: { s in onSetCompleted(ei, s, proxy) }
            )
            .id(ex.id)
        }

        // Session duration for a retrospective log OR edit — counts toward
        // the weekly ring even with no timed sets. A route's moving time is always the length
        // shown, so no duration is offered beside it.
        if !live && routineEdit == nil && existing?.moving_seconds == nil {
            Field("Duration (mm:ss or minutes, optional)", text: Binding(
                get: { durationInput },
                set: { durationInput = filterDurationInput($0) }
            ), keyboard: .numbersAndPunctuation)
                .accessibilityHint(!durationInput.isBlank && parseDurationToSecondsW(durationInput) == nil ? "Enter minutes or mm:ss." : "")
            if !durationInput.isBlank && parseDurationToSecondsW(durationInput) == nil { Text("Enter minutes or mm:ss.").foregroundStyle(Color.brandDestructive) }
        }

        // Add exercise: favourites + recents above search.
        Field("Search exercises to add", text: $query)
        if query.trimmingCharacters(in: .whitespaces).isEmpty {
            if !favs.isEmpty {
                MutedText("Favourites")
                ForEach(favs, id: \.name) { f in
                    ExercisePickRow(
                        name: f.name,
                        subtitle: measurementTypeLabelW(f.measurementType),
                        starred: true,
                        onPick: { addExercise(f.catalogItemId, f.name, f.measurementType) },
                        onStar: { toggleFav(f.name, f.measurementType, f.catalogItemId) }
                    )
                }
            }
            let recentRows = recents.filter { !isFav($0.name) }
            if !recentRows.isEmpty {
                MutedText("Recent")
                ForEach(recentRows, id: \.name) { r in
                    ExercisePickRow(
                        name: r.name,
                        subtitle: measurementTypeLabelW(r.measurement_type),
                        starred: false,
                        onPick: { addExercise(r.catalog_item_id, r.name, r.measurement_type) },
                        onStar: { toggleFav(r.name, r.measurement_type, r.catalog_item_id) }
                    )
                }
            }
        } else {
            VStack(spacing: 0) {
                CatalogueSearchNotice(search: $catalogueSearch)
                ForEach(catalogueSearch.items) { item in
                    ExercisePickRow(
                        name: item.name,
                        subtitle: [item.category, item.equipment].compactMap { $0 }.joined(separator: " · "),
                        starred: isFav(item.name),
                        onPick: { addExercise(item.id, item.name, item.measurement_type) },
                        onStar: { toggleFav(item.name, item.measurement_type, item.id) }
                    )
                }
                CatalogueScopeNote(search: catalogueSearch, query: query)
                // Free text once the catalogue has ANSWERED this query — never on a failed or
                // unanswered read, where it would stand in for a catalogue exercise the read could
                // not show. Known offline it is the only way to add one, and `addExercise` drops the
                // catalogue id there anyway.
                if offlineState.offline || catalogueSearch.answered(query) {
                    Button {
                        focusHost?.open(customSheet, from: customAnchor.target, route: focusRoute, parent: editorPresentation)
                        customName = PendingCustomName(name: query.trimmingCharacters(in: .whitespaces))
                    } label: {
                        Text("Add “\(query.trimmingCharacters(in: .whitespaces))” as custom")
                            .font(.subheadline)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .padding(.vertical, 6)
                    .focusReturnTarget(customAnchor)
                }
            }
        }

        Field("Notes (optional)", text: $notes)

        // Routine actions (new workouts only): save as new, or push the changes back into
        // the routine this session was started from.
        if !offlineState.offline && isDraftable && !exercises.isEmpty {
            if let startedFromRoutine {
                Button {
                    replaceRoutine(startedFromRoutine) {}
                } label: {
                    Text("Update routine “\(startedFromRoutine.name)”").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(busy || invalidNumbers || writeSaving)
            }
            Button {
                saveAsRoutine()
            } label: {
                Text(
                    title.trimmingCharacters(in: .whitespaces).isEmpty
                        ? "Name the workout to save as routine"
                        : (startedFromRoutine != nil ? "Save as new routine" : "Save as routine")
                )
                .frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            .disabled(busy || invalidNumbers || writeSaving || title.trimmingCharacters(in: .whitespaces).isEmpty)
        }
    }

    // MARK: - actions

    private func isFav(_ name: String) -> Bool {
        favs.contains { $0.name.lowercased() == name.lowercased() }
    }

    private func toggleFav(_ name: String, _ mt: String, _ catalogId: String?) {
        favs = ExerciseFavourites.toggle(FavouriteExercise(name: name, measurementType: mt, catalogItemId: catalogId))
    }

    private func toggleSuperset(_ ei: Int) {
        guard ei > 0, ei < exercises.count else { return }
        if exercises[ei].supersetGroup != nil {
            exercises[ei].supersetGroup = nil
        } else {
            let group = exercises[ei - 1].supersetGroup ?? ((exercises.compactMap { $0.supersetGroup }.max() ?? 0) + 1)
            if exercises[ei - 1].supersetGroup == nil { exercises[ei - 1].supersetGroup = group }
            exercises[ei].supersetGroup = group
        }
    }

    private func addExercise(_ catalogId: String?, _ name: String, _ mt: String) {
        let prev = lastByName[name]
        // New/prefilled sets: unticked in a live session, pre-ticked when logging
        // retrospectively; adding to an existing session pre-ticks too.
        let completedDefault = existing != nil || !live
        var sets: [EditSet]
        if let prev, !prev.isEmpty {
            sets = prev.map { st in
                var e = EditSet(from: st, system: system)
                e.completed = completedDefault
                return e
            }
        } else {
            sets = [EditSet(completed: completedDefault)]
        }
        // Default rest target for strength so the timer works out of the box; none for cardio.
        let rest = isStrengthW(mt) ? "150" : ""
        exercises.append(EditExercise(catalogItemId: offlineState.offline ? nil : catalogId, name: name, measurementType: mt, restSeconds: rest, sets: sets, supersetGroup: nil))
        if exercises.count == 1 && mt == "distance_duration" && activityView(activity) != "cardio" { activity = "cardio" }
        query = ""
    }

    // --- completion chain: haptic tick → PR check → superset partner → rest ----

    private func onSetCompleted(_ ei: Int, _ s: EditSet, _ proxy: ScrollViewProxy) {
        UIImpactFeedbackGenerator(style: .medium).impactOccurred()
        guard ei < exercises.count else { return }
        let ex = exercises[ei]
        // A PR moment gets a second, stronger nudge.
        if !setPrBadges(s.toDto(system), exercisePRs(priorSessions, ex.name)).isEmpty {
            UINotificationFeedbackGenerator().notificationOccurred(.success)
        }
        if let group = ex.supersetGroup {
            let members = exercises.indices.filter { exercises[$0].supersetGroup == group }
            if let last = members.last, last != ei {
                // Not the group's last member: hop to the partner, rest waits.
                if let next = members.first(where: { $0 > ei }) {
                    withAnimation { proxy.scrollTo(exercises[next].id, anchor: .top) }
                }
                return
            }
        }
        // Set-type-aware rest: warmup 60 s; working/failure/amrap → the exercise's
        // rest target (default 150 s); drop sets chain with no rest.
        if s.setType == "drop" { return }
        let secs = s.setType == "warmup" ? 60 : (Int(ex.restSeconds).flatMap { $0 > 0 ? $0 : nil } ?? 150)
        restEndMs = currentMillisW() + Int64(secs) * 1000
    }

    // --- shared save / routine plumbing ---------------------------------------------

    private func buildBody() -> WorkoutSessionCreate {
        let durationTyped = durationInput != openedDuration
        let now = finishedAtMs ?? currentMillisW()
        var liveEnd = now
        if clockSeconds(now) > liveClockCheckSeconds, let seconds = liveWorkoutSeconds(clockSeconds(now), durationInput) {
            liveEnd = startedAtMs + seconds * 1000
        }
        return WorkoutSessionCreate(
            member_id: memberId,
            performed_on: existing?.performed_on ?? day,
            activity_type: activity,
            // Live mode stamps the actual run; EDITING an existing session must carry the
            // recorded span through (the backend PUT is a full replace — web
            // `sessionSpanForSave` twin); a fresh retrospective log sends neither.
            started_at: live ? isoInstantW(startedAtMs) : existing?.started_at,
            ended_at: live ? isoInstantW(liveEnd) : existing.flatMap {
                correctedEndedAt($0.started_at, $0.ended_at, $0.source, durationTyped ? parseDurationToSecondsW(durationInput) : nil)
            },
            title: trimToNil(title),
            notes: trimToNil(notes),
            // For a class, the name IS the class name; carry studio/instructor too.
            class_name: isClass ? trimToNil(title) : nil,
            studio: isClass ? trimToNil(studio) : nil,
            instructor: isClass ? trimToNil(instructor) : nil,
            // Retrospective logs carry an explicit duration (Tier-1 payload key); the
            // duration twin prefers started/ended, so live sessions ignore this. An edit
            // that leaves the field alone keeps the stored value; clearing it clears that;
            // preserve seconds through the unrounded minutes conversion.
            duration_min: existing != nil && !durationTyped
                ? existing?.duration_min : workoutDurationMinutesForSaveW(durationInput, live),
            exercises: exercises.map { $0.toDto(system) }
        )
    }

    /// The editor's canonical recovery line: the first unresolved create (workout, replacement or
    /// "Save as routine") speaks, and its Retry resends that attempt's frozen key and bytes.
    private var writeError: String? { saveError ?? sessionSubmit.error ?? replaceSubmit.error ?? routineSubmit.error }
    private var writeSaving: Bool { sessionSubmit.saving || replaceSubmit.saving || routineSubmit.saving }
    private var editorLocked: Bool { sessionSubmit.editsLocked || replaceSubmit.editsLocked || routineSubmit.editsLocked }
    private var writeRetry: (() -> Void)? {
        if sessionSubmit.canRetry { return { saveSession() } }
        if replaceSubmit.canRetry, let target = routineEdit ?? startedFromRoutine {
            return { replaceRoutine(target) { if routineEdit != nil { onSaved() } } }
        }
        if routineSubmit.canRetry { return { saveAsRoutine() } }
        return nil
    }
    private var writeStartNew: (() -> Void)? {
        if sessionSubmit.phase == .PARKED { return { sessionSubmit.startNewAfterReview() } }
        if replaceSubmit.phase == .PARKED { return { replaceSubmit.startNewAfterReview() } }
        if routineSubmit.phase == .PARKED { return { routineSubmit.startNewAfterReview() } }
        return nil
    }

    private func saveSession() {
        guard canSave, !busy, !sessionSubmit.saving else { return }
        // Read the clock afresh: the summary may have stayed open while the phone slept.
        let atMs = currentMillisW()
        if askRealLength(atMs) && liveWorkoutSeconds(clockSeconds(atMs), durationInput) == nil {
            nowMs = atMs
            if !summaryOpen { openSummary() }
            return
        }
        if let existing {
            let body = buildBody()
            busy = true
            saveError = nil
            Task {
                do {
                    _ = try await repo.api.updateWorkout(familyId, existing.id, body)
                    onSaved()
                } catch is CancellationError {
                    return
                } catch {
                    // Save failed: keep the editor open + every typed value intact.
                    busy = false
                    saveError = "Couldn't save your workout on this device. Your draft is still here — retry."
                }
            }
            return
        }
        // An unresolved attempt is resent exactly as it was frozen (same key, same bytes).
        if let sent = sessionSubmit.snapshot, sessionSubmit.canRetry { sendSession(sent); return }
        if live && finishedAtMs == nil { finishedAtMs = atMs }
        let body = buildBody()
        busy = true
        saveError = nil
        Task { @MainActor in
            do {
                guard await captureStillCurrent() else { throw CancellationError() }
                draftSuppressed = true
                // Unlocked fields replace a corrected body whose own draft could not be written.
                if submissionBody == nil || (sessionSubmit.snapshot != nil && !sessionSubmit.editsLocked) { submissionBody = String(data: try JSONEncoder().encode(body), encoding: .utf8) }
                // Await the draft/key hand-off before sending: a crash/reopen cannot mint a new key.
                guard let submissionBody, let json = WorkoutDraftStore.toJson(draftData()) else { throw CocoaError(.fileWriteUnknown) }
                try WorkoutDraftStore.save(json, generation: phiGeneration)
                busy = false
                sendSession(WriteSnapshot(owner: formWriteOwner(repo, familyId, memberId, "workout-sessions"),
                    bodyJson: submissionBody, key: submissionKey,
                    capturedAtEpochMs: sessionSubmit.snapshot?.capturedAtEpochMs ?? RetryClock.system.wallMs()))
            } catch is CancellationError {
                return
            } catch {
                busy = false
                draftSuppressed = false
                saveError = "Couldn't save your workout on this device. Your draft is still here — retry."
            }
        }
    }

    /// Sends (or resends) the frozen workout under its draft-held key. Only a verified answer (or a
    /// durable queue hand-off) clears the capture and closes; a definite refusal reopens editing and
    /// the next Log freezes the corrected body under the same key. TWIN: Android saveSession runKeyed.
    private func sendSession(_ proposal: WriteSnapshot) {
        guard let frozen = sessionSubmit.begin(snapshot: proposal) else { return }
        let attempt = sessionSubmit.attempt
        saveError = nil
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { [repo] sending in
                do {
                    return try await repo.logWorkout(sending.owner.familyId, sending.bodyJson, sending.key)
                } catch let rejected as WorkoutRejected {
                    throw LocalWriteRefusal(message: rejected.errorDescription ?? "This workout couldn't be saved. Check it and try again.")
                }
            }
            guard sessionSubmit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil {
                if isDraftable {
                    guard await captureStillCurrent() else { return }
                    draftSuppressed = true
                    WorkoutDraftStore.clearCapture(submissionKey)
                }
                onSaved()
            } else {
                let refused = result.error is LocalWriteRefusal
                if refused || !sessionSubmit.editsLocked {
                    // Nothing was stored and the fields are the person's again: the draft and the next
                    // save hold what the editor shows, never the first body.
                    submissionBody = nil
                    draftSuppressed = false
                    if let json = WorkoutDraftStore.toJson(draftData()) { try? WorkoutDraftStore.save(json, generation: phiGeneration) }
                }
                if !refused { summaryOpen = false }
            }
        }
    }

    private func routineCreateBody(_ name: String) -> RoutineCreate {
        RoutineCreate(
            name: name,
            activity_type: activity,
            member_id: memberId,
            exercises: exercises.map { ex in
                RoutineExerciseDto(
                    catalog_item_id: ex.catalogItemId,
                    name: ex.name,
                    measurement_type: ex.measurementType,
                    sets: ex.sets.map { s in
                        let dto = s.toDto(system)
                        return RoutineSetDto(
                            set_type: dto.set_type,
                            weight: dto.weight,
                            reps: dto.reps,
                            distance_m: dto.distance_m,
                            duration_seconds: dto.duration_seconds
                        )
                    }
                )
            }
        )
    }

    /// "Update routine": PATCH can't carry exercises, so replace = create the updated copy (keyed)
    /// + delete the original (a plan day referencing the old id resets to "Rest"). Retry
    /// replays the create (the server answers with the same copy) and retries the delete, so a lost
    /// answer can never create a second replacement; an original already gone (404) is replaced.
    /// TWIN: Android WorkoutEditorDialog replaceRoutine / web AddWorkoutDialog replaceRoutine.
    private func replaceRoutine(_ target: RoutineOut, _ onDone: @escaping () -> Void) {
        guard !busy, !invalidNumbers, !replaceSubmit.saving else { return }
        let name = title.trimmingCharacters(in: .whitespaces)
        // A retained attempt keeps its own frozen body ([CreateSubmit.begin]).
        guard let proposal = try? formWriteSnapshot(routineCreateBody(name.isEmpty ? target.name : name),
                owner: formWriteOwner(repo, familyId, memberId, "workout-routines/replace/\(target.id)"), submit: replaceSubmit),
              let frozen = replaceSubmit.begin(snapshot: proposal) else { return }
        let attempt = replaceSubmit.attempt
        saveError = nil
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { [repo] sending in
                _ = try await repo.api.createRoutine(sending.owner.familyId, idempotencyKey: sending.key, bodyJson: sending.bodyJson)
                do {
                    try await repo.api.deleteRoutine(sending.owner.familyId, target.id)
                } catch let gone as ApiError where gone.status == 404 {
                    // Already removed: the replacement is complete.
                } catch let refused as ApiError where OfflinePolicy.isApiRejection(refused, statusCodes: [400, 403, 409, 422, 429]) {
                    // The copy is stored; only the delete was refused. It must not park the attempt
                    // (a 409 would), and the editor stays locked — a change would only replay the
                    // stored copy under the same key. Retry replays the copy and deletes the
                    // original. TWIN: Android WorkoutEditorDialog replaceRoutine.
                    throw PartialWriteRefusal(message: routineCleanupRefused)
                }
                return .SYNCED
            }
            guard replaceSubmit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil {
                onRoutineSaved()
                onDone()
            }
        }
    }

    private func saveAsRoutine() {
        let name = title.trimmingCharacters(in: .whitespaces)
        guard !busy, !invalidNumbers, !name.isEmpty, !routineSubmit.saving else { return }
        guard let proposal = try? formWriteSnapshot(routineCreateBody(name),
                owner: formWriteOwner(repo, familyId, memberId, "workout-routines"), submit: routineSubmit),
              let frozen = routineSubmit.begin(snapshot: proposal) else { return }
        let attempt = routineSubmit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { [repo] sending in
                _ = try await repo.api.createRoutine(sending.owner.familyId, idempotencyKey: sending.key, bodyJson: sending.bodyJson)
                return .SYNCED
            }
            guard routineSubmit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil { onRoutineSaved() }
        }
    }

    private func closeNow(clearDraft: Bool) {
        guard !busy else { return }
        // Leaving hides any send still on the wire: it becomes UNKNOWN and its late answer is
        // ignored (the canonical in-flight rule); the draft keeps the workout's key for a reopen.
        sessionSubmit.parkForPersonSwitch(); replaceSubmit.parkForPersonSwitch(); routineSubmit.parkForPersonSwitch()
        if clearDraft {
            draftSuppressed = true
            WorkoutDraftStore.clear()
            onDismiss()
            return
        }
        guard isDraftable else { onDismiss(); return }
        // Twin: Android closeNow. Suppress the debounce and await the CURRENT draft's flush.
        busy = true
        draftSuppressed = true
        saveError = nil
        Task { @MainActor in
            do {
                guard await captureStillCurrent() else { throw CocoaError(.fileWriteUnknown) }
                guard let json = WorkoutDraftStore.toJson(draftData()) else { throw CocoaError(.fileWriteUnknown) }
                try await Task.detached { try WorkoutDraftStore.save(json, generation: phiGeneration) }.value
                busy = false
                onDismiss()
            } catch {
                draftSuppressed = false
                busy = false
                saveError = "Could not save your draft on this device. Keep this editor open and retry."
            }
        }
    }

    private func requestClose() {
        guard !busy else { return }
        if dirty { confirmDiscard = true } else { closeNow(clearDraft: isDraftable) }
    }
}

// MARK: - one exercise's set editor

private struct ExerciseEditorRow: View {
    @Binding var ex: EditExercise
    let system: String
    let live: Bool
    let effortMode: String
    let prevSets: [WorkoutSetDto]?
    let priorPRs: ExercisePRsK
    let defaultCompleted: Bool
    let onRemove: () -> Void
    let onSetCompleted: (EditSet) -> Void

    var body: some View {
        let group = ex.supersetGroup
        let groupTone = group.map { SUPERSET_TONES[(($0 - 1) % SUPERSET_TONES.count + SUPERSET_TONES.count) % SUPERSET_TONES.count] }
        let fields = setFieldsW(ex.measurementType)
        let strength = isStrengthW(ex.measurementType)
        HStack(alignment: .top, spacing: 6) {
            // Shared left-edge colour marks the members of a superset group.
            if let groupTone, let group {
                RoundedRectangle(cornerRadius: 2)
                    .fill(toneColor(groupTone))
                    .frame(width: 4)
                    .frame(minHeight: 48)
                    .accessibilityLabel("Superset \(supersetLetter(group))")
            }
            SectionCard(ex.name) {
                if let group, let groupTone {
                    Text("Superset \(supersetLetter(group))")
                        .font(.caption)
                        .fontWeight(.semibold)
                        .foregroundStyle(toneColor(groupTone))
                }
                // Double-progression suggestion — dismissible, weight_reps only.
                if ex.measurementType == "weight_reps", !ex.hintDismissed,
                   let hint = progressionHint(prevSets ?? [], system) {
                    HStack {
                        Text(progressionHintText(hint, system))
                            .font(.caption)
                            .foregroundStyle(Color.brandPrimary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        Button { ex.hintDismissed = true } label: {
                            Image(systemName: "xmark").font(.caption)
                        }
                        .accessibilityLabel("Dismiss the progression suggestion")
                    }
                }
                // Per-exercise rest target — completing a set auto-starts the countdown.
                HStack(spacing: 8) {
                    Text("Rest (sec)").font(.subheadline).frame(maxWidth: .infinity, alignment: .leading)
                    CompactNumField(label: "sec", text: $ex.restSeconds).frame(width: 96)
                }
                // One-tap warm-up ladder above the working sets.
                if strength {
                    Button {
                        let workingKg = ex.sets.filter { $0.setType == "working" }
                            .compactMap { parseNumW($0.weight).map { v in displayWeightToKg(v, system) } }
                            .max()
                        if let workingKg, workingKg > 0 {
                            for step in warmupLadder(workingKg, system).reversed() {
                                ex.sets.insert(
                                    EditSet(
                                        setType: "warmup",
                                        completed: false,
                                        weight: formatDecimalInput(kgToDisplayWeight(step.weightKg, system)),
                                        reps: String(step.reps)
                                    ),
                                    at: 0
                                )
                            }
                        }
                    } label: {
                        Text("Add warm-up sets").font(.subheadline)
                    }
                }
                ForEach($ex.sets) { $s in
                    let si = ex.sets.firstIndex { $0.id == s.id } ?? 0
                    SetRow(
                        s: $s,
                        index: si,
                        fields: fields,
                        system: system,
                        effortMode: effortMode,
                        strength: strength,
                        ghost: prevSets.flatMap { si < $0.count ? $0[si] : nil },
                        priorPRs: priorPRs,
                        onDelete: {
                            let id = s.id
                            ex.sets.removeAll { $0.id == id }
                        },
                        onCompleted: { _ in onSetCompleted(s) }
                    )
                }
                Button {
                    let seed = ex.sets.last
                    ex.sets.append(EditSet(
                        completed: live ? false : defaultCompleted,
                        weight: seed?.weight ?? "",
                        reps: seed?.reps ?? "",
                        distanceKm: seed?.distanceKm ?? "",
                        durationMin: seed?.durationMin ?? ""
                    ))
                } label: {
                    Text("+ Add set").font(.subheadline)
                }
                Button(role: .destructive) { onRemove() } label: {
                    Text("Remove exercise").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
        }
    }
}

/// One set per row: [type cycle chip][prev ghost][fields][PR][✓ ≥44pt][…].
private struct SetRow: View {
    @Binding var s: EditSet
    let index: Int
    let fields: Set<String>
    let system: String
    let effortMode: String
    let strength: Bool
    let ghost: WorkoutSetDto?
    let priorPRs: ExercisePRsK
    let onDelete: () -> Void
    let onCompleted: (EditSet) -> Void

    private func adoptGhost() {
        guard let prev = ghost else { return }
        if s.weight.isEmpty, let w = prev.weight { s.weight = formatDecimalInput(kgToDisplayWeight(w, system)) }
        if s.reps.isEmpty, let r = prev.reps { s.reps = String(r) }
        if s.distanceKm.isEmpty, let d = prev.distance_m { s.distanceKm = formatDecimalInput(d / 1000) }
        if s.durationMin.isEmpty, let secs = prev.duration_seconds { s.durationMin = formatMmSsW(secs) }
    }

    var body: some View {
        HStack(alignment: .bottom, spacing: 6) {
            // Type cycle chip — tap advances warmup → working → drop → failure → amrap.
            Button { s.setType = nextSetType(s.setType) } label: {
                Text(SET_TYPE_LETTERS[s.setType] ?? "W")
                    .font(.subheadline)
                    .fontWeight(.semibold)
                    .frame(width: 36, height: 36)
            }
            .accessibilityLabel("Set \(index + 1) type: \(s.setType) — tap to change")
            // Ghost of the same set last session — adopted on ✓ when the row is empty.
            if let g = ghost {
                let text = ghostText(g, system)
                if !text.isEmpty {
                    Text(text)
                        .font(.caption)
                        .foregroundStyle(Color.brandMutedFg)
                        .frame(width: 56, alignment: .leading)
                }
            }
            if fields.contains("weight") {
                CompactNumField(label: weightUnitW(system), text: $s.weight).frame(maxWidth: .infinity)
            }
            if fields.contains("reps") {
                CompactNumField(label: "reps", text: $s.reps).frame(maxWidth: .infinity)
            }
            if fields.contains("distance") {
                CompactNumField(label: "km", text: $s.distanceKm).frame(maxWidth: .infinity)
            }
            if fields.contains("duration") {
                CompactNumField(label: "mm:ss", text: $s.durationMin, duration: true).frame(maxWidth: .infinity)
            }
            // Quiet PR badge — this completed set beats a prior best (no confetti).
            if s.completed && !setPrBadges(s.toDto(system), priorPRs).isEmpty {
                Text("PR")
                    .font(.caption2)
                    .fontWeight(.semibold)
                    .foregroundStyle(toneColor(.SAGE))
                    .accessibilityLabel(setPrBadges(s.toDto(system), priorPRs).joined(separator: ", "))
            }
            // Big ≥44pt completion target: ✓ on an empty row adopts the ghost
            // first, then runs the completion chain (haptic → PR → superset partner → rest).
            Button {
                let done = !s.completed
                if done { adoptGhost() }
                s.completed = done
                if done { onCompleted(s) }
            } label: {
                Image(systemName: s.completed ? "checkmark.circle.fill" : "circle")
                    .font(.title2)
                    .foregroundStyle(s.completed ? Color.brandPrimary : Color.brandMutedFg)
                    .frame(width: 44, height: 44)
            }
            .accessibilityLabel(s.completed ? "Mark set \(index + 1) incomplete" : "Complete set \(index + 1)")
            Button { s.expanded.toggle() } label: {
                Image(systemName: "ellipsis")
                    .frame(width: 32, height: 44)
            }
            .accessibilityLabel("More options for set \(index + 1)")
        }
        if fields.contains("weight") || fields.contains("distance") || (s.expanded && (strength || fields.contains("reps"))) {
            DecimalGroupHint()
        }
        // Live pace for distance+duration sets.
        if fields.contains("distance") && fields.contains("duration") {
            if let m = parseNumW(s.distanceKm).map({ $0 * 1000 }), m > 0,
               let secs = parseDurationToSecondsW(s.durationMin), secs > 0 {
                MutedText("Pace \(formatPaceForSystem(m, secs, system))")
            }
        }
        if s.expanded {
            HStack(spacing: 6) {
                if strength || fields.contains("reps") {
                    if effortMode == "rir" {
                        CompactNumField(label: "RIR", text: $s.rir).frame(maxWidth: .infinity)
                        CompactNumField(label: "RPE", text: $s.rpe).frame(maxWidth: .infinity)
                    } else {
                        CompactNumField(label: "RPE", text: $s.rpe).frame(maxWidth: .infinity)
                        CompactNumField(label: "RIR", text: $s.rir).frame(maxWidth: .infinity)
                    }
                }
                Button("Delete set", role: .destructive) { onDelete() }
                    .font(.subheadline)
            }
            .padding(.leading, 44)
            // Plate maths for the entered weight.
            if strength, let kgv = parseNumW(s.weight).map({ displayWeightToKg($0, system) }), kgv > 0 {
                let pb = plateBreakdown(kgv, system)
                MutedText(
                    pb.perSide.isEmpty
                        ? "At or below the empty bar (\(trimW(pb.bar)) \(pb.unit))"
                        : "Plates/side: " + pb.perSide.map { trimW($0) }.joined(separator: " · ") + " \(pb.unit)"
                            + (pb.remainder > 0 ? " · +\(trimW(pb.remainder)) \(pb.unit) not loadable" : "")
                )
            }
        }
    }
}

/// A picker row for favourites/recents/search results, with a star toggle.
private struct ExercisePickRow: View {
    let name: String
    let subtitle: String
    let starred: Bool
    let onPick: () -> Void
    let onStar: () -> Void

    var body: some View {
        HStack(spacing: 8) {
            Button { onPick() } label: {
                VStack(alignment: .leading, spacing: 2) {
                    Text(name).font(.subheadline).foregroundStyle(Color.primary)
                    if !subtitle.isEmpty { MutedText(subtitle) }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            Button { onStar() } label: {
                Image(systemName: starred ? "star.fill" : "star")
                    .foregroundStyle(starred ? Color.brandPrimary : Color.brandMutedFg)
            }
            .accessibilityLabel(starred ? "Remove \(name) from favourites" : "Add \(name) to favourites")
        }
        .padding(.vertical, 6)
        Divider().overlay(Color.brandBorder)
    }
}

/// The measurement-type / muscle / save-to-catalog step for a free-text exercise.
/// Saving to the catalogue is one canonical keyed attempt held by the editor
/// ([submit]); a lost answer keeps the choices locked and Retry re-runs Add, which resends the
/// frozen item under its key. TWIN: Android CustomExerciseDialog(write) / web CustomExercisePanel.
private struct CustomExerciseDialog: View {
    let name: String
    @Binding var submit: CreateSubmit
    let onDismiss: () -> Void
    let onAdd: (_ measurementType: String, _ primaryMuscle: String?, _ save: Bool) -> Void

    @State private var mt = "weight_reps"
    @State private var muscle = ""
    @State private var save = !OfflineState.shared.offline
    @ObservedObject private var offlineState = OfflineState.shared

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        MutedText("How is it measured?")
                        ChipRow(
                            options: [
                                ("weight_reps", "Weight × reps"),
                                ("reps_only", "Reps"),
                                ("duration", "Duration"),
                                ("distance_duration", "Distance + duration"),
                            ],
                            selected: mt
                        ) { mt = $0 }
                        MutedText("Primary muscle (optional)")
                        ChipRow(
                            options: [("", "None")] + MUSCLE_LANDMARKS.keys.sorted().map {
                                ($0, $0.replacingOccurrences(of: "_", with: " ").capitalized)
                            },
                            selected: muscle
                        ) { muscle = $0 }
                        ToggleRow(label: "Save to my exercises", checked: save) { save = $0 }
                            .disabled(offlineState.offline)
                        if offlineState.offline { MutedText("Catalog changes need a connection. This exercise will be saved in your workout.") }
                    }
                    .disabled(submit.editsLocked)
                    .padding(16)
                    FormActionMessage(error: submit.error,
                        onRetry: submit.canRetry ? { onAdd(mt, muscle.isEmpty ? nil : muscle, true) } : nil,
                        retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                        onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                        .padding(.horizontal, 16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Add “\(name)”")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: onDismiss) }
                ToolbarItem(placement: .confirmationAction) {
                    Button(submit.saving ? "Adding…" : "Add") { onAdd(mt, muscle.isEmpty ? nil : muscle, save && !offlineState.offline) }
                        .fontWeight(.semibold)
                        .disabled(submit.editsLocked)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

// MARK: - pre-save finish summary

/// A routine replacement whose copy is stored but whose original DossierMD refused to delete.
/// TWIN: Android ui/ExerciseScreen.kt `ROUTINE_CLEANUP_REFUSED` / web AddWorkoutDialog.
let routineCleanupRefused = "The new copy was saved, but the original routine could not be removed."

// TWIN: Android ExerciseScreen.kt; web WorkoutFinishSummary retains the same exact seconds.
func workoutFinishSecondsW(_ elapsedSec: Int64?, _ durationInput: String, _ setSeconds: Int) -> Double {
    if let elapsedSec { return Double(elapsedSec) }
    if let seconds = parseDurationToSecondsW(durationInput) { return Double(seconds) }
    return Double(setSeconds)
}

/// Pre-save finish summary: nothing writes until "Done"; a failed save keeps everything
/// and swaps the button to Retry. Twin of the Android WorkoutFinishSummary.
private struct WorkoutFinishSummary: View {
    let live: Bool
    let elapsedSec: Int64?
    let durationInput: String
    // Set when a live clock ran on: the real length must be entered before Done.
    let realLength: Binding<String>?
    // Already captured: Retry resends exactly that, so the length can't change any more.
    let captured: Bool
    let exercises: [EditExercise]
    let system: String
    let priorPRsFor: (String) -> ExercisePRsK
    let weekMinutesBefore: Double
    let weekMinutesTarget: Int
    // False when the session's day falls outside the current ISO week — the weekly
    // before→after line would be a lie for a backdated log.
    var weekCounts: Bool = true
    let busy: Bool
    let error: String?
    let onDone: () -> Void
    let onBack: () -> Void

    private var realLengthSeconds: Int64? { elapsedSec.flatMap { liveWorkoutSeconds($0, durationInput) } }
    private var lengthMissing: Bool { realLength != nil && realLengthSeconds == nil }

    var body: some View {
        let dtos: [(String, [WorkoutSetDto])] = exercises.map { ex in (ex.name, ex.sets.map { $0.toDto(system) }) }
        let completed = dtos.reduce(0) { $0 + $1.1.filter { $0.completed }.count }
        let volumeKg = dtos.reduce(0.0) { acc, pair in
            acc + pair.1.reduce(0.0) { a, st in
                (st.completed && st.set_type != "warmup" && (st.weight ?? 0.0) > 0 && (st.reps ?? 0) > 0)
                    ? a + st.weight! * Double(st.reps!) : a
            }
        }
        let distanceM = dtos.reduce(0.0) { acc, pair in
            acc + pair.1.reduce(0.0) { $0 + ($1.completed ? ($1.distance_m ?? 0.0) : 0.0) }
        }
        let setSeconds = dtos.reduce(0) { acc, pair in
            acc + pair.1.reduce(0) { $0 + ($1.completed ? ($1.duration_seconds ?? 0) : 0) }
        }
        let durationSeconds = realLength == nil
            ? workoutFinishSecondsW(elapsedSec, durationInput, setSeconds) : Double(realLengthSeconds ?? 0)
        let durationMin = durationSeconds / 60.0
        let prLines: [String] = dtos.flatMap { name, sets -> [String] in
            let prior = priorPRsFor(name)
            var lines: [String] = []
            for st in sets where st.completed {
                for b in setPrBadges(st, prior) {
                    let line = "\(name) — \(b)"
                    if !lines.contains(line) { lines.append(line) }
                }
            }
            return lines
        }

        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        if let error {
                            Text(error).font(.caption).foregroundStyle(Color.brandDestructive)
                        }
                        if let realLength, let elapsedSec {
                            Text(realLengthPrompt(elapsedSec))
                            Field("Workout length (h:mm or minutes)", text: realLength, keyboard: .numbersAndPunctuation)
                                .accessibilityHint(lengthMissing && !durationInput.isBlank ? realLengthError : "")
                                .disabled(busy || captured)
                            if lengthMissing && !durationInput.isBlank { Text(realLengthError).foregroundStyle(Color.brandDestructive) }
                        }
                        if durationMin > 0 { SummaryRow("Duration", formatDurationW(durationSeconds)) }
                        SummaryRow("Exercises", "\(exercises.count)")
                        SummaryRow("Completed sets", "\(completed)")
                        if volumeKg > 0 { SummaryRow("Volume", formatVolumeW(volumeKg, system)) }
                        if distanceM > 0 { SummaryRow("Distance", formatDistanceW(distanceM)) }
                        if !prLines.isEmpty {
                            Text("PRs earned").font(.caption).fontWeight(.semibold)
                            ForEach(prLines, id: \.self) { MutedText($0) }
                        }
                        if durationMin > 0 && weekCounts {
                            SummaryRow("Week", "\(Int(weekMinutesBefore.rounded())) → \(Int((weekMinutesBefore + durationMin).rounded())) of \(weekMinutesTarget) min")
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(live ? "Workout complete" : "Ready to log")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Keep editing", action: onBack).disabled(busy)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "Saving…" : (error != nil ? "Retry save" : "Done"), action: onDone)
                        .fontWeight(.semibold)
                        .disabled(busy || lengthMissing)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(busy)
    }
}

private struct SummaryRow: View {
    let label: String
    let value: String

    init(_ label: String, _ value: String) {
        self.label = label
        self.value = value
    }

    var body: some View {
        HStack {
            MutedText(label)
            Spacer(minLength: 0)
            Text(value).font(.subheadline).fontWeight(.semibold)
        }
    }
}

/// A compact bordered numeric input with a caption label above — the inline set/rest fields
/// (Android's small OutlinedTextField). Distinct from the full-width `Field`; used only here.
/// `duration = true` (the "mm:ss" fields) switches to a numbers-and-punctuation keyboard —
/// the decimal pad has no ':' key, so mm:ss was untypeable. Preserve raw text and validate the
/// complete duration before saving.
private struct CompactNumField: View {
    let label: String
    @Binding var text: String
    var duration: Bool = false

    var body: some View {
        if !duration && !["reps", "RIR", "sec"].contains(label) {
            DecimalField(label, text: $text, error: !text.isBlank && parseNumber(text) == nil ? "Enter a number." : nil,
                showHint: false, compact: true) { _, _ in }
        } else {
            let invalid = !text.isBlank && (duration ? parseDurationToSecondsW(text) == nil : Int(text) == nil)
            VStack(alignment: .leading, spacing: 2) {
                Text(label).font(.caption2).foregroundStyle(Color.brandMutedFg)
                TextField(label, text: $text)
                    .keyboardType(duration ? .numbersAndPunctuation : .numberPad)
                    .multilineTextAlignment(.leading)
                    .padding(.horizontal, 8).padding(.vertical, 8)
                    .background(RoundedRectangle(cornerRadius: 8).fill(Color.brandCard))
                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.brandBorder, lineWidth: 1))
                    .accessibilityLabel(label)
                    .accessibilityHint(invalid ? "Enter a valid duration or whole number." : "")
                if invalid { Text("Enter a valid duration or whole number.").font(.caption).foregroundStyle(Color.brandDestructive) }
            }
        }
    }
}

/// Trimmed string, or nil when blank (the `.trim().ifBlank { null }` idiom).
private func trimToNil(_ s: String) -> String? {
    let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
    return t.isEmpty ? nil : t
}

/// Current epoch milliseconds (the `System.currentTimeMillis()` substitution).
private func currentMillisW() -> Int64 {
    Int64((Date().timeIntervalSince1970 * 1000).rounded(.down))
}

// TWIN: web AddWorkoutDialog durationMin / Android WorkoutEditorDialog duration_min.
func workoutDurationMinutesForSaveW(_ input: String, _ live: Bool) -> Double? {
    guard !live, let seconds = parseDurationToSecondsW(input), seconds > 0 else { return nil }
    return Double(seconds) / 60.0
}
