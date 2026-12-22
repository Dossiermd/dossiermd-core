import SwiftUI

// Port of android ui/LifestyleSections.kt. The "social history" every clinician asks about
// (smoking with a smoke-free streak, typical alcohol, and PRIVATE substance-use notes that NEVER
// leave through reports/shares — the backend enforces it; the card says so) plus a weight goal
// with a sustainable-pace hint. TWINS: web SocialHistoryCard.tsx / WeightGoalCard.tsx.
//
// PersonSections.swift composes `SocialHistorySection` and `WeightGoalSection` (verbatim Kotlin
// names) — do not rename.


// --- Social history ---------------------------------------------------------------

private let SMOKING_LABELS: [String: String] =
    ["never": "Never smoked", "former": "Former smoker", "current": "Current smoker"]

private func smokingLabel(_ s: String) -> String {
    SMOKING_LABELS[s] ?? (s.prefix(1).uppercased() + s.dropFirst())
}

/// Days since a former smoker's quit date — the streak that keeps quitting sticky.
private func smokeFreeDays(_ h: SocialHistoryOut) -> Int? {
    guard h.smoking_status == "former", let quitStr = h.smoking_quit_date, !quitStr.isBlank else {
        return nil
    }
    guard let quit = LocalDate.parse(quitStr) else { return nil }
    let days = LocalDate.now().toEpochDay - quit.toEpochDay
    return days >= 0 ? days : nil
}

private func numStr(_ d: Double?) -> String {
    guard let d else { return "" }
    let asLong = Int64(d) // truncates toward zero, == Kotlin d.toLong()
    return d == Double(asLong) ? String(asLong) : String(d)
}

private func isEmptySocial(_ h: SocialHistoryOut) -> Bool {
    (h.smoking_status?.isBlank ?? true)
        && h.alcohol_units_per_week == nil
        && (h.alcohol_notes?.isBlank ?? true)
        && (h.drug_use_notes?.isBlank ?? true)
}

/// Smoking summary line — status + optional cigs/day, years, smoke-free streak.
private func smokingSummary(_ h: SocialHistoryOut, _ status: String) -> String {
    var bits: [String] = [smokingLabel(status)]
    if let c = h.cigarettes_per_day { bits.append("\(numStr(c))/day") }
    if let y = h.smoking_years { bits.append("\(numStr(y)) yrs") }
    if let sf = smokeFreeDays(h) { bits.append("\(sf) days smoke-free") }
    return bits.joined(separator: " · ")
}

private func alcoholNote(_ h: SocialHistoryOut) -> String {
    guard let n = h.alcohol_notes, !n.isBlank else { return "" }
    return " · \(n)"
}

struct SocialHistorySection: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let editable: Bool

    @State private var refresh = 0
    @State private var state: LoadState<SocialHistoryOut> = .loading
    @State private var editOpen = false

    var body: some View {
        SectionCard("Social history", action: {
            if editable, state.value != nil {
                Button { editOpen = true } label: {
                    Image(systemName: "pencil")
                }
                .accessibilityLabel("Edit social history")
            }
        }) {
            switch state {
            case .loading:
                MutedText("Loading…")
            case .failed:
                MutedText("Couldn't load social history.")
            case .loaded(let h):
                if isEmptySocial(h) {
                    MutedText(
                        "Smoking status, typical alcohol intake, and private substance-use notes — "
                            + "the \"social history\" every clinician asks about."
                    )
                } else {
                    VStack(alignment: .leading, spacing: 4) {
                        if let st = h.smoking_status, !st.isBlank {
                            Text(smokingSummary(h, st)).fontWeight(.medium)
                        }
                        if let u = h.alcohol_units_per_week {
                            Text("Alcohol: \(numStr(u)) units/week\(alcoholNote(h))")
                        }
                        if let dn = h.drug_use_notes, !dn.isBlank {
                            Text(dn)
                            MutedText("Private — never included in reports or shares.")
                        }
                    }
                }
            }
        }
        .loadTask(id: "\(memberId)|\(refresh)", into: $state) {
            try await repo.api.socialHistory(familyId, memberId)
        }
        .sheet(isPresented: $editOpen) {
            if let h = state.value {
                EditSocialHistoryDialog(
                    repo: repo,
                    familyId: familyId,
                    memberId: memberId,
                    current: h,
                    onDismiss: { editOpen = false },
                    onSaved: {
                        editOpen = false
                        refresh += 1
                    }
                )
            }
        }
    }
}

private struct EditSocialHistoryDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let current: SocialHistoryOut
    let onDismiss: () -> Void
    let onSaved: () -> Void

    @State private var status: String
    @State private var quitDate: String
    @State private var cigs: String
    @State private var years: String
    @State private var units: String
    @State private var alcoholNotes: String
    @State private var drugNotes: String
    @State private var saving = false

    init(
        repo: DossierMDRepository,
        familyId: String,
        memberId: String,
        current: SocialHistoryOut,
        onDismiss: @escaping () -> Void,
        onSaved: @escaping () -> Void
    ) {
        self.repo = repo
        self.familyId = familyId
        self.memberId = memberId
        self.current = current
        self.onDismiss = onDismiss
        self.onSaved = onSaved
        _status = State(initialValue: current.smoking_status ?? "")
        _quitDate = State(initialValue: current.smoking_quit_date ?? "")
        _cigs = State(initialValue: current.cigarettes_per_day.map { formatDecimalInput($0) } ?? "")
        _years = State(initialValue: current.smoking_years.map { formatDecimalInput($0) } ?? "")
        _units = State(initialValue: current.alcohol_units_per_week.map { formatDecimalInput($0) } ?? "")
        _alcoholNotes = State(initialValue: current.alcohol_notes ?? "")
        _drugNotes = State(initialValue: current.drug_use_notes ?? "")
    }

    var body: some View {
        LifestyleDialogSheet(title: "Social history", valid: !saving && [cigs, years, units].allSatisfy { $0.isBlank || parseNumber($0) != nil }, onDismiss: onDismiss, onSave: save) {
            Text("Smoking").fontWeight(.medium)
            ChipRow(
                options: [
                    ("", "Not recorded"),
                    ("never", "Never"),
                    ("former", "Former"),
                    ("current", "Current"),
                ],
                selected: status
            ) { status = $0 }
            if status == "former" {
                DateField("Quit date", value: quitDate) { quitDate = $0 }
            }
            if status == "current" || status == "former" {
                DecimalField("Cigarettes / day", text: $cigs, error: !cigs.isBlank && parseNumber(cigs) == nil ? "Enter a number." : nil) { _, _ in }
                DecimalField("Years smoked", text: $years, error: !years.isBlank && parseNumber(years) == nil ? "Enter a number." : nil) { _, _ in }
            }
            DecimalField("Alcohol (units / week)", text: $units, error: !units.isBlank && parseNumber(units) == nil ? "Enter a number." : nil) { _, _ in }
            Field("Alcohol notes (optional)", text: $alcoholNotes)
            MultilineField("Substance use (optional)", text: $drugNotes)
            MutedText("Substance-use notes are encrypted and NEVER included in reports or shares.")
        }
    }

    private func save() {
        guard [cigs, years, units].allSatisfy({ $0.isBlank || parseNumber($0) != nil }) else { return }
        saving = true
        let body = SocialHistoryUpdate(
            smoking_status: status.isBlank ? nil : status,
            smoking_quit_date: status == "former" ? (quitDate.isBlank ? nil : quitDate) : nil,
            cigarettes_per_day: parseNumber(cigs),
            smoking_years: parseNumber(years),
            alcohol_units_per_week: parseNumber(units),
            alcohol_notes: alcoholNotes.isBlank ? nil : alcoholNotes,
            drug_use_notes: drugNotes.isBlank ? nil : drugNotes
        )
        Task {
            _ = try? await repo.api.setSocialHistory(familyId, memberId, body)
            saving = false
            onSaved()
        }
    }
}

// --- Weight goal (twin of web/src/components/WeightGoalCard.tsx) ---------------------
// Adults only (the caller age-gates; the server enforces). NHS/CDC guidance: a sustainable
// pace is ~0.5–1 kg/week — the card flags a faster pace, never suggests one. ≈7700 kcal ≈ 1 kg.

private func toKg(_ value: Double, _ unit: String?) -> Double {
    switch unit?.lowercased() {
    case "lb", "lbs": return value * 0.45359237
    case "st": return value * 6.35029318
    default: return value
    }
}

/// Mirrors kotlin.math.round (ties-to-even) then formats to one decimal.
private func f1(_ d: Double) -> String { String((d * 10.0).rounded(.toNearestOrEven) / 10.0) }

struct WeightGoalSection: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let editable: Bool

    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var goalState: LoadState<WeightGoalOut?> = .loading
    // Latest weight ever (far-past start so an older-than-90-day weigh-in still anchors progress).
    @State private var latestState: LoadState<MeasurementOut?> = .loading
    @State private var editOpen = false

    var body: some View {
        let goal = goalState.value ?? nil
        let latest = latestState.value ?? nil
        let latestKg = latest.flatMap { measurementForDisplay($0,"kg") }?.value

        SectionCard("Weight goal", action: {
            if editable, goal != nil {
                Button {
                    actions.run("delete", "Couldn't remove the weight goal. Try again.", deleting: true) {
                        try await repo.api.deleteWeightGoal(familyId, memberId)
                    } onDone: { refresh += 1 }
                } label: {
                    Image(systemName: "trash")
                }
                .accessibilityLabel("Remove weight goal")
            }
        }) {
            ActionWriteErrors(writes: actions)
            if let latest, let note=measurementExclusionNote([latest]) { MutedText(note) }
            if let goal {
                WeightGoalProgress(goal: goal, latestKg: latestKg)
                if editable {
                    Button("Edit goal") { editOpen = true }
                }
            } else {
                MutedText("Set a target weight — progress, a sustainable pace, and a daily calorie hint.")
                if editable {
                    Button("Set a goal") { editOpen = true }
                        .disabled(latestKg == nil)
                }
            }
        }
        .loadTask(id: "\(memberId)|\(refresh)", into: $goalState) {
            try await repo.api.weightGoal(familyId, memberId)
        }
        .loadTask(id: ("\(memberId)|wg-latest") + "|\(displayZone().identifier)", into: $latestState) {
            try await repo.api.measurements(
                familyId,
                memberId: memberId,
                metricType: "weight",
                start: measurementFetchBounds(TimeRangeSel(preset: "all")).start,
                limit: 1
            ).first
        }
        .sheet(isPresented: $editOpen) {
            EditWeightGoalDialog(
                repo: repo,
                familyId: familyId,
                memberId: memberId,
                existing: goal,
                latest: latest,
                onDismiss: { editOpen = false },
                onSaved: {
                    editOpen = false
                    refresh += 1
                }
            )
        }
    }
}

private struct WeightGoalProgress: View {
    let goal: WeightGoalOut
    let latestKg: Double?

    var body: some View {
        let targetKg = toKg(goal.target_value, goal.unit)
        let startKg = goal.start_value // stored in kg on save
        let gaining = startKg.map { targetKg > $0 } ?? false
        let total = startKg.map { abs(targetKg - $0) }
        let done: Double? = {
            if let s = startKg, let l = latestKg { return gaining ? (l - s) : (s - l) }
            return nil
        }()
        let pct: Double? = {
            if let t = total, t > 0, let dn = done { return min(max(dn / t, 0.0), 1.0) }
            return nil
        }()
        let remaining = latestKg.map { abs(targetKg - $0) }

        VStack(alignment: .leading, spacing: 6) {
            let toGo: String = {
                if let r = remaining { return r > 0.1 ? " (\(f1(r)) kg to go)" : " — goal reached 🎉" }
                return ""
            }()
            Text("\(latestKg.map { f1($0) } ?? "—") kg → \(f1(targetKg)) kg\(toGo)")
                .fontWeight(.medium)
            if let p = pct {
                ProgressView(value: p)
                    .frame(maxWidth: .infinity)
                    .accessibilityLabel("Weight goal progress: \(Int((p * 100).rounded())) percent")
            }
            if let s = startKg {
                Text({
                    var line = "Started at \(f1(s)) kg"
                    if let sd = goal.start_date { line += " on \(fmtDate(sd))" }
                    if let p = pct { line += " · \(Int((p * 100).rounded()))% there" }
                    return line
                }())
                .font(.footnote)
                .foregroundStyle(Color.brandMutedFg)
            }
            if let td = goal.target_date, let remaining, remaining > 0.1 {
                let days: Int? = LocalDate.parse(td).map { $0.toEpochDay - LocalDate.now().toEpochDay }
                if let d = days, d > 0 {
                    let perWeek = remaining / Double(d) * 7
                    let warn = perWeek > 1.0
                    let kcalPerDay = Int((remaining * 7700 / Double(d)).rounded())
                    Text(
                        "\(f1(perWeek)) kg/week to hit \(fmtDate(td)) · ≈\(kcalPerDay) kcal/day "
                            + "\(gaining ? "above" : "below") maintenance"
                            + (warn ? " — faster than the sustainable 0.5–1 kg/week." : "")
                    )
                    .font(.footnote)
                    .foregroundStyle(warn ? Color.brandDestructive : Color.brandMutedFg)
                } else if days != nil {
                    Text("Target date \(fmtDate(td)) has passed — adjust the goal?")
                        .font(.footnote)
                        .foregroundStyle(Color.brandMutedFg)
                }
            }
        }
    }
}

private struct EditWeightGoalDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let existing: WeightGoalOut?
    let latest: MeasurementOut?
    let onDismiss: () -> Void
    let onSaved: () -> Void

    @State private var target: String
    @State private var unit: String
    @State private var targetDate: String
    @State private var saving = false

    init(
        repo: DossierMDRepository,
        familyId: String,
        memberId: String,
        existing: WeightGoalOut?,
        latest: MeasurementOut?,
        onDismiss: @escaping () -> Void,
        onSaved: @escaping () -> Void
    ) {
        self.repo = repo
        self.familyId = familyId
        self.memberId = memberId
        self.existing = existing
        self.latest = latest
        self.onDismiss = onDismiss
        self.onSaved = onSaved
        _target = State(initialValue: existing.map { formatDecimalInput($0.target_value) } ?? "")
        _unit = State(initialValue: existing?.unit ?? "kg")
        _targetDate = State(initialValue: existing?.target_date ?? "")
    }

    private var valid: Bool { !saving && (parseNumber(target) ?? 0) > 0 }

    var body: some View {
        LifestyleDialogSheet(title: "Weight goal", valid: valid, onDismiss: onDismiss, onSave: save) {
            DecimalField("Target weight", text: $target, error: !target.isBlank && parseNumber(target) == nil ? "Enter a number." : nil) { _, _ in }
            ChipRow(options: [("kg", "kg"), ("lb", "lb")], selected: unit) { unit = $0 }
            DateField("Target date (optional)", value: targetDate) { targetDate = $0 }
            MutedText("A sustainable pace is about 0.5–1 kg/week — the date only shows the pace needed.")
        }
    }

    private func save() {
        guard let tgt = parseNumber(target), tgt > 0 else { return }
        saving = true
        // Keep the start on edits (progress doesn't reset when the target moves). Stored in kg.
        let startKg = existing?.start_value ?? latest.flatMap { measurementForDisplay($0,"kg") }?.value
        let body = WeightGoalUpdate(
            target_value: tgt,
            unit: unit,
            start_value: startKg,
            start_date: existing?.start_date ?? LocalDate.now().description,
            target_date: targetDate.isBlank ? nil : targetDate,
            active: true
        )
        Task {
            _ = try? await repo.api.setWeightGoal(familyId, memberId, body)
            // One target concept: the weight chart's reference line is MetricRange.target.
            _ = try? await repo.api.setMetricRange(
                familyId,
                MetricRangeUpsert(
                    member_id: memberId,
                    metric_type: "weight",
                    custom_metric: nil,
                    unit: unit,
                    low: nil,
                    high: nil,
                    target: tgt
                )
            )
            saving = false
            onSaved()
        }
    }
}

/// Shared sheet chrome for this file's form dialogs (the `AlertDialog` → `.sheet` substitution),
/// mirroring the per-dialog-file `DialogSheet` pattern in the codebase.
/// Named apart from the shared `DialogSheet` (UI/DialogSheet.swift) so the two never
/// collide in type lookup; this chrome differs and is not yet consolidated (tracked as an issue).
private struct LifestyleDialogSheet<Content: View>: View {
    let title: String
    var saveLabel: String = "Save"
    let valid: Bool
    let onDismiss: () -> Void
    let onSave: () -> Void
    @ViewBuilder let content: () -> Content

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 10) { content() }
                        .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: onDismiss)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saveLabel, action: onSave)
                        .fontWeight(.semibold)
                        .disabled(!valid)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}
