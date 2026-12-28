import SwiftUI

// Port of android ui/SupplementsScreen.kt (dialog half — the screen/stack lives in
// Screens/SupplementsScreen.swift): AddSupplementDialog (catalog quick-add carrying
// class + UNII, custom entry, the dose schedule (UI/DoseScheduleEditor.swift) + intake_timing +
// course length + Keep private), EditSupplementDialog, and the GitHub-style
// SupplementHistoryDialog intake heatmap with dated inspection.

fileprivate extension String {
    /// Kotlin `.trim().ifBlank { null }`.
    var blankToNil: String? {
        let t = trimmed
        return t.isEmpty ? nil : t
    }
}

// --- civil-date helpers (heatmap + course math; fixed UTC calendar, ISO in/out) -------------

private let suppCivilCal: Calendar = {
    var c = Calendar(identifier: .gregorian)
    c.timeZone = TimeZone(identifier: "UTC")!
    return c
}()

private func suppCivilDate(_ iso: String) -> Date? {
    let parts = iso.split(separator: "-")
    guard parts.count == 3,
          let y = Int(parts[0]), let m = Int(parts[1]), let d = Int(parts[2]),
          (1...12).contains(m), (1...31).contains(d)
    else { return nil }
    var comps = DateComponents()
    comps.year = y
    comps.month = m
    comps.day = d
    return suppCivilCal.date(from: comps)
}

private func suppCivilIso(_ date: Date) -> String {
    let c = suppCivilCal.dateComponents([.year, .month, .day], from: date)
    return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
}

func suppAddDaysIso(_ iso: String, _ days: Int) -> String {
    guard let d = suppCivilDate(iso),
          let shifted = suppCivilCal.date(byAdding: .day, value: days, to: d)
    else { return iso }
    return suppCivilIso(shifted)
}

private func daysBetweenIso(_ startIso: String, _ endIso: String) -> Int {
    guard let s = suppCivilDate(startIso), let e = suppCivilDate(endIso) else { return 0 }
    return suppCivilCal.dateComponents([.day], from: s, to: e).day ?? 0
}

/// Sunday-based weekday index (Sun=0 … Sat=6) — the Kotlin `dayOfWeek.value % 7` twin.
private func sundayIndex(_ iso: String) -> Int {
    guard let d = suppCivilDate(iso) else { return 0 }
    return (suppCivilCal.component(.weekday, from: d) - 1 + 7) % 7
}

private func monthOf(_ iso: String) -> Int {
    let parts = iso.split(separator: "-")
    return parts.count > 1 ? (Int(parts[1]) ?? 0) : 0
}

private func monthShort(_ iso: String) -> String {
    let m = monthOf(iso)
    guard (1...12).contains(m) else { return "" }
    return fmtMonthName(m)
}

// --- course helpers --------------------------------------------------------

/// A course's end = start + (length − 1) inclusive (so "7 days" from today ends on day 7).
private func courseEnd(_ startIso: String, _ daysStr: String) -> String? {
    guard let days = parseCourseDays(daysStr) else { return nil }
    guard suppCivilDate(startIso) != nil else { return nil }
    return suppAddDaysIso(startIso, days - 1)
}

/// Inclusive course length between two ISO dates, for prefilling the edit form.
private func courseDaysBetween(_ startIso: String?, _ endIso: String?) -> String {
    guard let startIso, let endIso,
          suppCivilDate(startIso) != nil, suppCivilDate(endIso) != nil else { return "" }
    let n = daysBetweenIso(startIso, endIso) + 1
    return n > 0 ? String(n) : ""
}

// --- edit form: starting schedule + legacy time of day (pure; QuickDoseRowsTests pins them) ----

/// A legacy time-of-day `timing` that a slot label can say, on an item whose doses don't say when
/// yet — the one `editSchedule` moves onto the first dose. Twin: android `movableTiming`.
private func movableTiming(_ s: SupplementOut, _ schedule: DoseScheduleDto) -> String? {
    guard let timing = s.timing, SLOT_LABELS.contains(where: { $0.value == timing }), !schedule.slots.isEmpty,
          !slotsCarryWhen(schedule) else { return nil }
    return timing
}

/// The edit form's starting schedule: the item's own (scheduleOf), with a legacy time-of-day
/// `timing` that a slot label can say moved onto the first slot when no slot says when yet — so
/// saving keeps it. A schedule that reminds while a dose has no time (a legacy twice-daily item
/// with one reminder time) would open with Save blocked, so those doses get a time on open by
/// `setRemind`'s own fill rule, shown before anything is saved.
/// Twins: web AddSupplementDialog `defaultRegimen`, android `initialSchedule`.
func editSchedule(_ s: SupplementOut, _ todayIso: String) -> DoseScheduleDto {
    var schedule = scheduleOf(s, todayIso)
    if let timing = movableTiming(s, schedule) { schedule.slots[0].label = timing }
    if schedule.remind && schedule.slots.contains(where: { $0.time == nil }) {
        schedule = setRemind(schedule, true)
    }
    return schedule
}

/// The edit dialog's optional fields — android's EDIT_OPTIONAL_FIELDS, the same twelve. Web's edit
/// body sends each one as `x.trim() || null`, so a field the user emptied reaches the server as an
/// explicit null and clears. The name is required, and fields the dialog doesn't edit
/// (`unii_code`, `reminder_times`, …) stay omitted, which means unchanged. `supply` is one too, but
/// only for a switch-off (`supplementEditUpdate`'s `stopSupply`): an untouched Track supply section
/// sends nothing, and a null there would stop tracking.
let EDIT_OPTIONAL_FIELDS: Set<String> = [
    "brand", "dose", "dose_unit", "form", "timing", "intake_timing",
    "route", "prescriber", "source_url", "notes", "storage", "supply",
]

/// Shared decimal grammar on every locale. Twins: web parseNumber ↔ Android parseAmount.
func parseAmount(_ text: String) -> Double? { parseNumber(text) }

private func amountError(_ text: String) -> String? {
    !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && parseAmount(text) == nil
        ? "Enter a number using a dot or comma." : nil
}


/// The edit's PATCH. Once a dose says when (a time or a label) it sends no `timing`; otherwise the
/// item's own value goes back — unless `editSchedule` moved it onto the first dose, whose label
/// owns it now. Every optional field left empty (`timing` included) goes as an explicit null
/// (`clear`): an omitted key reads as unchanged, so an emptied Notes, Brand, … would stay.
///
/// `dose` is the pair to save, two nils to clear it. Nil leaves both keys out: the dose is as it
/// opened, so an old half-filled one stays as stored.
/// Twins: web AddSupplementDialog `regimenBody` / `defaultRegimen`, android `supplementEditBody` /
/// `legacyTiming`.
func supplementEditUpdate(
    _ update: SupplementUpdate,
    _ s: SupplementOut,
    _ todayIso: String,
    dose: RegimenDose?,
    /// The Track supply switch went off on a tracked item: `"supply": null` stops tracking.
    stopSupply: Bool = false
) -> SupplementUpdate {
    var next = update
    // An untouched schedule is omitted, and so is its legacy time of day — an
    // unrelated save never re-stamps a zone, re-sends a stored conflict or clears `timing`.
    let scheduleSent = update.schedule != nil
    next.timing = !scheduleSent || update.schedule.map(slotsCarryWhen) == true ? nil : legacyTiming(s, todayIso)
    next.dose = dose?.dose
    next.dose_unit = dose?.dose_unit
    var clear = dose == nil ? EDIT_OPTIONAL_FIELDS.subtracting(["dose", "dose_unit"]) : EDIT_OPTIONAL_FIELDS
    if !scheduleSent { clear.remove("timing") }
    // Supply: omitted while untouched (unchanged), an object when changed (SupplyIn writes all five
    // settings), an explicit null only on switch-off. TWIN: Android supplementEditPatch.
    if !stopSupply || update.supply != nil { clear.remove("supply") }
    next.clear = clear
    return next
}

/// The legacy `timing` the edit sends back while no dose says when: the item's own, unless
/// `editSchedule` moved it onto the first dose, whose label owns it now. Twin: android
/// SupplementsScreen.kt `legacyTiming`.
func legacyTiming(_ s: SupplementOut, _ todayIso: String) -> String? {
    let stored = s.timing.flatMap { $0.trimmingCharacters(in: .whitespaces).isEmpty ? nil : $0 }
    return movableTiming(s, scheduleOf(s, todayIso)) == nil ? stored : nil
}

/// `s` as wire JSON the way an untouched Save of the edit dialog sends it back — what an Inbox
/// medication change is compared against (`medicationChanges`). The schedule, `timing` and
/// the text fields don't round-trip as stored: the dialog opens on `editSchedule` (a legacy row's
/// derived schedule, a legacy time of day moved onto its first dose) and saves it in a zone
/// (`normalizeForSave`); it then sends no legacy `timing` once a dose says when
/// (`supplementEditUpdate`); and it trims its text fields, a blank one to nil — the name is trimmed
/// but never nil (`EditSupplementFields.update`) — while Android keeps a keyboard's trailing space in
/// the form and notes. Every other field it manages goes back as stored, bar a zero nutrient,
/// which Save drops (no editor writes one).
/// Supply is not part of it: a draft host's editor hides Track supply and its body never
/// carries `supply`, so the record as edited keeps its own (web `supplementAsEdited`), and
/// `changedFields` (which walks the body's keys) never reports one.
/// Twin: android SupplementsScreen.kt `supplementAsEdited`.
func supplementAsEdited(_ s: SupplementOut, _ todayIso: String) -> [String: JSONValue] {
    let opened = editSchedule(s, todayIso)
    let schedule = normalizeForSave(opened, scheduleZone(opened, own: resolvedTimeZone()))
    var json = recordJson(s)
    json["schedule"] = .object(recordJson(schedule))
    json["timing"] = (slotsCarryWhen(schedule) ? nil : legacyTiming(s, todayIso)).map(JSONValue.string) ?? .null
    // Every text field `EditSupplementFields.update` trims: the name, and each `blankToNil`.
    for key in ["name", "brand", "dose_unit", "form", "intake_timing", "route", "prescriber", "source_url", "notes",
                "storage"] {
        if case let .string(text)? = json[key] { json[key] = text.blankToNil.map(JSONValue.string) ?? .null }
    }
    return json
}

// --- single-ingredient nutrient recognition --------------------------------
// Twin of web `web/src/lib/supplements.ts derivedSupplementNutrient` + backend
// `derive_supplement_nutrients`: recognise a single-nutrient supplement (Vitamin C, Iron, …)
// from its name + dose so it counts toward the micronutrient view without manual entry. Keep the
// aliases/units in sync across all three. The backend is authoritative; this is for a live hint.

private let NUTRIENT_ALIASES: [(String, String)] = [
    ("vitamin b12", "vitamin_b12_ug"),
    ("cobalamin", "vitamin_b12_ug"),
    ("vitamin d3", "vitamin_d_iu"),
    ("vitamin d2", "vitamin_d_iu"),
    ("vitamin d", "vitamin_d_iu"),
    ("cholecalciferol", "vitamin_d_iu"),
    ("vitamin c", "vitamin_c_mg"),
    ("ascorbic acid", "vitamin_c_mg"),
    ("vitamin a", "vitamin_a_ug"),
    ("folate", "folate_ug"),
    ("folic acid", "folate_ug"),
    ("iron", "iron_mg"),
    ("calcium", "calcium_mg"),
    ("magnesium", "magnesium_mg"),
    ("zinc", "zinc_mg"),
    ("potassium", "potassium_mg"),
    ("sodium", "sodium_mg"),
    ("fibre", "fiber_g"),
    ("fiber", "fiber_g"),
    ("protein", "protein_g"),
]

private let MASS_UG: [String: Double] = ["g": 1_000_000.0, "mg": 1000.0, "mcg": 1.0]

private func normDoseUnit(_ unit: String?) -> String {
    switch (unit ?? "").trimmed.lowercased() {
    case "mcg", "µg", "ug", "microgram", "micrograms": return "mcg"
    case "mg", "milligram", "milligrams": return "mg"
    case "g", "gram", "grams", "gm": return "g"
    case "iu", "i.u.", "iu.", "international unit", "international units": return "iu"
    default: return (unit ?? "").trimmed.lowercased()
    }
}

private func canonicalUnit(_ key: String) -> String {
    for suffix in ["_iu", "_mg", "_ug", "_g"] where key.hasSuffix(suffix) {
        return String(suffix.dropFirst())
    }
    return ""
}

/// Best-effort per-dose nutrient a single-ingredient supplement provides, from its name + dose
/// (e.g. "Vitamin C" @ 500 mg -> ("vitamin_c_mg", 500.0)). nil when unrecognised or the dose
/// unit can't be converted (e.g. "1 tablet").
func derivedSupplementNutrient(_ name: String?, _ dose: String?, _ doseUnit: String?) -> (String, Double)? {
    guard let name, !name.trimmed.isEmpty else { return nil }
    // Read the way Save reads it, so the hint shows for a comma-decimal "2,5".
    guard let doseVal = parseAmount(dose ?? ""), doseVal > 0.0 else { return nil }
    let low = name.lowercased()
    guard let key = NUTRIENT_ALIASES.first(where: { low.contains($0.0) })?.1 else { return nil }
    let du = normDoseUnit(doseUnit)
    var amount: Double?
    switch canonicalUnit(key) {
    case "iu":
        if du == "iu" {
            amount = doseVal
        } else if let f = MASS_UG[du] {
            amount = doseVal * f * 40.0 // µg -> IU (1 µg = 40 IU)
        }
    case "mg":
        if let f = MASS_UG[du] { amount = doseVal * f / 1000.0 }
    case "ug":
        if let f = MASS_UG[du] { amount = doseVal * f }
    case "g":
        if let f = MASS_UG[du] { amount = doseVal * f / 1_000_000.0 }
    default:
        amount = nil
    }
    guard let amount, amount > 0.0 else { return nil }
    return (key, (amount * 10000.0).rounded() / 10000.0)
}

/// Live confirmation that a single-ingredient supplement (e.g. "Vitamin C" @ 500 mg) is
/// recognised and counted toward daily nutrients — so structured tracking is visible without
/// opening the "Nutrient contributions" editor. Mirrors the web DerivedNutrientHint.
private struct DerivedNutrientHint: View {
    let name: String
    let dose: String
    let doseUnit: String
    var explicit: [String: String] = [:]

    var body: some View {
        if let (key, amount) = derivedSupplementNutrient(name, dose, doseUnit),
           (explicit[key] ?? "").trimmed.isEmpty {
            // The user's own entered amount wins — don't show the auto hint then.
            let amt = amount >= 100
                ? String(Int(amount.rounded()))
                : String((amount * 10).rounded() / 10.0)
            Text("✓ Counted as \(amt) \(NUTRIENT_UNITS[key] ?? "") \(NUTRIENT_LABELS[key] ?? key) in your daily nutrient totals.")
                .font(.footnote)
                .foregroundStyle(Color.brandPrimary)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color.brandPrimary.opacity(0.06)))
        }
    }
}

// --- supplement nutrient contributions (feeds the unified Nutrients view) ----

private let SUPP_NUTRIENT_KEYS: [String] = ["protein_g", "fiber_g"] + MICRO_KEYS

private func toNutrientMap(_ edits: [String: String]) -> [String: Double] {
    var out: [String: Double] = [:]
    for (k, s) in edits {
        if let v = parseAmount(s), v != 0.0 { out[k] = v }
    }
    return out
}

private struct SupplementNutrientFields: View {
    @Binding var edits: [String: String]
    let name: String
    let dose: String
    let doseUnit: String

    var body: some View {
        // The whole point of tracking a supplement — shown prominently, not tucked behind a toggle.
        VStack(alignment: .leading, spacing: 6) {
            Text("Nutrient contributions")
                .font(.subheadline)
                .fontWeight(.semibold)
            MutedText(
                "What one dose provides — this is what makes a supplement count toward daily nutrient "
                    + "totals. A single-nutrient supplement (e.g. Vitamin C) is recognised automatically "
                    + "from the name + dose above; fill these in for a multivitamin or to override."
            )
            DerivedNutrientHint(name: name, dose: dose, doseUnit: doseUnit, explicit: edits)
            ForEach(SUPP_NUTRIENT_KEYS, id: \.self) { k in
                HStack(spacing: 8) {
                    DecimalField("\(NUTRIENT_LABELS[k] ?? k) per dose",
                        text: Binding(get: { edits[k] ?? "" }, set: { edits[k] = $0 }),
                        error: amountError(edits[k] ?? "")) { _, _ in }
                        .frame(maxWidth: .infinity)
                    Text(NUTRIENT_UNITS[k] ?? "")
                        .font(.caption2)
                        .foregroundStyle(Color.brandMutedFg)
                        .frame(width: 28, alignment: .leading)
                }
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 10).fill(Color.brandPrimary.opacity(0.05)))
    }
}

// --- add dialog -----------------------------------------------------------

struct AddSupplementDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    var kind: String
    let onDismiss: () -> Void
    let onSaved: () -> Void
    /// The roster's name for `memberId`, for the review of an entry they already have.
    let personName: String?
    /// Leaves for an entry the person already has.
    let onOpenItem: OpenRegimen?
    // Draft mode (the Inbox's "Add to your records"): with `onDraft` set, Save
    // hands the body to it and writes nothing (no add, and no "Save to my … for next time"
    // catalogue item, whose toggle is hidden), and the host closes the sheet. The body keeps
    // `memberId`; the Inbox re-stamps it when it files. Keep private is hidden too: the filing's own
    // decides for everything in it, and a private filing adds no records, so the body is never
    // private. Title, fields and confirm label stay. `draft` (init) reopens a saved draft with
    // every field as it was saved, its start date (and so its course end) included. TWIN: android
    // ui/SupplementsScreen.kt AddSupplementDialog (`draft`/`onDraft`), web
    // components/AddSupplementDialog.tsx (`draft`/`onSubmitDraft`).
    let onDraft: ((SupplementCreate) -> Void)?
    private var draftMode: Bool { onDraft != nil }
    /// A reopened draft opens on its saved fields — and offers neither the catalogue Search chip nor
    /// "Back to search" (which empties the name): the fields ARE the item. TWIN: Android
    /// ui/SupplementsScreen.kt AddSupplementDialog `reopened` ↔ web components/AddSupplementDialog.tsx
    /// `reopened`.
    private let reopened: Bool
    /// The day a reopened draft started on — kept, so reopening never re-dates it or its course end.
    private let draftStartedOn: String?

    @State private var mode = "search"
    @State private var query = ""
    // In-flight, failed and answered kept apart (UI/CatalogueSearch.swift): only an
    // answered "nothing" may offer the typed text as custom.
    @State private var catalogueSearch = CatalogueSearch<SupplementCatalogItemOut>()
    // ONE retained keyed attempt per open form: a retry after a lost
    // response is answered with the first save's regimen instead of creating a second one — and a
    // second set of reminders — and resends the frozen request, never the edited fields. The
    // custom "Save to my …" catalogue item is its own keyed create, confirmed once.
    // TWIN: Android SupplementsScreen.kt AddSupplementDialog addWrite / SupplementCatalogParent.
    @ObservedObject private var offline = OfflineState.shared
    @State private var submit = CreateSubmit()
    // The typed timing refusal of the last Save, until the person chooses. The keyed
    // write itself stays on `submit`, so a corrected Save keeps the same create key.
    @StateObject private var submitState: RegimenSubmitState
    @State private var catalogParent: SupplementCatalogParent?

    // Shared supplement fields (prefilled from catalog or typed for custom).
    @State private var name = ""
    @State private var brand = ""
    @State private var dose = DoseDraft()
    @State private var form = ""
    // When it's taken + whether to remind — the shared schedule editor's value.
    @State private var schedule = defaultSchedule(resolvedTimeZone())
    @State private var isCourse = false // finite course vs ongoing
    @State private var courseDays = "" // course length in days
    @State private var intakeTiming = "" // food/water relationship ("" = unset)
    @State private var sourceUrl = ""
    @State private var storage = ""
    @State private var route = ""
    @State private var prescriber = ""
    // "Keep private": exclude from reports, caregiver digest, and the assistant (birth control,
    // HRT…). Seeded from the unit's default_private (mirrors the web Add dialog). It fails CLOSED:
    // it starts on, Save waits until the seed has settled (`privacyReady`), and a read that failed
    // or timed out leaves it on — a failing /usage used to save contraception or HRT non-private.
    // A late answer never overrides a toggle the user has touched. TWIN: Android
    // SupplementsScreen.kt AddSupplementDialog (`privacyReady` / `privacyTouched`).
    @State private var keepPrivate = true
    @State private var privacyReady = false
    @State private var privacyTouched = false
    @State private var picked = false
    @State private var nutrientEdits: [String: String] = [:]
    // Custom-tab only: also persist this as a reusable catalog item for next time.
    @State private var saveToCatalog = false
    // Structured identity: an explicit class override ("" = follow the name) + the coded
    // substance (set only when a coded catalog item is picked).
    @State private var classOverride = ""
    @State private var uniiCode: String? = nil
    @State private var uniiDisplay: String? = nil
    @State private var moreOpen = false
    // "Track supply" (UI/SupplyFields.swift). A draft host hides it and never sends supply.
    @State private var supply = supplyDraft(nil)

    init(
        repo: DossierMDRepository,
        familyId: String,
        memberId: String,
        kind: String = "supplement",
        onDismiss: @escaping () -> Void,
        onSaved: @escaping () -> Void,
        personName: String? = nil,
        onOpenItem: OpenRegimen? = nil,
        submitState: RegimenSubmitState? = nil,
        draft: SupplementCreate? = nil,
        onDraft: ((SupplementCreate) -> Void)? = nil
    ) {
        self.repo = repo
        self.familyId = familyId
        self.memberId = memberId
        self.kind = kind
        self.onDismiss = onDismiss
        self.onSaved = onSaved
        self.personName = personName
        self.onOpenItem = onOpenItem
        // Tests pass their own state to observe the production refusal capture; the app owns one.
        self._submitState = StateObject(wrappedValue: submitState ?? RegimenSubmitState())
        self.onDraft = onDraft
        // Save needs a name, so a body handed over earlier has one; anything else is no draft.
        reopened = !(draft?.name.trimmed.isEmpty ?? true)
        draftStartedOn = draft?.started_on
        // Draft mode has no Keep private to seed, so Save never waits on the family's default.
        if onDraft != nil { _privacyReady = State(initialValue: true) }
        if let d = draft, !d.name.trimmed.isEmpty {
            _picked = State(initialValue: true)
            _name = State(initialValue: d.name)
            _brand = State(initialValue: d.brand ?? "")
            // Saved from these fields, so one without a dose was saved as not known.
            _dose = State(initialValue: doseDraft(d.dose, d.dose_unit, unknown: true))
            _form = State(initialValue: d.form ?? "")
            if let saved = d.schedule { _schedule = State(initialValue: saved) }
            _isCourse = State(initialValue: d.is_course)
            _courseDays = State(initialValue: d.is_course ? courseDaysBetween(d.started_on, d.ended_on) : "")
            _intakeTiming = State(initialValue: d.intake_timing ?? "")
            _sourceUrl = State(initialValue: d.source_url ?? "")
            _storage = State(initialValue: d.storage ?? "")
            _route = State(initialValue: d.route ?? "")
            _prescriber = State(initialValue: d.prescriber ?? "")
            _nutrientEdits = State(initialValue: d.nutrients.mapValues { formatDecimalInput($0) })
            // A class that only followed the name stays unset, so it follows a renamed item again.
            _classOverride = State(
                initialValue: (d.supplement_class == (kind == "medication" ? "other" : classifySupplement(d.name))) ? "" : (d.supplement_class ?? "")
            )
            _uniiCode = State(initialValue: d.unii_code)
            _uniiDisplay = State(initialValue: d.unii_display)
        }
    }

    private var noun: String { kind == "medication" ? "medication" : "supplement" }
    /// The item's form, which suggests the supply unit until one is picked.
    private var supplyForm: String? { form.jsTrim().isEmpty ? nil : form.jsTrim() }
    private var asNeeded: Bool { schedule.pattern == "as_needed" }
    private var canSave: Bool { !name.trimmed.isEmpty && privacyReady && !submit.editsLocked && (draftMode || !offline.offline) && dose.parsed != nil && (!isCourse || parseCourseDays(courseDays) != nil) && nutrientEdits.values.allSatisfy { amountError($0) == nil } && scheduleProblem(schedule) == nil && pendingRefusal(submitState.timingRefusal, schedule) == nil && (draftMode || !supplyBlocksSave(supply, form: supplyForm, asNeeded: asNeeded)) }

    var body: some View {
        DialogSheet(
            title: regimenVocabulary(kind).add,
            saveLabel: regimenVocabulary(kind).add,
            valid: canSave,
            // A failed add keeps the sheet open with every field intact.
            busy: submit.saving,
            error: submit.error,
            blockedReason: draftMode ? nil : networkFormBlockReason(offline: offline.offline),
            editsLocked: submit.editsLocked,
            unresolved: submit.unconfirmed,
            // A typed timing refusal is answered by a choice in the editor, never a resend of the
            // refused bytes: no Retry while it is pending.
            onRetry: submit.canRetry && !submitState.lastFailureWasRefusal ? { if let snapshot = submit.snapshot { send(snapshot) } } : nil,
            failureRevision: submit.failureRevision,
            // Start new keeps the parked parent: the next Save reuses its key only for an
            // identical body (nextCatalogParentKey).
            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil,
            onDismiss: onDismiss,
            onSave: save
        ) {
            Group {
                if !reopened {
                    ChipRow(
                        options: [("search", "Search"), ("custom", "Custom")],
                        selected: mode
                    ) { picked in
                        mode = picked
                        if picked == "custom" { self.picked = false }
                    }
                }

                if mode == "search" && !picked {
                    searchSection
                } else {
                    formSection
                }
            }
            .disabled(submit.editsLocked)
        }
        // Outside the sheet's content, which stays locked while the first Save's entry is on record.
        .safeAreaInset(edge: .bottom, spacing: 0) {
            if let onOpenItem, savedRegimenEntry(submit.lastFailure) != nil {
                SavedRegimenLink(submit: submit, kind: kind, onView: onOpenItem).padding(16)
            }
        }
        .createDuplicateReview(submit, personOf: { [memberId, personName] in $0 == memberId ? personName : nil },
                               onConfirm: sendFrozen, onBack: { submit.reopen() }, onView: onOpenItem)
        // Seed "Keep private" from the unit's default_private, bounded by the read deadline. Draft
        // mode has none to seed.
        .task(id: familyId) {
            guard !draftMode else { return }
            let outcome = await boundedRead { [repo, familyId] in try await repo.api.usage(familyId).default_private }
            // Left or replaced: the task that replaced this one owns the seed.
            if case .cancelled = outcome { return }
            keepPrivate = keepPrivateAfterSeed(outcome, current: keepPrivate, touched: privacyTouched)
            privacyReady = true
        }
        .catalogueSearch($catalogueSearch, query: query, scope: "\(familyId)|\(kind)") { [repo, familyId, kind] q in
            try await repo.api.supplementCatalog(familyId, q: q, kind: kind)
        }
    }

    /// Answered-empty search + return (or tapping the hint) → Custom tab, name prefilled.
    private func toCustom() {
        name = query.trimmed
        mode = "custom"
        picked = false
    }

    @ViewBuilder private var searchSection: some View {
        // The medication search no longer suggests vitamins (web twin placeholders).
        Field(
            "Search \(noun)s",
            text: $query,
            placeholder: kind == "medication"
                ? "Search (e.g. metformin, amlodipine)…"
                : "Search (e.g. vitamin D, magnesium)…"
        )
            .onSubmit {
                // Only on an ANSWERED "nothing": Return on a failed or unanswered read would file a
                // coded catalogue item as uncoded free text.
                if catalogueSearch.answeredNothingFor(query) { toCustom() }
            }
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                CatalogueSearchNotice(search: $catalogueSearch)
                if catalogueSearch.answeredNothingFor(query) {
                    Button {
                        toCustom()
                    } label: {
                        Text("No matches for \"\(query.trimmed)\" — tap to add it as custom")
                            .font(.subheadline)
                            .multilineTextAlignment(.leading)
                    }
                }
                ForEach(catalogueSearch.items) { item in
                    let subtitle = [
                        item.default_dose.map { d -> String in
                            var s = trimDose(d)
                            if let unit = item.default_unit { s += " \(unit)" }
                            return s
                        },
                        item.form.flatMap { $0.isEmpty ? nil : $0 },
                        {
                            let l = regimenClassLabel(kind, item.category)
                            return l.isEmpty ? nil : l
                        }(),
                        item.unii.map { "UNII \($0)" },
                        item.is_custom ? "yours" : nil,
                    ]
                    .compactMap { $0 }
                    .joined(separator: " · ")
                    RowItem(title: item.name, subtitle: subtitle, onClick: {
                        name = item.name
                        dose = doseDraft(item.default_dose, item.default_unit)
                        form = item.form ?? ""
                        // Carry the catalog row's structured identity onto the regimen.
                        classOverride = item.category ?? ""
                        uniiCode = item.unii
                        uniiDisplay = item.unii != nil ? item.name : nil
                        picked = true
                    })
                }
                CatalogueScopeNote(search: catalogueSearch, query: query)
            }
        }
        .frame(maxHeight: 240)
    }

    @ViewBuilder private var formSection: some View {
        if mode == "search" && picked && !reopened {
            Button("‹ Back to search") {
                picked = false
                name = ""
                dose = DoseDraft()
                classOverride = ""
                uniiCode = nil
                uniiDisplay = nil
            }
            .font(.subheadline)
        }
        // Manually editing the name drops any coded UNII (it may no longer apply).
        Field("Name", text: Binding(
            get: { name },
            set: { newValue in
                name = newValue
                uniiCode = nil
                uniiDisplay = nil
            }
        ))
        RegimenDoseFields(value: $dose)
        // What one dose adds to the day's nutrients — a supplement's concern, never a
        // medication's (web and android hide it on the medication form too).
        if kind != "medication" {
            SupplementNutrientFields(edits: $nutrientEdits, name: name, dose: dose.amount, doseUnit: dose.unit)
        }

        Text("Class").font(.subheadline)
        ChipRow(
            options: (kind == "medication" ? MEDICATION_CLASS_LABELS.keys.sorted() : SUPPLEMENT_CLASSES).map { ($0, regimenClassLabel(kind, $0)) },
            selected: classOverride.isEmpty ? (kind == "medication" ? "other" : classifySupplement(name)) : classOverride
        ) { classOverride = $0 }
        if let code = uniiCode {
            Text("✓ Coded as UNII \(code)")
                .font(.footnote)
                .foregroundStyle(Color.brandPrimary)
        }

        Text("Type").font(.subheadline)
        ChipRow(
            options: [("false", "Ongoing"), ("true", "Course")],
            selected: isCourse ? "true" : "false"
        ) { isCourse = $0 == "true" }
        if isCourse {
            CourseDaysField(text: $courseDays)
        }

        DoseScheduleEditor(value: schedule, onChange: { schedule = $0 },
                           refusal: pendingRefusal(submitState.timingRefusal, schedule), onRefusalResolved: { submitState.resolveRefusal() })

        Text("How to take it").font(.subheadline)
        ChipRow(options: INTAKE_TIMING, selected: intakeTiming) { intakeTiming = $0 }

        // Not in draft mode: a filing never carries supply.
        if !draftMode {
            SupplyFields(value: supply, onChange: { supply = $0 }, form: supplyForm, asNeeded: asNeeded)
        }

        // Not in draft mode: the Inbox filing's own Keep private decides.
        if !draftMode {
            // Locked until the family default has settled: the fail-closed "on" shown meanwhile
            // is a placeholder the seed may still replace. TWIN: Android AddSupplementDialog.
            ToggleRow(label: "Keep private", checked: keepPrivate, enabled: privacyReady, onChange: {
                privacyTouched = true
                keepPrivate = $0
            })
            MutedText(
                REGIMEN_PRIVACY_COPY
            )
        }

        // Secondary descriptive fields — collapsed by default (brand is not the point).
        Button(moreOpen ? "Hide extra details" : "More details (optional)") {
            moreOpen.toggle()
        }
        .font(.subheadline)
        if moreOpen {
            Field("Brand", text: $brand)
            Field("Form (e.g. tablet, capsule)", text: $form)
            if kind == "medication" {
                Field("Route (oral, topical…)", text: $route)
                Field("Prescriber", text: $prescriber)
            }
            Field("Source URL", text: $sourceUrl, keyboard: .URL)
            Field("Storage", text: $storage, placeholder: "e.g. Keep refrigerated")
        }

        // Custom tab only — mirror the web "Save to my supplements/medications for next time".
        // Hidden in draft mode, which writes nothing before File.
        if mode == "custom" && !draftMode {
            ToggleRow(
                label: "Save to my \(noun)s for next time",
                checked: saveToCatalog,
                onChange: { saveToCatalog = $0 }
            )
        }
    }

    private func save() {
        guard canSave else { return }
        submitState.beginAttempt()
        // Sent as-is: frequency is only its coarse summary, and the server ignores any
        // reminder_times alongside a schedule.
        let sched = normalizeForSave(schedule, scheduleZone(schedule, own: resolvedTimeZone()))
        // Capture the complete validated draft before any async work, including amount + unit.
        // Twins: Android SupplementsScreen.kt AddSupplementDialog; web AddSupplementDialog.tsx.
        // A reopened draft keeps the day it started on, and so its course end: never re-dated to today.
        let startedOn = draftStartedOn ?? today()
        let doseToSend = dose.asTyped
        let request = SupplementCreate(
            member_id: memberId,
            kind: kind,
            name: name.trimmed,
            brand: brand.blankToNil,
            dose: doseToSend.dose,
            dose_unit: doseToSend.dose_unit,
            form: form.blankToNil,
            intake_timing: intakeTiming.blankToNil,
            route: route.blankToNil,
            prescriber: prescriber.blankToNil,
            source_url: sourceUrl.blankToNil,
            storage: storage.blankToNil,
            nutrients: toNutrientMap(nutrientEdits),
            supplement_class: classOverride.isEmpty ? (kind == "medication" ? "other" : classifySupplement(name)) : classOverride,
            unii_code: uniiCode,
            unii_display: uniiDisplay,
            frequency: derivedFrequency(sched),
            is_course: isCourse,
            started_on: startedOn,
            ended_on: isCourse ? courseEnd(startedOn, courseDays) : nil,
            // An "off" nobody chose is left out: the server applies the setting as it is at save time.
            exclude_from_processing: draftMode ? false : (keepPrivate || privacyTouched ? keepPrivate : nil),
            schedule: sched,
            // Present only while Track supply is on, with the count; never in a draft.
            supply: draftMode ? nil : supplyBody(supply, form: supplyForm, asNeeded: asNeeded).tracked
        )
        // A draft is the Inbox's to file: nothing is written here.
        if let onDraft {
            onDraft(request)
            return
        }
        let catalogRequest = saveToCatalog && mode == "custom" ? SupplementCatalogCreate(
            kind: request.kind,
            name: request.name,
            default_dose: request.dose,
            default_unit: request.dose_unit,
            form: request.form,
            category: request.supplement_class
        ) : nil
        // TWIN: Android SupplementsScreen.kt AddSupplementDialog. Refused → new key; confirmed → kept
        // for this entry attempt only; an unconfirmed one keeps its key only for an IDENTICAL body
        // (nextCatalogParentKey).
        if let body = catalogRequest {
            let prior = catalogParent
            let key = nextCatalogParentKey(priorKey: prior?.key, priorBody: prior?.body, priorRefused: prior?.refused ?? false,
                                           priorConfirmed: prior?.confirmedId != nil, priorEntryKey: prior?.entryKey,
                                           body: body, entryKey: submit.snapshot?.key)
            if let prior, key == prior.key { catalogParent = prior } else { catalogParent = SupplementCatalogParent(key: key, body: body) }
        } else { catalogParent = nil }
        sendFrozen(request)
    }

    /// `request` under this form's key: the first Save, a correction or a confirmed duplicate.
    private func sendFrozen(_ request: SupplementCreate) {
        do { send(try formWriteSnapshot(request, owner: formWriteOwner(repo, familyId, memberId, "supplements"), submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Couldn't add this \(noun). Your details are still here.")) }
    }

    /// The ONE sender for Add and its Retry (a closure, so both resend this exact frozen request).
    /// It used to be `try?` and then onSaved() regardless: the sheet closed as if the regimen
    /// existed, and an offline add was simply gone.
    private var send: (WriteSnapshot) -> Void { { proposal in
        guard !offline.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        let parent = catalogParent
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                // Custom tab only: the reusable catalog item is created first, as part of THIS save,
                // under its own key (twins: the food "Save to my foods" parent; Android
                // AddSupplementDialog). Its failure reaches the keyed runner, so a lost answer is
                // Retry under this same parent key; only a definitive refusal lets the next Save
                // freeze a new parent. Catalog picks already exist.
                if let parent, parent.confirmedId == nil {
                    do {
                        let created = try await repo.api.createSupplementCatalog(snapshot.owner.familyId, idempotencyKey: parent.key, bodyJson: parent.bodyJson)
                        await MainActor.run { if catalogParent?.key == parent.key { catalogParent?.confirmedId = created.id; catalogParent?.entryKey = snapshot.key } }
                    } catch let refusal as ApiError where refusal.status >= 400 && refusal.status < 500 && !OfflinePolicy.isUnreachable(refusal) {
                        await MainActor.run { if catalogParent?.key == parent.key { catalogParent?.refused = true } }
                        throw refusal
                    }
                }
                do {
                    _ = try await sendRegimen(snapshot) { body in
                        try await repo.api.addSupplement(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: body)
                    }
                } catch {
                    // Captured BEFORE the generic failure path, then rethrown so the
                    // success branch never runs; the draft stays as typed.
                    let slots = (try? JSONDecoder().decode(SupplementCreate.self, from: Data(snapshot.bodyJson.utf8)))?.schedule?.slots
                    await MainActor.run { _ = submitState.record(error, slots: slots) }
                    throw error
                }
                return .SYNCED
            }
            guard submit.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            submit.end(outcome: result.outcome, error: result.error)
            if result.outcome == .SYNCED {
                catalogParent = nil
                OfflineState.shared.toast = regimenVocabulary(kind).added
                onSaved()
            }
        }
    } }
}

/// A custom regimen's "Save to my …" catalogue item: its own frozen key, and the server's id once
/// confirmed so a Retry of the regimen never recreates it.
/// TWIN: Android ui/SupplementsScreen.kt SupplementCatalogParent.
struct SupplementCatalogParent: Equatable {
    let key: String
    let body: SupplementCatalogCreate
    /// The bytes the first send put on the wire: a Retry resends exactly these (JSONEncoder's key
    /// order is not fixed from one encode to the next).
    let bodyJson: String
    var confirmedId: String? = nil
    /// The server definitively refused this parent (nothing filed): the next Save mints a new key.
    var refused = false
    /// The entry attempt (its key) the confirmation belongs to: only that entry keeps the parent.
    var entryKey: String? = nil

    init(key: String, body: SupplementCatalogCreate) {
        self.key = key
        self.body = body
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        bodyJson = (try? encoder.encode(body)).map { String(decoding: $0, as: UTF8.self) } ?? "{}"
    }
}

// --- typed timing refusal ------------------------------------------

/// The typed `422 schedule_label_time_conflict` in a refused write, read from the HTTP body
/// (never a stringified friendly message), or nil for anything else.
/// TWIN: web `scheduleTimingRefusal` (lib/doseSchedule.ts), Android `scheduleTimingRefusal`.
func scheduleTimingRefusal(_ error: Error) -> ScheduleTimingRefusal? {
    guard case let .http(status, body, contentType, _, _)? = (error as? ApiError)?.httpError,
          status == 422, contentType?.lowercased().contains("json") ?? true else { return nil }
    return scheduleTimingRefusalFromBody(Data(body.utf8))
}

/// What a regimen form submitted, frozen as it was sent.
enum RegimenSubmitIntent: Equatable {
    case create(SupplementCreate)
    case edit(SupplementUpdate)

    /// The schedule the request carried (nil when an untouched one was omitted).
    var schedule: DoseScheduleDto? {
        switch self {
        case let .create(body): return body.schedule
        case let .edit(body): return body.schedule
        }
    }
}

/// One regimen form's submit state. The production entry point `submit` snapshots the intent,
/// awaits the real write, catches a typed timing refusal BEFORE any friendly-error conversion and
/// calls `onSaved` only on success — a refusal keeps the form, its draft and the session. A
/// retired context (`retire`) suppresses a late answer. The add form keeps its keyed CreateSubmit
/// for the write itself and records its refusal here (`record`), so both forms show the same
/// targeted choices. TWIN: Android SupplementsScreen.kt edit/add refusal capture; web
/// AddSupplementDialog `useTimingRefusal`.
@MainActor final class RegimenSubmitState: ObservableObject {
    @Published private(set) var busy = false
    @Published private(set) var error: String?
    @Published private(set) var timingRefusal: ScheduleTimingRefusal?
    @Published private(set) var focusedSlotIndex: Int?
    @Published private(set) var submittedIntent: RegimenSubmitIntent?
    @Published private(set) var failureRevision = 0
    /// The last attempt ended in a typed timing refusal. Stays true after a choice: Retry would
    /// resend the refused bytes, so it is hidden until the next Save.
    @Published private(set) var lastFailureWasRefusal = false
    private var generation = 0

    /// A new keyed attempt (the add form's Save): the previous refusal no longer answers for it.
    func beginAttempt() {
        timingRefusal = nil
        focusedSlotIndex = nil
        lastFailureWasRefusal = false
    }

    func submit(_ intent: RegimenSubmitIntent, write: () async throws -> Void, onSaved: () -> Void) async {
        guard !busy else { return }
        generation += 1
        let mine = generation
        busy = true
        error = nil
        beginAttempt()
        submittedIntent = intent
        do {
            try await write()
            guard mine == generation else { return }
            busy = false
            onSaved()
        } catch {
            guard mine == generation else { return }
            busy = false
            if error is CancellationError { return }
            if !record(error, slots: intent.schedule?.slots) {
                self.error = friendlyWriteError(error, "Couldn't save. Your changes have not been saved.")
                failureRevision += 1
            }
        }
    }

    /// The edit sheet's Save on the wire, or whose answer was lost: its key and exact change. An edit
    /// can carry a supply count, which a second write would record again, cancelling a dose logged
    /// since. So the sheet stays as sent until Retry replays it, or the person leaves.
    @Published private(set) var sentEdit: (key: String, update: SupplementUpdate)?
    /// The Save whose answer was lost, once nothing is on the wire.
    var lostEdit: SupplementUpdate? { busy ? nil : sentEdit?.update }
    /// The server refused to replay it (the item is gone, or access changed): Retry can't help.
    @Published private(set) var editSpent = false
    /// More days on a finished course start it again, beside an active entry of the same name: the
    /// review waiting for the person's answer, with the edit it stopped.
    @Published private(set) var editReview: RegimenDuplicateReviewDetail?

    /// "Go back" from the review: the form stays as typed.
    func dismissEditReview() {
        editReview = nil
        error = nil
    }

    /// The full edit sheet's Save, under its own `Idempotency-Key`. A landed edit or DossierMD's own
    /// refusal retires the attempt; after a lost answer it is what goes out again, whatever `update`
    /// says. TWIN: Android ui/SupplementsScreen.kt RegimenEditor / web AddSupplementDialog edit.
    /// `review` is the duplicate review the person confirmed; `item` is the entry being edited, whose
    /// person and kind a review must answer for.
    func submitEdit(_ update: SupplementUpdate, item: SupplementOut? = nil, review: RegimenDuplicateReviewDetail? = nil,
                    write: (_ body: SupplementUpdate, _ idempotencyKey: String) async throws -> Void,
                    onSaved: () -> Void) async {
        await submit(.edit(update), write: {
            let lost = sentEdit != nil
            let sent = sentEdit ?? (key: UUID().uuidString, update: confirmingDuplicate(update, review))
            sentEdit = sent
            let mine = generation
            do {
                try await sendRegimen(sent.update, unconfirmed: { confirmingDuplicate(sent.update, nil) }) { body in
                    try await write(body, sent.key)
                }
                if mine == generation { editReview = nil; sentEdit = nil }
            } catch {
                if mine == generation {
                    editReview = item.flatMap { duplicateReview(error, memberId: $0.member_id, kind: $0.kind) }
                    // DossierMD's own refusal stored nothing, but says nothing about an earlier send whose
                    // answer was lost. The review and a 422 do: the server reads its receipt first.
                    if isDuplicateRefusal(error) || OfflinePolicy.isApiRejection(error, statusCodes: [422])
                        || (!lost && !keyedOutcomeUnknown(error)) { sentEdit = nil }
                    editSpent = sentEdit != nil && OfflinePolicy.isApiRejection(error, statusCodes: [404, 409])
                }
                throw error
            }
        }, onSaved: onSaved)
    }

    /// Record `error` as a typed timing refusal; false when it is not one.
    @discardableResult
    func record(_ error: Error, slots: [DoseSlotDto]?) -> Bool {
        guard let refusal = scheduleTimingRefusal(error) else { return false }
        timingRefusal = refusal
        lastFailureWasRefusal = true
        focusedSlotIndex = slots.flatMap { refusalSlotIndex($0, refusal.slot_index, refusal.time) }
        self.error = refusal.message
        failureRevision += 1
        return true
    }

    /// The person chose for the refused slot: nothing is resent until they save again.
    func resolveRefusal() {
        timingRefusal = nil
        focusedSlotIndex = nil
        error = nil
    }

    /// The form's context ended (dismissed, person/session change): a late answer publishes nothing.
    func retire() {
        generation += 1
        busy = false
        editReview = nil
        sentEdit = nil
        resolveRefusal()
    }
}

// --- edit dialog ----------------------------------------------------------

/// The edit form's fields as it holds them, and the one PATCH its Save builds — the Medications
/// page's write and an Inbox change alike (`supplementEditUpdate`, its explicit-null clears
/// included). Twin: android ui/SupplementsScreen.kt `EditSupplementDialog` (its remembered fields and
/// Save body).
struct EditSupplementFields: Hashable {
    var name: String
    var brand: String
    var dose: DoseDraft
    var form: String
    var schedule: DoseScheduleDto
    var isCourse: Bool
    var courseDays: String
    var intakeTiming: String // "" = unset
    var sourceUrl: String
    var storage: String
    var route: String
    var prescriber: String
    var notes: String
    var classOverride: String
    var keepPrivate: Bool
    var nutrientEdits: [String: String]

    init(_ supplement: SupplementOut, _ todayIso: String) {
        name = supplement.name
        brand = supplement.brand ?? ""
        dose = doseDraft(supplement.dose, supplement.dose_unit, unknown: true)
        form = supplement.form ?? ""
        schedule = editSchedule(supplement, todayIso)
        isCourse = supplement.is_course
        courseDays = supplement.is_course ? courseDaysBetween(courseStart(supplement.started_on, supplement.spans), supplement.ended_on) : ""
        intakeTiming = supplement.intake_timing ?? ""
        sourceUrl = supplement.source_url ?? ""
        storage = supplement.storage ?? ""
        route = supplement.route ?? ""
        prescriber = supplement.prescriber ?? ""
        notes = supplement.notes ?? ""
        classOverride = supplement.supplement_class ?? ""
        keepPrivate = supplement.exclude_from_processing
        nutrientEdits = supplement.nutrients.mapValues { formatDecimalInput($0) }
    }

    /// Save's PATCH for `supplement`, the item being edited. `baseline` is the schedule the form
    /// opened with: left untouched, it is omitted, so no legacy zone is stamped on it.
    /// `openedDose` likewise; without one the dose always goes, an old half-filled pair as it stands.
    /// `supply` is the Track supply section's request (`supplyBody`); a draft passes `.Omit`.
    func update(_ supplement: SupplementOut, _ todayIso: String, baseline: DoseScheduleDto? = nil,
                openedDose: DoseDraft? = nil, supply: SupplyBody = .Omit) -> SupplementUpdate {
        // The schedule keeps its own zone — the item may be someone else's.
        let sched: DoseScheduleDto? = (baseline != nil && schedule == baseline)
            ? nil : normalizeForSave(schedule, scheduleZone(schedule, own: resolvedTimeZone()))
        return supplementEditUpdate(
            SupplementUpdate(
                name: name.trimmed,
                brand: brand.blankToNil,
                form: form.blankToNil,
                intake_timing: intakeTiming.blankToNil,
                route: route.blankToNil,
                prescriber: prescriber.blankToNil,
                source_url: sourceUrl.blankToNil,
                notes: notes.blankToNil,
                storage: storage.blankToNil,
                nutrients: toNutrientMap(nutrientEdits),
                supplement_class: classOverride == (supplement.supplement_class ?? "") ? nil : classOverride,
                is_course: isCourse,
                ended_on: isCourse
                    ? courseEnd(courseStart(supplement.started_on, supplement.spans) ?? todayIso, courseDays)
                    : nil,
                exclude_from_processing: keepPrivate,
                // The whole schedule, reminders included — it replaces the stored one
                // (frequency / reminder_times are the legacy fields old clients send).
                schedule: sched,
                // An untouched section is omitted, a switch-off is an explicit null.
                supply: supply.tracked
            ),
            supplement,
            todayIso,
            dose: openedDose == nil ? dose.asTyped : dose == openedDose ? nil : dose.parsed,
            stopSupply: supply == .Stop
        )
    }
}

struct EditSupplementDialog: View {
    let supplement: SupplementOut
    let onDismiss: () -> Void
    /// Awaits the real write; throws its failure (a refusal keeps the form open). The key is this
    /// Save's `Idempotency-Key` (`RegimenSubmitState.submitEdit`): send it with the PATCH.
    let onSave: (SupplementUpdate, _ idempotencyKey: String) async throws -> Void
    /// The edit is saved, or was left without an answer and may be; `onDismiss` stays explicit cancellation.
    let onSaved: () -> Void
    let onDeactivate: () -> Void
    let onDelete: () -> Void
    /// The roster's name for a person, and the way to another entry, for the duplicate review.
    var personOf: (String) -> String?
    var onOpenItem: OpenRegimen?
    @StateObject private var submitState: RegimenSubmitState
    /// The schedule as the editor opened it: left untouched, it is not sent or re-checked. An
    /// explicit timing choice clears it (nil), so the chosen schedule is always sent.
    @State private var baseline: DoseScheduleDto?
    // Draft mode (the Inbox's "Add to your records"): with `onDraft` set, Save
    // hands it the PATCH this dialog would send (its explicit-null clears included) instead of
    // `onSave`, and the host closes the sheet. Deactivate and Delete, writes of their own, are
    // hidden, and so is Keep private (the filing's own decides, C3). Both paths take their PATCH
    // from the one builder, `EditSupplementFields.update`. To reopen a change, pass the medication
    // with that change applied as `supplement`.
    // TWIN: android ui/SupplementsScreen.kt EditSupplementDialog (`onDraft`), the edit dialog in web
    // components/AddSupplementDialog.tsx (`onSubmitDraft`).
    let onDraft: ((SupplementUpdate) -> Void)?
    private var draftMode: Bool { onDraft != nil }

    @State private var fields: EditSupplementFields
    /// The dose as it opened: left untouched, it is not sent or re-checked.
    @State private var openedDose: DoseDraft
    @State private var confirmStop = false
    @State private var moreOpen = false
    // "Track supply" opens on the stored supply (UI/SupplyFields.swift). Hidden in draft mode, where
    // it is neither checked nor sent: the record keeps its own.
    @State private var supply: SupplyDraft

    init(
        supplement: SupplementOut,
        onDismiss: @escaping () -> Void,
        onSave: @escaping (SupplementUpdate, _ idempotencyKey: String) async throws -> Void,
        onSaved: @escaping () -> Void = {},
        onDeactivate: @escaping () -> Void,
        onDelete: @escaping () -> Void,
        submitState: RegimenSubmitState? = nil,
        personOf: @escaping (String) -> String? = { _ in nil },
        onOpenItem: OpenRegimen? = nil,
        onDraft: ((SupplementUpdate) -> Void)? = nil
    ) {
        self.supplement = supplement
        self.personOf = personOf
        self.onOpenItem = onOpenItem
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.onSaved = onSaved
        self.onDeactivate = onDeactivate
        self.onDelete = onDelete
        self.onDraft = onDraft
        // Tests pass their own state to await the production submit; the app owns a fresh one.
        self._submitState = StateObject(wrappedValue: submitState ?? RegimenSubmitState())
        let opened = EditSupplementFields(supplement, today())
        self._fields = State(initialValue: opened)
        self._openedDose = State(initialValue: opened.dose)
        self._baseline = State(initialValue: opened.schedule)
        self._supply = State(initialValue: supplyDraft(supplement.supply))
    }

    /// Untouched, the schedule is neither sent nor re-checked (a stored label/time conflict stays
    /// accepted on an unrelated edit); a changed one must pass `scheduleProblem`.
    private var scheduleUntouched: Bool { baseline != nil && fields.schedule == baseline }

    /// The item's form, which suggests the supply unit until one is picked.
    private var supplyForm: String? { fields.form.jsTrim().isEmpty ? nil : fields.form.jsTrim() }
    private var asNeeded: Bool { fields.schedule.pattern == "as_needed" }
    /// A hidden section (draft mode) never gates Save.
    private var supplyBlocked: Bool { !draftMode && supplyBlocksSave(supply, form: supplyForm, asNeeded: asNeeded) }

    private var valid: Bool {
        !fields.name.trimmed.isEmpty && (fields.dose == openedDose || fields.dose.parsed != nil) &&
            (!fields.isCourse || parseCourseDays(fields.courseDays) != nil) &&
            fields.nutrientEdits.values.allSatisfy { amountError($0) == nil } &&
            (scheduleUntouched || scheduleProblem(fields.schedule) == nil) &&
            pendingRefusal(submitState.timingRefusal, fields.schedule) == nil && !submitState.busy && submitState.lostEdit == nil && !supplyBlocked
    }

    /// The PATCH this form stands for.
    private var update: SupplementUpdate {
        fields.update(supplement, today(), baseline: draftMode ? nil : baseline,
                      openedDose: draftMode ? nil : openedDose,
                      supply: draftMode ? .Omit : supplyBody(supply, form: supplyForm, asNeeded: asNeeded))
    }

    private func save(_ review: RegimenDuplicateReviewDetail? = nil) {
        let update = self.update
        Task { await submitState.submitEdit(update, item: supplement, review: review, write: onSave, onSaved: onSaved) }
    }

    /// Sends the edit whose answer was lost again, exactly as it was.
    private func retry(_ lost: SupplementUpdate) {
        Task { await submitState.submitEdit(lost, item: supplement, write: onSave, onSaved: onSaved) }
    }

    var body: some View {
        let lost = submitState.lostEdit
        DialogSheet(
            title: supplement.kind == "medication" ? "Edit medication" : "Edit supplement",
            valid: valid,
            busy: submitState.busy,
            // A typed timing refusal also targets its slot below.
            error: lost == nil ? submitState.error : submitState.editSpent ? REGIMEN_EDIT_SPENT : KEYED_WRITE_UNKNOWN,
            editsLocked: submitState.sentEdit != nil,
            unresolved: lost != nil,
            onRetry: (submitState.editSpent ? nil : lost).map { edit -> () -> Void in { retry(edit) } },
            failureRevision: submitState.failureRevision,
            onDismiss: {
                guard !submitState.busy else { return }
                submitState.retire()
                // Left without an answer: the edit may be saved, so the host reads the list again.
                if lost == nil { onDismiss() } else { onSaved() }
            },
            onSave: {
                guard valid else { return }
                // A DRAFT always carries the schedule (web: `baseline: onSubmitDraft ? null : baseline`): the
                // Inbox reopens a change laid over the record, and an omitted schedule would silently drop
                // that change. The Inbox diffs it against the record, so an untouched one is still no change.
                // Supply: never in a draft; otherwise omitted while untouched, null on a
                // switch-off, all five settings when a value changed.
                // A draft is the Inbox's to file: it gets the same PATCH this Save would send.
                if let onDraft { onDraft(update) } else { save() }
            }
        ) {
            Field("Name", text: $fields.name)
            RegimenDoseFields(value: $fields.dose)
            // A supplement's question, not a medication's — as on the add form (web and android
            // hide it too). Hidden, not cleared: the stored values still ride the save.
            if supplement.kind != "medication" {
                SupplementNutrientFields(edits: $fields.nutrientEdits, name: fields.name, dose: fields.dose.amount,
                                         doseUnit: fields.dose.unit)
            }

            Text("Class").font(.subheadline)
            ChipRow(
                options: (supplement.kind == "medication" ? MEDICATION_CLASS_LABELS.keys.sorted() : SUPPLEMENT_CLASSES).map { ($0, regimenClassLabel(supplement.kind, $0)) },
                selected: (supplement.kind == "medication" ? Array(MEDICATION_CLASS_LABELS.keys) : SUPPLEMENT_CLASSES).contains(fields.classOverride) ? fields.classOverride : "other"
            ) { fields.classOverride = $0 }
            if !fields.classOverride.isEmpty && !(supplement.kind == "medication" ? Array(MEDICATION_CLASS_LABELS.keys) : SUPPLEMENT_CLASSES).contains(fields.classOverride) {
                MutedText("Review class")
            }
            if let code = supplement.unii_code {
                Text("Coded as UNII \(code)" + (supplement.unii_display.map { " · \($0)" } ?? ""))
                    .font(.footnote)
                    .foregroundStyle(Color.brandMutedFg)
            }

            Text("Type").font(.subheadline)
            ChipRow(
                options: [("false", "Ongoing"), ("true", "Course")],
                selected: fields.isCourse ? "true" : "false"
            ) { fields.isCourse = $0 == "true" }
            if fields.isCourse {
                CourseDaysField(text: $fields.courseDays)
            }

            DoseScheduleEditor(value: fields.schedule, onChange: { fields.schedule = $0 }, originalSchedule: baseline,
                               refusal: pendingRefusal(submitState.timingRefusal, fields.schedule), onRefusalResolved: {
                                   submitState.resolveRefusal()
                                   // An explicit timing choice is a schedule change: always sent.
                                   baseline = nil
                               })

            Text("How to take it").font(.subheadline)
            ChipRow(options: INTAKE_TIMING, selected: fields.intakeTiming) { fields.intakeTiming = $0 }

            // Not in draft mode: a filing never carries supply.
            if !draftMode {
                SupplyFields(value: supply, onChange: { supply = $0 }, form: supplyForm, asNeeded: asNeeded,
                             enabled: !submitState.busy)
            }

            // Not in draft mode: the Inbox filing's own Keep private decides.
            if !draftMode {
                ToggleRow(label: "Keep private", checked: fields.keepPrivate, onChange: { fields.keepPrivate = $0 })
                MutedText(
                    REGIMEN_PRIVACY_COPY
                )
            }

            // Secondary descriptive fields — collapsed by default (brand is not the point).
            Button(moreOpen ? "Hide extra details" : "More details (optional)") {
                moreOpen.toggle()
            }
            .font(.subheadline)
            if moreOpen {
                Field("Brand", text: $fields.brand)
                Field("Form", text: $fields.form)
                if supplement.kind == "medication" {
                    Field("Route (oral, topical…)", text: $fields.route)
                    Field("Prescriber", text: $fields.prescriber)
                }
                Field("Source URL", text: $fields.sourceUrl, keyboard: .URL)
                Field("Storage", text: $fields.storage, placeholder: "e.g. Keep refrigerated")
                MultilineField("Notes", text: $fields.notes)
            }

            if !draftMode {
                Divider().overlay(Color.brandBorder)
                HStack(spacing: 8) {
                    Button(supplement.active ? regimenVocabulary(supplement.kind).stop : regimenVocabulary(supplement.kind).start) {
                        if supplement.active { confirmStop = true } else { onDeactivate() }
                    }
                    Button("Delete", role: .destructive, action: onDelete)
                        .foregroundStyle(Color.brandDestructive)
                }
                .font(.subheadline)
            }
        }
        .sheet(isPresented: Binding(get: { submitState.editReview != nil },
                                    set: { if !$0 && !submitState.busy { submitState.dismissEditReview() } })) {
            if let review = submitState.editReview {
                RegimenDuplicateReview(
                    review: review, person: personOf(review.member_id), restart: true, busy: submitState.busy,
                    onConfirm: { save(review) },
                    onBack: { submitState.dismissEditReview() },
                    onView: onOpenItem.map { open -> OpenRegimen in { kind, member, id in submitState.dismissEditReview(); open(kind, member, id) } }
                )
            }
        }
        .alert(regimenVocabulary(supplement.kind).stop, isPresented: $confirmStop) {
            Button(regimenVocabulary(supplement.kind).stop, action: onDeactivate)
            Button(regimenVocabulary(supplement.kind).keepTaking, role: .cancel) {}
        } message: {
            Text(regimenVocabulary(supplement.kind).stopConfirmation(supplement.name))
        }
    }
}

// --- intake heatmap day level (pure; twin: android SupplementsScreen.kt intakeDayLevel) -----

/// One heatmap day: 2 = full (the day's target met), 1 = incomplete (a PAST dose day below
/// target — missed once-daily or partial multi-daily), 0 = off (outside the regimen, TODAY still
/// in progress, or a day with no dose expected and none taken). `target` is the schedule's
/// `expectedDoses` for the day — 0 on a day it skips, nil for as-needed — so a skipped day is
/// never a miss. Same rule as web `adherenceDayLevel` and RegimenOverlay's `dayLevel`; pinned by
/// QuickDoseRowsTests (↔ android QuickDoseRowsTest.kt).
func intakeDayLevel(
    _ day: String,
    _ count: Int,
    _ target: Int?,
    effStart: String,
    endedOn: String?,
    today: String
) -> Int {
    if day < effStart { return 0 }
    if let endedOn, day > endedOn { return 0 }
    if day > today { return 0 }
    guard let target, target > 0 else { return count > 0 ? 2 : 0 }
    if count >= target { return 2 }
    if day == today { return 0 } // today's shortfall isn't a miss yet — the day isn't over
    return 1
}


/// Whether `day` is inside a recorded period (a pause between two periods expects nothing; a row
/// without periods has only its dates) and under the current schedule (`schedule_from`). Any other
/// day has no dose target. TWIN: `app/services/supplement.py` `_in_force`, web
/// `lib/supplements.ts`, android `ui/RegimenPresentation.kt`.
func inForce(_ supplement: SupplementOut, _ day: String) -> Bool {
    if underEarlierSchedule(supplement, day) { return false }
    guard let spans = supplement.spans, !spans.isEmpty else { return true }
    return spans.contains { span in span.started_on <= day && (span.ended_on.map { day <= $0 } ?? true) }
}

/// The doses `supplement` has as its target on `day`: nil for as-needed, 0 on a day not `inForce`.
/// TWIN: web `lib/supplements.ts`, android `ui/RegimenPresentation.kt` `doseTarget`.
func doseTarget(_ supplement: SupplementOut, _ schedule: DoseScheduleDto, _ day: String) -> Int? {
    expectedDoses(schedule, day).map { inForce(supplement, day) ? $0 : 0 }
}

/// Whether an older schedule set `day`'s doses. Its target is not kept, so such a day is neither
/// full nor missed. TWIN: web `lib/supplements.ts`, android `ui/RegimenPresentation.kt`.
func underEarlierSchedule(_ supplement: SupplementOut, _ day: String) -> Bool {
    supplement.schedule_from.map { day < $0 } ?? false
}

/// What a day of the intake history expected, in words. TWIN: web `lib/supplements.ts`, android
/// `ui/RegimenPresentation.kt` `doseTargetLabel`.
func doseTargetLabel(_ supplement: SupplementOut, _ schedule: DoseScheduleDto, _ day: String) -> String {
    guard let due = doseTarget(supplement, schedule, day) else { return "as needed" }
    if underEarlierSchedule(supplement, day) { return "earlier schedule" }
    return due == 0 ? "not scheduled" : "\(due) expected"
}

/// The heatmap level (0/1/2) of any ISO day for one item, from its intakes — `intakeDayLevel` over
/// the item's own schedule and regimen window. Shared by the intake-history dialog and the hub
/// adherence tile so both colour a day identically. TWIN: android `intakeLevelOf`.
func intakeLevelOf(_ supplement: SupplementOut, _ intakes: [SupplementIntakeOut], _ today: String, dayKnown: @escaping (String) -> Bool = { _ in true }) -> (String) -> Int {
    let countByDay = Dictionary(grouping: intakes, by: { $0.taken_on }).mapValues { $0.count }
    let schedule = scheduleOf(supplement, today)
    // Don't count days before the regimen started as missed (fallback: earliest intake, else
    // today). TWIN: web SupplementsPage IntakeHistory.
    let effStart = supplement.started_on ?? intakes.map(\.taken_on).min() ?? today
    return { day in
        guard dayKnown(day) else { return -1 }
        if underEarlierSchedule(supplement, day), schedule.pattern != "as_needed" { return 0 }
        return intakeDayLevel(
            day, countByDay[day] ?? 0, doseTarget(supplement, schedule, day),
            effStart: effStart, endedOn: supplement.ended_on, today: today
        )
    }
}

/// The GitHub-style intake heatmap (week columns, month labels) from `windowStart` to `today`
/// (ISO dates). `onDayTap` nil = read-only (the hub tile); the history dialog passes inspection
/// selection. TWIN: android `IntakeHeatmap`.
struct IntakeHeatmap: View {
    let supplement: SupplementOut
    let intakes: [SupplementIntakeOut]
    let windowStart: String
    let today: String
    var onDayTap: ((String) -> Void)? = nil
    var busy: Bool = false
    var dayKnown: (String) -> Bool = { _ in true }
    var statusToday: String? = nil
    var personName: String = ""
    var selection: String? = nil
    var focusReturn: Int = 0
    @State private var activeDate: String? = nil
    @FocusState private var focusedDate: String?
    @AccessibilityFocusState private var accessibleDate: String?

    // Green when the full day's target was taken, orange when only some of it was, muted for none.
    static let full = Color(red: 0x4C / 255.0, green: 0xAF / 255.0, blue: 0x50 / 255.0)
    static let partial = Color(red: 0xF5 / 255.0, green: 0x9E / 255.0, blue: 0x0B / 255.0)
    static let none = Color.brandMuted

    // Week columns (7 rows = Sun…Sat), GitHub-style, covering the window.
    private var weeks: [[String]] {
        guard suppCivilDate(windowStart) != nil else { return [] }
        var out: [[String]] = []
        var cur = suppAddDaysIso(windowStart, -sundayIndex(windowStart))
        while cur <= today {
            out.append((0 ..< 7).map { suppAddDaysIso(cur, $0) })
            let next = suppAddDaysIso(cur, 7)
            if next == cur { break } // parse failure guard — never loop forever
            cur = next
        }
        return out
    }

    var body: some View {
        let weeks = self.weeks
        let levelOf = intakeLevelOf(supplement, intakes, statusToday ?? today, dayKnown: dayKnown)
        VStack(alignment: .leading, spacing: 3) {
            ScrollView(.horizontal, showsIndicators: false) {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 3) {
                        ForEach(weeks.indices, id: \.self) { i in
                            let m = monthOf(weeks[i][0])
                            let prevM = i == 0 ? 0 : monthOf(weeks[i - 1][0])
                            ZStack(alignment: .leading) {
                                if m != prevM {
                                    Text(monthShort(weeks[i][0]))
                                        .font(.caption2)
                                        .foregroundStyle(Color.brandMutedFg)
                                        .fixedSize()
                                }
                            }
                            .frame(width: 13, alignment: .leading)
                        }
                    }
                    .frame(height: 14)
                    VStack(spacing: 3) {
                        ForEach(0..<7, id: \.self) { row in
                            HStack(spacing: 3) {
                                ForEach(weeks.indices, id: \.self) { column in
                                    cell(weeks[column][row], levelOf)
                                        .id(weeks[column][row]) // TWIN: Android IntakeHeatmap key(date).
                                }
                            }
                        }
                    }
                }
            }
            // TWIN: web SupplementsPage IntakeHistory ↔ Android SupplementsScreen IntakeHeatmap.
            MutedText("Full · Incomplete · Not yet complete today / not scheduled / earlier schedule / outside active period · Unknown")
                .fixedSize(horizontal: false, vertical: true)
        }
        .onAppear { activeDate = dateGridFallback(today, min(windowStart, today), today) }
        .onChange(of: "\(windowStart)/\(today)") { _, _ in
            activeDate = dateGridFallback(activeDate ?? today, min(windowStart, today), today)
            if focusedDate != nil { focusedDate = activeDate }
            if accessibleDate != nil { accessibleDate = activeDate }
            announce("Visible dates: \(fmtDate(windowStart)) to \(fmtDate(today)). Active date: \(fmtDate(activeDate ?? today)).")
        }
        .onChange(of: selection) { _, date in if let date { activeDate = dateGridFallback(date, min(windowStart, today), today) } }
        .onChange(of: focusReturn) { _, _ in focusedDate = activeDate; accessibleDate = activeDate }
    }

    @ViewBuilder private func cell(_ date: String, _ levelOf: (String) -> Int) -> some View {
        if date < windowStart || date > today {
            Color.clear.frame(width: 13, height: 13)
        } else {
            let lvl = levelOf(date)
            let color = lvl < 0 ? Self.none.opacity(0.3) : (lvl == 2 ? Self.full : (lvl == 1 ? Self.partial : Self.none))
            let entries = intakes.filter { $0.taken_on == date }
            let expected = doseTargetLabel(supplement, scheduleOf(supplement, statusToday ?? today), date)
            let first = supplement.started_on ?? intakes.map(\.taken_on).min() ?? (statusToday ?? today)
            let outside = date < first || supplement.ended_on.map { date > $0 } == true
            let status = lvl < 0 ? "Dose history unavailable" : "\(entries.count) taken · " +
                (outside ? "outside active period" : expected)
            let description = "\(fmtDate(date)) — \(status) · \(personName) · \(supplement.name)" +
                (entries.isEmpty ? "" : " · ") + entries.map(intakeHistoryLabel).joined(separator: ", ")
            if let onDayTap {
                Button {
                    activeDate = date
                    onDayTap(date)
                } label: {
                    RoundedRectangle(cornerRadius: 3).fill(color).frame(width: 13, height: 13)
                }
                .buttonStyle(.plain)
                .disabled(busy)
                .accessibilityLabel(description)
                .accessibilityIdentifier("date-\(date)")
                .focusable((activeDate ?? today) == date)
                .focused($focusedDate, equals: date)
                .accessibilityFocused($accessibleDate, equals: date)
                .overlay(RoundedRectangle(cornerRadius: 3).stroke(focusedDate == date ? Color.primary : Color.clear, lineWidth: 2))
                .modifier(DateGridKeys { key in
                    let next = dateGridMove(date, key, "heatmap", min(windowStart, today), today, 0)
                    activeDate = next; focusedDate = next
                })
            } else {
                RoundedRectangle(cornerRadius: 3).fill(color).frame(width: 13, height: 13)
                    .accessibilityLabel(description)
            }
        }
    }
}

// --- intake history dialog ------------------------------------------------

struct SupplementHistoryDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let editable: Bool
    let supplement: SupplementOut
    let personName: String
    let onDismiss: () -> Void
    let onChanged: () -> Void

    @State private var refresh = 0
    @State private var busy = false
    @State private var focusReturn = 0
    @State private var selectedDate: String?
    @State private var removalError: String?
    @State private var removalTask: Task<Void, Never>?
    @State private var active = true
    @State private var intakes: LoadState<IntakeHistoryRead> = .loading
    @State private var refreshError: String?
    // Shared date-range picker (same as the Measurements screen); "1y" preserves the old default.
    @State private var range = TimeRangeSel(preset: "1y")

    init(
        repo: DossierMDRepository,
        familyId: String,
        editable: Bool,
        supplement: SupplementOut,
        personName: String,
        onDismiss: @escaping () -> Void,
        onChanged: @escaping () -> Void
    ) {
        self.repo = repo
        self.familyId = familyId
        self.editable = editable
        self.supplement = supplement
        self.personName = personName
        self.onDismiss = onDismiss
        self.onChanged = onChanged
    }


    private var list: [SupplementIntakeOut] { intakes.value?.rows ?? [] }
    private var coverage: IntakeCoverage? { intakes.value?.coverage }

    private var entriesByDay: [String: [SupplementIntakeOut]] {
        Dictionary(grouping: list, by: { $0.taken_on })
    }

    /// The item's own day, which can be ahead of the account's: a dose filed on it shows here.
    private var todayStr: String { scheduleDayOf(supplement, today()) }

    // The regimen's active window: don't count days before it started (or after it ended) as
    // missed. Fall back to the earliest logged intake, else today, so a supplement with no
    // start date never paints its whole pre-history orange. TWIN: web SupplementsPage IntakeHistory.
    private var effStart: String {
        supplement.started_on
            ?? list.min { $0.taken_on < $1.taken_on }?.taken_on
            ?? todayStr
    }

    // Window start from the shared picker; "all" falls back to the regimen start.
    private var windowStartIso: String { rangeBounds(range, today: todayStr).start ?? effStart }

    private var requestStart: String { rangeBounds(range, today: todayStr).start ?? supplement.started_on ?? "1900-01-01" }
    private var requestEnd: String { rangeBounds(range, today: todayStr).end }

    private var windowLen: Int { max(daysBetweenIso(windowStartIso, todayStr) + 1, 1) }

    /// 2 = full, 1 = incomplete, 0 = off — `intakeDayLevel` against the day's `expectedDoses`
    /// (nil for as-needed, 0 on a day the schedule skips, so that day is never a miss).
    private func levelOf(_ day: String) -> Int {
        intakeLevelOf(supplement, list, todayStr, dayKnown: { intakes.value != nil && refreshError == nil && coverage?.contains($0) != false })(day)
    }

    private var dayCounts: (full: Int, incomplete: Int) {
        var f = 0
        var p = 0
        for i in 0..<windowLen {
            let lvl = levelOf(suppAddDaysIso(todayStr, -i))
            if lvl == 2 { f += 1 } else if lvl == 1 { p += 1 }
        }
        return (f, p)
    }

    private var windowLabel: String {
        if range.preset == "all" { return "all time" }
        if range.preset == "custom" { return "since \(windowStartIso)" }
        return "in the last \(rangeDays(range) ?? 0) days"
    }

    /// Only confirmation supplies an id. Offline removal is never queued.
    private func removeEntry(_ id: String) {
        guard editable, !busy, !OfflineState.shared.offline, intakes.value != nil, refreshError == nil else { return }
        let generation = repo.tokens.formEpoch()
        busy = true; removalError = nil
        removalTask = Task { @MainActor in
            let result = await runFormWrite(key: id, failure: "Could not remove this entry. Try again.") { _ in
                try await repo.api.deleteSupplementIntake(familyId, id)
            }
            guard !Task.isCancelled, active, repo.tokens.formEpoch() == generation else { return }
            busy = false; removalError = result
            if result == nil { refresh += 1; onChanged() }
        }
    }

    /// Recent dose days, newest first (distinct, capped at 14).
    private func recentDays() -> [String] {
        var seen = Set<String>()
        var days: [String] = []
        for d in list.map(\.taken_on).sorted(by: >) where seen.insert(d).inserted {
            days.append(d)
        }
        return Array(days.prefix(14))
    }

    var body: some View {
        let counts = dayCounts
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 6) {
                        TimeRangeChips(value: range) { selectedDate = nil; range = $0 }
                        if let dates = regimenHistoryDates(windowStartIso, todayStr) {
                            DateField("Choose date", value: selectedDate ?? dates.upperBound, min: dates.lowerBound, max: dates.upperBound) { date in
                                if dates.contains(date) { selectedDate = date }
                            }
                        } else {
                            MutedText("No history dates in this range.")
                        }
                        if refreshError != nil { MutedText("Showing the last successful dose history. Refresh unavailable.") }
                        if let coverage { MutedText("Saved dose history: \(fmtDate(coverage.start))–\(fmtDate(coverage.end)). Other dates are unknown and excluded from adherence.") }
                        if intakes.error != nil || refreshError != nil {
                            Text("Dose history is unavailable. Try again.")
                            Button("Try again") { refresh += 1 }
                        } else if intakes.isLoading { Text("Loading dose history…") }
                        if intakes.value != nil && refreshError == nil { MutedText(
                            "\(counts.full) full"
                                + (counts.incomplete > 0 ? " · \(counts.incomplete) incomplete" : "")
                                + " day\(counts.full + counts.incomplete == 1 ? "" : "s") \(windowLabel)"
                                + " — select a day to inspect."
                        ) }
                        heatmap
                        legend
                        Spacer().frame(height: 4)
                        // Recent doses with their times and recorded amounts (not just dates).
                        if list.isEmpty {
                            MutedText(coverage != nil ? "No doses recorded in the saved range." : (intakes.value != nil && refreshError == nil ? "Nothing logged yet." : "Dose history unknown."))
                        } else {
                            ForEach(recentDays(), id: \.self) { day in
                                MutedText("\(fmtDate(day)) · \(intakeHistoryDetail(entriesByDay[day] ?? []))")
                            }
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(supplement.name)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Close", action: onDismiss)
                        .fontWeight(.semibold)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .onAppear { active = true }
        .onDisappear { active = false; selectedDate = nil; removalTask?.cancel() }
        .sheet(isPresented: Binding(get: { selectedDate != nil }, set: { if !$0 { selectedDate = nil } }), onDismiss: { focusReturn += 1 }) {
            if let date = selectedDate {
                let history: LoadState<[SupplementIntakeOut]> = (intakes.value != nil && refreshError == nil && coverage?.contains(date) != false)
                    ? .loaded(list) : (intakes.isLoading ? .loading : .failed("Dose history is unavailable. Try again."))
                RegimenDaySheet(date: date, personName: personName, supplement: supplement, history: history,
                    editable: editable && !OfflineState.shared.offline, busy: busy, error: removalError,
                    onDismiss: { selectedDate = nil }, onRemove: removeEntry, onRetry: { refresh += 1 })
            }
        }
        .retainedLoadTask(identity: "\(familyId)|\(supplement.id)|\(requestStart)|\(requestEnd)", id: refresh, into: $intakes, refreshError: $refreshError) { [repo] in
            try await repo.supplementIntakesCovered(familyId, supplement.id, start: requestStart, end: requestEnd)
        }
    }

    /// Heatmap: the shared IntakeHeatmap, tappable here for inspection.
    private var heatmap: some View {
        IntakeHeatmap(
            supplement: supplement,
            intakes: list,
            windowStart: windowStartIso,
            today: todayStr,
            onDayTap: { selectedDate = $0 },
            busy: false,
            dayKnown: { intakes.value != nil && refreshError == nil && coverage?.contains($0) != false },
            personName: personName, selection: selectedDate, focusReturn: focusReturn
        )
        .accessibilityLabel(
            intakes.value != nil && refreshError == nil ? "Intake heatmap for \(supplement.name): \(dayCounts.full) full and "
                + "\(dayCounts.incomplete) incomplete days \(windowLabel)." : "Dose history is unavailable. Try again."
        )
    }

    /// none / partial / full colour key (twin of the web IntakeHistory legend).
    private var legend: some View {
        HStack(spacing: 12) {
            legendItem(IntakeHeatmap.none.opacity(0.3), "Unknown")
            legendItem(IntakeHeatmap.none, "None")
            legendItem(IntakeHeatmap.partial, "Partial")
            legendItem(IntakeHeatmap.full, "Full")
        }
        .accessibilityElement(children: .combine)
    }

    private func legendItem(_ color: Color, _ label: String) -> some View {
        HStack(spacing: 4) {
            RoundedRectangle(cornerRadius: 3)
                .fill(color)
                .frame(width: 10, height: 10)
            Text(label)
                .font(.caption2)
                .foregroundStyle(Color.brandMutedFg)
        }
    }
}
