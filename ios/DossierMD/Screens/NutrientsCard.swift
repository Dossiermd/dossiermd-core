import SwiftUI

// Port of android ui/NutrientsCard.kt. The nutrient metadata, goal/status/gap helpers, DRI presets
// and nutrient evidence/assessment twins (MACRO_KEYS / MICRO_KEYS / NUTRIENT_LABELS / NUTRIENT_UNITS /
// DRI_PRESETS / effectiveTargets / resolvePreset / nutrientStatus / lowNutrients / nutrientIntake /
// upperLimitAssessments / NUTRIENT_COPY / fmtNutrient / NUTRITION_SOURCES) live in
// UI/Nutrients.swift — never redefined here.

/// One person's selected `day`: food, supplement doses actually recorded that day, and the
/// regimen's PLANNED doses — three separate quantities. Recorded supplement amounts are
/// estimated from acknowledged intakes and the current label (`nutrientIntake`); planned doses
/// come only from the dose schedule (`plannedDoses`) and are never added to what was recorded.
/// Reference upper limits are owned by `NutrientAssessment`, independent of the goal targets.
/// Twins: web `components/NutrientsCard.tsx`, Android `ui/NutrientsCard.kt`.
struct NutrientsCard: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let country: String?
    /// The selected civil day (YYYY-MM-DD) — the card follows it; it never averages a window.
    let day: String
    /// The account time zone (IANA): a timestamped dose belongs to its day in this zone.
    let zone: String
    /// The family's nutrition units, so the Targets editor's water field matches the family.
    let imperial: Bool
    /// "cards" is not ported on iOS; rows only. Kept for mount parity with web/Android.
    var parentRefresh: Int = 0
    /// Read-only viewers get no write affordance: no Targets button and no save.
    let editable: Bool

    @State private var refresh = 0
    @State private var refOpen = false
    // Show food only, supplement intake only, or both (default combined).
    @State private var source = "combined"
    @State private var showPlanned = false

    @State private var foods: LoadState<FoodHistoryRead> = .loading
    @State private var supplements: LoadState<[SupplementOut]> = .loading
    @State private var intakes: LoadState<IntakeHistoryRead> = .loading
    @State private var person: LoadState<MemberDto> = .loading
    @State private var goalRes: LoadState<NutritionGoalOut> = .loading
    @StateObject private var captures = PendingCaptures()

    init(
        repo: DossierMDRepository,
        familyId: String,
        memberId: String,
        country: String?,
        day: String,
        zone: String,
        imperial: Bool,
        parentRefresh: Int = 0,
        editable: Bool
    ) {
        self.repo = repo
        self.familyId = familyId
        self.memberId = memberId
        self.country = country
        self.day = day
        self.zone = zone
        self.imperial = imperial
        self.parentRefresh = parentRefresh
        self.editable = editable
    }

    private var readKey: String { "\(familyId)|\(memberId)|\(day)|\(zone)|\(refresh)|\(parentRefresh)" }

    /// Complete only when every read succeeded AND the intake answer itself certifies this
    /// account day — cached bounds or the global banner never do (the account-day coverage contract).
    private var complete: Bool {
        foods.value != nil && supplements.value != nil
            && intakes.value?.coverage?.contains(day, dayTimezone: zone) == true
    }

    private var readFailed: Bool {
        foods.error != nil || supplements.error != nil || intakes.error != nil
            || (intakes.value != nil && intakes.value?.coverage?.contains(day, dayTimezone: zone) != true)
    }

    /// A private item and its doses are dropped BEFORE the reducer unless the person shown is the
    /// signed-in user (the regimen overlay's rule), so neither amounts, unquantified counts nor
    /// completeness reveal it. An unknown person is treated as not-self. Only rows for a KNOWN
    /// visible item reach the reducer: without a successful regimen read no row is passed, and a
    /// row for an item the regimen read does not know (a stale list, a new private item) makes the
    /// day incomplete instead of counting as "could not be quantified". Twin: web NutrientsCard.
    private var dayEvidence: IntakeEvidence {
        let all = supplements.value ?? []
        let isSelf = person.value?.is_self == true
        let visible = all.filter { isSelf || !$0.exclude_from_processing }
        let visibleIds = Set(visible.map(\.id))
        let knownIds = Set(all.map(\.id))
        var dayComplete = complete
        var rows: [IntakeEvidenceRow] = []
        if supplements.value != nil {
            for row in intakes.value?.rows ?? [] {
                if !knownIds.contains(row.supplement_id) { dayComplete = false }
                guard visibleIds.contains(row.supplement_id) else { continue }
                rows.append(IntakeEvidenceRow(id: row.id, supplement_id: row.supplement_id, member_id: row.member_id,
                                              taken_on: row.taken_on, taken_at: row.taken_at, dose: row.dose, status: row.status))
            }
        }
        let foodRows = (foods.value?.rows ?? []).map {
            FoodEvidence(member_id: $0.member_id, logged_on: $0.logged_on,
                         nutrients: $0.nutrients.byKey().mapValues { Optional($0) })
        }
        return nutrientIntake(day, zone, foodRows, visible, rows, dayComplete)
    }

    var body: some View {
        let goal = goalRes.value
        let evidence = dayEvidence
        let targets = effectiveTargets(goal, country)
        let preset = resolvePreset(goal, country)
        let context = ReferenceContext(as_of: day, birth_date: person.value?.birth_date,
                                       birth_year: person.value?.birth_year)

        // The amounts shown for the active source toggle; the toggle never changes the caution map.
        func sourceVal(_ k: String) -> Double {
            let food = evidence.food[k] ?? 0.0
            let supp = evidence.recorded_supplements[k] ?? 0.0
            switch source {
            case "food": return food
            case "supplements": return supp
            default: return food + supp
            }
        }
        // "Declared" = the displayed scope reported a non-zero amount. Twin: web NutrientsCard.
        func declared(_ k: String) -> Bool {
            (source != "supplements" && (evidence.food[k] ?? 0) > 0)
                || (source != "food" && (evidence.recorded_supplements[k] ?? 0) > 0)
        }
        let values = Dictionary(uniqueKeysWithValues: TRACKED_NUTRIENT_KEYS.map { ($0, sourceVal($0)) })
        let plannedKeys = MICRO_KEYS.filter { (evidence.planned_supplements[$0] ?? 0) > 0 }
        let hasRecorded = !evidence.recorded_supplements.isEmpty
        let isEmpty = (foods.value?.rows ?? []).isEmpty && !hasRecorded && plannedKeys.isEmpty
            && evidence.unquantified_doses == 0
        let sourceLabel: String = {
            switch source {
            case "food": return "Food only"
            case "supplements": return "Recorded supplement doses only"
            default: return "Food + recorded supplement doses"
            }
        }()

        let waiting = foodWaiting(captures.current(repo).writes, familyId, memberId, day...day, foods.value)

        return SectionCard("Nutrients") {
            HStack {
                Text(NUTRIENT_COPY.recorded).font(.subheadline.weight(.semibold))
                    .accessibilityAddTraits(.isHeader)
                Spacer()
                if editable {
                    Button("Targets") { refOpen = true }
                        .disabled(goal == nil)
                        .buttonStyle(.borderless)
                }
            }
            // Food / Supplements / Combined — combined by default.
            ChipRow(options: NUTRITION_SOURCES, selected: source, onSelect: { source = $0 })
            if case .failed = goalRes {
                SectionReadError(message: "Couldn't load your targets. The defaults are shown.") { refresh += 1 }
            }
            if readFailed { MutedText(NUTRIENT_COPY.incompleteRead) }
            if waiting { MutedText(FOOD_WAITING) }
            if foods.isLoading || supplements.isLoading || intakes.isLoading {
                ProgressView().controlSize(.small)
            } else if isEmpty && (foods.error != nil || waiting) {
                // Unread or waiting food is not an empty day; the lines above say which it is.
                EmptyView()
            } else if isEmpty {
                EmptyState(
                    icon: "fork.knife",
                    title: "Nothing logged for this day",
                    description: "Log food or add nutrient amounts to a supplement — your daily nutrient breakdown fills in here."
                )
            } else {
                NutrientAssessment(evidence: evidence, context: context, scope: "recorded") { upperLimits, planned, _ in
                    MutedText("\(sourceLabel) vs your daily target. Reference: "
                        + (DRI_PRESETS.first { $0.value == preset }?.label ?? preset) + ".")
                    if hasRecorded { MutedText(NUTRIENT_COPY.recordedEstimate) }
                    if evidence.unquantified_doses > 0 { MutedText(NUTRIENT_COPY.incompleteDoses) }
                    MutedText("SECONDARY MACROS")
                    ForEach(SECONDARY_MACRO_KEYS, id: \.self) { k in
                        NutrientRow(key: k, total: values[k] ?? 0, target: targets[k],
                                    status: nutrientStatus(k, values[k] ?? 0, targets[k], declared(k)), limit: upperLimits[k])
                    }
                    MutedText("VITAMINS & MINERALS")
                    ForEach(MICRO_KEYS, id: \.self) { k in
                        NutrientRow(key: k, total: values[k] ?? 0, target: targets[k],
                                    status: nutrientStatus(k, values[k] ?? 0, targets[k], declared(k)), limit: upperLimits[k])
                    }
                    NutrientSources(repo: repo, familyId: familyId, values: values, targets: targets,
                                    declared: declared, upperLimits: upperLimits)
                    if !plannedKeys.isEmpty || !evidence.planned_complete {
                        Divider()
                        Button(NUTRIENT_COPY.planned) { showPlanned.toggle() }
                            .buttonStyle(.borderless)
                        if showPlanned {
                            ForEach(plannedKeys, id: \.self) { k in
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("\(NUTRIENT_LABELS[k] ?? k): \(fmtNutrient(evidence.planned_supplements[k] ?? 0)) \(NUTRIENT_UNITS[k] ?? "")")
                                        .font(.subheadline)
                                    if planned[k]?.status == "above" { LimitNote(assessment: planned[k]) }
                                }
                            }
                        }
                    }
                }
                // A person or family change resets the comparison and retires the old map.
                .id("\(familyId)|\(memberId)")
            }
            MedicalDisclaimer(
                "Reference intakes are general population guidance, not personalised nutrition or "
                    + "medical advice. Ask a clinician or dietitian about your own targets."
            )
        }
        .observeCaptures(repo, captures, "\(familyId)|\(memberId)")
        .onFoodConfirmed(captures) { refresh += 1 }
        .loadTask(id: readKey, into: $foods) { [repo, familyId, memberId, day] in
            try await repo.foodHistory(familyId, memberId: memberId, start: day, end: day)
        }
        // Stopped items too: a dose recorded on a stopped regimen still counts as recorded.
        .loadTask(id: readKey, into: $supplements) { [api = repo.api, familyId, memberId] in
            try await api.supplements(familyId, memberId: memberId, includeInactive: true)
        }
        .loadTask(id: readKey, into: $intakes) { [repo, familyId, memberId, day, zone] in
            try await repo.supplementIntakesCovered(familyId, start: day, end: day, memberId: memberId, dayTimezone: zone)
        }
        .loadTask(id: "\(familyId)|\(memberId)", into: $person) { [api = repo.api, familyId, memberId] in
            try await api.member(familyId, memberId)
        }
        .loadTask(id: "\(familyId)|\(memberId)|\(refresh)|\(parentRefresh)", into: $goalRes) { [api = repo.api, familyId, memberId] in
            try await api.nutritionGoal(familyId, memberId: memberId)
        }
        // A role that drops to read-only while the editor is open closes it.
        .onChange(of: editable) { _, _ in refOpen = false }
        .sheet(isPresented: $refOpen) {
            // One shared editor — opens on the micronutrients tab. Reused from the Nutrition screen.
            NutritionTargetsDialog(
                goal: goal,
                country: country,
                defaultTab: "micros",
                imperial: imperial,
                onDismiss: { refOpen = false },
                onSave: { update in _ = try await repo.api.setNutritionGoal(familyId, memberId: memberId, update) },
                onSaved: {
                    refOpen = false
                    refresh += 1
                }
            )
        }
    }
}

/// The one owner of the reference upper-limit comparison: the transient population
/// choice — "Not assessed for this person" by default, or an explicit general-adult comparison
/// when the age is unambiguously adult — and the assessment maps handed to `content`, so the
/// nutrient rows and "Where to find it" read the SAME map. The caller gives it an `.id` per
/// identity so an account, family or person change resets the choice; it is never stored or sent.
/// Twins: web `components/NutrientAssessment.tsx`, Android `NutrientAssessment` (ui/NutrientsCard.kt).
struct NutrientAssessment<Content: View>: View {
    let evidence: IntakeEvidence
    let context: ReferenceContext
    let scope: String
    var references: [NutrientUpperLimitReference] = NUTRIENT_UPPER_LIMITS
    /// Food-only outputs: each ORIGINAL day total, assessed as of its own day with the SAME
    /// population choice — never a window mean.
    var days: [(day: String, evidence: IntakeEvidence)] = []
    let content: ([String: UpperLimitAssessment], [String: UpperLimitAssessment],
                  [(day: String, limits: [String: UpperLimitAssessment])]) -> Content

    @State private var adult = false
    @State private var open = false

    // Explicit: private @State makes the memberwise initializer private.
    init(evidence: IntakeEvidence, context: ReferenceContext, scope: String,
         references: [NutrientUpperLimitReference] = NUTRIENT_UPPER_LIMITS,
         days: [(day: String, evidence: IntakeEvidence)] = [],
         @ViewBuilder content: @escaping ([String: UpperLimitAssessment], [String: UpperLimitAssessment],
                                          [(day: String, limits: [String: UpperLimitAssessment])]) -> Content) {
        self.evidence = evidence
        self.context = context
        self.scope = scope
        self.references = references
        self.days = days
        self.content = content
    }

    var body: some View {
        let adultAllowed = ageBand(context) != nil
        let compared = adult && adultAllowed
        var effective = context
        effective.population = compared ? "general_adult" : context.population
        let upperLimits = upperLimitAssessments(effective, evidence, scope == "recorded" ? "recorded" : "food_only",
                                                references: references)
        let planned = scope == "recorded"
            ? upperLimitAssessments(effective, evidence, "planned", references: references) : [:]
        let dayLimits = days.map { entry -> (day: String, limits: [String: UpperLimitAssessment]) in
            let asOf = ReferenceContext(as_of: entry.day, birth_date: effective.birth_date,
                                        birth_year: effective.birth_year, population: effective.population)
            return (entry.day, upperLimitAssessments(asOf, entry.evidence, scope == "recorded" ? "recorded" : "food_only",
                                                     references: references))
        }
        return VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 4) {
                Button(NUTRIENT_COPY.referenceTitle) { open.toggle() }
                    .buttonStyle(.borderless)
                    .accessibilityValue(open ? "Expanded" : "Collapsed")
                MutedText(compared ? NUTRIENT_COPY.adultCompared : NUTRIENT_COPY.personUnknown)
                if open {
                    PopulationOption(label: NUTRIENT_COPY.notAssessedChoice, selected: !compared, enabled: true) {
                        adult = false
                    }
                    PopulationOption(label: NUTRIENT_COPY.adultChoice, selected: compared, enabled: adultAllowed) {
                        adult = true
                    }
                    if !adultAllowed { MutedText(NUTRIENT_COPY.adultUnavailable) }
                    MutedText("NIH/FNB · \(references.first?.version ?? UPPER_LIMIT_VERSION)")
                    ForEach(Array(references.enumerated()), id: \.offset) { _, r in
                        let band = r.max_age.map { "\(r.min_age)–\($0)" } ?? "\(r.min_age)+"
                        let amount = r.amount.map { "\(fmtNutrient($0)) \(r.unit)" } ?? "no number"
                        let scopeText = r.form ?? (r.scope == "supplements" ? "supplements only" : "all sources")
                        MutedText("\(NUTRIENT_LABELS[r.key] ?? r.key): \(amount), ages \(band), \(scopeText) — \(r.source_url)")
                    }
                    MutedText(NUTRIENT_COPY.unlinked)
                }
            }
            .padding(10)
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.brandMuted))
            content(upperLimits, planned, dayLimits)
        }
    }
}

/// The food-only scope of report and hub nutrition: recorded FOOD only,
/// never supplement intake, and it says so. With the server's metadata, the canonical
/// `NutrientAssessment` lets the reader make the explicit local general-adult comparison of each
/// ORIGINAL day total, with the payload's own reference rows. An old payload shows only the scope
/// sentences — no verdict is invented. Twins: web `components/FoodNutrientReference.tsx`,
/// Android `FoodNutrientReference` (ui/NutrientsCard.kt).
struct FoodNutrientReference: View {
    let identity: String
    let meta: FoodNutrientInterpretationOut?
    var birthDate: String? = nil
    var birthYear: Int? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(NUTRIENT_COPY.foodOnlyScope).font(.footnote.weight(.semibold))
            MutedText(NUTRIENT_COPY.supplementsExcluded)
            if let meta, let newest = meta.days.last {
                let complete = meta.complete
                let days = meta.days.map { d in
                    (day: d.day, evidence: IntakeEvidence(food: d.nutrients, complete: complete, planned_complete: complete))
                }
                let references = meta.references.map {
                    NutrientUpperLimitReference(key: $0.key, amount: $0.amount, unit: $0.unit, source_url: $0.source_url,
                                                min_age: $0.min_age, max_age: $0.max_age, population: $0.population,
                                                source: $0.source, scope: $0.scope, form: $0.form,
                                                availability: $0.availability, version: $0.version)
                }
                let context = ReferenceContext(as_of: newest.day, birth_date: birthDate, birth_year: birthYear)
                NutrientAssessment(evidence: days.last!.evidence, context: context, scope: "food_only",
                                   references: references, days: days) { _, _, dayLimits in
                    let exceptions = dayLimits.flatMap { entry in
                        // MICRO_KEYS order, as web/Android iterate their maps.
                        MICRO_KEYS.compactMap { key -> (String, String, UpperLimitAssessment)? in
                            guard let a = entry.limits[key], a.status == "above" else { return nil }
                            return (entry.day, key, a)
                        }
                    }
                    ForEach(Array(exceptions.enumerated()), id: \.offset) { _, e in
                        Text("\(fmtDate(e.0)) · \(NUTRIENT_LABELS[e.1] ?? e.1) \(fmtNutrient(e.2.amount ?? 0)) \(NUTRIENT_UNITS[e.1] ?? "") — \(upperLimitMessage(e.2) ?? "")")
                            .font(.footnote.weight(.semibold))
                            .foregroundStyle(toneColor(.OCHRE))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    // Form / no-reference / supplement-scope notes are per nutrient, once each.
                    ForEach(foodReferenceNotes(dayLimits, meta.days), id: \.0) { note in
                        MutedText("\(NUTRIENT_LABELS[note.0] ?? note.0): \(note.1)")
                    }
                }
                .id(identity)
            }
        }
    }
}

/// Per-nutrient notes (form required, no reference, supplement scope) once each, for nutrients the
/// food actually declared. TWIN: the notes loop in web FoodNutrientReference / Android.
func foodReferenceNotes(_ dayLimits: [(day: String, limits: [String: UpperLimitAssessment])],
                        _ days: [FoodNutrientDayOut]) -> [(String, String)] {
    var out: [(String, String)] = []
    for entry in dayLimits {
        for key in entry.limits.keys.sorted() {
            guard let a = entry.limits[key], a.status != "above", a.status != "within",
                  let text = upperLimitMessage(a), !out.contains(where: { $0.0 == key }),
                  days.contains(where: { ($0.nutrients[key] ?? 0) > 0 }) else { continue }
            out.append((key, text))
        }
    }
    return out
}

/// One food-only metadata view over the report's days (each carries its own); nil when an older
/// report carries none, so no limit verdict is invented. TWIN: web ReportView
/// `reportFoodInterpretation`, Android ReportsScreen `reportFoodInterpretation`.
func reportFoodInterpretation(_ days: [ReportNutritionDay]) -> FoodNutrientInterpretationOut? {
    let metas = days.compactMap(\.nutrient_interpretation)
    guard let first = metas.first else { return nil }
    return FoodNutrientInterpretationOut(
        reference_version: first.reference_version,
        references: first.references,
        days: metas.flatMap(\.days).sorted { $0.day < $1.day },
        complete: metas.count == days.count && metas.allSatisfy(\.complete))
}

private struct PopulationOption: View {
    let label: String
    let selected: Bool
    let enabled: Bool
    let onSelect: () -> Void

    var body: some View {
        Button(action: onSelect) {
            HStack(spacing: 8) {
                Image(systemName: selected ? "largecircle.fill.circle" : "circle")
                    .accessibilityHidden(true)
                Text(label).font(.subheadline)
            }
        }
        .buttonStyle(.borderless)
        .disabled(!enabled)
        .accessibilityAddTraits(selected ? [.isSelected] : [])
    }
}

/// An assessment's per-nutrient line (`upperLimitMessage`); a caution reads in words, never
/// colour alone.
private struct LimitNote: View {
    let assessment: UpperLimitAssessment?

    var body: some View {
        if let note = upperLimitMessage(assessment) {
            let above = assessment?.status == "above"
            Text(note)
                .font(.footnote.weight(above ? .semibold : .regular))
                .foregroundStyle(above ? toneColor(.OCHRE) : Color.brandMutedFg)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// "Where to find it": which tracked nutrients are short, and (when the catalog has USDA data) which
/// foods are commonly high in them. A nutrient already above its reference upper limit in the
/// combined recorded map is never offered, whatever the goal says, and its expanded foods retire
/// with it. Informational, never directive. Twin: web `NutrientSources`.
private struct NutrientSources: View {
    let repo: DossierMDRepository
    let familyId: String
    let values: [String: Double]
    let targets: [String: Double]
    let declared: (String) -> Bool
    let upperLimits: [String: UpperLimitAssessment]

    @State private var focus: String?

    init(repo: DossierMDRepository, familyId: String, values: [String: Double], targets: [String: Double],
         declared: @escaping (String) -> Bool, upperLimits: [String: UpperLimitAssessment]) {
        self.repo = repo
        self.familyId = familyId
        self.values = values
        self.targets = targets
        self.declared = declared
        self.upperLimits = upperLimits
    }

    var body: some View {
        let low = lowNutrients(values, targets, declared).filter { upperLimits[$0]?.status != "above" }
        if !low.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                Divider()
                SectionLabel("Where to find it")
                Text("You're low on \(low.count) \(low.count == 1 ? "nutrient" : "nutrients")").font(.subheadline)
                FlowRowLayout(spacing: 6) {
                    ForEach(low, id: \.self) { k in
                        Button("\(NUTRIENT_LABELS[k] ?? k) · \(fmtNutrient(nutrientGap(k, values[k] ?? 0, targets[k]))) \(NUTRIENT_UNITS[k] ?? "") to go") {
                            focus = focus == k ? nil : k
                        }
                        .buttonStyle(.borderless)
                        .fontWeight(focus == k ? .bold : .regular)
                    }
                }
                if let focus, low.contains(focus) {
                    FoodSources(repo: repo, familyId: familyId, nutrient: focus)
                }
            }
        }
    }
}

/// Foods commonly high in one nutrient. Renders NOTHING when the catalog has no USDA data.
private struct FoodSources: View {
    let repo: DossierMDRepository
    let familyId: String
    let nutrient: String
    @State private var rows: LoadState<[NutrientSourceOut]> = .loading

    init(repo: DossierMDRepository, familyId: String, nutrient: String) {
        self.repo = repo
        self.familyId = familyId
        self.nutrient = nutrient
    }

    var body: some View {
        let list = rows.value ?? []
        VStack(alignment: .leading, spacing: 2) {
            if !list.isEmpty {
                MutedText("Foods commonly high in \((NUTRIENT_LABELS[nutrient] ?? nutrient).lowercased())")
                ForEach(list, id: \.name) { r in
                    HStack {
                        Text(r.name).font(.footnote).lineLimit(1)
                        Spacer()
                        MutedText("\(fmtNutrient(r.per_100g)) \(NUTRIENT_UNITS[nutrient] ?? "") / 100 g")
                    }
                }
            }
        }
        .loadTask(id: nutrient, into: $rows) { [api = repo.api, familyId, nutrient] in
            try await api.nutrientSources(familyId, nutrient)
        }
    }
}

/// One nutrient row: amount vs goal target, status in words, and its reference-limit line.
/// Micronutrient goal achievement is neutral ("Reference intake reached", never "On target"), and
/// an upper-limit caution outranks goal styling. The bar is decorative and capped at 100%.
private struct NutrientRow: View {
    let key: String
    let total: Double
    let target: Double?
    let status: NutrientStatus
    let limit: UpperLimitAssessment?

    private var label: String {
        if limit?.status == "above" { return "Above upper limit" }
        if MICRO_KEYS.contains(key) && status == "met" { return NUTRIENT_COPY.microMet }
        switch status {
        case "over": return "Over"
        case "met": return "On target"
        case "partial": return "Partial"
        case "low": return "Low"
        default: return "Not tracked"
        }
    }

    var body: some View {
        let unit = NUTRIENT_UNITS[key] ?? ""
        let frac: Double = {
            guard let target, target > 0 else { return 0 }
            return min(max(total / target, 0), 1)
        }()
        let above = limit?.status == "above"
        let concerning = above || (LIMIT_KEYS.contains(key) && status == "over")
        VStack(alignment: .leading, spacing: 2) {
            HStack {
                Text(NUTRIENT_LABELS[key] ?? key).font(.subheadline)
                Spacer()
                Text(label).font(.footnote.weight(.semibold))
                    .foregroundStyle(concerning ? toneColor(.OCHRE) : Color.brandMutedFg)
            }
            MutedText(status == "untracked"
                ? "No logged food carries this nutrient"
                : "\(fmtNutrient(total))\(target != nil ? " / \(fmtNutrient(target!))" : "") \(unit)")
            if status != "untracked" {
                GeometryReader { geo in
                    ZStack(alignment: .leading) {
                        RoundedRectangle(cornerRadius: 3).fill(Color.brandMuted)
                        RoundedRectangle(cornerRadius: 3)
                            .fill(concerning ? toneColor(.OCHRE) : Color.brandPrimary)
                            .frame(width: geo.size.width * CGFloat(frac))
                    }
                }
                .frame(height: 6)
                .accessibilityHidden(true) // the value/target text above carries the numbers
            }
            LimitNote(assessment: limit)
        }
        .padding(.vertical, 3)
    }
}
