import SwiftUI

// Port of android ui/NutritionScreen.kt (part 1: the screen + cards + charts + the
// serving/water/mass unit twins). The form dialogs (AddFoodDialog / CreateMealPresetDialog /
// NutritionTargetsDialog / MealsEditorDialog) live in Screens/NutritionDialogs.swift to keep
// this file under the size cap — the unit-conversion helpers they share are internal here
// (Kotlin had them file-private in the one file; the split forces internal visibility).
//
// Diet diary — the iOS mirror of the web Nutrition (MyFitnessPal-style) page.
// Member selector + day navigation, a daily calorie/macro summary against the
// goal, and meals (breakfast/lunch/dinner/snack) each with an add-food dialog and
// tap-to-delete entries. Food names + nutrients are decrypted server-side.

struct NutritionScreen: View {
    let vm: MainViewModel
    let session: Session
    var preselectMemberId: String? = nil

    @ObservedObject private var activePerson = ActivePerson.shared
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var membersRetry = 0

    init(vm: MainViewModel, session: Session, preselectMemberId: String? = nil) {
        self.vm = vm
        self.session = session
        self.preselectMemberId = preselectMemberId
    }

    var body: some View {
        let fid = session.activeFamilyId
        let memberList = members.value ?? []
        // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
        let memberId = preselectMemberId ?? activePerson.memberId ?? session.selfMemberId
            ?? memberList.first?.id

        Group {
            if let memberId {
                NutritionBody(vm: vm, session: session, fid: fid, memberId: memberId)
            } else {
                ScreenColumn("Nutrition") {
                    ListState(state: members, empty: "Add a person first.", onRetry: { membersRetry += 1 }) { (_: [MemberDto]) in
                        CenteredLoader()
                    }
                }
            }
        }
        .loadTask(id: "\(fid)|\(membersRetry)", into: $members) { [api = vm.repo.api] in
            try await api.members(fid)
        }
    }
}

/// The member-resolved page body — holds the day/refresh state and every fetch (the Kotlin
/// screen after its null-member early return).
private struct NutritionBody: View {
    let vm: MainViewModel
    let session: Session
    let fid: String
    let memberId: String

    @State private var day = today()
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    /// Bumped when a water log is saved: the card empties its amount only then, so a failed or
    /// unconfirmed log keeps what was typed (TWIN: Android WaterCard `write.receivedCount`).
    @State private var waterLogged = 0
    // The shared range selector drives both the trend chart and how far back the
    // food-entries fetch reaches (presets → days; 1Y/All → 365; Custom → its span).
    @State private var trendRange = TimeRangeSel(preset: "14d")
    @State private var goalsOpen = false
    @State private var mealsOpen = false
    @State private var addMeal: String? = nil
    @State private var deleteEntry: FoodEntryOut? = nil
    @State private var createPresetOpen = false
    @State private var deletePreset: MealPresetOut? = nil
    // Bumped after creating/logging/deleting a preset so the list refetches.
    @State private var presetRefresh = 0
    // Water and a saved-meal re-log are keyed quick logs: each retained attempt locks its card on a
    // lost answer, says why on that card, and Retry resends the frozen entry.
    // TWIN: Android NutritionScreen.kt waterCreate / presetLog. Each saved meal owns its attempt
    // (its own endpoint), so logging another meal never swallows or re-keys this one; the card says
    // the last-tapped meal's outcome (web SavedMealsTab presetTarget). Attempts are per person and
    // viewed day, held in the session's CreateSubmitStore (a person switch
    // hides them, returning restores them with the same key).
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    @State private var presetLogTarget: String?
    private var waterOwner: WriteOwner { formWriteOwner(vm.repo, fid, memberId, "measurements", userId: session.me.id) }
    private var waterRow: String { "water|\(day)" }
    private var waterSubmit: CreateSubmit {
        get { submitStore[waterOwner, row: waterRow] }
        nonmutating set { submitStore[waterOwner, row: waterRow] = newValue }
    }
    private func presetOwner(_ presetId: String) -> WriteOwner {
        formWriteOwner(vm.repo, fid, memberId, "meal-presets/\(presetId)/log", userId: session.me.id)
    }
    /// The last-tapped saved meal's own attempt (a fresh one before any tap).
    private var presetLogSubmit: CreateSubmit {
        get { presetLogTarget.map { submitStore[presetOwner($0), row: day] } ?? CreateSubmit() }
        nonmutating set { if let target = presetLogTarget { submitStore[presetOwner(target), row: day] = newValue } }
    }

    // Food units follow the family setting (Settings → Food & nutrition units).
    @State private var usage: LoadState<UsageOut> = .loading
    @State private var entries: LoadState<FoodHistoryRead> = .loading
    @State private var goal: LoadState<NutritionGoalOut> = .loading
    @State private var presets: LoadState<[MealPresetOut]> = .loading
    // Energy expended (calorie-balance card) — synced calories_burned readings.
    @State private var measurements: LoadState<[MeasurementOut]> = .loading
    // Water quick-log readings (7-day window ending on the viewed day).
    @State private var waterReadings: LoadState<[MeasurementOut]> = .loading
    @StateObject private var captures = PendingCaptures()
    @State private var waterProjection = PendingProjection<MeasurementOut>()
    @State private var foodProjection = FoodProjection()
    @State private var waterRefreshError: String?
    @State private var foodRefreshError: String?
    @State private var goalRefreshError: String?
    // Focus return for the page's four sheets: the launcher captured before each
    // opens; the sheet's onDismiss finishes after it has actually gone. A routed quick-add "Food"
    // claims the shell's Add launch instead.
    @Environment(\.focusHandoff) private var focusHost
    @Environment(\.focusRoute) private var focusRoute
    @StateObject private var targetsAnchor = FocusAnchor()
    @StateObject private var mealsAnchor = FocusAnchor()
    @StateObject private var addFoodAnchors = FocusAnchorSet()
    @StateObject private var savedMealAnchor = FocusAnchor()
    @StateObject private var targetsSheet = FocusPresentation()
    @StateObject private var mealsSheet = FocusPresentation()
    @StateObject private var addFoodSheet = FocusPresentation()
    @StateObject private var savedMealSheet = FocusPresentation()

    init(vm: MainViewModel, session: Session, fid: String, memberId: String) {
        self.vm = vm
        self.session = session
        self.fid = fid
        self.memberId = memberId
    }

    /// Capture the launcher (or claim a routed quick add, `anchor` nil) as a sheet opens.
    private func present(_ sheet: FocusPresentation, from anchor: FocusAnchor?) {
        focusHost?.open(sheet, from: anchor?.target, route: focusRoute)
    }

    // First logged item (goal saved OR food logged) completes the nutrition setup step, synced —
    // matches the web page (empty diary → prompt; either action marks it done).
    private func completeNutritionSetup() {
        if session.onboarding["nutrition"] == nil { vm.markOnboarding("nutrition", "done") }
    }

    /// The ONE sender for a water log and its Retry (a closure, so both resend this exact frozen
    /// reading through the keyed wrapper).
    private var sendWater: (WriteSnapshot) -> Void { { proposal in
        let repo = vm.repo
        let row = waterRow
        var write = submitStore[proposal.owner, row: row]
        guard formWriteCurrent(proposal, repo: repo), let frozen = write.begin(snapshot: proposal) else { return }
        submitStore[proposal.owner, row: row] = write
        let attempt = write.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await repo.logMeasurement(snapshot.owner.familyId, try snapshot.decoded(MeasurementCreate.self),
                    frozenBodyJson: snapshot.bodyJson, idempotencyKey: snapshot.key)
            }
            // A log hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: row, attempt: attempt, result) else { return }
            if result.outcome != nil { refresh += 1; waterLogged += 1 }
        }
    } }

    /// The ONE sender for a saved-meal re-log and its Retry. Capture the preset log first; a
    /// sender refusal stays reviewable, and the retained read keeps the loaded day through an
    /// offline refresh.
    private var sendPresetLog: (String, WriteSnapshot) -> Void { { presetId, proposal in
        let repo = vm.repo
        // The meal's own attempt: its endpoint names the preset, its row the viewed day.
        let row = day
        var write = submitStore[proposal.owner, row: row]
        guard formWriteCurrent(proposal, repo: repo), let frozen = write.begin(snapshot: proposal) else { return }
        submitStore[proposal.owner, row: row] = write
        let attempt = write.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await repo.logMealPreset(snapshot.owner.familyId, presetId, try snapshot.decoded(MealPresetLog.self), idempotencyKey: snapshot.key)
            }
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: row, attempt: attempt, result) else { return }
            if result.outcome != nil { refresh += 1; completeNutritionSetup() }
        }
    } }

    /// The person's configured meal slots (custom or default) plus any meal that already
    /// has entries (so removing a slot never hides logged food).
    private func dayMeals(_ g: NutritionGoalOut?, _ list: [FoodEntryOut]) -> [String] {
        var out: [String] = []
        for m in mealsFor(g) + list.map(\.meal) where !out.contains(m) { out.append(m) }
        return out
    }

    /// The meal sections: the person's slots plus any meal that already has entries. Its own view
    /// builder, because inline it pushed `body` past the type checker's time limit.
    @ViewBuilder
    private func mealSections(_ meals: [String], list: [FoodEntryOut], foodKnown: Bool, editable: Bool, imperial: Bool, repo: DossierMDRepository) -> some View {
        ForEach(meals, id: \.self) { meal in
            let mealEntries = list.filter { $0.meal == meal }
            let mealKcal = mealEntries.reduce(0.0) { $0 + $1.nutrients.calories }
            let total: String = foodKnown ? "\(Int(mealKcal)) kcal" : "Total unknown"
            SectionCard("\(mealLabel(meal)) · \(total)") {
                if editable {
                    Button { present(addFoodSheet, from: addFoodAnchors(meal)); addMeal = meal } label: {
                        Text("Add to \(mealLabel(meal))").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .focusReturnTarget(addFoodAnchors(meal))
                    .accessibilityIdentifier("nutrition-add-food")
                }
                if mealEntries.isEmpty {
                    MutedText(foodKnown ? "Nothing logged." : "Food history unavailable.")
                } else {
                    ForEach(mealEntries) { e in
                        FoodEntryRow(
                            entry: e,
                            imperial: imperial,
                            onClick: editable && !e.id.hasPrefix("pending:") ? { deleteEntry = e } : nil,
                            repo: repo,
                            familyId: fid
                        )
                    }
                }
            }
        }
    }

    /// The day page and its reads. Split from `body` (which adds the sheets and alerts)
    /// because as one expression it passed the type checker's time limit.
    @ViewBuilder
    private var page: some View {
        let repo = vm.repo
        let captureRead = captures.current(repo)
        let editable = canEdit(session) // read-only viewers get no write affordances
        let imperial = usage.value?.nutrition_units == "imperial"
        let trendDays = trendDaysFor(trendRange)

        // Widen the fetch window to cover the selected trend period: start =
        // viewed day minus (trendDays - 1), end = viewed day. The day view / daily
        // summary only use the viewed day, which stays inside this window.
        let trendStart = addDays(day, -Int64(trendDays - 1))
        let foodScope: String = "\(memberId)|\(trendStart)|\(day)"
        let waterStart = addDays(day, -6)
        let waterWindow = measurementFetchBounds(TimeRangeSel(preset: "custom", start: waterStart, end: day))
        // The fetch spans the whole trend window; the day view uses only the viewed day.
        let unconfirmed = captureRead.writes.filter { $0.confirmedId == nil }
        let foodAnswer: FoodHistoryRead? = entries.value.flatMap { $0.scope == foodScope ? $0 : nil }
        let unconfirmedFood = projectFood([], unconfirmed.filter { $0.mayBeIn(foodAnswer) }, fid, memberId, nil).contains { $0.logged_on >= trendStart && $0.logged_on <= day }
        let foodBaseline = foodProjection.adopt(foodAnswer, awaitingIdentity: !captureRead.ready || unconfirmedFood, failed: entries.error != nil)
        let windowEntries: [FoodEntryOut] = foodBaseline?.rows ?? []
        let pendingFood = foodProjection.waiting(captureRead.writes)
        let projectedFood = projectFood(windowEntries, pendingFood, fid, memberId, nil).filter { $0.logged_on >= trendStart && $0.logged_on <= day }
        let list = projectedFood.filter { $0.logged_on == day }
        let unconfirmedWater = projectHydration([], unconfirmed, fid, memberId, nil, window: waterWindow).isEmpty == false
        let waterBaseline = waterProjection.baseline(waterReadings.value, !captureRead.ready || unconfirmedWater, failed: waterReadings.error != nil)
        let pendingWater = waterProjection.update(captureRead.writes, Set((waterBaseline ?? []).map(\.id)))
        let waterRows = projectHydration(waterBaseline ?? [], pendingWater, fid, memberId, nil, window: waterWindow).filter { measurementContains($0.measured_at, waterWindow) }
        let g = goal.value
        let energyWindow = measurementFetchBounds(TimeRangeSel(preset: "custom", start: day, end: day))
        let expendedOriginals = (measurements.value ?? []).filter {
            ($0.metric_type == "calories_burned" || ($0.metric_type == "other" && $0.custom_metric == "calories_burned")) && measurementContains($0.measured_at, energyWindow)
        }
        let expendedDay: Double? = expendedDailyKcal(expendedOriginals)
        let intakeKcal: Double = list.reduce(0.0) { $0 + $1.nutrients.calories }
        let foodWindowLabel: String = "\(fmtDate(foodBaseline?.start ?? trendStart))–\(fmtDate(day))"
        let foodKnown = foodBaseline != nil
        // A saved copy may start inside the trend window; the days before it are unknown, not empty.
        let foodWindowKnown: Bool = foodBaseline.map { $0.start <= trendStart } ?? false
        // The phone does not hold a saved meal's nutrients, so a queued one cannot be counted yet.
        let savedMealQueued: Bool = foodCaptured(pendingFood, fid, memberId, day...day, kinds: ["meal_preset_log"])
        let savedMealWaiting: Bool = foodCaptured(pendingFood.filter { $0.willReplay || $0.confirmedId != nil }, fid, memberId, day...day, kinds: ["meal_preset_log"])
        let foodLoading: Bool = foodAnswer == nil && entries.error == nil

        ScreenColumn("Nutrition") {
            // First-run setup takes over the page for a fresh, editable account whose food diary is
            // still empty (parity with the web page — keyed on entries, not the goal; the whole day
            // view is hidden during first-run). Also the fix for "goals unreachable until one exists":
            // the CTA opens the goal editor. Marks done on goal save OR first food logged.
            if g != nil && foodWindowKnown && !savedMealQueued && windowEntries.isEmpty && list.isEmpty && onboardingActive(session, "nutrition") {
                PageSetup(
                    session: session,
                    pageKey: "nutrition",
                    title: "Set your daily goals",
                    description: "Set your calorie and macro targets, then log meals against them — your day fills in with rings and trends like the preview behind this.",
                    primaryLabel: "Set your daily goals",
                    onPrimary: { present(targetsSheet, from: nil); goalsOpen = true },
                    onSkip: { vm.markOnboarding("nutrition", "skipped") },
                    icon: "fork.knife",
                    sample: .RINGS
                )
            } else {
                // Compact day stepper — the date label between the chevrons IS the date picker (tap
                // it to jump to any day); no separate "Jump to date" field on its own line.
                HStack {
                    Button("‹ Prev") { day = addDays(day, -1) }
                        .buttonStyle(.borderless)
                    Spacer()
                    DatePickerButton(value: day, onChange: { picked in
                        if !picked.isEmpty { day = picked }
                    }) {
                        Text(day == today() ? "Today · \(fmtDate(day))" : fmtDate(day))
                            .font(.headline)
                            .fontWeight(.semibold)
                            .foregroundStyle(Color.brandForeground)
                    }
                    Spacer()
                    Button("Next ›") { day = addDays(day, 1) }
                        .buttonStyle(.borderless)
                        .disabled(day >= today())
                }
                if day != today() {
                    Button("Jump to today") { day = today() }
                        .buttonStyle(.borderless)
                }

                if editable {
                    HStack(spacing: 8) {
                        Button { present(targetsSheet, from: targetsAnchor); goalsOpen = true } label: {
                            Text("Targets").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .focusReturnTarget(targetsAnchor)
                        .accessibilityIdentifier("nutrition-targets")
                        Button { present(mealsSheet, from: mealsAnchor); mealsOpen = true } label: {
                            Text("Meals").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .focusReturnTarget(mealsAnchor)
                        .accessibilityIdentifier("nutrition-meals")
                    }
                    // Both editors save the whole record: opened on a goal that was never read, they
                    // would write the defaults over the saved one.
                    .disabled(g == nil)
                }
                if case .failed = goal {
                    SectionReadError(message: "Couldn't load your targets. The defaults are shown.") { refresh += 1 }
                }

                CaptureRefusalNotice(writes: captureRead.writes, familyId: fid, kinds: ["food_entry", "meal_preset_log", "measurement"])

                // Daily summary.
                if let foodRefreshError { MutedText("Showing food saved for \(foodWindowLabel). Refresh unavailable: \(foodRefreshError)") }
                if goalRefreshError != nil { MutedText("Using your last saved targets.") }
                if foodBaseline != nil {
                    DailySummaryCard(entries: list, goal: g, imperial: imperial)
                    if savedMealWaiting { MutedText(SAVED_MEAL_WAITING) }
                } else {
                    MutedText(foodLoading ? "Loading…" : "Food totals unknown. This day's food couldn't be loaded.")
                }
                if list.contains(where: { $0.id.hasPrefix("pending:") }) { MutedText("Includes food saved on this device · Pending sync") }
                if waterRows.contains(where: { $0.id.hasPrefix("pending:") }) { MutedText("Includes water saved on this device · Pending sync") }

                if waterRefreshError != nil { MutedText("Showing saved water. Refresh unavailable.") }
                if waterBaseline == nil { MutedText("Water history unknown; only captures saved on this device are shown.") }

                // Water quick-log (hydration measurements — same series the health importers use).
                WaterCard(
                    readings: waterRows,
                    day: day,
                    imperial: imperial,
                    editable: editable,
                    targetMl: Double(g?.water_target_ml ?? 2000),
                    error: nil,
                    logged: waterLogged,
                    onLog: { ml in
                        guard !waterSubmit.editsLocked else { return }
                        // Capture is durable before returning; the shared projection adds it.
                        // Sender refusals remain visible as review receipts. Frozen once here, so
                        // Retry resends this exact reading.
                        let reading = MeasurementCreate(
                            member_id: memberId,
                            metric_type: "other",
                            value: ml,
                            unit: "ml",
                            // Midday-UTC of the viewed day, clamped to now so a morning
                            // log is never "in the future" (web twin ditto).
                            measured_at: hydrationMeasuredAt(day),
                            source: "manual",
                            custom_metric: "hydration"
                        )
                        do { sendWater(try formWriteSnapshot(reading, owner: waterOwner, submit: waterSubmit)) }
                        catch { waterSubmit.end(formWriteFailureMessage(error, "Couldn't log that water.")) }
                    },
                    onDelete: { id in
                        actions.run("water|\(id)", "Couldn't delete this reading.", deleting: true) {
                            try await repo.api.deleteMeasurement(fid, id)
                        } onDone: { refresh += 1 }
                    }
                )
                .disabled(waterSubmit.editsLocked)
                FormActionMessage(error: waterSubmit.error,
                    onRetry: waterSubmit.canRetry ? { if let snapshot = waterSubmit.snapshot { sendWater(snapshot) } } : nil,
                    retryEnabled: !waterSubmit.saving, failureRevision: waterSubmit.failureRevision,
                    onStartNewAfterReview: waterSubmit.phase == .PARKED ? { waterSubmit.startNewAfterReview() } : nil)

                // Calories in (food) vs out (synced) vs net — only when expenditure has synced.
                if expendedDay == nil && !expendedOriginals.isEmpty { MutedText("Energy expenditure unavailable — no compatible saved kcal readings.") }
                if let note = expendedEnergyExclusionNote(expendedOriginals) { MutedText(note) }
                if let expendedDay, foodKnown {
                    CalorieBalanceCard(
                        intake: intakeKcal,
                        expended: expendedDay
                    )
                }

                // Switchable, range-selectable trend (nutrient + shared 7D/14D/…/All/Custom).
                NutritionTrendCard(
                    entries: projectedFood,
                    known: foodWindowKnown,
                    loading: foodLoading,
                    endDay: day,
                    trendDays: trendDays,
                    range: trendRange,
                    onRangeChange: { trendRange = $0 }
                )

                // Meals — the person's configured slots (custom or default) plus any meal that
                // already has entries (so removing a slot never hides logged food).
                mealSections(dayMeals(g, list), list: list, foodKnown: foodKnown, editable: editable, imperial: imperial, repo: repo)

                // Saved meals — reusable presets re-logged to the diary in one tap.
                if editable {
                    SavedMealsCard(
                        presets: presets.value ?? [],
                        loading: presets.value == nil,
                        error: nil,
                        onCreate: { present(savedMealSheet, from: savedMealAnchor); createPresetOpen = true },
                        onLog: { preset in
                            guard !presetLogSubmit.saving else { return }
                            // Another saved meal is another intent with its OWN attempt, never a
                            // correction of this one; tapping a meal whose attempt is unresolved
                            // shows that attempt again (same key) instead of sending.
                            presetLogTarget = preset.id
                            guard !presetLogSubmit.editsLocked else { return }
                            // Log into the currently-viewed person + day; the preset's own meal is
                            // used (meal = nil).
                            let body = MealPresetLog(member_id: memberId, logged_on: day, meal: nil)
                            do { sendPresetLog(preset.id, try formWriteSnapshot(body, owner: presetOwner(preset.id), submit: presetLogSubmit)) }
                            catch { presetLogSubmit.end(formWriteFailureMessage(error, "Couldn't log this meal.")) }
                        },
                        onDelete: { deletePreset = $0 },
                        createAnchor: savedMealAnchor
                    )
                    .disabled(presetLogSubmit.saving)
                    FormActionMessage(error: presetLogSubmit.error,
                        onRetry: presetLogSubmit.canRetry ? { if let snapshot = presetLogSubmit.snapshot, let target = presetLogTarget { sendPresetLog(target, snapshot) } } : nil,
                        retryEnabled: !presetLogSubmit.saving, failureRevision: presetLogSubmit.failureRevision,
                        onStartNewAfterReview: presetLogSubmit.phase == .PARKED ? { presetLogSubmit.startNewAfterReview() } : nil)
                }

                // Micronutrients (vitamins & minerals) vs reference intake, including the
                // contribution from supplements — a common micronutrient source.
                NutrientsCard(
                    repo: repo,
                    familyId: fid,
                    memberId: memberId,
                    country: session.me.country,
                    day: day,
                    zone: displayZone().identifier,
                    imperial: usage.value?.nutrition_units == "imperial",
                    parentRefresh: refresh,
                    editable: editable
                )
            }
        }
        .actionWriteErrors(actions)
        // The bottom-bar "＋ → Log food" opens the food dialog straight away; it claims the shell's
        // Add launch, so the final close returns to Add.
        .consumeQuickAdd("food") { present(addFoodSheet, from: nil); addMeal = "snack" }
        .loadTask(id: fid, into: $usage) { [api = repo.api] in
            try await api.usage(fid)
        }
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)|\(memberId)")
        .onChange(of: captures.confirmations) { _, _ in refresh += 1 }
        .onChange(of: "\(session.me.id)|\(fid)|\(memberId)|\(day)|\(trendDays)") { _, _ in
            foodProjection = FoodProjection(); waterProjection = PendingProjection<MeasurementOut>()
        }
        .retainedLoadTask(identity: "\(session.me.id)|\(fid)|\(memberId)|\(day)|\(trendDays)", id: refresh, into: $entries, refreshError: $foodRefreshError) {
            // Day totals: the whole window, or offline the saved copy's days up to the viewed one, or
            // a failed read. Never a prefix.
            var read = try await repo.foodHistory(fid, memberId: memberId, start: trendStart, end: day)
            read.scope = foodScope
            let answer = read
            await MainActor.run { if !Task.isCancelled { foodProjection.offer(answer) } }
            return read
        }
        .retainedLoadTask(identity: "\(session.me.id)|\(fid)|\(memberId)", id: refresh, into: $goal, refreshError: $goalRefreshError) { [api = repo.api] in
            try await api.nutritionGoal(fid, memberId: memberId)
        }
        .loadTask(id: presetRefresh, into: $presets) { [api = repo.api] in
            try await api.mealPresets(fid)
        }
        .loadTask(id: "\(session.me.id)|\(fid)|\(memberId)|\(energyWindow.start)|\(energyWindow.end)|\(energyWindow.tz)|\(refresh)|energy", into: $measurements) { [api = repo.rawApi] in
            // Exact totals cannot use the sampled vault; honour the foreground offline latch.
            guard await MainActor.run(body: { !OfflineState.shared.shortCircuit }) else { throw URLError(.notConnectedToInternet) }
            return try await api.measurements(fid, memberId: memberId, start: energyWindow.start, end: energyWindow.end, tz: energyWindow.tz)
        }
        // 7-day window ending on the viewed day powers today's total + the history bars.
        // Hydration history is fetched separately at full resolution — totals need every reading.
        .retainedLoadTask(identity: "\(session.me.id)|\(fid)|\(memberId)|\(day)|water|\(waterWindow.tz)", id: refresh, into: $waterReadings, refreshError: $waterRefreshError) { [api = repo.api] in
            try await api.measurements(
                fid,
                memberId: memberId,
                metricType: "other",
                start: waterWindow.start,
                end: waterWindow.end,
                tz: waterWindow.tz
            )
        }
    }

    private var pageWithSheets: some View {
        let repo = vm.repo
        let imperial = usage.value?.nutrition_units == "imperial"
        let g = goal.value
        return page
        .sheet(isPresented: $goalsOpen, onDismiss: { focusHost?.dismissed(targetsSheet) }) {
            NutritionTargetsDialog(
                goal: g,
                country: session.me.country,
                defaultTab: "macros",
                imperial: imperial,
                onDismiss: { goalsOpen = false },
                onSave: { update in
                    _ = try await repo.api.setNutritionGoal(fid, memberId: memberId, update)
                    completeNutritionSetup()
                },
                onSaved: {
                    goalsOpen = false
                    refresh += 1
                }
            )
            .focusPresented(targetsSheet)
        }
        .sheet(isPresented: $mealsOpen, onDismiss: { focusHost?.dismissed(mealsSheet) }) {
            MealsEditorDialog(
                goal: g,
                onDismiss: { mealsOpen = false },
                onSave: { slots in
                    _ = try await repo.api.setNutritionGoal(
                        fid,
                        memberId: memberId,
                        NutritionGoalUpdate(
                            calorie_target: g?.calorie_target ?? 2000,
                            protein_g: g?.protein_g ?? 100,
                            carbs_g: g?.carbs_g ?? 250,
                            fat_g: g?.fat_g ?? 67,
                            water_target_ml: g?.water_target_ml ?? 2000,
                            dri_preset: g?.dri_preset ?? "",
                            nutrient_targets: g?.nutrient_targets ?? [:],
                            meals: slots
                        )
                    )
                },
                onSaved: {
                    mealsOpen = false
                    refresh += 1
                }
            )
            .focusPresented(mealsSheet)
        }
        .sheet(
            isPresented: Binding(
                get: { addMeal != nil },
                set: { if !$0 { addMeal = nil } }
            ),
            onDismiss: { focusHost?.dismissed(addFoodSheet) }
        ) {
            if let meal = addMeal {
                AddFoodDialog(
                    repo: repo,
                    photoPolicyAllowed: session.featureFlagsLive && session.flag("food_estimate_photo"),
                    familyId: fid,
                    memberId: memberId,
                    day: day,
                    initialMeal: meal,
                    imperial: imperial,
                    onDismiss: { addMeal = nil },
                    onLogged: { batch in
                        if let batch, batch.logged_on != day {
                            Task {
                                _ = try? await repo.api.foodEntryHistory(fid, memberId: batch.member_id,
                                    start: batch.logged_on, end: batch.logged_on)
                            }
                        }
                        addMeal = nil
                        refresh += 1
                        completeNutritionSetup()
                    }
                )
                .focusPresented(addFoodSheet)
            }
        }
        .sheet(isPresented: $createPresetOpen, onDismiss: { focusHost?.dismissed(savedMealSheet) }) {
            CreateMealPresetDialog(
                repo: repo,
                writeOwner: formWriteOwner(repo, fid, memberId, "meal-presets", userId: session.me.id),
                onDismiss: { createPresetOpen = false },
                onSave: { snapshot in
                    _ = try await repo.api.createMealPreset(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                },
                onSaved: {
                    createPresetOpen = false
                    presetRefresh += 1
                }
            )
            .focusPresented(savedMealSheet)
        }
    }

    var body: some View {
        let repo = vm.repo
        return pageWithSheets
        // Another person or day shows its own attempts: the card says the first saved meal with a
        // retained attempt there, if any. A person switch hides this person's attempts (every
        // endpoint, so every meal) and returning restores them; the session boundary erases them.
        .onChange(of: "\(session.me.id)|\(fid)|\(memberId)|\(day)") { _, _ in
            presetLogTarget = (presets.value ?? []).first { submitStore.peek(presetOwner($0.id), row: day)?.snapshot != nil }?.id
        }
        .retainsCreateSubmit(owner: waterOwner, row: waterRow)
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            presetLogTarget = nil
        }
        .alert(
            "Remove food",
            isPresented: Binding(
                get: { deleteEntry != nil },
                set: { if !$0 { deleteEntry = nil } }
            ),
            presenting: deleteEntry
        ) { e in
            Button("Delete", role: .destructive) {
                actions.run("food|\(e.id)", "Couldn't remove this food.", deleting: true) {
                    try await repo.api.deleteFood(fid, e.id)
                } onLanded: { foodProjection.remove(e.id) } onDone: { refresh += 1 }
            }
            Button("Cancel", role: .cancel) { deleteEntry = nil }
        } message: { e in
            Text("Remove \"\(e.name)\" from this day?")
        }
        .alert(
            "Delete saved meal",
            isPresented: Binding(
                get: { deletePreset != nil },
                set: { if !$0 { deletePreset = nil } }
            ),
            presenting: deletePreset
        ) { p in
            Button("Delete", role: .destructive) {
                actions.run("preset|\(p.id)", "Couldn't delete this saved meal.", deleting: true) {
                    try await repo.api.deleteMealPreset(fid, p.id)
                } onDone: { presetRefresh += 1 }
            }
            Button("Cancel", role: .cancel) { deletePreset = nil }
        } message: { p in
            Text("Delete \"\(p.name)\"? Diary entries already logged from it stay.")
        }
    }
}

// --- saved meals -----------------------------------------------------------

/// Saved meals (presets) — the list of reusable meals, each with a one-tap **Log**
/// (re-logs the preset to the current person + day in its own meal slot) and a
/// **Delete**, plus a "New saved meal" action. The macro summary mirrors the web
/// preset row ("420 kcal · 24P/30C/22F").
private struct SavedMealsCard: View {
    let presets: [MealPresetOut]
    let loading: Bool
    let error: String?
    let onCreate: () -> Void
    let onLog: (MealPresetOut) -> Void
    let onDelete: (MealPresetOut) -> Void
    /// "New saved meal" is the create sheet's launcher (focus return).
    let createAnchor: FocusAnchor

    var body: some View {
        SectionCard("Saved meals") {
            MutedText("Quick-log a meal you eat often.")
            if let error {
                Text(error)
                    .font(.footnote)
                    .foregroundStyle(Color.brandDestructive)
            }
            if loading {
                MutedText("Loading…")
            } else if presets.isEmpty {
                MutedText("No saved meals yet.")
            } else {
                ForEach(presets) { p in
                    VStack(spacing: 0) {
                        HStack(spacing: 8) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(p.name).font(.body)
                                MutedText(presetSubtitle(p))
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            Button("Log") { onLog(p) }
                                .buttonStyle(.borderless)
                            Button("Delete") { onDelete(p) }
                                .buttonStyle(.borderless)
                                .foregroundStyle(Color.brandDestructive)
                        }
                        .padding(.vertical, 8)
                        Divider().overlay(Color.brandBorder)
                    }
                }
            }
            Button(action: onCreate) {
                Text("New saved meal").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            .focusReturnTarget(createAnchor)
            .accessibilityIdentifier("nutrition-saved-meal")
        }
    }

    private func presetSubtitle(_ p: MealPresetOut) -> String {
        var s = presetMacroSummary(p.nutrients)
        s += " · " + (p.meal.isEmpty ? p.meal : p.meal.prefix(1).uppercased() + p.meal.dropFirst())
        if let items = p.items, !items.trimmingCharacters(in: .whitespaces).isEmpty {
            s += " · \(items)"
        }
        return s
    }
}

/// "420 kcal · 24P/30C/22F" — the compact macro summary for a saved meal.
private func presetMacroSummary(_ n: Nutrients) -> String {
    "\(Int(n.calories)) kcal · \(Int(n.protein_g))P/\(Int(n.carbs_g))C/\(Int(n.fat_g))F"
}

// --- water / hydration ------------------------------------------------------

/// Volume of a hydration reading in millilitres — manual logs store ml, but synced
/// readings can arrive in l or fl oz (Apple Health / Health Connect). Twin: web
/// NutritionPage hydrationMl.
func hydrationMl(_ m: MeasurementOut) -> Double? {
    guard let checked=measurementForComputation(m), checked.metric_type == "other", (checked.unit ?? "").trimmingCharacters(in:.whitespaces).lowercased() == "ml" else { return nil }
    return checked.value
}

/// A tapered tumbler that fills bottom-up to [fraction] (0–1): a gradient body, a wavy
/// surface, rising bubbles, a rounded base and a glass shine. Twin: web GlassOfWater.
private struct GlassOfWater: View {
    let fraction: Double

    var body: some View {
        let f = min(max(fraction, 0), 1)
        Canvas { context, size in
            let w = size.width
            let h = size.height
            let topInset = w * 0.12
            let botInset = w * 0.22
            let rimTop = h * 0.04
            let base = h * 0.98
            let corner = w * 0.11
            // tapered tumbler with a rounded base
            var glass = Path()
            glass.move(to: CGPoint(x: topInset, y: rimTop))
            glass.addLine(to: CGPoint(x: w - topInset, y: rimTop))
            glass.addLine(to: CGPoint(x: w - botInset, y: base - corner))
            glass.addQuadCurve(
                to: CGPoint(x: w - botInset - corner, y: base),
                control: CGPoint(x: w - botInset, y: base)
            )
            glass.addLine(to: CGPoint(x: botInset + corner, y: base))
            glass.addQuadCurve(
                to: CGPoint(x: botInset, y: base - corner),
                control: CGPoint(x: botInset, y: base)
            )
            glass.closeSubpath()

            var inner = context
            inner.clip(to: glass)
            // faint empty-glass tint
            inner.fill(Path(CGRect(origin: .zero, size: size)), with: .color(Color(hex: 0x1438BDF8)))
            if f > 0.01 {
                let wy = rimTop + (1 - f) * (base - rimTop)
                var water = Path()
                water.move(to: CGPoint(x: 0, y: wy))
                water.addQuadCurve(
                    to: CGPoint(x: w * 0.5, y: wy),
                    control: CGPoint(x: w * 0.25, y: wy - 3)
                )
                water.addQuadCurve(
                    to: CGPoint(x: w, y: wy),
                    control: CGPoint(x: w * 0.75, y: wy + 3)
                )
                water.addLine(to: CGPoint(x: w, y: h))
                water.addLine(to: CGPoint(x: 0, y: h))
                water.closeSubpath()
                inner.fill(
                    water,
                    with: .linearGradient(
                        Gradient(colors: [Color(hex: 0xFF7DD3FC), Color(hex: 0xFF0284C7)]),
                        startPoint: CGPoint(x: 0, y: wy),
                        endPoint: CGPoint(x: 0, y: h)
                    )
                )
                let col = h - wy
                let bubble = Color(hex: 0xCCE0F2FE)
                func drawBubble(_ cx: CGFloat, _ cy: CGFloat, _ r: CGFloat) {
                    inner.fill(
                        Path(ellipseIn: CGRect(x: cx - r, y: cy - r, width: r * 2, height: r * 2)),
                        with: .color(bubble)
                    )
                }
                drawBubble(w * 0.42, wy + col * 0.35, w * 0.045)
                drawBubble(w * 0.56, wy + col * 0.6, w * 0.03)
                drawBubble(w * 0.48, wy + col * 0.8, w * 0.025)
            }
            // vertical glass shine
            inner.fill(
                Path(
                    roundedRect: CGRect(x: topInset + 2, y: rimTop + 6, width: w * 0.06, height: h * 0.68),
                    cornerRadius: 3
                ),
                with: .color(Color(hex: 0x33FFFFFF))
            )
            context.stroke(glass, with: .color(Color(hex: 0xB30EA5E9)), lineWidth: 4)
        }
        .frame(width: 60, height: 76)
        .accessibilityLabel("Glass of water \(Int((f * 100).rounded()))% full")
    }
}

/// Weekday initial (S M T W T F S) for a YYYY-MM-DD date.
private func weekdayInitial(_ iso: String) -> String {
    guard let date = civilDay(iso) else { return "S" }
    // Fixed-UTC calendar: weekday 1 = Sunday … 7 = Saturday.
    switch dayCalendar.component(.weekday, from: date) {
    case 2: return "M"
    case 3: return "T"
    case 4: return "W"
    case 5: return "T"
    case 6: return "F"
    case 7: return "S"
    default: return "S"
    }
}

/// 7-day hydration history: each day's total in a consistent track with a dashed target line,
/// weekday labels, today emphasised, and the average of logged days in the header. Twin: web.
private struct WaterWeekBars: View {
    let dailyMl: [(String, Double?)]
    let targetMl: Double
    let imperial: Bool

    private let fillColor = Color(hex: 0x9938BDF8)
    private let hitColor = Color(hex: 0xFF0EA5E9)
    private let track = Color(hex: 0x1A38BDF8)

    var body: some View {
        let maxV = max(([targetMl] + dailyMl.compactMap { $0.1 }).max() ?? 1.0, 1.0)
        let logged = dailyMl.compactMap { $0.1 }.filter { $0 > 0 }
        let avg:Double? = logged.isEmpty ? nil : logged.reduce(0,+)/Double(logged.count)
        let todayKey = dailyMl.last?.0

        VStack(alignment: .leading, spacing: 0) {
            HStack {
                MutedText("Last 7 days")
                Spacer()
                if let avg { MutedText("avg \(formatWater(avg, imperial))") }
            }
            Spacer().frame(height: 6)
            HStack(alignment: .bottom, spacing: 6) {
                ForEach(dailyMl.indices, id: \.self) { i in
                    let ml = dailyMl[i].1
                    let hit = ml.map { targetMl > 0 && $0 >= targetMl } ?? false
                    GeometryReader { geo in
                        ZStack(alignment: .bottom) {
                            RoundedRectangle(cornerRadius: 4).fill(track)
                            if let ml {
                                RoundedRectangle(cornerRadius: 4).fill(hit ? hitColor : fillColor)
                                    .frame(height: geo.size.height * CGFloat(min(max(ml / maxV,0),1)))
                            } else { Text("—").foregroundStyle(Color.brandMutedFg) }
                        }
                    }.accessibilityLabel(ml.map { "\(dailyMl[i].0): \(formatWater($0,imperial))" } ?? "\(dailyMl[i].0): subtotal unavailable for ml")
                }
            }
            .frame(height: 64)
            .background {
                if targetMl > 0 {
                    GeometryReader { geo in
                        let y = geo.size.height * CGFloat(min(max(1 - targetMl / maxV, 0), 1))
                        Path { p in
                            p.move(to: CGPoint(x: 0, y: y))
                            p.addLine(to: CGPoint(x: geo.size.width, y: y))
                        }
                        .stroke(Color(hex: 0x660EA5E9), style: StrokeStyle(lineWidth: 2, dash: [6, 6]))
                    }
                }
            }
            .accessibilityLabel(
                avg.map { "Water over the last 7 days — average \(formatWater($0,imperial)) per logged day" } ?? "Water over the last 7 days"
            )
            Spacer().frame(height: 4)
            HStack(spacing: 6) {
                ForEach(dailyMl.indices, id: \.self) { i in
                    let date = dailyMl[i].0
                    let isToday = date == todayKey
                    Text(weekdayInitial(date))
                        .font(.caption2)
                        .fontWeight(isToday ? .bold : .regular)
                        .foregroundStyle(isToday ? hitColor : Color.brandMutedFg)
                        .frame(maxWidth: .infinity)
                }
            }
        }
    }
}

/// Water logging — a filling glass toward the daily target, quick / custom / undo logging,
/// and a 7-day history. Amounts respect nutrition_units (ml / fl oz). Twin: web WaterCard.
struct WaterCard: View {
    let readings: [MeasurementOut]
    let day: String
    let imperial: Bool
    let editable: Bool
    let targetMl: Double
    let error: String?
    /// Changes when a log is saved; only then is the typed amount cleared.
    var logged = 0
    let onLog: (Double) -> Void
    let onDelete: (String) -> Void

    @State private var custom = ""

    init(
        readings: [MeasurementOut],
        day: String,
        imperial: Bool,
        editable: Bool,
        targetMl: Double,
        error: String?,
        logged: Int = 0,
        onLog: @escaping (Double) -> Void,
        onDelete: @escaping (String) -> Void
    ) {
        self.readings = readings
        self.day = day
        self.imperial = imperial
        self.editable = editable
        self.targetMl = targetMl
        self.error = error
        self.logged = logged
        self.onLog = onLog
        self.onDelete = onDelete
    }

    var body: some View {
        let hydration = readings.filter {
            $0.metric_type == "other"
                && ($0.custom_metric ?? "").trimmingCharacters(in: .whitespaces).lowercased() == "hydration"
        }
        let zone = displayZone()
        let dayWindow = measurementFetchBounds(TimeRangeSel(preset: "custom", start: day, end: day), zone: zone)
        let todayReadings = hydration.filter { measurementContains($0.measured_at, dayWindow) }
        let savedMl = todayReadings.compactMap { hydrationMl($0) }
        let dayMl = hydrationDailyMl(todayReadings) ?? 0
        let pendingHydration = pendingHydrationHistory(hydration, day, zone: zone)
        // With no target (0 = "no goal"), the glass still fills against a soft reference so it
        // stays a useful "how much today" gauge — the % / progress bar / target line stay hidden.
        let fillRef = targetMl > 0 ? targetMl : WATER_VISUAL_REFERENCE_ML
        let frac = min(max(dayMl / fillRef, 0), 1)
        let pct: Int? = targetMl > 0 ? Int((dayMl / targetMl * 100).rounded()) : nil
        let dailyMl: [(String, Double?)] = (0...6).map { i in
            let d = addDays(day, -(6 - Int64(i)))
            let window = measurementFetchBounds(TimeRangeSel(preset: "custom", start: d, end: d), zone: zone)
            return (d, hydrationDailyMl(hydration.filter { measurementContains($0.measured_at, window) }))
        }

        SectionCard("Water") {
            if !todayReadings.isEmpty && savedMl.isEmpty { MutedText("Water subtotal unavailable for ml — no compatible saved readings.") }
            if todayReadings.count > savedMl.count { MutedText("\(todayReadings.count - savedMl.count) readings are outside the saved ml subtotal.") }
            if todayReadings.isEmpty || !savedMl.isEmpty { HStack(spacing: 16) {
                GlassOfWater(fraction: frac)
                VStack(alignment: .leading, spacing: 2) {
                    Text(
                        formatWater(dayMl, imperial)
                            + (targetMl > 0 ? " / \(formatWater(targetMl, imperial))" : "")
                    )
                    .font(.title3)
                    .fontWeight(.semibold)
                    MutedText(
                        pct != nil
                            ? "\(pct!)% of your daily target"
                            : (dayMl > 0 ? "logged today · no target set" : "No water logged this day")
                    )
                    if targetMl > 0 {
                        Spacer().frame(height: 6)
                        ProgressView(value: frac)
                            .tint(Color.brandPrimary)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            }
            if editable {
                Spacer().frame(height: 10)
                if let error {
                    Text(error)
                        .font(.footnote)
                        .foregroundStyle(Color.brandDestructive)
                }
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(waterQuickAdds(imperial), id: \.0) { label, ml in
                            Button(label) { onLog(ml) }
                                .buttonStyle(.bordered)
                        }
                    }
                }
                Spacer().frame(height: 6)
                DecimalField(waterUnit(imperial), text: $custom,
                    error: nutritionNumberError(custom) ?? (!custom.isEmpty && (parseNumber(custom) ?? 0) <= 0 ? "Enter a positive amount." : nil),
                    action: AnyView(HStack(spacing: 8) {
                        Button("Add") {
                            if let v = parseNumber(custom), v > 0 {
                                onLog(waterFromDisplay(v, imperial))
                            }
                        }
                        .buttonStyle(.bordered)
                        .disabled((parseNumber(custom) ?? 0) <= 0)
                        if !todayReadings.isEmpty && !todayReadings.contains(where: { $0.id.hasPrefix("pending:") }) {
                            Button("Undo") {
                                if let latest = todayReadings.max(by: { $0.measured_at < $1.measured_at }) {
                                    onDelete(latest.id)
                                }
                            }
                            .buttonStyle(.borderless)
                        }
                    }.frame(minHeight: 44))) { _, _ in }
            }
            if dailyMl.contains(where: { $0.1 != nil }) {
                Spacer().frame(height: 12)
                WaterWeekBars(dailyMl: dailyMl, targetMl: targetMl, imperial: imperial)
            }
            if !pendingHydration.isEmpty {
                MutedText("Water saved on this device")
                ForEach(pendingHydration) { original in
                    MutedText("\(fmtDate(original.measured_at)) · \(original.display()) pending on this device")
                }
            }
        }
        .onChange(of: logged) { custom = "" }
    }
}

// --- calorie balance --------------------------------------------------------

/// Calories in (food) vs out (synced energy expenditure) vs net, for the selected day.
private struct CalorieBalanceCard: View {
    let intake: Double
    let expended: Double

    var body: some View {
        let inK = Int(intake)
        let outK = Int(expended)
        let net = inK - outK
        SectionCard {
            HStack {
                Spacer()
                BalanceCell(label: "Intake", value: "\(inK)", color: Color(hex: 0xFF10B981))
                Spacer()
                BalanceCell(label: "Expended", value: "\(outK)", color: Color(hex: 0xFF0EA5E9))
                Spacer()
                BalanceCell(
                    label: "Net (kcal)",
                    value: "\(net > 0 ? "+" : "")\(net)",
                    color: net > 0 ? Color(hex: 0xFFD97706) : Color(hex: 0xFF10B981)
                )
                Spacer()
            }
        }
    }
}

private struct BalanceCell: View {
    let label: String
    let value: String
    let color: Color

    var body: some View {
        VStack(spacing: 2) {
            Text(value)
                .font(.title3)
                .fontWeight(.semibold)
                .foregroundStyle(color)
            MutedText(label)
        }
    }
}

// --- daily summary ----------------------------------------------------------

/// Calories vs goal — a circular progress ring + per-macro progress lines.
private struct DailySummaryCard: View {
    let entries: [FoodEntryOut]
    let goal: NutritionGoalOut?
    let imperial: Bool

    var body: some View {
        let kcal = entries.reduce(0.0) { $0 + $1.nutrients.calories }
        let protein = entries.reduce(0.0) { $0 + $1.nutrients.protein_g }
        let carbs = entries.reduce(0.0) { $0 + $1.nutrients.carbs_g }
        let fat = entries.reduce(0.0) { $0 + $1.nutrients.fat_g }
        let target = goal?.calorie_target ?? 2000
        let consumed = Int(kcal)

        SectionCard("Today's summary") {
            HStack(spacing: 16) {
                CalorieRing(consumed: consumed, target: target)
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        MutedText("Consumed")
                        Spacer()
                        Text("\(consumed) / \(target) kcal")
                            .font(.subheadline)
                            .fontWeight(.semibold)
                    }
                    MacroLine(label: "Protein", consumed: protein, goal: Double(goal?.protein_g ?? 100), imperial: imperial)
                    MacroLine(label: "Carbs", consumed: carbs, goal: Double(goal?.carbs_g ?? 250), imperial: imperial)
                    MacroLine(label: "Fat", consumed: fat, goal: Double(goal?.fat_g ?? 67), imperial: imperial)
                    // How much of this day was guessed rather than measured or looked up.
                    // Text, not a bar: it has to be readable before anything else on the
                    // card is taken as a measurement.
                    let share = estimatedShareLine(estimatedShare(entries))
                    if !share.isEmpty {
                        MutedText(share)
                    }
                }
                .frame(maxWidth: .infinity)
            }
        }
    }
}

/// Circular calorie progress ring — fills clockwise to consumed/target (capped at a
/// full circle), turns red once over the goal, and shows the remaining (or over)
/// calories in the centre. Mirrors the web NutritionPage calorie ring.
private struct CalorieRing: View {
    let consumed: Int
    let target: Int

    var body: some View {
        let remaining = target - consumed
        let over = remaining < 0
        let pct = target > 0 ? min(max(Double(consumed) / Double(target), 0), 1) : 0
        let valStr = "\(abs(remaining))"

        ZStack {
            Canvas { context, size in
                let stroke = StrokeStyle(lineWidth: 12, lineCap: .round)
                let inset: CGFloat = 6 + 6 // Compose padding(6.dp) + half the stroke width
                let rect = CGRect(origin: .zero, size: size).insetBy(dx: inset, dy: inset)
                // Full background track.
                context.stroke(
                    Path(ellipseIn: rect),
                    with: .color(Color.brandMuted),
                    style: stroke
                )
                // Progress arc starting at 12 o'clock, clockwise.
                let ringColor: Color = over ? .brandDestructive : .brandPrimary
                if pct >= 1 {
                    context.stroke(Path(ellipseIn: rect), with: .color(ringColor), style: stroke)
                } else if pct > 0 {
                    var arc = Path()
                    arc.addArc(
                        center: CGPoint(x: size.width / 2, y: size.height / 2),
                        radius: rect.width / 2,
                        startAngle: .degrees(-90),
                        endAngle: .degrees(-90 + 360 * pct),
                        clockwise: false
                    )
                    context.stroke(arc, with: .color(ringColor), style: stroke)
                }
            }
            .frame(width: 120, height: 120)
            .accessibilityLabel("Calorie progress ring — \(consumed) of \(target) kcal, \(abs(remaining)) \(over ? "over" : "left")")
            VStack(spacing: 0) {
                Text(valStr)
                    // Shrink the figure as it lengthens so it never spills past the ring (twin of web).
                    .font(.system(
                        size: CGFloat(min(26, 100 / max(valStr.count, 1))),
                        weight: .bold,
                        design: .serif
                    ))
                    .lineLimit(1)
                MutedText(over ? "over" : "left")
            }
        }
    }
}

// --- person-screen summary card ----------------------------------------------

/// TWIN: Android NutritionScreen.kt `SAVED_MEAL_WAITING`.
let SAVED_MEAL_WAITING = "A saved meal is still syncing, so these totals may not include it yet."

/// Compact today's-nutrition summary for one member — calories vs goal, macro
/// lines, and a couple of recent days — for the person-screen Nutrition section.
/// Reuses [MacroLine] and the daily sums so it stays in lockstep with the full
/// Nutrition page. [onOpenNutrition] navigates to the full screen.
struct PersonNutritionCard: View {
    let entries: [FoodEntryOut]
    let goal: NutritionGoalOut?
    let onOpenNutrition: () -> Void
    var imperial: Bool = false

    var body: some View {
        SectionCard("Nutrition") {
            let todayList = entries.filter { $0.logged_on == today() }
            if entries.isEmpty {
                BlurredPreview(
                    title: "Nothing logged yet",
                    description: "Add a food to any meal — your calorie ring and macros fill in like the preview behind this.",
                    sample: .RINGS
                )
            } else {
                let kcal = todayList.reduce(0.0) { $0 + $1.nutrients.calories }
                let protein = todayList.reduce(0.0) { $0 + $1.nutrients.protein_g }
                let carbs = todayList.reduce(0.0) { $0 + $1.nutrients.carbs_g }
                let fat = todayList.reduce(0.0) { $0 + $1.nutrients.fat_g }
                let target = goal?.calorie_target ?? 2000

                Text("\(Int(kcal)) / \(target) kcal today")
                    .font(.headline)
                    .fontWeight(.semibold)
                if goal == nil { MutedText("No goal set — using defaults.") }
                MacroLine(label: "Protein", consumed: protein, goal: Double(goal?.protein_g ?? 100), imperial: imperial)
                MacroLine(label: "Carbs", consumed: carbs, goal: Double(goal?.carbs_g ?? 250), imperial: imperial)
                MacroLine(label: "Fat", consumed: fat, goal: Double(goal?.fat_g ?? 67), imperial: imperial)
                // The same caveat the diary carries: a summary card is exactly where a rough
                // number gets mistaken for a measured one.
                let todayShare = estimatedShareLine(estimatedShare(todayList))
                if !todayShare.isEmpty { MutedText(todayShare) }

                // Recent days (kcal per logged day), newest-first excluding today.
                let recent = recentDays()
                ForEach(recent.indices, id: \.self) { i in
                    RowItem(title: recent[i].0, subtitle: "\(Int(recent[i].1)) kcal")
                }
            }
            Button(action: onOpenNutrition) {
                Text("Open Nutrition").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
        }
    }

    private func recentDays() -> [(String, Double)] {
        var byDay: [String: Double] = [:]
        for e in entries where e.logged_on != today() {
            byDay[e.logged_on, default: 0] += e.nutrients.calories
        }
        return byDay.map { ($0.key, $0.value) }
            .sorted { $0.0 > $1.0 }
            .prefix(3)
            .map { $0 }
    }
}

private struct MacroLine: View {
    let label: String
    let consumed: Double
    let goal: Double
    let imperial: Bool

    var body: some View {
        let frac = goal > 0 ? min(max(consumed / goal, 0), 1) : 0
        VStack(alignment: .leading, spacing: 2) {
            HStack {
                Text(label).font(.subheadline)
                Spacer()
                MutedText(
                    "\(trimNum(massToDisplay(consumed, imperial))) / "
                        + "\(trimNum(massToDisplay(goal, imperial))) \(massUnit(imperial))"
                )
            }
            ProgressView(value: frac)
                .tint(Color.brandPrimary)
        }
    }
}

private struct FoodEntryRow: View {
    let entry: FoodEntryOut
    let imperial: Bool
    var onClick: (() -> Void)? = nil
    /// Supplied where the row can reach the API — the plate thumbnail needs an authenticated
    /// fetch, so a caller without a repo simply renders the row without it.
    var repo: DossierMDRepository? = nil
    var familyId: String? = nil

    var body: some View {
        VStack(spacing: 0) {
            let row = HStack(spacing: 12) {
                if let photoId = entry.meal_photo_id, let repo, let familyId {
                    MealPhotoThumbnail(repo: repo, familyId: familyId, mealPhotoId: photoId)
                }
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(entry.name).font(.body)
                        if isApprox(entry.source) {
                            ApproxChip(source: entry.source, hasPhoto: entry.meal_photo_id != nil)
                        }
                    }
                    MutedText((entry.id.hasPrefix("pending:") ? "Pending sync · " : "") + subtitle)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                Text("\(Int(entry.nutrients.calories)) kcal")
                    .font(.subheadline)
            }
            .padding(.vertical, 8)
            .contentShape(Rectangle())

            if let onClick {
                row
                    .onTapGesture { onClick() }
                    .accessibilityAddTraits(.isButton)
                    .accessibilityHint("Removes this food from the day")
            } else {
                row
            }
            Divider().overlay(Color.brandBorder)
        }
    }

    private var subtitle: String {
        var s = formatServing(entry.quantity, entry.serving_unit, imperial)
        if let brand = entry.brand, !brand.trimmingCharacters(in: .whitespaces).isEmpty {
            s += " · \(brand)"
        }
        return s
    }
}

// --- trend chart -------------------------------------------------------------

/// Switchable, range-selectable daily trend — pick a nutrient (Calories /
/// Protein / Carbs / Fat) and a time range (the shared 7D/14D/…/All/Custom
/// selector); we sum the nutrient per day over the window and chart it. The range
/// lives in the parent ([range] / [onRangeChange]) because it also drives how far
/// back the food-entries fetch reaches (via [trendDays]).
private struct NutritionTrendCard: View {
    let entries: [FoodEntryOut]
    /// False when the food for every day of the window could not be read.
    let known: Bool
    let loading: Bool
    let endDay: String
    let trendDays: Int
    let range: TimeRangeSel
    let onRangeChange: (TimeRangeSel) -> Void

    @State private var macroKey = "calories"

    init(
        entries: [FoodEntryOut],
        known: Bool,
        loading: Bool,
        endDay: String,
        trendDays: Int,
        range: TimeRangeSel,
        onRangeChange: @escaping (TimeRangeSel) -> Void
    ) {
        self.entries = entries
        self.known = known
        self.loading = loading
        self.endDay = endDay
        self.trendDays = trendDays
        self.range = range
        self.onRangeChange = onRangeChange
    }

    /// One point per CALENDAR day in the window (oldest-first), zero-filling days with
    /// no entries — so an unlogged day reads as 0, not skipped. (Grouping only logged
    /// days would spread sparse points across the whole width and look like every past
    /// day had a high value.) Mirrors web NutritionPage `trend` (the nutrition twin).
    private func perDay(_ macro: TrendMacro) -> [(String, Double)] {
        var byDay: [String: Double] = [:]
        for e in entries { byDay[e.logged_on, default: 0] += macro.valueOf(e.nutrients) }
        return (0..<trendDays).map { i in
            let d = addDays(endDay, -Int64(trendDays - 1 - i))
            return (d, byDay[d] ?? 0.0)
        }
    }

    var body: some View {
        let macro = TREND_MACROS.first { $0.key == macroKey } ?? TREND_MACROS[0]
        let values = perDay(macro).map(\.1)

        SectionCard("\(macro.label) — last \(trendDays) days") {
            ChipRow(
                options: TREND_MACROS.map { ($0.key, $0.label) },
                selected: macroKey,
                onSelect: { macroKey = $0 }
            )
            Spacer().frame(height: 8)
            TimeRangeChips(value: range, onChange: onRangeChange)
            Spacer().frame(height: 8)

            if !known {
                MutedText(loading ? "Loading…" : "Food trend unknown. Food for some of these days couldn't be loaded.")
            } else if !values.contains(where: { $0 > 0 }) {
                BlurredPreview(
                    title: "Nothing logged yet",
                    description: "Log food to see your trend over this window — it fills in like the preview behind this.",
                    sample: .CHART
                )
            } else {
                let minV = 0.0
                let maxV = values.max().flatMap { $0 > 0 ? $0 : nil } ?? 1.0
                let peak = Int(values.max() ?? 0)
                let avg = Int(values.reduce(0, +) / Double(values.count))
                Canvas { context, size in
                    let w = size.width
                    let h = size.height
                    let n = values.count
                    func px(_ i: Int) -> CGFloat { n == 1 ? 0 : w * CGFloat(i) / CGFloat(n - 1) }
                    func py(_ v: Double) -> CGFloat { h - CGFloat((v - minV) / (maxV - minV)) * h }
                    var path = Path()
                    for (i, v) in values.enumerated() {
                        let point = CGPoint(x: px(i), y: py(v))
                        if i == 0 { path.move(to: point) } else { path.addLine(to: point) }
                    }
                    context.stroke(path, with: .color(Color.brandPrimary), lineWidth: 3)
                    for (i, v) in values.enumerated() {
                        let r: CGFloat = 4
                        context.fill(
                            Path(ellipseIn: CGRect(x: px(i) - r, y: py(v) - r, width: r * 2, height: r * 2)),
                            with: .color(Color.brandPrimary)
                        )
                    }
                }
                .frame(height: 120)
                .padding(.vertical, 8)
                .accessibilityLabel(
                    "\(macro.label) trend over the last \(trendDays) days — peak \(peak) \(macro.unit), average \(avg) \(macro.unit) per day"
                )
                MutedText("Peak \(peak) \(macro.unit) · avg \(avg) \(macro.unit)")
            }
        }
    }
}

/// The nutrients the trend chart can switch between (key, label, unit).
private struct TrendMacro {
    let key: String
    let label: String
    let unit: String

    func valueOf(_ n: Nutrients) -> Double {
        switch key {
        case "protein_g": return n.protein_g
        case "carbs_g": return n.carbs_g
        case "fat_g": return n.fat_g
        default: return n.calories
        }
    }
}

private let TREND_MACROS = [
    TrendMacro(key: "calories", label: "Calories", unit: "kcal"),
    TrendMacro(key: "protein_g", label: "Protein", unit: "g"),
    TrendMacro(key: "carbs_g", label: "Carbs", unit: "g"),
    TrendMacro(key: "fat_g", label: "Fat", unit: "g"),
]

// --- small shared helpers (nutrition-local) ---------------------------------

/// Fixed-UTC civil calendar for YYYY-MM-DD day arithmetic (LocalDate parity — DST-safe).
private let dayCalendar: Calendar = {
    var c = Calendar(identifier: .gregorian)
    c.timeZone = TimeZone(identifier: "UTC")!
    return c
}()

private func civilDay(_ iso: String) -> Date? {
    let parts = iso.split(separator: "-")
    guard parts.count == 3,
          let y = Int(parts[0]), let m = Int(parts[1]), let d = Int(parts[2])
    else { return nil }
    var comps = DateComponents()
    comps.year = y
    comps.month = m
    comps.day = d
    return dayCalendar.date(from: comps)
}

/// `LocalDate.parse(day).plusDays(n)` parity for YYYY-MM-DD strings. Internal because the
/// dialogs file (NutritionDialogs.swift) shares it — see the header note.
func addDays(_ day: String, _ n: Int64) -> String {
    guard let base = civilDay(day),
          let shifted = dayCalendar.date(byAdding: .day, value: Int(n), to: base)
    else { return day }
    let c = dayCalendar.dateComponents([.year, .month, .day], from: shifted)
    return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
}

// --- food units (metric / imperial) ---------------------------------------
// Display-only conversion of serving sizes. Calories stay kcal and macros stay
// grams in BOTH systems — only the *serving unit of measure* is converted.
// TWIN: android NutritionScreen.kt / web lib/nutrition.ts — numbers identical.

let G_PER_OZ = 28.3495
let ML_PER_FLOZ = 29.5735

private func round1(_ n: Double) -> Double { (n * 10.0).rounded() / 10.0 }

/// The base serving unit a custom food defaults to in each system.
func baseServingUnit(_ imperial: Bool) -> String { imperial ? "oz" : "g" }

/// Convert a serving size to the chosen unit system for display/entry only.
/// g<->oz and ml<->fl oz are converted; every other unit (cup, slice, medium,
/// capsule, tablet, IU, mg, mcg, serving…) passes through unchanged. Rounds 1dp.
func convertServing(_ value: Double, _ unit: String, _ imperial: Bool) -> (Double, String) {
    let u = unit.trimmingCharacters(in: .whitespaces).lowercased()
    if imperial {
        if u == "g" { return (round1(value / G_PER_OZ), "oz") }
        if u == "ml" { return (round1(value / ML_PER_FLOZ), "fl oz") }
    } else {
        if u == "oz" { return (round1(value * G_PER_OZ), "g") }
        if u == "fl oz" || u == "floz" { return (round1(value * ML_PER_FLOZ), "ml") }
    }
    return (round1(value), unit)
}

/// "120 g" / "4.2 oz" — a serving size shown in the chosen system.
func formatServing(_ value: Double, _ unit: String, _ imperial: Bool) -> String {
    let (v, u) = convertServing(value, unit, imperial)
    return "\(trimNum(v)) \(u)"
}

// --- water / hydration (ml / fl oz) --- TWIN: web lib/nutrition.ts water helpers ---
// Water is stored in ml everywhere (readings + the goal target); convert for display/entry.

/// A soft daily reference (ml) used ONLY to fill the water glass when there's no target
/// (target 0 = "no goal") — never shown as a goal (no %, no progress bar, no target line),
/// it just keeps the glass a useful "how much today" gauge. TWIN: web WATER_VISUAL_REFERENCE_ML.
private let WATER_VISUAL_REFERENCE_ML = 2000.0

/// The hydration unit label for the chosen system.
func waterUnit(_ imperial: Bool) -> String { imperial ? "fl oz" : "ml" }

/// ml → the whole number shown in the chosen system's unit.
func waterToDisplay(_ ml: Double, _ imperial: Bool) -> Int {
    imperial ? Int((ml / ML_PER_FLOZ).rounded()) : Int(ml.rounded())
}

/// A value entered in the chosen system's unit → ml.
func waterFromDisplay(_ value: Double, _ imperial: Bool) -> Double {
    imperial ? (value * ML_PER_FLOZ).rounded() : value.rounded()
}

/// "1250 ml" / "42 fl oz" — a hydration amount in the chosen system.
func formatWater(_ ml: Double, _ imperial: Bool) -> String {
    "\(waterToDisplay(ml, imperial)) \(waterUnit(imperial))"
}

// --- macro / mass amounts (g / oz) --- TWIN: web lib/nutrition.ts massUnit/massToDisplay ---
// Nutrients are stored in grams; convert the DISPLAYED amount so nutrition_units is respected
// in the diary summary too (sodium etc. stay mg — no imperial small-mass unit).

/// The macro/mass unit label for the chosen system.
func massUnit(_ imperial: Bool) -> String { imperial ? "oz" : "g" }

/// grams → the number shown in the chosen system (g whole, oz to 1 dp).
func massToDisplay(_ grams: Double, _ imperial: Bool) -> Double {
    imperial ? round1(grams / G_PER_OZ) : grams.rounded()
}

/// "84 g" / "3 oz" — a macro/mass amount in the chosen system.
func formatMass(_ grams: Double, _ imperial: Bool) -> String {
    "\(trimNum(massToDisplay(grams, imperial))) \(massUnit(imperial))"
}

/// measured_at (ISO-8601 UTC) for a manual hydration log on [day] (YYYY-MM-DD): midday UTC,
/// clamped to now so a morning log is never "in the future" (the server rejects future
/// readings — the "water could not be logged" bug). TWIN: web hydrationMeasuredAt. A widget tap
/// passes its own time as [now]: every send of one tap must carry the same body under its key.
func hydrationMeasuredAt(_ day: String, now: Date = Date()) -> String {
    let fmt = ISO8601DateFormatter()
    fmt.formatOptions = [.withInternetDateTime]
    let noonUtc = fmt.date(from: "\(day)T12:00:00Z") ?? now
    return fmt.string(from: noonUtc > now ? now : noonUtc)
}

/// Quick-add chips for one-tap logging, per system (label + ml).
func waterQuickAdds(_ imperial: Bool) -> [(String, Double)] {
    imperial
        ? [("+8 fl oz", 8 * ML_PER_FLOZ), ("+12 fl oz", 12 * ML_PER_FLOZ), ("+16 fl oz", 16 * ML_PER_FLOZ)]
        : [("+200 ml", 200.0), ("+330 ml", 330.0), ("+500 ml", 500.0)]
}

/// Scale every nutrient on a catalog item by the eaten servings. Internal — shared with the
/// AddFoodDialog in NutritionDialogs.swift.
func scaleNutrients(_ item: FoodCatalogItemOut, _ qty: Double) -> Nutrients {
    Nutrients(
        calories: item.calories * qty,
        protein_g: item.protein_g * qty,
        carbs_g: item.carbs_g * qty,
        fat_g: item.fat_g * qty,
        saturated_fat_g: item.saturated_fat_g * qty,
        fiber_g: item.fiber_g * qty,
        sugar_g: item.sugar_g * qty,
        sodium_mg: item.sodium_mg * qty,
        cholesterol_mg: item.cholesterol_mg * qty,
        potassium_mg: item.potassium_mg * qty,
        // micronutrients — carry them through so the catalog food contributes to micro totals.
        vitamin_a_ug: item.vitamin_a_ug * qty,
        vitamin_c_mg: item.vitamin_c_mg * qty,
        vitamin_d_iu: item.vitamin_d_iu * qty,
        vitamin_b12_ug: item.vitamin_b12_ug * qty,
        folate_ug: item.folate_ug * qty,
        iron_mg: item.iron_mg * qty,
        calcium_mg: item.calcium_mg * qty,
        magnesium_mg: item.magnesium_mg * qty,
        zinc_mg: item.zinc_mg * qty
    )
}

/// Scale a typed-in per-serving Nutrients by the eaten servings (custom-food path).
func scaleN(_ n: Nutrients, _ qty: Double) -> Nutrients {
    Nutrients(
        calories: n.calories * qty,
        protein_g: n.protein_g * qty,
        carbs_g: n.carbs_g * qty,
        fat_g: n.fat_g * qty,
        saturated_fat_g: n.saturated_fat_g * qty,
        fiber_g: n.fiber_g * qty,
        sugar_g: n.sugar_g * qty,
        sodium_mg: n.sodium_mg * qty,
        cholesterol_mg: n.cholesterol_mg * qty,
        potassium_mg: n.potassium_mg * qty,
        vitamin_a_ug: n.vitamin_a_ug * qty,
        vitamin_c_mg: n.vitamin_c_mg * qty,
        vitamin_d_iu: n.vitamin_d_iu * qty,
        vitamin_b12_ug: n.vitamin_b12_ug * qty,
        folate_ug: n.folate_ug * qty,
        iron_mg: n.iron_mg * qty,
        calcium_mg: n.calcium_mg * qty,
        magnesium_mg: n.magnesium_mg * qty,
        zinc_mg: n.zinc_mg * qty
    )
}

/// Drop a trailing ".0" so "1.0 cup" reads "1 cup" but "1.5 cup" stays.
private func trimNum(_ d: Double) -> String {
    d == d.rounded(.towardZero) && abs(d) < Double(Int64.max)
        ? String(Int64(d))
        : String(d)
}

/// One day's readings → its total, from one automatic source (ADR-0076); nil without a usable one.
private func dayTotal(_ rows: [MeasurementOut], _ amount: (MeasurementOut) -> Double?) -> Double? {
    let values = countedInDayTotal(rows.filter { amount($0) != nil }) { _ in "" }.compactMap(amount)
    return values.isEmpty ? nil : values.reduce(0, +)
}

/// One day's water in the ml custom scale; absent/incompatible days stay unavailable. TWIN: web nutrition.ts ↔ Android.
func hydrationDailyMl(_ rows: [MeasurementOut]) -> Double? { dayTotal(rows, hydrationMl) }

/// Whether `today`'s (yyyy-MM-dd) water is still to come rather than zero, for a `today` with no
/// `water` row: the phone can't send its total yet (`dayTotalStamp`, by the `phoneZone`'s noon), and
/// the last day with water, at most 13 days ago, had one. TWIN: Android `phoneWaterAwaited`.
func phoneWaterAwaited(_ water: [MeasurementOut], today: String, zone: TimeZone, now: Date = Date(), phoneZone: TimeZone = .current) -> Bool {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = phoneZone
    let parts = today.split(separator: "-").compactMap { Int($0) }
    guard parts.count == 3,
          let day = calendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2])),
          dayTotalStamp(day, until: now, calendar: calendar) == nil,
          let oldest = calendar.date(byAdding: .day, value: -13, to: day) else { return false }
    let days = Dictionary(grouping: water) { row in measurementInstant(row.measured_at).map { isoDate($0, in: zone) } ?? "" }
    guard let last = days.max(by: { $0.key < $1.key }), last.key >= isoDate(oldest, in: phoneZone) else { return false }
    return last.value.contains { $0.source == "health_app" && $0.source_app == nil }
}

/// One day's kcal burned. TWIN: web nutrition.ts ↔ Android.
func expendedDailyKcal(_ rows: [MeasurementOut]) -> Double? { dayTotal(rows, expendedEnergyKcal) }

/// Canonical known energy and the selected custom kcal scale. TWIN: web nutrition.ts ↔ Android.
func expendedEnergyKcal(_ m:MeasurementOut) -> Double? {
    guard let checked=measurementForComputation(m), checked.unit == "kcal",
          checked.metric_type == "calories_burned" || (checked.metric_type == "other" && checked.custom_metric == "calories_burned") else { return nil }
    return checked.value
}

/// Includes partial exclusions beside a usable kcal subtotal. TWIN: web NutritionPage / Android.
func expendedEnergyExclusionNote(_ rows: [MeasurementOut]) -> String? {
    let excluded = rows.filter { expendedEnergyKcal($0) == nil }.count
    return excluded > 0 ? "\(excluded) excluded from kcal calculations — other units or readings need review." : nil
}

/// Capture originals remain dated and separate from saved bars/averages over the seven-day view.
/// TWIN: Android NutritionTrendsScreen pendingHydration / web WaterCard pending originals.
func pendingHydrationHistory(_ rows: [MeasurementOut], _ day: String, zone: TimeZone = displayZone()) -> [MeasurementOut] {
    let window = measurementFetchBounds(TimeRangeSel(preset: "custom", start: addDays(day, -6), end: day), zone: zone)
    return rows.filter {
        $0.id.hasPrefix("pending:") && $0.metric_type == "other"
            && ($0.custom_metric ?? "").trimmingCharacters(in: .whitespaces).lowercased() == "hydration"
            && measurementContains($0.measured_at, window)
    }.sorted { $0.measured_at < $1.measured_at }
}
