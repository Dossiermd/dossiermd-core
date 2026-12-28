import SwiftUI

// Port of android ui/NutritionScreen.kt (part 2: the form dialogs) — split out of
// Screens/NutritionScreen.swift to keep files under the size cap. Compose `AlertDialog`
// forms → `.sheet` content views (PORTING.md); each dialog carries its own Cancel / Save
// chrome so callers just present it. The serving/water/mass unit twins these dialogs use
// (convertServing / baseServingUnit / waterToDisplay / scaleNutrients / …) live in
// NutritionScreen.swift; the nutrient metadata (MACRO_KEYS / MICRO_KEYS / NUTRIENT_LABELS /
// DRI_PRESETS / fmtNutrient / nutrientsFromMap / catalogCreateFrom / mealsFor) in
// UI/Nutrients.swift — never redefined here.

fileprivate extension String {
    /// Kotlin `.trim().ifBlank { null }`.
    var blankToNil: String? {
        let t = trimmed
        return t.isEmpty ? nil : t
    }
}

// The form dialogs' sheet chrome is the shared `DialogSheet` (UI/DialogSheet.swift): one
// copy with the write dialogs'. `valid: nil` still hides Save (the Kotlin dialogs omit the confirm
// button in some modes); false shows it disabled.

/// Decimal input (integer macro targets opt out) — twin: Android ui/NutritionScreen.kt NumberField.
/// Integer target feedback also mirrors web components/NutritionGoalDialog.tsx; retain each client's bounds.
private struct NumberField: View {
    let label: String
    @Binding var text: String
    var integer: Bool = false

    init(_ label: String, text: Binding<String>, integer: Bool = false) {
        self.label = label
        self._text = text
        self.integer = integer
    }

    var body: some View {
        if integer {
            let error = !text.isBlank && Int(text) == nil ? "Enter a whole number." : nil
            VStack(alignment: .leading, spacing: 4) {
                Field(label, text: $text, keyboard: .numberPad)
                    .accessibilityLabel(label)
                    .accessibilityHint(error ?? "")
                if let error {
                    Text(error)
                        .font(.caption)
                        .foregroundStyle(Color.brandDestructive)
                        .accessibilityHidden(true)
                }
            }
        } else {
            DecimalField(label, text: $text, error: nutritionNumberError(text)) { _, _ in }
        }
    }
}

// --- create-meal-preset dialog -------------------------------------------

/// A saved-meal CREATE is an online-only keyed form write: one retained attempt, its frozen body
/// resent on Retry, never queued. TWIN: Android NutritionScreen presetCreate.
struct CreateMealPresetDialog: View {
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let onDismiss: () -> Void
    let onSave: @MainActor (WriteSnapshot) async throws -> Void
    let onSaved: () -> Void

    @ObservedObject private var offline = OfflineState.shared
    @State private var submit = CreateSubmit()
    @State private var leaving = false
    @State private var name = ""
    @State private var items = ""
    @State private var meal = "breakfast"
    @State private var calories = ""
    @State private var protein = ""
    @State private var carbs = ""
    @State private var fat = ""

    init(repo: DossierMDRepository, writeOwner: WriteOwner, onDismiss: @escaping () -> Void,
         onSave: @escaping @MainActor (WriteSnapshot) async throws -> Void, onSaved: @escaping () -> Void) {
        self.repo = repo
        self.writeOwner = writeOwner
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.onSaved = onSaved
    }

    private var values: [String: String] {
        ["calories": calories, "protein_g": protein, "carbs_g": carbs, "fat_g": fat]
    }
    private var validNumbers: Bool { values.values.allSatisfy { nutritionNumberError($0) == nil } }

    private func prepare(_ body: MealPresetCreate) {
        guard !submit.editsLocked else { return }
        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this meal.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await onSave(snapshot)
                return .SYNCED
            }
            guard submit.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            submit.end(outcome: result.outcome, error: result.error)
            if result.outcome == .SYNCED { onSaved() }
        }
    }
    private func close() {
        guard !submit.saving else { return }
        if submit.unconfirmed { leaving = true } else { onDismiss() }
    }

    var body: some View {
        DialogSheet(
            title: "New saved meal",
            saveLabel: submit.saving ? "Saving…" : "Save",
            valid: !name.isBlank && validNumbers && !submit.editsLocked && !offline.offline,
            onDismiss: close,
            onSave: {
                guard validNumbers else { return }
                // Whose meal this is is part of the frozen body, never added after the snapshot.
                prepare(
                    MealPresetCreate(
                        name: name.trimmed,
                        meal: meal,
                        items: items.blankToNil,
                        member_id: writeOwner.subjectId,
                        nutrients: nutrientsFromMap(values)
                    )
                )
            },
            dismissEnabled: !submit.saving
        ) {
            FormActionMessage(error: submit.error, blockedReason: networkFormBlockReason(offline: offline.offline),
                onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                failureRevision: submit.failureRevision,
                onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
            Group {
            Field("Name", text: $name)
            Field("Items (optional)", text: $items)
            ChipRow(
                options: [
                    ("breakfast", "Breakfast"),
                    ("lunch", "Lunch"),
                    ("dinner", "Dinner"),
                    ("snack", "Snack"),
                ],
                selected: meal,
                onSelect: { meal = $0 }
            )
            MutedText("Macros:")
            NumberField("Calories (kcal)", text: $calories)
            NumberField("Protein (g)", text: $protein)
            NumberField("Carbs (g)", text: $carbs)
            NumberField("Fat (g)", text: $fat)
            }
            .disabled(submit.editsLocked)
        }
        .leaveFormPrompt($leaving, onLeave: onDismiss)
        .interactiveDismissDisabled(submit.saving || submit.unconfirmed)
    }
}

// --- targets dialog (calories & macros | micronutrients) ------------------

// The DRI-tracked nutrients beyond the four primary macros — secondary macros
// (fibre/sugar/sodium/…) sit alongside the vitamins & minerals on the micronutrients tab,
// so any target a person doesn't align with can be overridden.
private let SECONDARY_MACROS = MACRO_KEYS.filter {
    !["calories", "protein_g", "carbs_g", "fat_g"].contains($0)
}

/// Edit a person's daily nutrition **targets** — calories + macros on one tab, and (for anyone
/// who doesn't align with general population guidance) a per-nutrient micronutrient override tab
/// that builds on a chosen DRI preset. One dialog, reused by the Nutrition screen and the
/// NutrientsCard. Twin: web `web/src/components/NutritionGoalDialog.tsx`.
struct NutritionTargetsDialog: View {
    let goal: NutritionGoalOut?
    let country: String?
    var defaultTab: String = "macros"
    var imperial: Bool = false
    let onDismiss: () -> Void
    let onSave: @MainActor (NutritionGoalUpdate) async throws -> Void
    /// The host closes the sheet and reads again.
    let onSaved: @MainActor () -> Void

    @State private var tab: Int
    @State private var cal: String
    @State private var protein: String
    @State private var carbs: String
    @State private var fat: String
    @State private var water: String
    @State private var preset: String
    // Per-nutrient overrides being edited (string inputs); blank = fall back to the preset.
    @State private var edits: [String: String]
    @State private var submit = CreateSubmit()

    init(
        goal: NutritionGoalOut?,
        country: String?,
        defaultTab: String = "macros",
        imperial: Bool = false,
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (NutritionGoalUpdate) async throws -> Void,
        onSaved: @escaping @MainActor () -> Void = {}
    ) {
        self.goal = goal
        self.country = country
        self.defaultTab = defaultTab
        self.imperial = imperial
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.onSaved = onSaved
        self._tab = State(initialValue: defaultTab == "micros" ? 1 : 0)
        self._cal = State(initialValue: "\(goal?.calorie_target ?? 2000)")
        self._protein = State(initialValue: "\(goal?.protein_g ?? 100)")
        self._carbs = State(initialValue: "\(goal?.carbs_g ?? 250)")
        self._fat = State(initialValue: "\(goal?.fat_g ?? 67)")
        self._water = State(initialValue: formatDecimalInput(Double(waterToDisplay(Double(goal?.water_target_ml ?? 2000), imperial))))
        self._preset = State(initialValue: resolvePreset(goal, country))
        var initialEdits: [String: String] = [:]
        for (k, v) in goal?.nutrient_targets ?? [:] { initialEdits[k] = formatDecimalInput(v) }
        self._edits = State(initialValue: initialEdits)
    }

    private func editBinding(_ key: String) -> Binding<String> {
        Binding(get: { edits[key] ?? "" }, set: { edits[key] = $0 })
    }

    private var validNumbers: Bool {
        [cal, protein, carbs, fat].allSatisfy { $0.isBlank || Int($0) != nil } &&
            nutritionNumberError(water) == nil && edits.values.allSatisfy { nutritionNumberError($0) == nil }
    }

    var body: some View {
        DialogSheet(
            title: "Daily nutrition targets",
            saveLabel: "Save targets",
            valid: validNumbers,
            edit: submit,
            onDismiss: onDismiss,
            onSaved: onSaved,
            onSave: {
                guard validNumbers else { return }
                var targets: [String: Double] = [:]
                for k in SECONDARY_MACROS + MICRO_KEYS {
                    if let s = edits[k], !s.isBlank, let v = parseNumber(s) { targets[k] = v }
                }
                let update = NutritionGoalUpdate(
                    calorie_target: Int(cal) ?? (goal?.calorie_target ?? 2000),
                    protein_g: Int(protein) ?? (goal?.protein_g ?? 100),
                    carbs_g: Int(carbs) ?? (goal?.carbs_g ?? 250),
                    fat_g: Int(fat) ?? (goal?.fat_g ?? 67),
                    water_target_ml: parseNumber(water).map { Int(waterFromDisplay($0, imperial).rounded()) }
                        ?? (goal?.water_target_ml ?? 2000),
                    dri_preset: preset,
                    nutrient_targets: targets
                )
                sendEdit($submit, failure: "Couldn't save nutrition targets.", { try await onSave(update) }, onSaved: onSaved)
            }
        ) {
            Picker("Targets tab", selection: $tab) {
                Text("Calories & macros").tag(0)
                Text("Micronutrients").tag(1)
            }
            .pickerStyle(.segmented)

            if tab == 0 {
                NumberField("Calorie target (kcal)", text: $cal, integer: true)
                NumberField("Protein (g)", text: $protein, integer: true)
                NumberField("Carbs (g)", text: $carbs, integer: true)
                NumberField("Fat (g)", text: $fat, integer: true)
                NumberField("Water target (\(waterUnit(imperial)))", text: $water)
                MutedText("Your daily hydration goal — the Water card fills a glass toward it. 0 = no target.")
            } else {
                ChipRow(
                    options: DRI_PRESETS.map { ($0.value, $0.label) },
                    selected: preset,
                    onSelect: { preset = $0 }
                )
                MutedText(
                    "Start from the chosen standard — override any value for this person; "
                        + "leave a field blank to keep the standard."
                )
                ForEach(SECONDARY_MACROS + MICRO_KEYS, id: \.self) { k in
                    DecimalField("\(NUTRIENT_LABELS[k] ?? k) daily target", text: editBinding(k),
                        placeholder: presetValue(preset, k).map { formatDecimalInput($0) } ?? "",
                        error: nutritionNumberError(edits[k] ?? "")) { _, _ in }
                    MutedText(NUTRIENT_UNITS[k] ?? "")
                }
            }
        }
    }
}

// --- meals editor ---------------------------------------------------------

/// Customise a person's meal slots — for people who don't do the default 3 meals + snack.
/// Twin of the web NutritionPage MealsDialog.
struct MealsEditorDialog: View {
    let onDismiss: () -> Void
    let onSave: @MainActor ([String]) async throws -> Void
    /// The host closes the sheet and reads again.
    let onSaved: @MainActor () -> Void

    @State private var slots: [String]
    @State private var submit = CreateSubmit()

    init(goal: NutritionGoalOut?, onDismiss: @escaping () -> Void, onSave: @escaping @MainActor ([String]) async throws -> Void,
         onSaved: @escaping @MainActor () -> Void) {
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.onSaved = onSaved
        self._slots = State(initialValue: mealsFor(goal))
    }

    var body: some View {
        DialogSheet(
            title: "Meals",
            saveLabel: "Save",
            valid: slots.contains { !$0.isBlank },
            edit: submit,
            onDismiss: onDismiss,
            onSaved: onSaved,
            onSave: {
                let meals = slots.map { $0.trimmed }.filter { !$0.isEmpty }
                sendEdit($submit, failure: "Couldn't save meal slots.", { try await onSave(meals) }, onSaved: onSaved)
            }
        ) {
            MutedText(
                "Customise your meal slots for how you actually eat — add, rename or remove "
                    + "them (e.g. a baby's feeds, or two meals a day)."
            )
            ForEach(slots.indices, id: \.self) { i in
                HStack(spacing: 4) {
                    TextField("Meal name", text: $slots[i])
                        .padding(.horizontal, 12)
                        .padding(.vertical, 10)
                        .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandCard))
                        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.brandBorder, lineWidth: 1))
                    Button("✕") {
                        if slots.indices.contains(i) { slots.remove(at: i) }
                    }
                    .buttonStyle(.borderless)
                    .disabled(slots.count <= 1)
                    .accessibilityLabel("Remove meal slot")
                }
            }
            HStack {
                Button("Add meal") { slots.append("") }
                    .buttonStyle(.bordered)
                Spacer()
                Button("Reset") { slots = DEFAULT_MEALS }
                    .buttonStyle(.borderless)
            }
        }
    }
}

// --- add-food dialog ------------------------------------------------------

struct AddFoodDialog: View {
    let repo: DossierMDRepository
    let photoPolicyAllowed: Bool
    let familyId: String
    let memberId: String
    let day: String
    let initialMeal: String
    let imperial: Bool
    let onDismiss: () -> Void
    let onLogged: (FoodEntryBatch?) -> Void

    // The estimate batch's attempt lives in the session's CreateSubmitStore under its person (a person
    // switch hides it, returning restores it with the same key).
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var estimateOwner: WriteOwner { formWriteOwner(repo, familyId, memberId, "food-entries/batch") }
    private var estimateSubmit: CreateSubmit {
        get { submitStore[estimateOwner] } nonmutating set { submitStore[estimateOwner] = newValue }
    }
    @State private var estimateRetryAction: (() -> Void)?
    // ONE retained keyed attempt for the diary entry: Retry resends the frozen entry. A "Save to my
    // foods" parent is its own keyed create, confirmed once, so Retry never files a second catalogue
    // row. TWIN: Android NutritionScreen.kt AddFoodDialog write/catalogParent.
    @State private var foodSubmit = CreateSubmit()
    @State private var catalogParent: FoodCatalogParent?
    @State private var foodRetry: FoodSender?
    @State private var discarding = false
    @State private var leaving = false

    @State private var mode = "search"
    @State private var query = ""
    // A failed or still-running search is said as such, never as "No matches."
    // (UI/CatalogueSearch.swift).
    @State private var catalogueSearch = CatalogueSearch<FoodCatalogItemOut>()
    @State private var selected: FoodCatalogItemOut? = nil
    @State private var servings = "1"
    // "serving" = count of servings; "measure" = an amount in the food's own unit
    // (g/ml/oz…) so you can log e.g. 150 g instead of 1.5 servings.
    @State private var amountUnit = "serving"
    @State private var busy = false
    // Barcode scanning: open the scanner, and surface a "not found" message.
    @State private var scanning = false
    @State private var scanMessage: String? = nil
    // The scanner is a nested child of this sheet: its close returns to Scan barcode (or
    // this sheet's title), never past the food editor to the page or the shell.
    @Environment(\.focusHandoff) private var focusHost
    @Environment(\.focusRoute) private var focusRoute
    @Environment(\.focusPresentation) private var hostPresentation
    @StateObject private var scanAnchor = FocusAnchor()
    @StateObject private var scanPresentation = FocusPresentation()
    /// Whether `selected` arrived from the catalog list or from a barcode scan. The two share
    /// the same state, so the source has to be remembered separately or every scan is
    /// mislabelled "catalog". Twin: web `pickedVia`, Android `pickedVia`.
    @State private var pickedVia = "catalog"

    // Custom-food fields. Default the serving unit to the system base (g / oz).
    @State private var customName = ""
    @State private var customUnit: String
    // Per-nutrient inputs keyed by nutrient key (macros + micros), like web's `vals`.
    @State private var customVals: [String: String] = [:]
    @State private var customServings = "1"
    @State private var saveToMyFoods = false
    @State private var showMicros = false

    // Recently-logged foods for this member — deduped to the most recent per food (name +
    // brand), newest first — for one-tap re-logging. Twin of web AddFoodDialog RecentsTab.
    @State private var recents: [FoodEntryOut] = []

    init(
        repo: DossierMDRepository,
        photoPolicyAllowed: Bool = false,
        familyId: String,
        memberId: String,
        day: String,
        initialMeal: String,
        imperial: Bool,
        onDismiss: @escaping () -> Void,
        onLogged: @escaping (FoodEntryBatch?) -> Void
    ) {
        self.repo = repo
        self.photoPolicyAllowed = photoPolicyAllowed
        self.familyId = familyId
        self.memberId = memberId
        self.day = day
        self.initialMeal = initialMeal
        self.imperial = imperial
        self.onDismiss = onDismiss
        self.onLogged = onLogged
        self._customUnit = State(initialValue: baseServingUnit(imperial))
    }

    private func customBinding(_ key: String) -> Binding<String> {
        Binding(get: { customVals[key] ?? "" }, set: { customVals[key] = $0 })
    }

    /// The meal is fixed by which "Add to …" you tapped, so no meal picker here.
    private var meal: String { initialMeal }

    /// What this deployment can actually do. Nil while unresolved, which never blocks the
    /// description box — only the camera waits on it.
    @State private var estimateStatus: FoodEstimateStatusOut? = nil

    private func loadEstimateStatus() async {
        estimateStatus = try? await repo.api.foodEstimateStatus(familyId)
    }

    private var mealTitle: String {
        meal.isEmpty ? meal : meal.prefix(1).uppercased() + meal.dropFirst()
    }

    private var saveValid: Bool? {
        switch mode {
        case "search": return selected != nil ? !busy && !foodSubmit.editsLocked && nutritionNumberError(servings) == nil : nil
        case "custom": return !customName.isBlank ? !busy && !foodSubmit.editsLocked && nutritionNumberError(customServings) == nil &&
            customVals.values.allSatisfy { nutritionNumberError($0) == nil } : nil
        // recents rows log directly, and the estimate panel carries its own confirm — in both
        // cases the sheet hides its Save button (Kotlin parity).
        default: return nil
        }
    }

    /// Cancel never abandons a write in flight, and an unresolved one asks first.
    private func close() {
        guard !estimateSubmit.saving, !foodSubmit.saving else { return }
        if foodSubmit.unconfirmed || estimateSubmit.unconfirmed { leaving = true }
        else if estimateSubmit.snapshot != nil { discarding = true } else { onDismiss() }
    }

    var body: some View {
        DialogSheet(
            title: "Add to \(mealTitle)",
            saveLabel: "Add to diary",
            valid: saveValid,
            onDismiss: close,
            onSave: { save() },
            dismissEnabled: !estimateSubmit.saving && !foodSubmit.saving
        ) {
            FormActionMessage(error: estimateSubmit.error, onRetry: estimateSubmit.canRetry ? estimateRetryAction : nil,
                retryEnabled: estimateSubmit.canRetry, failureRevision: estimateSubmit.failureRevision,
                onStartNewAfterReview: estimateSubmit.phase == .PARKED ? { estimateSubmit.startNewAfterReview() } : nil)
            // Whatever DossierMD refused, said in the sheet rather than swallowed.
            FormActionMessage(error: foodSubmit.error,
                onRetry: foodSubmit.canRetry ? { if let snapshot = foodSubmit.snapshot, let send = foodRetry { driveFood(snapshot, send) } } : nil,
                retryEnabled: !foodSubmit.saving, failureRevision: foodSubmit.failureRevision,
                // Start new keeps the parked parent: the next Save reuses its key only for an
                // identical body (nextCatalogParentKey).
                onStartNewAfterReview: foodSubmit.phase == .PARKED ? { foodSubmit.startNewAfterReview(); foodRetry = nil } : nil)
            Group {
            ChipRow(
                options: [
                    ("search", "Search"),
                    ("recents", "Recents"),
                    ("custom", "Custom"),
                    ("estimate", "Estimate"),
                ],
                selected: mode,
                onSelect: { mode = $0 }
            )

            switch mode {
            case "search":
                searchTab
            case "recents":
                recentsTab
            case "estimate":
                EmptyView()
            default:
                customTab
            }
            FoodEstimatePanel(
                repo: repo,
                familyId: familyId,
                memberId: memberId,
                day: day,
                meal: meal,
                photoEnabled: photoEstimateAvailable(photoPolicyAllowed, estimateStatus),
                status: estimateStatus,
                submit: Binding(get: { estimateSubmit }, set: { estimateSubmit = $0 }),
                retryAction: $estimateRetryAction,
                showRecovery: false,
                onLogged: { batch in onLogged(batch) }
            )
            .frame(height: mode == "estimate" ? nil : 0)
            .opacity(mode == "estimate" ? 1 : 0)
            .accessibilityHidden(mode != "estimate")
            .disabled(mode != "estimate" || estimateSubmit.editsLocked)
            }
            .disabled(estimateSubmit.editsLocked || foodSubmit.editsLocked)
        }
        .leaveFormPrompt($leaving, onLeave: onDismiss)
        // TWIN: Android DiscardEntryDialog. A refused batch kept here would lock the sheet for every other meal.
        .confirmationDialog("Discard this entry?", isPresented: $discarding, titleVisibility: .visible) {
            Button("Keep editing", role: .cancel) {}
            Button("Discard", role: .destructive) { estimateSubmit.clear(); onDismiss() }
        } message: { Text("Nothing here has been saved yet. Keep editing to come back to it, or discard what you have typed.") }
        .interactiveDismissDisabled(estimateSubmit.snapshot != nil || foodSubmit.unconfirmed)
        .task(id: familyId) {
            await loadEstimateStatus()
        }
        .task(id: memberId) {
            let end = today()
            let start = addDays(end, -60)
            let logged = (try? await repo.foodHistory(familyId, memberId: memberId, start: start, end: end, partial: true).rows) ?? []
            var seen = Set<String>()
            var out: [FoodEntryOut] = []
            for e in logged.sorted(by: { $0.logged_on > $1.logged_on }) {
                let key = e.name.trimmed.lowercased() + "|" + (e.brand ?? "").trimmed.lowercased()
                if seen.insert(key).inserted { out.append(e) }
            }
            recents = out
        }
        .catalogueSearch($catalogueSearch, query: query, scope: familyId) { [repo, familyId] q in
            try await repo.api.foodCatalog(familyId, q: q)
        }
        .sheet(isPresented: $scanning, onDismiss: { focusHost?.dismissed(scanPresentation) }) {
            BarcodeScannerDialog(
                onDetected: { code in
                    scanning = false
                    Task {
                        busy = true
                        do {
                            let item = try await repo.api.foodBarcode(familyId, code)
                            // Prefill exactly like picking a catalog item.
                            mode = "search"
                            selected = item
                            pickedVia = "barcode"
                            servings = "1"
                            scanMessage = nil
                        } catch {
                            scanMessage = (error as? ApiError)?.status == 404
                                ? "Barcode \(code) not found — search or add a custom food."
                                : "Couldn't look up that barcode — try again."
                        }
                        busy = false
                    }
                },
                onDismiss: { scanning = false }
            )
            .focusPresented(scanPresentation)
        }
    }

    // --- tabs ---

    @ViewBuilder private var searchTab: some View {
        if let sel = selected {
            Text(sel.name)
                .font(.headline)
                .fontWeight(.semibold)
            MutedText(selectionSubtitle(sel))
            NumberField("Amount", text: $servings)
            let measure = convertServing(sel.serving_qty, sel.serving_unit, imperial)
            let hasMeasure = measure.1 != "serving" && measure.0 > 0
            if hasMeasure {
                ChipRow(
                    options: [("serving", "servings"), ("measure", measure.1)],
                    selected: amountUnit,
                    onSelect: { amountUnit = $0 }
                )
            }
            let amount = servings.isBlank ? 1.0 : parseNumber(servings)
            if let amount {
                let mult = (amountUnit == "measure" && hasMeasure) ? amount / measure.0 : amount
                MutedText("\(Int(sel.calories * mult)) kcal total")
            }
            if showsOffAttribution([sel.source]) { OffAttribution() }
            Button("‹ Back to search") { selected = nil }
                .buttonStyle(.borderless)
        } else {
            Field("Search foods", text: $query)
            Button {
                scanMessage = nil
                focusHost?.open(scanPresentation, from: scanAnchor.target, route: focusRoute, parent: hostPresentation)
                scanning = true
            } label: {
                Text("Scan barcode").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            .focusReturnTarget(scanAnchor)
            if let scanMessage { MutedText(scanMessage) }
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    CatalogueSearchNotice(search: $catalogueSearch)
                    // A suggestions-only answer has not searched the whole catalogue.
                    if catalogueSearch.answeredNothingFor(query) && !catalogueSearch.suggestionsOnlyFor(query) {
                        MutedText("No matches.")
                    }
                    ForEach(catalogueSearch.items) { item in
                        RowItem(
                            title: item.name,
                            subtitle: resultSubtitle(item),
                            onClick: {
                                selected = item
                                pickedVia = "catalog"
                                servings = "1"
                                amountUnit = "serving"
                            }
                        )
                    }
                    CatalogueScopeNote(search: catalogueSearch, query: query)
                }
            }
            .frame(maxHeight: 280)
            if showsOffAttribution(catalogueSearch.items.map(\.source)) { OffAttribution() }
        }
    }

    @ViewBuilder private var recentsTab: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                if recents.isEmpty {
                    MutedText("Nothing logged recently. Foods you log show up here for quick re-adding.")
                }
                ForEach(recents) { e in
                    RowItem(
                        title: e.name,
                        subtitle: recentSubtitle(e),
                        onClick: {
                            submitFood(
                                FoodEntryCreate(
                                    member_id: memberId,
                                    logged_on: day,
                                    meal: meal,
                                    name: e.name,
                                    brand: e.brand,
                                    quantity: e.quantity,
                                    serving_unit: e.serving_unit,
                                    nutrients: e.nutrients,
                                    // A re-log inherits the original's provenance, but
                                    // never its photo — that was a different plate.
                                    source: e.source,
                                    confidence: e.confidence
                                ),
                                via: sendRecent
                            )
                        }
                    )
                }
            }
        }
        .frame(maxHeight: 320)
    }

    @ViewBuilder private var customTab: some View {
        Field("Food name", text: $customName)
        Field("Serving unit", text: $customUnit)
        MutedText("Per serving:")
        ForEach(MACRO_KEYS, id: \.self) { k in
            NumberField("\(NUTRIENT_LABELS[k] ?? k) (\(NUTRIENT_UNITS[k] ?? ""))", text: customBinding(k))
        }
        Button(showMicros ? "Hide micronutrients" : "Micronutrients (optional)") {
            showMicros.toggle()
        }
        .buttonStyle(.borderless)
        if showMicros {
            ForEach(MICRO_KEYS, id: \.self) { k in
                NumberField("\(NUTRIENT_LABELS[k] ?? k) (\(NUTRIENT_UNITS[k] ?? ""))", text: customBinding(k))
            }
        }
        NumberField("Number of servings", text: $customServings)
        let qty = customServings.isBlank ? 1.0 : parseNumber(customServings)
        let calories = customVals["calories"] ?? ""
        let cal = calories.isBlank ? 0.0 : parseNumber(calories)
        if let qty, let cal, customVals.values.allSatisfy({ nutritionNumberError($0) == nil }) {
            MutedText("\(Int(cal * qty)) kcal total")
        }
        Toggle(isOn: $saveToMyFoods) {
            Text("Save to my foods for next time")
                .font(.subheadline)
        }
        .toggleStyle(CheckboxToggleStyle())
    }

    // --- subtitles / actions ---

    private func selectionSubtitle(_ sel: FoodCatalogItemOut) -> String {
        var s = formatServing(sel.serving_qty, sel.serving_unit, imperial)
        if let brand = sel.brand, !brand.isBlank { s += " · \(brand)" }
        return s
    }

    private func resultSubtitle(_ item: FoodCatalogItemOut) -> String {
        var s = formatServing(item.serving_qty, item.serving_unit, imperial)
        if let brand = item.brand, !brand.isBlank { s += " · \(brand)" }
        if item.is_custom { s += " · yours" }
        s += " · \(Int(item.calories)) kcal"
        return s
    }

    private func recentSubtitle(_ e: FoodEntryOut) -> String {
        var s = ""
        if let brand = e.brand, !brand.isBlank { s += "\(brand) · " }
        s += formatServing(e.quantity, e.serving_unit, imperial)
        s += " · \(Int(e.nutrients.calories)) kcal"
        return s
    }

    private func save() {
        if mode == "search" {
            guard !busy, let sel = selected,
                let amount = servings.isBlank ? 1.0 : parseNumber(servings) else { return }
            let measure = convertServing(sel.serving_qty, sel.serving_unit, imperial)
            let hasMeasure = measure.1 != "serving" && measure.0 > 0
            // "measure" mode: amount is in the food's unit; convert to a
            // per-serving multiplier. "serving" mode: amount IS servings.
            let mult = (amountUnit == "measure" && hasMeasure) ? amount / measure.0 : amount
            let unit = amountUnit == "measure" ? measure.1 : "serving"
            submitFood(
                FoodEntryCreate(
                    member_id: memberId,
                    logged_on: day,
                    meal: meal,
                    name: sel.name,
                    brand: sel.brand,
                    quantity: amount,
                    serving_unit: unit,
                    nutrients: scaleNutrients(sel, mult),
                    source: pickedVia
                ),
                via: sendPicked
            )
        } else if mode == "custom" {
            guard !busy, !customName.isBlank,
                customVals.values.allSatisfy({ nutritionNumberError($0) == nil }),
                let qty = customServings.isBlank ? 1.0 : parseNumber(customServings) else { return }
            let name = customName.trimmed
            let unit = customUnit.isBlank ? "serving" : customUnit
            let perServing = nutrientsFromMap(customVals)
            submitFood(
                FoodEntryCreate(
                    member_id: memberId,
                    logged_on: day,
                    meal: meal,
                    name: name,
                    brand: nil,
                    quantity: qty,
                    serving_unit: unit,
                    nutrients: scaleN(perServing, qty),
                    source: "manual"
                ),
                saveToMyFoods: saveToMyFoods ? catalogCreateFrom(name, unit, perServing) : nil,
                via: sendCustom
            )
        }
    }

    /// One save for each of the three pick paths — a catalogue or barcode pick, a custom food, a
    /// recent re-log — through the quick-log wrapper. Offline, or with DossierMD unreachable,
    /// the entry is queued and confirmed as saved offline; only DossierMD's own refusal keeps the
    /// sheet open, with the reason, and a lost answer keeps it open with Retry. It used to be
    /// `try? await repo.api.logFood` and then close: offline, ApiService fails the request at once,
    /// so the sheet closed as if saved and the meal was gone.
    private func submitFood(_ body: FoodEntryCreate, saveToMyFoods catalogue: FoodCatalogCreate? = nil, via send: @escaping FoodSender) {
        guard !busy, !foodSubmit.editsLocked else { return }
        // A pick without "Save to my foods" carries no parent. Refused → new key; confirmed → kept for
        // this entry attempt only; an unconfirmed one keeps its key only for an IDENTICAL body
        // (nextCatalogParentKey).
        if let body = catalogue {
            let prior = catalogParent
            let key = nextCatalogParentKey(priorKey: prior?.key, priorBody: prior?.body, priorRefused: prior?.refused ?? false,
                                           priorConfirmed: prior?.confirmedId != nil, priorEntryKey: prior?.entryKey,
                                           body: body, entryKey: foodSubmit.snapshot?.key)
            if let prior, key == prior.key { catalogParent = prior } else { catalogParent = FoodCatalogParent(key: key, body: body) }
        } else { catalogParent = nil }
        do { driveFood(try formWriteSnapshot(body, owner: formWriteOwner(repo, familyId, memberId, "food-entries"), submit: foodSubmit), send) }
        catch { foodSubmit.end(formWriteFailureMessage(error, "Couldn't add this food.")) }
    }

    /// Begin and settle one keyed food attempt. The launcher's own sender is kept, so Retry resends
    /// the frozen entry through exactly the path that captured it.
    private func driveFood(_ proposal: WriteSnapshot, _ send: @escaping FoodSender) {
        guard formWriteCurrent(proposal, repo: repo), let frozen = foodSubmit.begin(snapshot: proposal) else { return }
        let parent = catalogParent
        foodRetry = send
        Task { @MainActor in
            let result = await send(frozen, parent)
            guard foodSubmit.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            foodSubmit.end(outcome: result.outcome, error: result.error)
            if result.outcome != nil { catalogParent = nil; foodRetry = nil; onLogged(nil) }
        }
    }

    // One keyed sender per launcher (TWIN: Android NutritionScreen.kt AddFoodDialog, whose three
    // launchers each send inline).

    /// A catalogue or barcode pick.
    private var sendPicked: FoodSender { { frozen, _ in
        await runFormWrite(snapshot: frozen) { snapshot in
            try await repo.logFood(snapshot.owner.familyId, try snapshot.decoded(FoodEntryCreate.self), idempotencyKey: snapshot.key)
        }
    } }

    /// A custom food. The "Save to my foods" row is part of THIS save and runs first, bounded so the
    /// quick-log keeps its own whole attempt and capture (twin of Android). It carries its own key
    /// and, once confirmed, is never sent again.
    private var sendCustom: FoodSender { { frozen, parent in
        await runFormWrite(snapshot: frozen) { snapshot in
            if let parent, parent.confirmedId == nil {
                try await saveToMyFoodsRow { [repo] in
                    do {
                        let created = try await repo.api.createFood(snapshot.owner.familyId, idempotencyKey: parent.key, bodyJson: parent.bodyJson)
                        await MainActor.run { if catalogParent?.key == parent.key { catalogParent?.confirmedId = created.id; catalogParent?.entryKey = snapshot.key } }
                    } catch let refusal as ApiError where refusal.status >= 400 && refusal.status < 500 && !OfflinePolicy.isUnreachable(refusal) {
                        // Only a definitive refusal frees the next Save to mint a new parent (TWIN: supplements).
                        await MainActor.run { if catalogParent?.key == parent.key { catalogParent?.refused = true } }
                        throw refusal
                    }
                }
            }
            return try await repo.logFood(snapshot.owner.familyId, try snapshot.decoded(FoodEntryCreate.self), idempotencyKey: snapshot.key)
        }
    } }

    /// A recent re-log.
    private var sendRecent: FoodSender { { frozen, _ in
        await runFormWrite(snapshot: frozen) { snapshot in
            try await repo.logFood(snapshot.owner.familyId, try snapshot.decoded(FoodEntryCreate.self), idempotencyKey: snapshot.key)
        }
    } }
}

/// One food launcher's keyed send of a frozen entry (and its optional catalogue parent).
typealias FoodSender = @MainActor (WriteSnapshot, FoodCatalogParent?) async -> FormWriteResult

/// A custom food's "Save to my foods" catalogue row: its own frozen key, and the server's id once
/// confirmed so a Retry of the diary entry never recreates it.
/// TWIN: Android ui/NutritionScreen.kt FoodCatalogParent.
struct FoodCatalogParent: Equatable {
    let key: String
    let body: FoodCatalogCreate
    /// The bytes the first send put on the wire: a Retry resends exactly these (its nutrient map
    /// would otherwise encode in another key order).
    let bodyJson: String
    var confirmedId: String? = nil
    /// The server definitively refused this parent (nothing filed): the next Save mints a new key.
    var refused = false
    /// The entry attempt (its key) the confirmation belongs to: only that entry keeps the parent.
    var entryKey: String? = nil

    init(key: String, body: FoodCatalogCreate) {
        self.key = key
        self.body = body
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        bodyJson = (try? encoder.encode(body)).map { String(decoding: $0, as: UTF8.self) } ?? "{}"
    }
}

// MARK: - Save to my foods

/// Ticking "Save to my foods" makes the catalogue row part of the save, and that row is the one
/// half of it DossierMD must write — so the offer is to drop it, not to log a food whose catalogue
/// entry silently never happened. Twin of Android `SAVE_TO_MY_FOODS_NEEDS_NETWORK`
/// (ui/NutritionScreen.kt).
let SAVE_TO_MY_FOODS_NEEDS_NETWORK =
    "Couldn't save this to your foods — that needs a connection. " +
    "Untick \"Save to my foods for next time\" to log it now."

/// The catalogue row ran out of time. POST /food-catalog carries no idempotency key, so DossierMD
/// may have written it anyway — "that needs a connection" would be false, and a retry with the tick
/// still on files a second "My foods" row. Twin of Android `SAVE_TO_MY_FOODS_UNCONFIRMED`
/// (ui/NutritionScreen.kt).
let SAVE_TO_MY_FOODS_UNCONFIRMED =
    "DossierMD didn't answer in time, so this may already be in your foods. " +
    "Untick \"Save to my foods for next time\" to log it now."

/// The bound on the catalogue row: what is left of ``OfflinePolicy/formWriteDeadline`` once the
/// food's own quick-log has had its attempt and its capture (``OfflinePolicy/writeDeadline``
/// each). Android's bound for the same row.
let SAVE_TO_MY_FOODS_DEADLINE: TimeInterval = OfflinePolicy.formWriteDeadline - 2 * OfflinePolicy.writeDeadline

/// The catalogue row could not be written because DossierMD could not be asked.
struct SaveToMyFoodsNeedsNetwork: Error {}

/// The catalogue row did not answer inside its bound, so whether it was written is unknown.
struct SaveToMyFoodsUnconfirmed: Error {}

/// The sheet's copy for a refusal ``saveToMyFoodsRow`` raised; nil for any other error.
func saveToMyFoodsRefusal(_ error: Error) -> String? {
    switch error {
    case is SaveToMyFoodsUnconfirmed: return SAVE_TO_MY_FOODS_UNCONFIRMED
    case is SaveToMyFoodsNeedsNetwork: return SAVE_TO_MY_FOODS_NEEDS_NETWORK
    default: return nil
    }
}

/// Write the "Save to my foods" catalogue row that goes IN FRONT of the food's quick-log.
///
/// It was `_ = try? await repo.api.createFood(…)`: unbounded, so on a link that trickles bytes
/// "Add to diary" sat disabled for up to URLSession's 600 s resource cap before the food's own
/// bounded quick-log even began; and swallowed, so offline the entry was queued, the sheet closed
/// as saved, and the food the user asked to keep never reached "My foods", with nothing said.
///
/// Throws ``SaveToMyFoodsUnconfirmed`` when the row did not answer inside `deadline` (it may have
/// been written), and ``SaveToMyFoodsNeedsNetwork`` when DossierMD could not be asked
/// (``OfflinePolicy/isUnreachable(_:)`` — exactly the failures that would have queued the food
/// itself, so "untick it to log it now" is true). DossierMD's own refusal is
/// rethrown, so its reason is what the sheet shows.
func saveToMyFoodsRow(
    deadline: TimeInterval = SAVE_TO_MY_FOODS_DEADLINE,
    _ write: @escaping @Sendable () async throws -> Void
) async throws {
    let written: Void?
    do {
        written = try await OfflinePolicy.withDeadline(deadline, write)
    } catch {
        guard OfflinePolicy.isUnreachable(error) else { throw error }
        throw SaveToMyFoodsNeedsNetwork()
    }
    guard written != nil else { throw SaveToMyFoodsUnconfirmed() }
}

/// The ODbL credit for Open Food Facts products (`OFF_ATTRIBUTION`); tapping opens OFF.
private struct OffAttribution: View {
    var body: some View {
        Link(destination: OFF_URL) {
            Text(OFF_ATTRIBUTION)
                .font(.caption2)
                .foregroundStyle(.secondary)
        }
        .accessibilityHint("Opens Open Food Facts")
    }
}
