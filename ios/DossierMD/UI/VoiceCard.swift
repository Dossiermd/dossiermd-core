import Foundation

// Port of android ui/VoiceCard.kt — the voice confirm card's PURE logic: labels, headlines, the
// editable row model, validation, the apply body and Undo. Pinned by DossierMDTests/
// VoiceCardTests.swift (same vectors as android VoiceCardTest.kt). TWIN: android `ui/VoiceCard.kt`
// ↔ web lib/voiceDraft.ts: dose, selectSupplement, spokenCountNote and rescaleFoodItem.
// ↔ web `web/src/lib/voice.ts` — the kind labels, headlines and copy are VERBATIM across all three.

/// Voice-log labels + confirm-card copy. Twin of web `lib/voice.ts` and android `VoiceLabels`.
enum VoiceLabels {
    // ↔ web IntakeWizard.PrivateCreationNote ↔ Android VoiceLabels.PRIVATE_CREATION
    static let PRIVATE_CREATION = "New items follow this family's privacy setting."
    /// Every kind, in picker order, with its label. `unknown` is never offered in the picker.
    static let KIND_LABELS: [(String, String)] = [
        ("supplement", "Supplement / medication"),
        ("measurement", "Measurement"),
        ("water", "Water"),
        ("sleep", "Sleep"),
        ("dose", "Dose"),
        ("journal", "Mood & journal"),
        ("symptom", "Symptom"),
        ("food", "Food"),
        ("exercise", "Exercise"),
        ("unknown", "Not recognised"),
    ]

    /// The kinds a row can be switched to with the Type picker.
    static let LOGGABLE_KINDS: [String] = KIND_LABELS.map { $0.0 }.filter { $0 != "unknown" }

    static func kindLabel(_ kind: String) -> String {
        KIND_LABELS.first { $0.0 == kind }?.1 ?? "Not recognised"
    }

    static let UNKNOWN_FALLBACK =
        "I didn't catch a loggable action — try rephrasing, e.g. “I took my vitamin D”, " +
        "“weight is 82 kilos”, or “slept 7 hours”."
    static let LOW_CONFIDENCE = "Low confidence — please double-check this."
    static let FOOD_NOT_FOUND = "Not found — remove it, or add it from the food diary"
    static let OFFLINE = "Voice logging needs a connection. You can still log from the quick-log buttons."
    static let NO_ON_DEVICE =
        "Speech recognition on this phone would send your voice to the internet, so it's switched off. " +
        "Type your log instead."
    static let JOURNAL_SAVED = "Added to your journal"
    static let FUTURE_TIME = "That time is in the future."
    static let TOO_FAR_BACK = "Voice can only log things from the last 30 days."
    static let CONFIRM = "Confirm & log"
    static let SAVE_ANYWAY = "Save anyway"

    /// A couple of spoken examples, shown under the type-instead field.
    static let EXAMPLES = "e.g. \"I took my vitamin D\", \"weight is 82 kilos\", \"slept 7 hours\""

    /// The line an `unknown` row shows: the server's own explanation, else the rephrase hint.
    static func unknownText(_ summary: String) -> String {
        let s = summary.trimmingCharacters(in: .whitespacesAndNewlines)
        return s.isEmpty ? UNKNOWN_FALLBACK : s
    }

    /// Whether a row carries the "double-check this" note.
    static func lowConfidence(_ kind: String, _ confidence: Double) -> Bool {
        kind != "unknown" && confidence < 0.6
    }

    /// Minutes → "7h 30m" / "8h" / "45m".
    static func durationText(_ min: Int) -> String {
        let h = min / 60
        let m = min % 60
        if h > 0 && m > 0 { return "\(h)h \(m)m" }
        if h > 0 { return "\(h)h" }
        return "\(m)m"
    }

    /// Metres → "5 km" / "3.1 mi", one decimal at most.
    static func distanceText(_ metres: Double, _ imperial: Bool) -> String {
        let v = metres / (imperial ? METRES_PER_MILE : 1000)
        return "\(trim((v * 10).rounded() / 10)) \(imperial ? "mi" : "km")"
    }

    /// The confirm-card row headline — what WILL be saved, recomputed from the (edited) row.
    static func headline(_ a: VoiceAction, _ imperial: Bool = false) -> String {
        let who = a.member_name
        switch a.kind {
        case "supplement":
            let dose = nonBlank(a.intake_dose).map { " · \($0)" } ?? ""
            return "Log \(nonBlank(a.supplement_name) ?? "a supplement")\(dose) for \(who)"
        case "measurement":
            let label = nonBlank(a.custom_metric) ?? nonBlank(a.metric_type).map(metricLabel) ?? "reading"
            let v = a.value.map(trim) ?? ""
            let value = a.value2.map { "\(v)/\(trim($0))" } ?? v
            let unit = nonBlank(a.unit).map { " \($0)" } ?? ""
            return collapse("Log \(label) \(value)\(unit) for \(who)")
        case "water":
            return collapse("Log \(a.value.map(trim) ?? "") ml of water for \(who)")
        case "sleep":
            return "Log \(durationText(a.duration_min ?? 0)) of sleep for \(who)"
        case "dose":
            let amount = a.dose_amount.map { trim($0) + (nonBlank(a.dose_unit).map { " \($0)" } ?? "") + " " } ?? ""
            return "Log \(amount)\(nonBlank(a.dose_name) ?? "a dose") for \(who)"
        case "journal":
            if let mood = a.mood { return "Log mood \(mood)/5 for \(who)" }
            return "Add a journal note for \(who)"
        case "symptom":
            let label = nonBlank(a.symptom_kind).map(episodeKindLabel) ?? "a symptom"
            return "Log \(label)\(a.severity.map { " · \($0)/10" } ?? "") for \(who)"
        case "food":
            let meal = nonBlank(a.meal) ?? "snack"
            let n = a.food_items.count
            return "Log \(meal.prefix(1).uppercased() + meal.dropFirst()): \(n) \(n == 1 ? "item" : "items") for \(who)"
        case "exercise":
            let activity = activityLabelW(nonBlank(a.activity_type) ?? "other")
            let dist = a.distance_m.map { " · \(distanceText($0, imperial))" } ?? ""
            let mins = a.duration_min.map { " · \($0) min" } ?? ""
            return "Log \(activity)\(dist)\(mins) for \(who)"
        default:
            return unknownText(a.summary)
        }
    }

    /// The primary button: "Save anyway" once a shown soft prompt was acknowledged (the
    /// `softSaveLabel` rule — the first tap only acknowledges), else "Confirm & log".
    static func confirmLabel(_ anyPrompt: Bool, _ acknowledged: Bool) -> String {
        anyPrompt && acknowledged ? SAVE_ANYWAY : CONFIRM
    }

    /// The success line after a batch saves.
    static func savedMessage(_ results: [VoiceApplyOut], _ replay: Bool) -> String {
        if replay { return "Already logged" }
        if !results.isEmpty && results.allSatisfy({ $0.kind == "journal" }) { return JOURNAL_SAVED }
        if results.count == 1 { return results[0].summary }
        return "Logged \(results.count) items"
    }
}

let METRES_PER_MILE = 1609.344

/// The resources whose created rows Undo can delete through their own DELETE (a journal merge is
/// not undoable, so `journal` is deliberately absent).
let VOICE_UNDO_RESOURCES: Set<String> = ["measurements", "supplements", "sleep", "doses", "episodes", "nutrition", "workouts"]

/// (resource, id) of every row a batch created that Undo removes.
func voiceUndoTargets(_ results: [VoiceApplyOut]) -> [(String, String)] {
    results.filter { VOICE_UNDO_RESOURCES.contains($0.resource) }
        .flatMap { r in r.created_ids.map { (r.resource, $0) } }
}

/// A voice request that failed because the server couldn't be reached (a transport failure, not
/// an HTTP answer). Voice needs the server to parse, so this reads as "offline".
func isVoiceOffline(_ e: Error) -> Bool { e is URLError }

private func nonBlank(_ s: String?) -> String? {
    guard let t = s?.trimmingCharacters(in: .whitespacesAndNewlines), !t.isEmpty else { return nil }
    return t
}

private func collapse(_ s: String) -> String {
    s.split(whereSeparator: { $0 == " " || $0 == "\n" || $0 == "\t" }).joined(separator: " ")
}

private func blankToNil(_ s: String) -> String? { nonBlank(s) }

// MARK: - The editable row

/// One food line on the card. `nutrients` nil = NOT FOUND (blocks Confirm while the row is
/// checked); `kcal` edits the stored calories.
struct VoiceFoodDraft: Hashable {
    var name: String
    var quantity: String
    var unit: String
    var kcal: String
    var nutrients: [String: Double?]?
    var confidence: Double?
    /// Last valid quantity the nutrients are scaled to. ↔ web FoodItemDraft ↔ Android VoiceFoodDraft.
    var nutrientQuantity: Double? = nil
}

/// Scale nutrients/kcal while retaining their basis through invalid or incomplete raw text.
/// ↔ web lib/voiceDraft.ts rescaleFoodItem ↔ Android ui/VoiceCard.kt rescaleFoodItem.
func rescaleFoodItem(_ item: VoiceFoodDraft, _ quantity: String) -> VoiceFoodDraft {
    let prev = item.nutrientQuantity ?? parseNumber(item.quantity)
    let next = parseNumber(quantity)
    var result = item
    result.quantity = quantity
    result.nutrientQuantity = prev
    guard let known = item.nutrients, let prev, let next, prev > 0, next > 0 else { return result }
    let factor = next / prev
    let nutrients = known.mapValues { $0.map { $0 * factor } }
    result.nutrientQuantity = next
    result.nutrients = nutrients
    result.kcal = (nutrients["calories"] ?? nil).map { formatDecimalInput(floor($0 + 0.5)) } ?? ""
    return result
}

/// One confirm-card row: a proposed action as the user is editing it. Numbers stay text until
/// save. `date`/`time` blank = now.
struct VoiceDraft: Hashable {
    var key: Int
    var kind: String
    var checked: Bool
    var confidence: Double
    var summary: String
    var memberId: String
    var memberName: String
    var date: String = ""
    var time: String = ""
    var supplementId: String? = nil
    var candidates: [VoiceIntentCandidate] = []
    var supplementName: String = ""
    var dose: String = ""
    var spokenCount: Int? = nil
    var metricType: String = ""
    var customMetric: String = ""
    var value: String = ""
    var value2: String = ""
    var unit: String = ""
    var hours: String = ""
    var minutes: String = ""
    var nightOf: String = ""
    var doseKind: String? = nil
    var doseName: String = ""
    var doseAmount: String = ""
    var doseUnit: String = ""
    var mood: Int? = nil
    var tags: [String] = []
    var journalText: String = ""
    var symptomKind: String = ""
    var severity: Int? = nil
    var ongoing: Bool = true
    var meal: String = "snack"
    var foodItems: [VoiceFoodDraft] = []
    var activityType: String = "other"
    var exerciseMinutes: String = ""
    var distance: String = ""

    var isBp: Bool { kind == "measurement" && metricType == "blood_pressure" }

    /// A supplement row bound to a regimen item stays with its person — that item's id would
    /// 404 for anyone else.
    var personLocked: Bool { kind == "supplement" && supplementId != nil }

    var sleepMinutes: Int {
        voiceSleepMinutes(hours, minutes) ?? 0
    }
}

// Twin: Android VoiceAssistant.kt voiceSleepMinutes; retain the existing rounded-minute wire value.
func voiceSleepMinutes(_ hours: String, _ minutes: String) -> Int? {
    guard let h = hours.isBlank ? 0 : parseNumber(hours), let m = minutes.isBlank ? 0 : parseNumber(minutes),
          h >= 0, m >= 0, m <= 59 else { return nil }
    let total = (h * 60 + m).rounded()
    guard total.isFinite, total >= 1, total <= 2_147_483_647 else { return nil }
    return Int(total)
}

/// The rows for a parse — `actions` (older servers: the top-level single action).
func voiceDrafts(_ out: VoiceIntentOut, zone: TimeZone, today: String, imperial: Bool) -> [VoiceDraft] {
    let actions = out.actions.isEmpty ? [topLevelAction(out)] : out.actions
    return actions.enumerated().map { i, a in voiceDraft(a, key: i, zone: zone, today: today, imperial: imperial) }
}

private func topLevelAction(_ o: VoiceIntentOut) -> VoiceAction {
    VoiceAction(
        kind: o.kind, confidence: o.confidence, summary: o.summary, member_id: o.member_id,
        member_name: o.member_name, reason: o.reason, occurred_at: o.occurred_at,
        supplement_id: o.supplement_id, supplement_name: o.supplement_name, intake_dose: o.intake_dose,
        spoken_count: o.spoken_count, candidates: o.candidates,
        metric_type: o.metric_type, custom_metric: o.custom_metric, value: o.value, value2: o.value2,
        unit: o.unit, duration_min: o.duration_min, night_of: o.night_of, dose_kind: o.dose_kind,
        dose_name: o.dose_name, dose_amount: o.dose_amount, dose_unit: o.dose_unit, mood: o.mood,
        journal_tags: o.journal_tags, journal_text: o.journal_text, symptom_kind: o.symptom_kind,
        severity: o.severity, ongoing: o.ongoing, meal: o.meal, food_items: o.food_items,
        activity_type: o.activity_type, distance_m: o.distance_m
    )
}

private func zonedCalendar(_ zone: TimeZone) -> Calendar {
    var c = Calendar(identifier: .gregorian)
    c.timeZone = zone
    return c
}

/// "YYYY-MM-DD" → (y, m, d), or nil.
private func ymd(_ s: String) -> (Int, Int, Int)? {
    let p = s.trimmingCharacters(in: .whitespaces).split(separator: "-").compactMap { Int($0) }
    guard p.count == 3 else { return nil }
    return (p[0], p[1], p[2])
}

/// "HH:MM" → (h, m), or nil.
private func hm(_ s: String) -> (Int, Int)? {
    let p = s.trimmingCharacters(in: .whitespaces).split(separator: ":").compactMap { Int($0) }
    guard p.count >= 2, (0 ..< 24).contains(p[0]), (0 ..< 60).contains(p[1]) else { return nil }
    return (p[0], p[1])
}

/// "YYYY-MM-DD" `days` before/after `iso` (calendar arithmetic, zone-free).
private func voiceAddDaysIso(_ iso: String, _ days: Int) -> String {
    guard let parts = ymd(iso) else { return iso }
    let (y, m, d) = parts
    let c = zonedCalendar(TimeZone(identifier: "UTC")!)
    guard let date = c.date(from: DateComponents(year: y, month: m, day: d)),
          let moved = c.date(byAdding: .day, value: days, to: date) else { return iso }
    return isoDate(moved, in: TimeZone(identifier: "UTC")!)
}

private let isoInstantOut: ISO8601DateFormatter = {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    return f
}()

private func roundTo2(_ v: Double) -> Double { (v * 100).rounded() / 100 }

/// A proposed action → its editable row, dates shown in `zone` (the account zone).
func voiceDraft(_ a: VoiceAction, key: Int, zone: TimeZone, today: String, imperial: Bool) -> VoiceDraft {
    var date = ""
    var time = ""
    if let iso = a.occurred_at, let ms = isoMillis(iso) {
        let at = Date(timeIntervalSince1970: Double(ms) / 1000)
        date = isoDate(at, in: zone)
        let c = zonedCalendar(zone).dateComponents([.hour, .minute], from: at)
        time = String(format: "%02d:%02d", c.hour ?? 0, c.minute ?? 0)
    }
    let water = a.kind == "water"
    let duration = a.duration_min
    return VoiceDraft(
        key: key,
        kind: a.kind,
        checked: a.kind != "unknown",
        confidence: a.confidence,
        summary: a.summary,
        memberId: a.member_id,
        memberName: a.member_name,
        date: date,
        time: time,
        supplementId: a.supplement_id ?? a.candidates.first?.supplement_id,
        candidates: a.candidates,
        supplementName: a.supplement_name ?? "",
        dose: a.intake_dose ?? "",
        spokenCount: a.spoken_count,
        metricType: a.metric_type ?? (water ? "other" : ""),
        customMetric: a.custom_metric ?? (water ? "hydration" : ""),
        value: a.value.map { formatDecimalInput($0) } ?? "",
        value2: a.value2.map { formatDecimalInput($0) } ?? "",
        unit: a.unit ?? (water ? "ml" : ""),
        hours: a.kind == "sleep" ? duration.map { String($0 / 60) } ?? "" : "",
        minutes: a.kind == "sleep" ? duration.map { String($0 % 60) } ?? "" : "",
        nightOf: a.kind == "sleep" ? (a.night_of ?? voiceAddDaysIso(today, -1)) : "",
        doseKind: a.dose_kind,
        doseName: a.dose_name ?? "",
        doseAmount: a.dose_amount.map { formatDecimalInput($0) } ?? "",
        doseUnit: a.dose_unit ?? "",
        mood: a.mood,
        tags: a.journal_tags,
        journalText: a.journal_text ?? "",
        symptomKind: a.symptom_kind ?? "",
        severity: a.severity,
        ongoing: a.ongoing ?? true,
        meal: a.meal ?? "snack",
        foodItems: a.food_items.map(foodDraft),
        activityType: a.activity_type ?? "other",
        exerciseMinutes: a.kind == "exercise" ? duration.map { String($0) } ?? "" : "",
        distance: a.distance_m.map { formatDecimalInput(roundTo2($0 / (imperial ? METRES_PER_MILE : 1000))) } ?? ""
    )
}

private func foodDraft(_ i: VoiceFoodItem) -> VoiceFoodDraft {
    let kcal: Double?? = i.nutrients?["calories"]
    return VoiceFoodDraft(
        name: i.name,
        quantity: formatDecimalInput(i.quantity ?? 1),
        unit: i.serving_unit ?? "",
        kcal: (kcal ?? nil).map { formatDecimalInput(roundTo2($0)) } ?? "",
        nutrients: i.nutrients,
        confidence: i.confidence
    )
}

/// Dose-field limit. ↔ Android ui/VoiceCard.kt clampDose; web VoiceReviewCard maxLength.
func clampDose(_ s: String) -> String { String(s.prefix(120)) }

/// ↔ web lib/voiceDraft.ts spokenCountNote ↔ Android ui/VoiceCard.kt spokenCountNote
func spokenCountNote(_ n: Int?) -> String? {
    guard let n, n >= 2 else { return nil }
    let count = n == 2 ? "two" : n == 3 ? "three" : String(n)
    let repeatText = n == 2 ? "if you took both" : "for each one you took"
    return "You said \(count) — this logs one dose. Log it again \(repeatText)."
}

extension VoiceDraft {
    /// ↔ web lib/voiceDraft.ts selectSupplement ↔ Android ui/VoiceCard.kt selectSupplement
    func selectSupplement(_ id: String) -> VoiceDraft {
        var d = self
        d.supplementId = id
        d.dose = candidates.first { $0.supplement_id == id }?.intake_dose ?? ""
        return d
    }

    /// The Type picker: switch a misheard kind. Keeps the person and the time; every kind field
    /// starts blank (with the kind's own defaults). A manual choice needs no low-confidence note.
    func withKind(_ kind: String, today: String) -> VoiceDraft {
        let water = kind == "water"
        return VoiceDraft(
            key: key,
            kind: kind,
            checked: kind != "unknown",
            confidence: 1.0,
            summary: "",
            memberId: memberId,
            memberName: memberName,
            date: date,
            time: time,
            metricType: water ? "other" : "",
            customMetric: water ? "hydration" : "",
            unit: water ? "ml" : "",
            nightOf: kind == "sleep" ? voiceAddDaysIso(today, -1) : ""
        )
    }

    /// The row as the action it will save — what the headline describes.
    func toAction(_ imperial: Bool) -> VoiceAction {
        let custom = metricType == "other"
        var duration: Int? = nil
        if kind == "sleep" { duration = sleepMinutes }
        if kind == "exercise" { duration = Int(exerciseMinutes.trimmingCharacters(in: .whitespaces)) }
        return VoiceAction(
            kind: kind,
            confidence: confidence,
            summary: summary,
            member_id: memberId,
            member_name: memberName,
            supplement_name: candidates.first { $0.supplement_id == supplementId }?.name ?? blankToNil(supplementName),
            intake_dose: kind == "supplement" ? blankToNil(dose) : nil,
            metric_type: metricType.isEmpty ? nil : metricType,
            custom_metric: custom ? blankToNil(customMetric) : nil,
            value: parseNumber(value),
            value2: isBp ? parseNumber(value2) : nil,
            unit: blankToNil(unit),
            duration_min: duration,
            dose_name: blankToNil(doseName),
            dose_amount: parseNumber(doseAmount),
            dose_unit: blankToNil(doseUnit),
            mood: mood,
            symptom_kind: blankToNil(symptomKind),
            severity: severity,
            meal: meal,
            food_items: foodItems.map { VoiceFoodItem(name: $0.name) },
            activity_type: activityType,
            distance_m: distanceMetres(imperial)
        )
    }

    /// The typed distance (km or mi, per the unit system) in metres; nil when blank.
    func distanceMetres(_ imperial: Bool) -> Double? {
        parseNumber(distance).map { $0 * (imperial ? METRES_PER_MILE : 1000) }
    }

    /// TWIN: web voiceDraft.draftProblems ↔ Android VoiceCard.measurementProblem.
    func measurementProblem() -> String? {
        guard kind == "measurement", !metricType.isEmpty else { return nil }
        return measurementDraftError(metricType, value, isBp ? value2 : nil, unit)?.message
    }

    /// Blank means the usual dose. TWIN: web voiceDraft.doseAmountProblem ↔ Android VoiceDraft.doseAmountProblem.
    func doseAmountProblem() -> String? {
        guard blankToNil(doseAmount) != nil else { return nil }
        guard let amount = parseNumber(doseAmount) else { return DECIMAL_HINT }
        return amount <= 0 ? "Enter a positive amount." : nil
    }

    /// Whether the row has everything its kind needs. An unknown row is never loggable.
    func valid() -> Bool {
        switch kind {
        case "supplement":
            return supplementId != nil || blankToNil(supplementName) != nil
        case "measurement":
            return !metricType.isEmpty && parseNumber(value) != nil
                && (metricType != "other" || blankToNil(customMetric) != nil)
                && (!isBp || parseNumber(value2) != nil)
                && measurementProblem() == nil
        case "water":
            return (parseNumber(value) ?? 0) > 0
        case "sleep":
            return voiceSleepMinutes(hours, minutes) != nil && blankToNil(nightOf) != nil
        case "dose":
            return blankToNil(doseName) != nil && doseAmountProblem() == nil
        case "journal":
            return mood != nil || blankToNil(journalText) != nil || !tags.isEmpty
        case "symptom":
            return blankToNil(symptomKind) != nil
        case "food":
            return !foodItems.isEmpty && foodItems.allSatisfy { $0.nutrients != nil && blankToNil($0.name) != nil && (parseNumber($0.quantity) ?? 0) > 0 && (blankToNil($0.kcal) == nil || parseNumber($0.kcal) != nil) }
        case "exercise":
            return (blankToNil(distance) == nil || parseNumber(distance).map { $0 > 0 } == true)
                && ((Int(exerciseMinutes.trimmingCharacters(in: .whitespaces)) ?? 0) > 0 || (parseNumber(distance) ?? 0) > 0)
        default:
            return false
        }
    }

    /// When the row happened, as an ISO instant; nil = now. A date without a time is midday that
    /// day (today: now); a time without a date is today. Sleep is dated by `nightOf`.
    func occurredAtIso(_ zone: TimeZone, _ nowMs: Int64) -> String? {
        if kind == "sleep" { return nil }
        return occurredInstant(zone, nowMs).map { isoInstantOut.string(from: $0) }
    }

    private func occurredInstant(_ zone: TimeZone, _ nowMs: Int64) -> Date? {
        let d = date.trimmingCharacters(in: .whitespaces)
        let t = time.trimmingCharacters(in: .whitespaces)
        if d.isEmpty && t.isEmpty { return nil }
        let today = isoDate(Date(timeIntervalSince1970: Double(nowMs) / 1000), in: zone)
        let day = d.isEmpty ? today : d
        guard let parts = ymd(day) else { return nil }
        let (y, m, dd) = parts
        var hour = 12
        var minute = 0
        if !t.isEmpty {
            guard let clock = hm(t) else { return nil }
            let (h, mi) = clock
            hour = h
            minute = mi
        } else if day == today {
            return nil
        }
        return zonedCalendar(zone).date(from: DateComponents(year: y, month: m, day: dd, hour: hour, minute: minute))
    }

    /// Why the row's date/time can't be saved, or nil. Checked BEFORE calling the server, which
    /// rejects a future time and anything more than 30 days back.
    func whenError(_ zone: TimeZone, _ nowMs: Int64) -> String? {
        let now = Date(timeIntervalSince1970: Double(nowMs) / 1000)
        if kind == "sleep" {
            guard ymd(nightOf) != nil else { return nil }
            let today = isoDate(now, in: zone)
            let night = nightOf.trimmingCharacters(in: .whitespaces)
            if night > today { return VoiceLabels.FUTURE_TIME }
            if night < voiceAddDaysIso(today, -30) { return VoiceLabels.TOO_FAR_BACK }
            return nil
        }
        guard let at = occurredInstant(zone, nowMs) else { return nil }
        if at > now { return VoiceLabels.FUTURE_TIME }
        if at < now.addingTimeInterval(-30 * 86_400) { return VoiceLabels.TOO_FAR_BACK }
        return nil
    }

    /// A measurement row's soft confirm (swapped BP, big jump / unit slip), or nil — the SAME
    /// twins the log dialogs run (`measurementSoftPrompt`). `prev` is the series' newest reading.
    func softPrompt(_ prev: MeasurementOut?, _ zone: TimeZone, _ nowMs: Int64) -> String? {
        guard kind == "measurement", !metricType.isEmpty, measurementProblem() == nil else { return nil }
        let atMs = occurredInstant(zone, nowMs).map { Int64(($0.timeIntervalSince1970 * 1000).rounded()) } ?? nowMs
        return measurementSoftPrompt(
            metricType, parseNumber(value), isBp ? parseNumber(value2) : nil, unit, prev, atMs, value
        )
    }

    /// The confirmed row → the apply body. `tz` is the zone name sent on the parse too.
    func toApplyRequest(_ zone: TimeZone, _ tz: String, _ nowMs: Int64, _ imperial: Bool) -> VoiceApplyRequest {
        var body = VoiceApplyRequest(
            kind: kind, member_id: memberId, occurred_at: occurredAtIso(zone, nowMs), tz: tz
        )
        switch kind {
        case "supplement":
            body.supplement_id = supplementId
            body.intake_dose = blankToNil(dose)
            body.supplement_name = supplementId == nil ? blankToNil(supplementName) : nil
        case "measurement", "water":
            body.metric_type = metricType
            body.custom_metric = metricType == "other" ? blankToNil(customMetric) : nil
            body.value = parseNumber(value)
            body.value2 = isBp ? parseNumber(value2) : nil
            body.unit = blankToNil(unit)
        case "sleep":
            body.duration_min = sleepMinutes
            body.night_of = nightOf.trimmingCharacters(in: .whitespaces)
        case "dose":
            body.dose_kind = doseKind
            body.dose_name = doseName.trimmingCharacters(in: .whitespaces)
            body.dose_amount = parseNumber(doseAmount)
            body.dose_unit = blankToNil(doseUnit)
        case "journal":
            body.mood = mood
            body.journal_tags = tags
            body.journal_text = blankToNil(journalText)
        case "symptom":
            body.symptom_kind = symptomKind.trimmingCharacters(in: .whitespaces)
            body.severity = severity
            body.ongoing = ongoing
        case "food":
            body.meal = meal
            body.food_items = foodItems.compactMap { $0.toItemIn() }
        case "exercise":
            body.activity_type = activityType
            body.duration_min = Int(exerciseMinutes.trimmingCharacters(in: .whitespaces))
            body.distance_m = distanceMetres(imperial)
        default:
            break
        }
        return body
    }
}

/// A dictated note that could not be sealed. Nothing was sent; the copy is `JOURNAL_KEY_LOCKED`.
/// TWIN: Android ui/VoiceCard.kt `JournalKeyLockedException`.
struct JournalKeyLocked: Error {}

/// An instant as the ISO string the apply body carries.
func voiceInstantIso(_ ms: Int64) -> String {
    isoInstantOut.string(from: Date(timeIntervalSince1970: Double(ms) / 1000))
}

/// Whose key seals this row's dictated note, or nil when it is not sealed: `journalSealAuthor`
/// (Screens/JournalScreen.swift) for the row's person. A person the roster has not resolved is
/// treated as sealed when the row is for the user's own record, so the note cannot go in plain.
func voiceJournalSealAuthor(_ draft: VoiceDraft, members: [MemberDto], userId: String, selfMemberId: String?) -> String? {
    if let member = members.first(where: { $0.id == draft.memberId }) { return journalSealAuthor(member, userId) }
    return draft.memberId == selfMemberId ? userId : nil
}

extension VoiceDraft {
    /// The calendar day a journal row lands on: its own date and time, else now, in the parse's zone.
    /// TWIN: Android ui/VoiceCard.kt `journalDayIso`.
    func journalDayIso(_ zone: TimeZone, _ nowMs: Int64) -> String {
        isoDate(occurredInstant(zone, nowMs) ?? Date(timeIntervalSince1970: Double(nowMs) / 1000), in: zone)
    }
}

/// The day's prose with a dictated note added, joined the way the server joins unsealed prose.
/// TWIN: Android ui/VoiceCard.kt `joinedJournalText`.
func joinedJournalText(_ dayText: String, _ note: String) -> String {
    let held = dayText.trimmingCharacters(in: .whitespacesAndNewlines)
    let added = note.trimmingCharacters(in: .whitespacesAndNewlines)
    return held.isEmpty ? added : "\(held)\n\n\(added)"
}

extension VoiceApplyRequest {
    /// Whether this row's note must leave sealed under `sealAuthorUserId`'s journal key.
    /// TWIN: Android ui/VoiceCard.kt `needsJournalSeal`.
    func needsJournalSeal(_ sealAuthorUserId: String?) -> Bool {
        kind == "journal" && sealAuthorUserId != nil
            && !(journal_text ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && (encrypted_text ?? "").isEmpty
    }

    /// A dictated journal note is sealed exactly as a typed one is (`JournalScreen.save`): for
    /// `sealAuthorUserId`'s own unshared journal the text leaves as `encrypted_text`, under the
    /// same key and authenticated data, and `journal_text` is left out. With the journal key
    /// unavailable it throws `JournalKeyLocked` and the text is never sent in plain.
    /// `occurredAtIso` pins the day the server files it under to the day it was sealed for.
    ///
    /// The server cannot append to sealed prose: a sealed request REPLACES the day's prose. So the
    /// request carries the day's WHOLE text, `dayText` (what the day already holds) with the note
    /// added, bound to `entryId` once the day has an entry. `sealDictatedNotes` supplies both.
    /// Mood and tags carry no prose and are untouched.
    /// TWIN: Android ui/VoiceCard.kt `sealedJournal` ↔ web lib/api.ts `sealVoiceJournalAction`.
    func sealedJournal(
        familyId: String,
        sealAuthorUserId: String?,
        entryDayIso: String,
        occurredAtIso: String,
        dayText: String = "",
        entryId: String? = nil,
        seal: (_ authorUserId: String, _ entryDayIso: String, _ text: String, _ familyId: String, _ entryId: String?) -> String? = { author, day, text, family, entry in
            VaultCustody.encryptJournalText(authorUserId: author, entryDateIso: day, plaintext: text, familyId: family, entryId: entry)
        }
    ) throws -> VoiceApplyRequest {
        guard let author = sealAuthorUserId, needsJournalSeal(author) else { return self }
        let whole = joinedJournalText(dayText, journal_text ?? "")
        guard let sealed = seal(author, entryDayIso, whole, familyId, entryId) else { throw JournalKeyLocked() }
        var out = self
        out.journal_text = nil
        out.encrypted_text = sealed
        out.occurred_at = occurred_at ?? occurredAtIso
        return out
    }
}

/// What the voice card says when the day's journal could not be read or opened: sending the
/// note alone would replace what the day already holds. Nothing was sent.
/// TWIN: Android ui/VoiceCard.kt `VOICE_JOURNAL_DAY_UNREAD` — byte-identical.
let VOICE_JOURNAL_DAY_UNREAD = "Couldn't open that day's journal, so your note wasn't added. Try again."

/// The day changed between reading it and saving the note onto it.
/// TWIN: web components/VoiceAssistantDialog.tsx ↔ Android ui/VoiceCard.kt.
let VOICE_JOURNAL_DAY_CHANGED = "The journal entry changed on another device. Nothing was saved."

/// The day a dictated note belongs to could not be read or opened; the copy is
/// `VOICE_JOURNAL_DAY_UNREAD`. TWIN: Android ui/VoiceCard.kt `JournalDayUnreadException`.
struct JournalDayUnread: Error {}

/// Seal every dictated note bound for a private journal: `sealAuthors` names whose key per row
/// (`voiceJournalSealAuthor`) and `entryDays` the day each row lands on. For each such row the
/// day's entry is read LIVE (`dayEntry`) and opened, so the sealed request carries the day's whole
/// prose (`sealedJournal`); two notes for one day build on each other. A missing key throws
/// `JournalKeyLocked`; a day that cannot be read or opened throws `JournalDayUnread`, or
/// `LocalWriteRefusal` when trying again can't help. Either way
/// nothing is sent, and rows with nothing to seal pass through untouched (a mood-only row keeps
/// the day's prose on the server).
/// TWIN: Android ui/VoiceCard.kt `sealDictatedNotes` ↔ web lib/api.ts `sealVoiceJournalAction`.
func sealDictatedNotes(
    _ requests: [VoiceApplyRequest],
    sealAuthors: [String?],
    entryDays: [String],
    familyId: String,
    occurredAtIso: String,
    hasKey: (String) -> Bool = { VaultCustody.hasJournalKey($0) },
    dayEntry: (_ memberId: String, _ dayIso: String) async throws -> JournalEntryOut?
) async throws -> [VoiceApplyRequest] {
    // "person|day" -> the prose that day holds so far, its entry id and that entry's revision.
    var held: [String: (text: String, entryId: String?, revision: String?)] = [:]
    var out: [VoiceApplyRequest] = []
    for (index, request) in requests.enumerated() {
        guard let author = sealAuthors[index], request.needsJournalSeal(author) else {
            out.append(request)
            continue
        }
        guard hasKey(author) else { throw JournalKeyLocked() }
        let day = entryDays[index]
        let slot = "\(request.member_id)|\(day)"
        let before: (text: String, entryId: String?, revision: String?)
        if let known = held[slot] {
            before = known
        } else {
            let read: JournalEntryOut?
            do {
                read = try await dayEntry(request.member_id, day)
            } catch is CancellationError {
                throw CancellationError()
            } catch {
                throw JournalDayUnread()
            }
            let entry = read.map { VaultCustody.decryptJournalEntry($0, familyId: familyId) }
            // Still sealed after opening: this device cannot read it, so it must not replace it.
            if let entry, entry.isLocked { throw JournalDayUnread() }
            // It can't be opened, so it reads as empty: the note would replace it unseen.
            if entry?.unreadable != nil { throw LocalWriteRefusal(message: JournalUnreadableCopy.REFUSED) }
            before = (text: entry?.text ?? "", entryId: entry?.id, revision: entry?.updated_at)
        }
        held[slot] = (text: joinedJournalText(before.text, request.journal_text ?? ""), entryId: before.entryId, revision: before.revision)
        var sealed = try request.sealedJournal(
            familyId: familyId, sealAuthorUserId: author, entryDayIso: day, occurredAtIso: occurredAtIso,
            dayText: before.text, entryId: before.entryId
        )
        sealed.journal_expected_updated_at = before.revision
        out.append(sealed)
    }
    return out
}

private extension VoiceFoodDraft {
    /// A found food line → its confirmed body: only KNOWN nutrient values ride (the server's
    /// `Nutrients` rejects null), and an edited kcal replaces the stored calories.
    func toItemIn() -> VoiceFoodItemIn? {
        guard let known = nutrients else { return nil }
        var values: [String: Double] = [:]
        for (k, v) in known { if let v { values[k] = v } }
        if let k = parseNumber(kcal) { values["calories"] = k }
        let q = parseNumber(quantity).flatMap { $0 > 0 ? $0 : nil } ?? 1
        return VoiceFoodItemIn(
            name: name.trimmingCharacters(in: .whitespaces),
            quantity: q,
            serving_unit: blankToNil(unit),
            nutrients: values,
            confidence: confidence
        )
    }
}
