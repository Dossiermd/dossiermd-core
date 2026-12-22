import SwiftUI
import UIKit

// Port of android ui/IntakeWizard.kt — a guided health-history intake. A DATA-CAPTURE wizard
// that renders the server's intake catalog GENERICALLY (never hardcodes questions), collects
// everything into one [IntakeAnswers] across steps, then submits a SINGLE payload. Filled by an
// owner/member in-app it applies immediately (server: owner is trusted). Screeners referenced by
// a group are rendered inline from the questionnaire catalog; scoring stays server-side.
//
// Also here: [SendIntakeLinkDialog] (mint/reveal-once/share/list/revoke a capability link) and
// [IntakePendingReviewSection] (owner/admin approve/reject link-sourced submissions). There is NO
// public fill page on iOS — that is a browser-only unauthenticated flow; iOS mints + shares the
// link instead. Kotlin names verbatim (ios/PORTING.md).

struct IntakeWizard: View {
    var isPresented: Binding<Bool>? = nil
    @State private var hasOpened = false
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let memberName: String
    let onDismiss: () -> Void
    let onApplied: () -> Void

    @State private var catalog: LoadState<IntakeCatalogOut> = .loading
    @State private var screeners: [QuestionnaireDefOut] = []
    @State private var preferred = "none"

    var body: some View {
        Group {
            if isPresented == nil || isPresented?.wrappedValue == true || hasOpened { content }
        }
        .onChange(of: isPresented?.wrappedValue, initial: true) { _, open in if open == true { hasOpened = true } }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            hasOpened = false; isPresented?.wrappedValue = false; catalog = .loading
        }
    }

    private var content: some View {
        Group {
            switch catalog {
            case .loading:
                CenteredLoader().formPresentation(isPresented)
            case .failed:
                VStack(spacing: 12) {
                    Text("Couldn't load the questionnaire.").font(.body)
                    Button("Close") { onDismiss() }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .formPresentation(isPresented)
            case .loaded(let cat):
                IntakeWizardBody(
                    repo: repo,
                    familyId: familyId,
                    memberId: memberId,
                    memberName: memberName,
                    catalog: cat,
                    screenerDefs: screeners,
                    preferred: preferred,
                    onDismiss: onDismiss,
                    onApplied: onApplied,
                    isPresented: isPresented
                )
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.brandBackground)
        .loadTask(id: familyId, into: $catalog) { try await repo.intakeCatalog(familyId) }
        .task(id: familyId) {
            screeners = (try? await repo.api.questionnaireCatalog(familyId).questionnaires) ?? []
            preferred = (try? await repo.api.usage(familyId).preferred_taxonomy) ?? "none"
        }
    }
}

/// Holds every answer as reference state so the wizard survives step navigation. List groups
/// (medications/allergies/…) each own a growable array of entry maps; screeners own a qid→value
/// map. Created once per loaded catalog. Twin of the Android `IntakeState`.
final class IntakeState: ObservableObject {
    // "<group.key>::<field.id>" -> value (bools stored "true"/"false").
    @Published var fieldValues: [String: String] = [:]
    @Published var conditionSel: [String: IntakeConcept] = [:] // checklist picks, by label
    @Published var otherConditions: [String] = [] // free-text additions
    @Published var lists: [String: [[String: String]]] = [:] // group.key -> entries
    @Published var screenerAnswers: [String: [String: Int]] = [:] // screenerKey -> qid -> value

    init(catalog: IntakeCatalogOut, screenerKeys: [String]) {
        for g in catalog.groups where g.kind == "list" { lists[g.key] = [] }
        for key in screenerKeys { screenerAnswers[key] = [:] }
    }

    func entries(_ groupKey: String) -> [[String: String]] { lists[groupKey] ?? [] }
    func addEntry(_ groupKey: String) { lists[groupKey, default: []].append([:]) }
    func removeEntry(_ groupKey: String, _ index: Int) {
        guard var arr = lists[groupKey], arr.indices.contains(index) else { return }
        arr.remove(at: index)
        lists[groupKey] = arr
    }
    func setEntryField(_ groupKey: String, _ index: Int, _ fieldId: String, _ value: String) {
        guard var arr = lists[groupKey], arr.indices.contains(index) else { return }
        arr[index][fieldId] = value
        lists[groupKey] = arr
    }
    func setScreener(_ key: String, _ qid: String, _ value: Int?) {
        if let value { screenerAnswers[key, default: [:]][qid] = value }
        else { screenerAnswers[key]?[qid] = nil }
    }

    func clear() {
        fieldValues.removeAll(); conditionSel.removeAll(); otherConditions.removeAll()
        for key in Array(lists.keys) { lists[key] = [] }
        for key in Array(screenerAnswers.keys) { screenerAnswers[key] = [:] }
    }

    func fv(_ group: String, _ id: String) -> String {
        (fieldValues["\(group)::\(id)"] ?? "").trimmingCharacters(in: .whitespaces)
    }
}

struct IntakeWizardBody: View {
    let isPresented: Binding<Bool>?
    @State private var leaving = false
    @State private var discarding = false
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let memberName: String
    let catalog: IntakeCatalogOut
    let screenerDefs: [QuestionnaireDefOut]
    let preferred: String
    let onDismiss: () -> Void
    let onApplied: () -> Void

    @StateObject private var state: IntakeState
    @State private var step = 0
    @State private var write = CreateSubmit()
    private var busy: Bool { write.saving }
    // One Idempotency-Key for the wizard's answers (Android IntakeWizard.kt `rememberCreateKey(state)`):
    // a retry after a lost answer files the history once. Editing does NOT rotate it (the form-key rule).

    init(
        repo: DossierMDRepository,
        familyId: String,
        memberId: String,
        memberName: String,
        catalog: IntakeCatalogOut,
        screenerDefs: [QuestionnaireDefOut],
        preferred: String,
        onDismiss: @escaping () -> Void,
        onApplied: @escaping () -> Void,
        isPresented: Binding<Bool>? = nil
    ) {
        self.isPresented = isPresented
        self.repo = repo
        self.familyId = familyId
        self.memberId = memberId
        self.memberName = memberName
        self.catalog = catalog
        self.screenerDefs = screenerDefs
        self.preferred = preferred
        self.onDismiss = onDismiss
        self.onApplied = onApplied
        _state = StateObject(wrappedValue: IntakeState(catalog: catalog, screenerKeys: distinct(catalog.groups.flatMap { $0.screeners ?? [] })))
    }

    private var groups: [IntakeGroup] { catalog.groups }
    private var totalSteps: Int { groups.count + 1 } // + a final Review & submit step
    private var onReview: Bool { step == groups.count }
    private var invalidDose: Bool {
        state.entries("medications").contains { row in
            let raw = row["dose"] ?? ""
            return !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && parseNumber(raw) == nil
        }
    }
    // The screener defs actually referenced by the catalog (order preserved).
    private var activeScreeners: [QuestionnaireDefOut] {
        distinct(catalog.groups.flatMap { $0.screeners ?? [] }).compactMap { key in
            screenerDefs.first { $0.key == key && canStartQuestionnaire($0) }
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            // Top bar
            HStack(alignment: .center) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Health history").font(.headline)
                    MutedText(memberName)
                }
                Spacer(minLength: 0)
                Button {
                    if write.snapshot != nil { leaving = true } else { discarding = true }
                } label: {
                    Image(systemName: "xmark")
                }
                .accessibilityLabel("Close")
                .disabled(busy)
            }
            .padding(.horizontal, 16)
            .padding(.top, 12)
            .padding(.bottom, 4)

            ProgressView(value: Double(step + 1), total: Double(totalSteps))
                .accessibilityLabel("Step \(step + 1) of \(totalSteps)")

            // Body
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if onReview {
                        ReviewStep(memberName: memberName, answers: buildAnswers(state, activeScreeners, preferred))
                        if invalidDose { WriteErrorText(message: "Enter a valid medication dose before submitting. Go back to Medications to correct it.") }
                    } else {
                        GroupStep(group: groups[step], state: state, activeScreeners: activeScreeners).disabled(write.editsLocked)
                    }

                }
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)

            FormActionMessage(error: write.error,
                onRetry: write.canRetry ? { if let snapshot = write.snapshot { dispatch(snapshot) } } : nil,
                retryEnabled: !busy, failureRevision: write.failureRevision,
                    onStartNewAfterReview: write.phase == .PARKED ? { write.startNewAfterReview() } : nil)
            // Footer
            Divider().overlay(Color.brandBorder)
            HStack(spacing: 8) {
                Button("Back") { step -= 1 }
                    .disabled(step == 0 || busy || write.editsLocked)
                Spacer(minLength: 0)
                if !onReview {
                    Button("Skip") { step += 1 }
                        .disabled(busy || write.editsLocked)
                    Button { step += 1 } label: { Text("Next") }
                        .buttonStyle(.borderedProminent)
                        .disabled(busy || write.editsLocked)
                } else {
                    Button { submit() } label: { Text(busy ? "Saving…" : "Submit") }
                        .buttonStyle(.borderedProminent)
                        .disabled(busy || invalidDose || write.editsLocked)
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 10)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .interactiveDismissDisabled()
        .confirmationDialog("This save hasn't been confirmed. Leave this form?", isPresented: $leaving, titleVisibility: .visible) {
            Button("Keep editing", role: .cancel) {}
            Button("Leave form", role: .destructive, action: onDismiss)
        } message: { Text("Check your saved history before starting a new entry.") }
        .confirmationDialog("Discard this health history?", isPresented: $discarding, titleVisibility: .visible) {
            Button("Keep editing", role: .cancel) {}
            Button("Discard", role: .destructive) { state.clear(); step = 0; write.clear(); onDismiss() }
        } message: { Text("Closing now loses every answer you've given.") }
        .formPresentation(isPresented)
        .onDisappear { write.clear(); state.clear() }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            write.clear(); state.clear(); step = 0; isPresented?.wrappedValue = false
        }
    }

    private func submit() {
        guard !busy, !invalidDose, !write.editsLocked else { return }
        let body = IntakeSubmissionCreate(answers: buildAnswers(state, activeScreeners, preferred))
        do { dispatch(try formWriteSnapshot(body, owner: formWriteOwner(repo, familyId, memberId, "members/\(memberId)/intake"), submit: write)) }
        catch { write.end(formWriteFailureMessage(error, "Could not prepare the history.")) }
    }
    private func dispatch(_ proposed: WriteSnapshot) {
        guard let frozen = write.begin(snapshot: proposed) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                _ = try await repo.api.submitIntake(snapshot.owner.familyId, snapshot.owner.subjectId,
                    idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                return .SYNCED
            }
            guard write.snapshot == frozen, familyId == frozen.owner.familyId,
                  formWriteCurrent(frozen, repo: repo) else { return }
            write.end(outcome: result.outcome, error: result.error)
            if result.outcome != nil && result.error == nil { onApplied() }
        }
    }
}

// MARK: - Steps

/// Render one catalog group into [state], dispatching on its `kind`.
private struct GroupStep: View {
    let group: IntakeGroup
    @ObservedObject var state: IntakeState
    let activeScreeners: [QuestionnaireDefOut]

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(group.label)
                .font(.system(.title3, design: .serif))
                .fontWeight(.semibold)
            if let d = group.description { MutedText(d) }

            switch group.kind {
            case "fields":
                ForEach(group.questions ?? []) { field in
                    IntakeFieldInput(
                        field: field,
                        value: state.fieldValues["\(group.key)::\(field.id)"] ?? "",
                        onChange: { state.fieldValues["\(group.key)::\(field.id)"] = $0 }
                    )
                }
            case "conditions":
                ConditionsStep(group: group, state: state)
            case "list":
                ListStep(group: group, state: state)
            default:
                EmptyView()
            }

            // Optional embedded scored screeners (rendered inline from the questionnaire catalog).
            if let keys = group.screeners, !keys.isEmpty, !activeScreeners.isEmpty {
                ForEach(activeScreeners.filter { keys.contains($0.key) }, id: \.key) { def in
                    ScreenerCard(def: def, state: state)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// A body-system checklist of common issues + a free-text "Other" adder.
private struct ConditionsStep: View {
    let group: IntakeGroup
    @ObservedObject var state: IntakeState
    @State private var otherText = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(group.by_system ?? [], id: \.key) { system in
                Text(system.label).font(.subheadline).fontWeight(.semibold)
                FlowChips(
                    options: (system.items ?? []).map { $0.label },
                    selected: { state.conditionSel[$0] != nil },
                    onToggle: { label in
                        let concept = (system.items ?? []).first { $0.label == label }
                            ?? IntakeConcept(label: label, icd10: nil, snomed: nil)
                        if state.conditionSel[label] != nil {
                            state.conditionSel[label] = nil
                        } else {
                            state.conditionSel[label] = concept
                        }
                    }
                )
            }
            // Free-text "Other" conditions.
            Text("Anything else").font(.subheadline).fontWeight(.semibold)
            HStack(spacing: 8) {
                Field("Add a condition", text: $otherText)
                Button("Add") {
                    state.otherConditions.append(otherText.trimmingCharacters(in: .whitespaces))
                    otherText = ""
                }
                .buttonStyle(.bordered)
                .disabled(otherText.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            if !state.otherConditions.isEmpty {
                FlowChips(
                    options: state.otherConditions,
                    selected: { _ in true },
                    onToggle: { label in state.otherConditions.removeAll { $0 == label } }
                )
                MutedText("Tap an added condition to remove it.")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// A repeatable entry list (medications, allergies, procedures, family history, vaccines).
private struct ListStep: View {
    let group: IntakeGroup
    @ObservedObject var state: IntakeState

    var body: some View {
        let entries = state.entries(group.key)
        VStack(alignment: .leading, spacing: 12) {
            ForEach(Array(entries.enumerated()), id: \.offset) { index, entry in
                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Text("#\(index + 1)")
                            .font(.footnote)
                            .foregroundStyle(Color.brandMutedFg)
                        Spacer(minLength: 0)
                        Button("Remove") { state.removeEntry(group.key, index) }
                            .font(.subheadline)
                            .foregroundStyle(Color.brandDestructive)
                    }
                    ForEach(group.entry_fields ?? []) { field in
                        IntakeFieldInput(
                            field: field,
                            value: entry[field.id] ?? "",
                            onChange: { state.setEntryField(group.key, index, field.id, $0) }
                        )
                    }
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandCard))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.brandBorder, lineWidth: 1))
            }
            Button {
                state.addEntry(group.key)
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "plus").accessibilityHidden(true)
                    Text("Add \(entryNoun(group.key))")
                }
                .frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            if entries.isEmpty { MutedText("Nothing added yet — this section is optional.") }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private func entryNoun(_ groupKey: String) -> String {
    switch groupKey {
    case "medications": return "medication"
    case "allergies": return "allergy / intolerance"
    case "procedures": return "procedure"
    case "family_history": return "family condition"
    case "immunizations": return "vaccine"
    default: return "entry"
    }
}

/// One generic intake field, dispatching on `kind`. `multi` and coded-`concept` fall back to
/// plain inputs today (free text always works) — see parity notes for the deferred
/// concept-autocomplete + multi picker.
private struct IntakeFieldInput: View {
    let field: IntakeField
    let value: String
    let onChange: (String) -> Void

    private var labelWithHint: String { field.label + (field.optional == false ? " *" : "") }

    var body: some View {
        switch field.kind {
        case "bool":
            ToggleRow(label: field.label, checked: value == "true") { onChange($0 ? "true" : "false") }
        case "choice":
            VStack(alignment: .leading, spacing: 4) {
                Text(labelWithHint).font(.subheadline)
                ChipRow(options: (field.options ?? []).map { ($0.value, $0.label) }, selected: value) { onChange($0) }
            }
        case "date":
            DateField(field.label, value: value) { onChange($0) }
        case "number":
            if field.id == "dose" {
                DecimalField(labelWithHint, text: Binding(get: { value }, set: onChange),
                    error: !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && parseNumber(value) == nil
                        ? "Enter a number using a dot or comma." : nil) { _, _ in }
            } else {
                Field(labelWithHint,
                    text: Binding(get: { value }, set: { onChange($0.filter { $0.isNumber || $0 == "." }) }),
                    keyboard: .numberPad)
            }
        default: // text | concept | multi (fallback)
            Field(labelWithHint, text: Binding(get: { value }, set: { onChange($0) }))
        }
    }
}

/// An inline scored screener (e.g. AUDIT-C) rendered generically from the
/// questionnaire catalog. Only fully-answered screeners are submitted (scoring is server-side;
/// this mirrors the assessment "complete" gate).
struct ScreenerCard: View {
    let def: QuestionnaireDefOut
    @ObservedObject var state: IntakeState

    private var answers: [String: Int] { state.screenerAnswers[def.key] ?? [:] }

    var body: some View {
        SectionCard {
            Text(def.name).fontWeight(.semibold)
            MutedText(def.instructions + " · Optional — answer all questions to include it.")
            QuestionnaireAttribution(attribution: def.attribution)
            ForEach(Array(def.questions.enumerated()), id: \.offset) { qi, q in
                Text("\(qi + 1). \(q.text)")
                    .font(.subheadline)
                    .fontWeight(.medium)
                if q.input == "count" {
                    ScreenerCountField(q: q, key: def.key, state: state)
                } else {
                    ForEach(Array(q.options.enumerated()), id: \.offset) { _, o in
                        ScreenerOptionRow(
                            label: o.label,
                            value: o.value,
                            selected: answers[q.id] == o.value,
                            onTap: { state.setScreener(def.key, q.id, o.value) }
                        )
                    }
                }
            }
            let complete = allAnswered(def, answers)
            Text(complete ? "Will be included" : "Answer all questions to include this")
                .font(.caption)
                .foregroundStyle(complete ? Color.brandPrimary : Color.brandMutedFg)
        }
    }
}

private struct ScreenerOptionRow: View {
    let label: String
    let value: Int
    let selected: Bool
    let onTap: () -> Void

    var body: some View {
        Button(action: onTap) {
            HStack {
                Text(label).font(.subheadline)
                Spacer(minLength: 0)
                Text("\(value)").font(.caption2).foregroundStyle(Color.brandMutedFg)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
            .background(RoundedRectangle(cornerRadius: 8).fill(selected ? Color.brandPrimary.opacity(0.10) : Color.clear))
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(selected ? Color.brandPrimary : Color.brandBorder, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
    }
}

/// A bounded integer answer (value = score). Keeps its own raw text so partial/invalid input
/// isn't lost while only valid values get stored (Compose `remember(q.id)` parity).
private struct ScreenerCountField: View {
    let q: QuestionnaireQuestionOut
    let key: String
    @ObservedObject var state: IntakeState
    @State private var raw = ""

    var body: some View {
        Field(
            "\(q.count_min)–\(q.count_max)",
            text: Binding(
                get: { raw },
                set: { text in
                    raw = text
                    if let v = Int(text.trimmingCharacters(in: .whitespaces)), v >= q.count_min, v <= q.count_max {
                        state.setScreener(key, q.id, v)
                    } else {
                        state.setScreener(key, q.id, nil)
                    }
                }
            ),
            keyboard: .numberPad
        )
        .onAppear { raw = state.screenerAnswers[key]?[q.id].map(String.init) ?? "" }
    }
}

private struct ReviewStep: View {
    let memberName: String
    let answers: IntakeAnswers

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
        MutedText(VoiceLabels.PRIVATE_CREATION)
        Text("Review & submit")
            .font(.system(.title3, design: .serif))
            .fontWeight(.semibold)
        MutedText("This will be saved to \(memberName)'s record. You can go back to change anything.")
        let rows: [(String, Int)] = [
            ("Profile details", answers.demographics != nil ? 1 : 0),
            ("Conditions", answers.conditions.count),
            ("Medications", answers.medications.count),
            ("Allergies & intolerances", answers.allergies.count),
            ("Surgeries & procedures", answers.procedures.count),
            ("Family history", answers.family_history.count),
            ("Vaccinations", answers.immunizations.count),
            ("Lifestyle", answers.lifestyle != nil ? 1 : 0),
            ("Questionnaires", answers.screeners.count),
        ]
        VStack(spacing: 0) {
            ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                HStack {
                    Text(row.0).font(.subheadline)
                    Spacer(minLength: 0)
                    Text(row.1 > 0 ? "\(row.1)" : "—")
                        .font(.subheadline)
                        .fontWeight(.semibold)
                        .foregroundStyle(row.1 > 0 ? Color.brandForeground : Color.brandMutedFg)
                }
                .padding(.vertical, 6)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandCard))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.brandBorder, lineWidth: 1))
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Wrapping row of toggle chips (the Compose `FlowRow` substitution).
private struct FlowChips: View {
    let options: [String]
    let selected: (String) -> Bool
    let onToggle: (String) -> Void

    var body: some View {
        FlowRowLayout(spacing: 8) {
            ForEach(options, id: \.self) { label in
                Chip(label: label, selected: selected(label)) { onToggle(label) }
            }
        }
    }
}

// `FlowRowLayout` (the Compose `FlowRow` substitution) now lives once in UI/Common.swift, beside
// `ChipRow`, which is built on it.

// MARK: - Answer assembly (pure)

private func distinct(_ xs: [String]) -> [String] {
    var seen = Set<String>()
    return xs.filter { seen.insert($0).inserted }
}

private func buildAnswers(_ state: IntakeState, _ activeScreeners: [QuestionnaireDefOut], _ preferred: String) -> IntakeAnswers {
    let demographics: IntakeDemographics? = {
        let sex = state.fv("demographics", "sex").nilIfEmpty
        let bdate = state.fv("demographics", "birth_date").nilIfEmpty
        let blood = state.fv("demographics", "blood_type").nilIfEmpty
        if sex == nil, bdate == nil, blood == nil { return nil }
        return IntakeDemographics(sex: sex, birth_date: bdate, birth_year: nil, blood_type: blood)
    }()
    let lifestyle: IntakeLifestyle? = {
        let sm = state.fv("lifestyle", "smoking").nilIfEmpty
        let al = state.fv("lifestyle", "alcohol").nilIfEmpty
        let ex = state.fv("lifestyle", "exercise").nilIfEmpty
        if sm == nil, al == nil, ex == nil { return nil }
        return IntakeLifestyle(smoking: sm, alcohol: al, exercise: ex)
    }()
    let conditions = state.conditionSel.values.map { c -> IntakeConditionAnswer in
        let (cs, code) = codeFor(c, preferred)
        return IntakeConditionAnswer(label: c.label, display: c.label, code_system: cs, code: code)
    } + state.otherConditions.filter { !$0.isEmpty }.map {
        IntakeConditionAnswer(label: $0.trimmingCharacters(in: .whitespaces), display: nil, code_system: nil, code: nil)
    }
    let medications = state.entries("medications").compactMap { e -> IntakeMedicationAnswer? in
        let name = (e["name"] ?? "").trimmingCharacters(in: .whitespaces)
        if name.isEmpty { return nil }
        return IntakeMedicationAnswer(
            name: name,
            dose: e["dose"].flatMap { parseNumber($0) },
            dose_unit: e["dose_unit"].nilIfBlank,
            frequency: e["frequency"].nilIfBlank,
            route: e["route"].nilIfBlank
        )
    }
    let allergies = state.entries("allergies").compactMap { e -> IntakeAllergyAnswer? in
        let substance = (e["substance"] ?? "").trimmingCharacters(in: .whitespaces)
        if substance.isEmpty { return nil }
        return IntakeAllergyAnswer(
            substance: substance,
            type: e["type"].nilIfBlank,
            reaction: e["reaction"].nilIfBlank,
            severity: e["severity"].nilIfBlank,
            code_system: nil,
            code: nil
        )
    }
    let procedures = state.entries("procedures").compactMap { e -> IntakeProcedureAnswer? in
        let name = (e["name"] ?? "").trimmingCharacters(in: .whitespaces)
        if name.isEmpty { return nil }
        return IntakeProcedureAnswer(
            name: name,
            year: e["year"].flatMap { Int($0.trimmingCharacters(in: .whitespaces)) },
            facility: e["facility"].nilIfBlank
        )
    }
    let familyHistory = state.entries("family_history").compactMap { e -> IntakeFamilyHistoryAnswer? in
        let cond = (e["condition"] ?? "").trimmingCharacters(in: .whitespaces)
        if cond.isEmpty { return nil }
        return IntakeFamilyHistoryAnswer(
            condition: cond,
            relative: e["relative"].nilIfBlank,
            hereditary: e["hereditary"].map { $0 == "true" },
            inheritance_pattern: nil,
            code_system: nil,
            code: nil
        )
    }
    let immunizations = state.entries("immunizations").compactMap { e -> IntakeImmunizationAnswer? in
        let v = (e["vaccine"] ?? "").trimmingCharacters(in: .whitespaces)
        if v.isEmpty { return nil }
        return IntakeImmunizationAnswer(vaccine: v, date: e["date"].nilIfBlank)
    }
    let screeners = activeScreeners.compactMap { def -> IntakeScreenerAnswer? in
        let ans = state.screenerAnswers[def.key] ?? [:]
        if !ans.isEmpty, allAnswered(def, ans) { return IntakeScreenerAnswer(key: def.key, answers: ans) }
        return nil
    }
    return IntakeAnswers(
        demographics: demographics,
        conditions: conditions,
        medications: medications,
        allergies: allergies,
        procedures: procedures,
        family_history: familyHistory,
        immunizations: immunizations,
        lifestyle: lifestyle,
        screeners: screeners
    )
}

/// Resolve a checklist concept's code under the unit's preferred taxonomy — mirrors how
/// AddRecordDialog tags a suggestion "with the code it would apply under preferred_taxonomy".
/// `none` (or a concept lacking that code) → free text only, which always works.
private func codeFor(_ c: IntakeConcept, _ preferred: String) -> (String?, String?) {
    switch preferred {
    case "icd10":
        if let v = c.icd10, !v.isEmpty { return ("icd10", v) }
        return (nil, nil)
    case "snomed":
        if let v = c.snomed, !v.isEmpty { return ("snomed", v) }
        return (nil, nil)
    default:
        return (nil, nil)
    }
}

private extension String {
    var nilIfEmpty: String? { isEmpty ? nil : self }
}

private extension Optional where Wrapped == String {
    /// Kotlin `?.trim()?.ifBlank { null }` — trimmed value, or nil if absent/blank.
    var nilIfBlank: String? {
        guard let s = self?.trimmingCharacters(in: .whitespaces), !s.isEmpty else { return nil }
        return s
    }
}

// MARK: - Capability link: mint / reveal-once / share / list / revoke

// Native review/link copy. TWIN: Android ui/IntakeWizard.kt; the review strings match web
// components/IntakeCard.tsx. The fixed refusal sentences live in UI/IntakeMessages.swift.
let INTAKE_NO_ANSWERS = "No answers were provided."
let INTAKE_VIEW_DETAILS = "View submitted details"
let INTAKE_HIDE_DETAILS = "Hide submitted details"
let INTAKE_REFRESH = "Refresh"
let INTAKE_REVOKE_FAILED = "Couldn't revoke the link."

/// The dialog's use limit: a whole number from `INTAKE_MAX_USES_MIN` to `INTAKE_MAX_USES_MAX` (ASCII
/// digits, surrounding space ignored), else nil — and Create stays disabled with
/// `INTAKE_MAX_USES_INVALID_MESSAGE`. TWIN: web `parseMaxUses` (components/IntakeLinkDialog.tsx) ↔
/// Android `parseMaxUses` (ui/IntakeWizard.kt).
func parseMaxUses(_ value: String) -> Int? {
    let text = value.trimmingCharacters(in: .whitespaces)
    guard (1...3).contains(text.unicodeScalars.count),
          text.unicodeScalars.allSatisfy({ ("0"..."9").contains($0) }),
          let n = Int(text), (INTAKE_MAX_USES_MIN...INTAKE_MAX_USES_MAX).contains(n) else { return nil }
    return n
}

/// The mint body from the dialog's fields. TWIN: Android `intakeLinkCreate` (ui/IntakeWizard.kt).
func intakeLinkCreate(expiryDays: String, passwordProtect: Bool, recipientEmail: String, maxUses: Int) -> IntakeLinkCreate {
    let email = recipientEmail.trimmingCharacters(in: .whitespaces)
    return IntakeLinkCreate(
        expires_in_days: Int(expiryDays).map { min(max($0, 1), 365) } ?? 14,
        password_protect: passwordProtect,
        recipient_email: email.isEmpty ? nil : email,
        max_uses: maxUses
    )
}

/// Send an intake questionnaire to a relative (no account) to fill on the web. Mints a
/// capability link (expiry + password toggle + optional email, and — under Advanced options — how
/// many submissions it accepts), reveals the URL + password ONCE (reusing the recovery-phrase/
/// report-link show-once pattern), shares it via the iOS share sheet, and lists/revokes active
/// links. A link that reached its limit says so and offers "Create new link" (a NEW link; nothing
/// renews an old one). Owner/admin only.
struct SendIntakeLinkDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let memberName: String
    let onDismiss: () -> Void

    @State private var refresh = 0
    @State private var busy = false
    @State private var created: IntakeLinkOut?
    @State private var expiryDays = "14"
    @State private var recipientEmail = ""
    @State private var passwordProtect = true
    @State private var advanced = false
    @State private var maxUses = "\(INTAKE_MAX_USES_DEFAULT)"
    @State private var links: LoadState<[IntakeLinkOut]> = .loading
    @State private var toast: String?
    @State private var createError: String?
    @StateObject private var sharing = RecentAuthState(purpose: "sharing")

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("Send intake questionnaire").font(.headline)
                    Spacer(minLength: 0)
                    Button("Close") { onDismiss() }
                }
                MutedText(
                    "Send \(memberName) a secure link to fill in their own health history. It opens in " +
                    "a browser; what they submit lands in your review queue to approve."
                )
                Field("Expires in (days)", text: Binding(
                    get: { expiryDays },
                    set: { expiryDays = String($0.filter(\.isNumber).prefix(3)) }
                ), keyboard: .numberPad)
                Field("Email to (optional)", text: $recipientEmail, keyboard: .emailAddress)
                if !recipientEmail.trimmingCharacters(in: .whitespaces).isEmpty {
                    MutedText("This emails the link to that address. Make sure it's the right recipient.")
                }
                ToggleRow(label: "Password protect (recommended)", checked: passwordProtect) { passwordProtect = $0 }
                Button(advanced ? "Hide advanced options" : "Advanced options") { advanced.toggle() }
                    .font(.subheadline)
                if advanced {
                    Field("Maximum submissions", text: Binding(
                        get: { maxUses },
                        set: { maxUses = String($0.filter(\.isNumber).prefix(3)) }
                    ), keyboard: .numberPad)
                    if let n = parseMaxUses(maxUses) { MutedText(maxUsesHint(n)) }
                }
                // Refused before sending, as on web; visible even with the options folded away.
                if parseMaxUses(maxUses) == nil { WriteErrorText(message: INTAKE_MAX_USES_INVALID_MESSAGE) }
                Button {
                    create()
                } label: {
                    Text(busy ? "Creating…" : "Create link").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(busy || parseMaxUses(maxUses) == nil)

                // Shown ONCE, right after creation — the token is hashed at rest and the password
                // only ever exists here, so we can never display either again.
                if let link = created {
                    if let url = link.url {
                        Divider().overlay(Color.brandBorder)
                        MutedText(
                            "New link — copy or share it now. For security it's shown only once; if " +
                            "lost, revoke it and create a new one." +
                            (link.emailed ? " A copy was emailed to the recipient." : "")
                        )
                        RowItem(title: url, subtitle: "Tap to copy link", onClick: { copyShareLink(url); toast = "Link copied" })
                        ShareLink(item: url) { Text("Share") }
                    }
                    if link.emailed && link.password_protected { MutedText(SHARE_PASSWORD_EMAIL_NOTE) }
                    if let pw = link.password {
                        RowItem(
                            title: pw,
                            subtitle: "Password · shown only once · tap to copy",
                            onClick: { copy(pw, "Password copied") }
                        )
                    }
                }
                if let createError { WriteErrorText(message: createError) }
                Divider().overlay(Color.brandBorder)
                MutedText("Active links — tap to revoke. Links are shown in full only when created.")
                ListState(state: links, empty: "No active links.", onRetry: { refresh += 1 }) { list in
                    ForEach(list.filter { $0.revoked_at == nil }) { link in
                        RowItem(
                            title: "Created \(fmtDate(link.created_at))",
                            subtitle: "Expires \(fmtDate(link.expires_at)) · \(usageLine(link.use_count, link.max_uses))" +
                                (link.password_protected ? " · password-protected" : "") + " · tap to revoke",
                            onClick: { revoke(link) }
                        )
                        if intakeLinkExhausted(link.use_count, link.max_uses) {
                            MutedText(INTAKE_LINK_EXHAUSTED_MESSAGE)
                            Button("Create new link") { create() }
                                .buttonStyle(.bordered)
                                .disabled(busy || parseMaxUses(maxUses) == nil)
                        }
                    }
                }
            }
            .padding(16)
        }
        .presentationDetents([.medium, .large])
        .toast(message: $toast)
        .sharingAuthHost(sharing, repo: repo, familyId: familyId)
        .loadTask(id: "\(memberId)|\(refresh)", into: $links) {
            try await repo.intakeLinks(familyId, memberId)
        }
    }

    /// One mint at a time, never retried on its own. A failure keeps every field and reveals nothing.
    private func create() {
        guard !busy, let uses = parseMaxUses(maxUses) else { return }
        busy = true
        createError = nil
        let body = intakeLinkCreate(expiryDays: expiryDays, passwordProtect: passwordProtect,
                                    recipientEmail: recipientEmail, maxUses: uses)
        Task { @MainActor in
            defer { busy = false }
            do {
                created = try await sharing.runSharing(repo) { [repo, familyId, memberId] stepUp in
                    try await repo.createIntakeLink(familyId, memberId, body, stepUpToken: stepUp)
                }
                refresh += 1
            } catch is CancellationError {
            } catch {
                createError = intakeErrorMessage(error) ?? friendlyWriteError(error, "Couldn't create the link.")
            }
        }
    }

    /// A failed revoke says so and keeps the link listed (it used to be swallowed by `try?`).
    private func revoke(_ link: IntakeLinkOut) {
        guard !busy else { return }
        busy = true
        createError = nil
        Task { @MainActor in
            defer { busy = false }
            do {
                try await boundedFormWrite { [repo, familyId] in try await repo.deleteIntakeLink(familyId, link.id) }
                if created?.id == link.id { created = nil }
                refresh += 1
            } catch is CancellationError {
            } catch {
                createError = intakeErrorMessage(error) ?? friendlyWriteError(error, INTAKE_REVOKE_FAILED)
            }
        }
    }

    @MainActor
    private func copy(_ value: String, _ message: String) {
        copyShareText(value, sensitive: true)
        toast = message
    }
}

// MARK: - Pending review (link-sourced submissions)

/// One row's saved answers: absent until its details are opened. TWIN: Android `IntakeDetail`.
enum IntakeDetail: Equatable {
    case loading
    case failed
    case loaded([String: JSONValue]?)
}

/// The review queue's per-scope state: details fetched on demand, one write at a time, and the
/// typed refusal of the last write. Owned by `IntakePendingReviewContent`, whose `.id` (login,
/// family, role) drops it on a scope change. Android keeps the same state inside its keyed
/// composable (`IntakePendingReviewSection`).
@MainActor
final class IntakeReviewState: ObservableObject {
    @Published private(set) var details: [String: IntakeDetail] = [:]
    @Published private(set) var busy = false
    @Published var reviewError: String?
    /// After "already reviewed": the explicit way to re-read the list.
    @Published var offerRefresh = false
    /// Retires a detail read that was on the wire when the list was invalidated.
    private var generation = 0

    /// Approve needs this row's answers, loaded.
    func canApprove(_ id: String) -> Bool {
        if case .loaded = details[id] { return !busy }
        return false
    }

    /// Read a row's answers once; a failed read may be asked again.
    func openDetail(_ id: String, fetch: @escaping @Sendable () async throws -> IntakeSubmissionOut) async {
        switch details[id] {
        case .loading?, .loaded?: return
        default: break
        }
        let started = generation
        details[id] = .loading
        let outcome = await boundedRead(OfflinePolicy.readDeadline, fetch)
        guard started == generation else { return }
        switch outcome {
        case .loaded(let sub): details[id] = .loaded(sub.answers)
        case .failed: details[id] = .failed
        case .cancelled: details[id] = nil
        }
    }

    /// Drop every loaded detail (the caller re-reads the list).
    func invalidate() {
        generation += 1
        details = [:]
        reviewError = nil
        offerRefresh = false
    }

    /// One approve/reject at a time. True only when the server confirmed it; then the details are
    /// dropped and the caller refreshes the list. A failure keeps the item and says why.
    func review(approve: Bool, _ write: () async throws -> Void) async -> Bool {
        guard !busy else { return false }
        busy = true
        reviewError = nil
        offerRefresh = false
        defer { busy = false }
        do {
            try await write()
            invalidate()
            return true
        } catch is CancellationError {
            return false
        } catch {
            let mapped = intakeErrorMessage(error)
            offerRefresh = mapped == INTAKE_ALREADY_REVIEWED_MESSAGE
            reviewError = mapped ?? ((error as? ApiError)?.status == 404
                ? "This submission is no longer available."
                : friendlyWriteError(error, approve ? "Could not approve this submission." : "Could not reject this submission."))
            return false
        }
    }
}

/// Owner/admin review queue for a person: link-sourced intake submissions land PENDING and are
/// applied only after review. The list is metadata only — keyset pages the SERVER filters on
/// `member_id`, with "Load more" when it stopped early — and a row's answers are fetched
/// only when its details are opened. Approve needs that row's loaded answers; reject writes nothing
/// and does not. Renders nothing when there's nothing pending. [externalRefresh] lets the person
/// screen force a reload; [onReviewed] fires after an approve/reject so the caller can refresh the
/// person's data. Connected-only: no vault, no offline queue.
struct IntakePendingReviewSection: View {
    let repo: DossierMDRepository
    let session: Session
    let familyId: String
    let memberId: String
    var externalRefresh: Int = 0
    let onReviewed: () -> Void

    var body: some View {
        if session.activeFamilyId == familyId && canManage(session) {
            IntakePendingReviewContent(repo: repo, familyId: familyId, memberId: memberId,
                externalRefresh: externalRefresh, onReviewed: onReviewed)
                .id("\(session.me.id)|\(familyId)|\(session.role)")
        }
    }
}

private struct IntakePendingReviewContent: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let externalRefresh: Int
    let onReviewed: () -> Void

    @State private var refresh = 0
    @State private var subs: LoadState<[IntakeSubmissionSummaryOut]> = .loading
    @State private var more = HistoryContinuationState()
    @StateObject private var review = IntakeReviewState()

    private var pending: [IntakeSubmissionSummaryOut] { subs.value ?? [] }

    var body: some View {
        content
            // The zero-height anchor keeps the fetch running even when nothing is pending; the
            // section itself renders only when there's something to review.
            .loadTask(id: "\(memberId)|\(refresh)|\(externalRefresh)", into: $subs) {
                do {
                    let window = try await repo.intakeSubmissionHistory(familyId, memberId: memberId, status: "pending")
                    await MainActor.run { if !Task.isCancelled { more = HistoryContinuationState(window) } }
                    return window.items
                } catch let error as ApiError where error.status == 404 {
                    throw RepositoryError("This submission is no longer available.")
                }
            }
    }

    @ViewBuilder private var content: some View {
        if let error = subs.error {
            Text(error == "This submission is no longer available." ? error : "Couldn't load intake submissions. Try again.")
                .font(.footnote).foregroundStyle(Color.brandDestructive)
        } else if pending.isEmpty && more.complete {
            Color.clear.frame(height: 0)
        } else {
            // A loaded prefix is never presented as the total.
            SectionCard(more.complete ? "Intake to review (\(pending.count))" : "Intake to review") {
                MutedText("These histories were submitted via a link. Approve to add them to the record, or reject.")
                MutedText(VoiceLabels.PRIVATE_CREATION)
                if !more.complete { MutedText(loadedCountLabel(pending.count)) }
                if let reviewError = review.reviewError {
                    Text(reviewError).font(.footnote).foregroundStyle(Color.brandDestructive)
                }
                if review.offerRefresh {
                    Button(INTAKE_REFRESH) { review.invalidate(); refresh += 1 }.font(.subheadline)
                }
                ForEach(pending) { sub in
                    PendingSubmissionRow(
                        sub: sub,
                        detail: review.details[sub.id],
                        canApprove: review.canApprove(sub.id),
                        busy: review.busy,
                        onOpen: { open(sub.id) },
                        onApprove: { write(sub.id, approve: true) },
                        onReject: { write(sub.id, approve: false) }
                    )
                }
                HistoryContinuation(rows: $subs, state: $more, idOf: { $0.id }) { cursor in
                    try await repo.intakeSubmissionHistory(familyId, memberId: memberId, status: "pending", cursor: cursor)
                }
            }
        }
    }

    private func open(_ id: String) {
        Task { @MainActor in
            await review.openDetail(id) { [repo, familyId] in try await repo.intakeSubmission(familyId, id) }
        }
    }

    private func write(_ id: String, approve: Bool) {
        Task { @MainActor in
            let done = await review.review(approve: approve) { [repo, familyId] in
                try await boundedFormWrite {
                    if approve { _ = try await repo.applyIntakeSubmission(familyId, id) }
                    else { _ = try await repo.rejectIntakeSubmission(familyId, id) }
                }
            }
            if done {
                refresh += 1
                onReviewed()
            }
        }
    }
}

private struct PendingSubmissionRow: View {
    let sub: IntakeSubmissionSummaryOut
    let detail: IntakeDetail?
    let canApprove: Bool
    let busy: Bool
    let onOpen: () -> Void
    let onApprove: () -> Void
    let onReject: () -> Void

    @State private var expanded = false
    @State private var confirmReject = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            // Metadata first; the answers are read only when asked for.
            Text("Submitted \(fmtDate(sub.created_at)) · via \(sub.source) · \(sub.status)")
                .font(.subheadline)
                .fontWeight(.medium)
            Button(expanded ? INTAKE_HIDE_DETAILS : INTAKE_VIEW_DETAILS) {
                expanded.toggle()
                if expanded { onOpen() }
            }
            .font(.subheadline)
            if expanded {
                switch detail {
                case .loaded(let answers)?: SubmissionDetails(answers: answers)
                case .failed?:
                    WriteErrorText(message: INTAKE_DETAIL_UNAVAILABLE_MESSAGE)
                    Button("Try again") { onOpen() }.font(.subheadline)
                default: MutedText(HISTORY_LOADING)
                }
            }
            HStack(spacing: 8) {
                Button("Approve") { onApprove() }
                    .buttonStyle(.borderedProminent)
                    .disabled(!canApprove)
                Button {
                    if confirmReject { onReject() } else { confirmReject = true }
                } label: {
                    Text(confirmReject ? "Tap again to reject" : "Reject")
                        .foregroundStyle(Color.brandDestructive)
                }
                .buttonStyle(.bordered)
                .disabled(busy)
            }
            Divider().overlay(Color.brandBorder)
        }
        .padding(.vertical, 6)
    }
}

private struct SubmissionDetails: View {
    let answers: [String: JSONValue]?

    var body: some View {
        let lines = intakeDetailLines(answers)
        // Only a LOADED detail can say it holds nothing.
        if lines.isEmpty {
            MutedText(INTAKE_NO_ANSWERS)
        } else {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(lines, id: \.label) { line in DetailLine(label: line.label, value: line.value) }
            }
        }
    }
}

/// One review line: a domain's label and its display strings.
struct IntakeDetailLine: Equatable {
    let label: String
    let value: String
}

/// The review lines of a submission's RAW saved answers. Reads only the display strings of
/// each known domain — never `code_system`, never a non-string value, never coerced — so a legacy
/// row with a number or object for its taxonomy still renders. TWIN: Android `intakeDetailLines`.
func intakeDetailLines(_ answers: [String: JSONValue]?) -> [IntakeDetailLine] {
    guard let answers else { return [] }
    func text(_ value: JSONValue?) -> String? {
        guard let s = value?.stringValue, !s.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
        return s
    }
    func fields(_ key: String, _ names: [String]) -> String? {
        guard let object = answers[key]?.objectValue else { return nil }
        let joined = names.compactMap { text(object[$0]) }.joined(separator: ", ")
        return joined.isEmpty ? nil : joined
    }
    func items(_ key: String, _ pick: ([String: JSONValue]) -> String?) -> String? {
        guard let list = answers[key]?.arrayValue else { return nil }
        let joined = list.compactMap { $0.objectValue.flatMap(pick) }.joined(separator: ", ")
        return joined.isEmpty ? nil : joined
    }
    let lines: [(String, String?)] = [
        ("Profile", fields("demographics", ["sex", "birth_date", "blood_type"])),
        ("Conditions", items("conditions") { text($0["display"]) ?? text($0["label"]) }),
        ("Medications", items("medications") { text($0["name"]) }),
        ("Allergies", items("allergies") { text($0["substance"]) }),
        ("Procedures", items("procedures") { text($0["name"]) }),
        ("Family history", items("family_history") { text($0["condition"]) }),
        ("Vaccines", items("immunizations") { text($0["vaccine"]) }),
        ("Lifestyle", fields("lifestyle", ["smoking", "alcohol", "exercise"])),
        ("Questionnaires", items("screeners") { text($0["key"])?.uppercased() }),
    ]
    return lines.compactMap { label, value in value.map { IntakeDetailLine(label: label, value: $0) } }
}

private struct DetailLine: View {
    let label: String
    let value: String

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            Text("\(label):").font(.caption).fontWeight(.semibold)
            Text(value).font(.caption).foregroundStyle(Color.brandMutedFg)
        }
    }
}
