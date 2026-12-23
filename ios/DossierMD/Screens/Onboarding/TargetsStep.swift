import SwiftUI

// TWIN: web/src/components/onboarding/TargetsStep.tsx ↔ Android ui/onboarding/TargetsStep.kt.
//
// Optional daily/weekly targets for the signed-in person's own profile. Blank fields send nothing;
// the filled ones save as independent requests, so one refusal never undoes the others. Every
// write is an idempotent PUT/PATCH (it REPLACES a value, it never creates a row), so Save can
// simply be pressed again for the fields that failed, and a write the app stopped waiting for
// ("We can't tell whether this went through") is safe to retry. Each write is bounded by
// `boundedFormWrite`, the primitive `runFormWrite` is built on.

enum TargetField: String, CaseIterable {
    case calories, weight, workouts, steps, sleep
    var key: String { rawValue }
    /// The page the target belongs to, when that page can be switched off.
    var flag: String? {
        switch self {
        case .calories: return "nutrition"
        case .workouts: return "exercise"
        case .sleep: return "sleep"
        case .weight, .steps: return nil
        }
    }
}

let CHILD_WEIGHT_NOTE = "Weight goals aren't offered for children, so this one was skipped."
let TARGETS_INTRO = "Fill in only the ones you want. Leave the rest blank."

/// A parsed field: `value` nil = blank (send nothing) or invalid, in which case `problem` says why.
struct TargetCheck: Equatable {
    let value: Double?
    var problem: String? = nil
}

private func whole(_ raw: String, _ lo: Int, _ hi: Int, _ problem: String) -> TargetCheck {
    let t = raw.trimmingCharacters(in: DECIMAL_WHITESPACE)
    if t.isEmpty { return TargetCheck(value: nil) }
    guard t.unicodeScalars.allSatisfy({ $0.value >= 48 && $0.value <= 57 }),
          let n = Int(t), n >= lo, n <= hi, let v = parseNumber(t) else {
        return TargetCheck(value: nil, problem: problem)
    }
    return TargetCheck(value: v)
}

private func decimal(_ raw: String, _ ok: (Double) -> Bool, _ problem: String) -> TargetCheck {
    if raw.trimmingCharacters(in: DECIMAL_WHITESPACE).isEmpty { return TargetCheck(value: nil) }
    if let n = parseNumber(raw), ok(n) { return TargetCheck(value: n) }
    return TargetCheck(value: nil, problem: problem)
}

/// Validate one field exactly as the web step does. Sleep is in HOURS, valid 4 to 14.
func checkTarget(_ field: TargetField, _ raw: String) -> TargetCheck {
    switch field {
    case .calories: return whole(raw, 1, 20000, "Enter a whole number of calories, up to 20000.")
    case .weight: return decimal(raw, { $0 > 0 && $0 <= 1100 }, "Enter a weight above zero.")
    case .workouts: return whole(raw, 1, 21, "Enter a whole number from 1 to 21.")
    case .steps: return whole(raw, 1, 100000, "Enter a whole number of steps, up to 100000.")
    case .sleep: return decimal(raw, { $0 >= 4 && $0 <= 14 }, "Enter a number between 4 and 14 hours.")
    }
}

/// Weights follow the account's units.
func targetWeightUnit(_ system: String?) -> String { system == "imperial" ? "lb" : "kg" }

/// The PUT replaces the whole goal, so start from the current one and change only the calories.
func nutritionGoalWithCalories(_ g: NutritionGoalOut, _ kcal: Int) -> NutritionGoalUpdate {
    NutritionGoalUpdate(
        calorie_target: kcal, protein_g: g.protein_g, carbs_g: g.carbs_g, fat_g: g.fat_g,
        water_target_ml: g.water_target_ml, dri_preset: g.dri_preset, nutrient_targets: g.nutrient_targets)
}

/// Same for the workout goal: only the weekly session count changes.
func workoutGoalWithSessions(_ g: WorkoutGoalOut, _ sessions: Int) -> WorkoutGoalUpdate {
    WorkoutGoalUpdate(
        weekly_sessions_target: sessions, weekly_active_minutes_target: g.weekly_active_minutes_target,
        weekly_sets_target: g.weekly_sets_target, weekly_distance_m_target: g.weekly_distance_m_target,
        max_hr_override: g.max_hr_override, resting_hr: g.resting_hr)
}

/// The PUT replaces the whole goal: keep an existing goal's start and date (as the weight-goal card does).
func weightGoalBody(_ value: Double, _ unit: String, _ today: String, _ existing: WeightGoalOut? = nil) -> WeightGoalUpdate {
    WeightGoalUpdate(
        target_value: value, unit: unit, start_value: existing?.start_value, start_date: existing?.start_date ?? today,
        target_date: existing?.target_date, active: true)
}

/// The metric-range PUT replaces the whole row, so keep a band the person already set (in the same
/// unit) and change only the target: a Replay must not erase a range they own. TWIN: web
/// `TargetsStep.tsx` `setTarget` <-> Android `onboarding/TargetsStep.kt` `targetOnlyRange`.
func targetOnlyRange(_ memberId: String, _ metric: String, _ unit: String, _ value: Double, _ existing: [MetricRangeOut]) -> MetricRangeUpsert {
    let cur = existing.first { $0.member_id == memberId && $0.metric_type == metric && ($0.custom_metric ?? "").isEmpty }
    let keep = cur != nil && (cur?.unit ?? unit) == unit
    return MetricRangeUpsert(
        member_id: memberId, metric_type: metric, unit: unit,
        low: keep ? cur?.low : nil, high: keep ? cur?.high : nil, target: value,
        value2_low: keep ? cur?.value2_low : nil, value2_high: keep ? cur?.value2_high : nil)
}

/// One target concept: the weight chart's reference line is the metric range's target.
func weightChartTarget(_ memberId: String, _ value: Double, _ unit: String, _ existing: [MetricRangeOut] = []) -> MetricRangeUpsert {
    targetOnlyRange(memberId, "weight", unit, value, existing)
}

func stepsTarget(_ memberId: String, _ value: Double, _ existing: [MetricRangeOut] = []) -> MetricRangeUpsert {
    targetOnlyRange(memberId, "steps", "steps", value, existing)
}

func sleepTargetMinutes(_ hours: Double) -> Int { Int((hours * 60).rounded(.toNearestOrAwayFromZero)) }

/// The member PATCH carrying ONLY the sleep target. The shared member DTO also holds fields with
/// non-null defaults (is_deceased, …) that a partial update must never send.
func sleepTargetJson(_ hours: Double) -> String {
    let data = (try? JSONEncoder().encode(["sleep_target_min": sleepTargetMinutes(hours)])) ?? Data()
    return String(decoding: data, as: UTF8.self)
}

func targetRecap(_ field: TargetField, _ value: Double, _ unit: String, _ memberId: String) -> RecapItem {
    switch field {
    case .calories:
        return RecapItem(kind: "target", id: field.key, label: "Daily calories: \(Int(value)) kcal", route: "nutrition")
    case .weight:
        return RecapItem(kind: "target", id: field.key, label: "Weight goal: \(formatDecimalInput(value)) \(unit)", route: "measurements/\(memberId)")
    case .workouts:
        return RecapItem(kind: "target", id: field.key, label: "Workouts per week: \(Int(value))", route: "exercise")
    case .steps:
        return RecapItem(kind: "target", id: field.key, label: "Daily steps: \(Int(value))", route: "measurements/\(memberId)")
    case .sleep:
        return RecapItem(kind: "target", id: field.key, label: "Sleep target: \(formatDecimalInput(value)) hours", route: "sleep")
    }
}

/// Is this failure DossierMD saying a weight goal is not offered (422, under-adults)?
private func isChildWeightRefusal(_ error: Error) -> Bool {
    OfflinePolicy.isApiRejection(error, statusCodes: [422])
}

/// One field's write. Idempotent: the same value written twice leaves the same state.
private func writeTarget(_ repo: DossierMDRepository, _ fid: String, _ me: String, _ field: TargetField, _ value: Double, _ unit: String) async throws {
    switch field {
    case .calories:
        let g = try await repo.api.nutritionGoal(fid, memberId: me)
        _ = try await repo.api.setNutritionGoal(fid, memberId: me, nutritionGoalWithCalories(g, Int(value)))
    case .weight:
        let goal = try await repo.api.weightGoal(fid, me)
        _ = try await repo.api.setWeightGoal(fid, me, weightGoalBody(value, unit, today(), goal))
        let ranges = try await repo.api.metricRanges(fid, memberId: me)
        _ = try await repo.api.setMetricRange(fid, weightChartTarget(me, value, unit, ranges))
    case .workouts:
        let g = try await repo.api.workoutGoal(fid, memberId: me)
        _ = try await repo.api.setWorkoutGoal(fid, memberId: me, workoutGoalWithSessions(g, Int(value)))
    case .steps:
        let ranges = try await repo.api.metricRanges(fid, memberId: me)
        _ = try await repo.api.setMetricRange(fid, stepsTarget(me, value, ranges))
    case .sleep:
        _ = try await repo.api.updateMemberSleepTarget(fid, me, bodyJson: sleepTargetJson(value))
    }
}

/// "Set your targets": optional calories, weight, workouts, steps and sleep, inline.
struct TargetsStep: View {
    let scope: FollowUpScope

    @State private var raw: [TargetField: String] = [:]
    // Fields already saved (or deliberately skipped) are locked; the rest can be edited and retried.
    @State private var settled: Set<TargetField> = []
    @State private var errors: [TargetField: String] = [:]
    @State private var notes: [TargetField: String] = [:]
    @State private var pending = false

    private var weightUnit: String { targetWeightUnit(UnitSystemPrefs.system) }
    private var checks: [TargetField: TargetCheck] {
        Dictionary(uniqueKeysWithValues: TargetField.allCases.map { ($0, checkTarget($0, raw[$0] ?? "")) })
    }
    private var open: [TargetField] {
        TargetField.allCases.filter { !settled.contains($0) && !(raw[$0] ?? "").trimmingCharacters(in: DECIMAL_WHITESPACE).isEmpty }
    }
    private var hasProblem: Bool { open.contains { checks[$0]?.problem != nil } }
    private var canSave: Bool { !pending && !hasProblem && !open.isEmpty }

    private func text(_ field: TargetField) -> Binding<String> {
        Binding(get: { raw[field] ?? "" }, set: { raw[field] = $0 })
    }
    /// A page switched off meanwhile never takes away a field that was already used.
    private func shows(_ field: TargetField) -> Bool {
        guard let flag = field.flag else { return true }
        return scope.session.flag(flag) || !(raw[field] ?? "").isEmpty
    }
    private func locked(_ field: TargetField) -> Bool { pending || settled.contains(field) }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            MutedText(TARGETS_INTRO)
            if shows(.calories) { wholeField(.calories, "Daily calories (kcal)") }
            decimalField(.weight, "Body weight goal (\(weightUnit))")
            if shows(.workouts) { wholeField(.workouts, "Workouts per week") }
            wholeField(.steps, "Daily steps")
            if shows(.sleep) { decimalField(.sleep, "Sleep target (hours a night)") }
            Button { save() } label: {
                Text("Save").frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .disabled(!canSave)
        }
        // Typed input not yet saved, for the wizard's discard guard.
        .onChange(of: !open.isEmpty, initial: true) { _, dirty in scope.markDirty(dirty) }
    }

    @ViewBuilder private func status(_ field: TargetField) -> some View {
        if settled.contains(field) && notes[field] == nil { MutedText("Saved.") }
        if let note = notes[field] { MutedText(note) }
        if let message = errors[field] { WriteErrorText(message: message) }
    }

    @ViewBuilder private func wholeField(_ field: TargetField, _ label: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Field(label, text: text(field), keyboard: .numberPad)
                .disabled(locked(field))
            if let problem = checks[field]?.problem {
                Text(problem).font(.caption).foregroundStyle(Color.brandDestructive)
            }
            status(field)
        }
    }

    @ViewBuilder private func decimalField(_ field: TargetField, _ label: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            DecimalField(label, text: text(field), enabled: !locked(field), error: checks[field]?.problem) { _, _ in }
            status(field)
        }
    }

    private func save() {
        guard canSave else { return }
        pending = true
        errors = [:]
        let toSave = open
        let values = checks
        let repo = scope.vm.repo
        let fid = scope.familyId
        let me = scope.selfId
        let unit = weightUnit
        Task { @MainActor in
            for field in toSave {
                guard let value = values[field]?.value else { continue }
                do {
                    try await boundedFormWrite { try await writeTarget(repo, fid, me, field, value, unit) }
                    settled.insert(field)
                    scope.addRecap(targetRecap(field, value, unit, me))
                } catch {
                    if field == .weight && isChildWeightRefusal(error) {
                        // Not offered for under-adults: say so plainly and carry on.
                        settled.insert(field)
                        notes[field] = CHILD_WEIGHT_NOTE
                    } else {
                        errors[field] = formWriteFailureMessage(error, "Couldn't save this one. Try again.")
                    }
                }
            }
            pending = false
            if errors.isEmpty { scope.onDone() }
        }
    }
}
