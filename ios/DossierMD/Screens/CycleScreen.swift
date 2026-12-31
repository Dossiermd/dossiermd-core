import HealthKit
import SwiftUI

// Port of android ui/CycleScreen.kt — keep in lockstep (see ios/PORTING.md).

// ===========================================================================
// Menstrual-cycle labels + analytics.
//
// TWIN: this ports web/src/lib/cycle.ts byte-for-byte in logic — the cycle/period
// lengths, current phase, and next-period / fertile-window predictions are all
// derived CLIENT-SIDE from the decrypted daily logs (the server never reads flow).
// Change both files together (CLAUDE.md "shared client logic twins" rule).
// ===========================================================================

let FLOW_OPTIONS = ["spotting", "light", "medium", "heavy"]

let FLOW_LABEL: [String: String] = [
    "spotting": "Spotting",
    "light": "Light",
    "medium": "Medium",
    "heavy": "Heavy",
]

/// Intensity rank (for colour scaling); spotting < light < medium < heavy.
let FLOW_RANK: [String: Int] = ["spotting": 1, "light": 2, "medium": 3, "heavy": 4]

let COMMON_SYMPTOMS = [
    "cramps", "headache", "bloating", "tender breasts", "fatigue", "acne",
    "backache", "nausea", "cravings", "insomnia", "diarrhea", "constipation",
    // Perimenopause-relevant symptoms (cycles often turn irregular in the 40s).
    "hot flashes", "night sweats", "mood swings", "low libido", "dizziness",
]

// --- Fertility-awareness fields (TTC + ovulation confirmation) ---------------
// CYCLE_ prefix on the options list: even file-private, a same-name top-level `let` collides
// with ExerciseCards.swift's internal ACTIVITY_OPTIONS (variables don't overload). The names
// still mirror the cycle.ts twin (MUCUS_OPTIONS/MUCUS_LABEL, ACTIVITY_OPTIONS/ACTIVITY_LABEL).
private let MUCUS_OPTIONS = ["dry", "sticky", "creamy", "eggwhite", "watery"]
private let MUCUS_LABEL: [String: String] = [
    "dry": "Dry",
    "sticky": "Sticky",
    "creamy": "Creamy",
    "eggwhite": "Egg-white",
    "watery": "Watery",
]
private let CYCLE_ACTIVITY_OPTIONS = ["none", "protected", "unprotected"]
private let ACTIVITY_LABEL: [String: String] = [
    "none": "None",
    "protected": "Protected",
    "unprotected": "Unprotected",
]

let COMMON_MOODS = [
    "happy", "calm", "energetic", "irritable", "anxious", "sad", "tired",
]

enum Phase: String, Hashable {
    case MENSTRUAL, FOLLICULAR, FERTILE, LUTEAL, LATE, PREGNANCY, POSTPARTUM, UNKNOWN

    /// Kotlin enum `.name` parity (the TwinLogicTests assert on it).
    var name: String { rawValue }
}

/// Options that steer prediction (twin: web cycle.ts CycleOptions): an active pregnancy suspends
/// period/fertile predictions, and user-declared expected lengths seed predictions before enough
/// cycles are logged to measure the real averages.
struct CycleOptions {
    var pregnant: Bool = false
    var expectedCycleLength: Int? = nil
    var expectedPeriodLength: Int? = nil
    /// True after a pregnancy ends and before the first period back — suspends predictions
    /// rather than rolling a stale pre-pregnancy period start forward.
    var postpartum: Bool = false
    /// ISO date the pregnancy ended. A period logged after it means cycles have resumed, so the
    /// postpartum suspension lifts on its own.
    var postpartumSince: String? = nil
    /// True when the person uses contraception that suppresses ovulation (continuous pill, IUD,
    /// implant). Periods are still predicted; the fertile window is not drawn. User-declared —
    /// never inferred from a medication name.
    var suppressesOvulation: Bool = false
}

let PHASE_LABEL: [Phase: String] = [
    .MENSTRUAL: "Period",
    .FOLLICULAR: "Follicular",
    .FERTILE: "Fertile window",
    .LUTEAL: "Luteal",
    .LATE: "Late",
    .PREGNANCY: "Pregnant",
    .POSTPARTUM: "Postpartum",
    .UNKNOWN: "—",
]

struct CycleStats {
    let loggedDays: Int
    let completedCycles: Int
    let avgCycleLength: Int?
    let avgPeriodLength: Int?
    // The length every phase and prediction uses: measured, else declared, else 28 days.
    let cycleLength: Int
    let cycleLengthRange: (Int, Int)?
    let regularity: String // "regular" | "irregular" | "unknown"
    let lastPeriodStart: String?
    let periodStarts: [String]
    let currentCycleDay: Int?
    let phase: Phase
    let nextPeriod: String?
    // Confidence window for the next period (ISO earliest..latest), widened by how much the
    // user's cycle length varies — so an irregular cycle shows a range, not a false-precise day.
    let nextPeriodRange: (String, String)?
    let daysUntilNextPeriod: Int?
    // Days past the predicted date when the period is overdue beyond the confidence window,
    // else null. Non-null implies `phase == .LATE`.
    let daysLate: Int?
    let ovulation: String?
    // The day ovulation was OBSERVED to have happened (a sustained BBT rise or a positive LH
    // test), or null when neither signal is present. `ovulation` prefers this over the
    // forecast-derived estimate.
    let ovulationConfirmed: String?
    // Which signal confirmed it, for labelling ("confirmed" vs "est."): "bbt" | "lh" | null.
    let ovulationSource: String?
    let fertileWindow: (String, String)?
    // The person's contraception stops ovulation: no day of theirs, past ones included, is fertile.
    let suppressesOvulation: Bool
    let predictionIsEstimate: Bool
    // Spread of observed cycle lengths in days (max−min); drives the confidence range.
    let cycleVariability: Int?
    // A plain-language note when cycles are irregular. Null when regular/unknown.
    let insight: String?
}

// --- date helpers (treat the YYYY-MM-DD as a calendar day, TZ-safe) ----------
func addDaysIso(_ iso: String, _ n: Int) -> String {
    LocalDate.parse(iso)?.plusDays(n).description ?? iso
}

/// daysBetween(a, b) = a − b in whole days (matches web cycle.ts).
func daysBetween(_ aIso: String, _ bIso: String) -> Int {
    guard let a = LocalDate.parse(aIso), let b = LocalDate.parse(bIso) else { return 0 }
    return a.toEpochDay - b.toEpochDay
}

func cycleTodayIso() -> String { LocalDate.now().description }

private let DEFAULT_CYCLE = 28
private let LUTEAL = 14 // ovulation ≈ next period − 14 days
private let FERTILE_BEFORE = 5 // fertile window opens ~5 days before ovulation (sperm survival)
private let FERTILE_AFTER = 1 // …and closes ~1 day after it (the egg stays viable ~24h)
// Ovulation confirmation from a biphasic BBT chart: N high readings above the mean of the
// preceding M, by at least this many °C. Values are stored canonically in °C.
private let BBT_BASELINE_DAYS = 6
private let BBT_HIGH_DAYS = 3
private let BBT_SHIFT_C = 0.2
private let LH_SURGE_TO_OVULATION = 1 // a positive LH test precedes ovulation by ~a day
// How far past the predicted date a period is simply "late" rather than a missed log. Scaled by
// the user's own variability, then floored so a very regular cycle still gets a day's grace.
private let LATE_GRACE_DAYS = 1

/// Java `Math.round` parity (half-up) — matches the Kotlin/web twins.
private func mathRound(_ v: Double) -> Double { (v + 0.5).rounded(.down) }

private func cycleMean(_ xs: [Double]) -> Double {
    xs.reduce(0, +) / Double(xs.count)
}

/// The days with a flow, and one or two damaged days between two of them: what such a day said is
/// unknown, and read as "no bleeding" it would split one period in two. A longer gap may be the time
/// between two periods.
/// TWIN: web `lib/cycle.ts` / Android `ui/CycleScreen.kt` `bleedingDays`, server
/// `app/services/cycle.py` `bleeding_days`.
func bleedingDays(_ logs: [CycleLogOut]) -> Set<String> {
    var bleeding = Set(logs.filter { !($0.flow ?? "").isEmpty }.map { $0.logged_on })
    let unreadable = Set(logs.filter { $0.unreadable != nil }.map { $0.logged_on })
    for day in unreadable.sorted() {
        let next = addDaysIso(day, 1)
        let gap = unreadable.contains(next) ? [day, next] : [day]
        if bleeding.contains(addDaysIso(day, -1)) && bleeding.contains(addDaysIso(gap[gap.count - 1], 1)) { bleeding.formUnion(gap) }
    }
    return bleeding
}

/// Period starts = a bleeding day whose previous calendar day had no bleeding — but spotting
/// alone doesn't open a period. Ovulation spotting, implantation spotting and breakthrough
/// bleeding on contraception each forge a false cycle start, which shortens the measured
/// average, widens the range, and can flip the regularity verdict to "irregular". A start must
/// reach `light` (FLOW_RANK >= 2), or be the first day of a run that does.
func detectPeriodStarts(_ logs: [CycleLogOut]) -> [String] {
    let bleeding = bleedingDays(logs)
    let strong = Set(
        logs.filter { (FLOW_RANK[$0.flow ?? ""] ?? 0) >= (FLOW_RANK["light"] ?? 2) }
            .map { $0.logged_on }
    )
    let unreadable = Set(logs.filter { $0.unreadable != nil }.map { $0.logged_on })
    func nextOpen(_ day: String) -> String {
        var next = addDaysIso(day, 1)
        while unreadable.contains(next) && bleeding.contains(next) { next = addDaysIso(next, 1) }
        return next
    }
    let days = bleeding.sorted()
    return days.filter {
        !bleeding.contains(addDaysIso($0, -1)) && (strong.contains($0) || strong.contains(nextOpen($0)))
    }
}

/// The day a sustained BBT rise confirms ovulation already happened, or null.
///
/// The classic fertility-awareness rule: three consecutive readings above the mean of the six
/// before them by at least `BBT_SHIFT_C`. Ovulation is the day BEFORE the first high reading.
/// This is a confirmation, never a prediction — the shift only shows up after the fact.
func confirmOvulationFromBbt(_ logs: [CycleLogOut], _ since: String?) -> String? {
    let temps = logs
        .filter { $0.bbt != nil && (since == nil || $0.logged_on >= since!) }
        .sorted { $0.logged_on < $1.logged_on }
    var i = BBT_BASELINE_DAYS
    while i + BBT_HIGH_DAYS <= temps.count {
        let baseline = temps[(i - BBT_BASELINE_DAYS)..<i].map { $0.bbt! }
        let highs = temps[i..<(i + BBT_HIGH_DAYS)].map { $0.bbt! }
        let threshold = cycleMean(baseline) + BBT_SHIFT_C
        if highs.allSatisfy({ $0 >= threshold }) { return addDaysIso(temps[i].logged_on, -1) }
        i += 1
    }
    return nil
}

/// The day a positive LH (ovulation) test implies ovulation, or null. A surge precedes
/// ovulation by roughly a day.
func confirmOvulationFromLh(_ logs: [CycleLogOut], _ since: String?) -> String? {
    let positives = logs
        .filter { $0.lh_test == "positive" && (since == nil || $0.logged_on >= since!) }
        .map { $0.logged_on }
        .sorted()
    guard let last = positives.last else { return nil }
    return addDaysIso(last, LH_SURGE_TO_OVULATION)
}

private func periodLengthFrom(_ start: String, _ bleeding: Set<String>) -> Int {
    var n = 0
    var cur = start
    while bleeding.contains(cur) {
        n += 1
        cur = addDaysIso(cur, 1)
    }
    return n
}

func analyzeCycles(
    _ logs: [CycleLogOut],
    _ today: String = cycleTodayIso(),
    _ opts: CycleOptions = CycleOptions()
) -> CycleStats {
    let bleeding = bleedingDays(logs)
    let starts = detectPeriodStarts(logs)

    var cycleLengths: [Int] = []
    if starts.count >= 2 {
        for i in 1..<starts.count { cycleLengths.append(daysBetween(starts[i], starts[i - 1])) }
    }
    // Period lengths for completed periods (exclude an in-progress current period).
    let periodLengths = starts.map { periodLengthFrom($0, bleeding) }.filter { $0 > 0 }

    let avgCycleLength: Int? = cycleLengths.isEmpty
        ? nil
        : Int(mathRound(Double(cycleLengths.reduce(0, +)) / Double(cycleLengths.count)))
    let avgPeriodLength: Int? = periodLengths.isEmpty
        ? nil
        : Int(mathRound(Double(periodLengths.reduce(0, +)) / Double(periodLengths.count)))
    let cycleLengthRange: (Int, Int)? = cycleLengths.isEmpty
        ? nil
        : (cycleLengths.min()!, cycleLengths.max()!)
    let regularity: String
    if cycleLengths.count < 2 {
        regularity = "unknown"
    } else if let r = cycleLengthRange, r.1 - r.0 <= 7 {
        regularity = "regular"
    } else {
        regularity = "irregular"
    }

    let lastPeriodStart = starts.last
    // Prefer the measured average; fall back to the user's declared expected length (predictions
    // from cycle 1), then the population default only if neither exists.
    let cycleLen = avgCycleLength ?? opts.expectedCycleLength ?? DEFAULT_CYCLE
    let predictionIsEstimate = avgCycleLength == nil

    // Confidence margin: half the observed spread of cycle lengths, clamped to 1–7 days, so an
    // irregular cycle yields a wider window rather than a false-precise single day.
    let cycleVariability = cycleLengthRange.map { $0.1 - $0.0 }
    let margin: Int = cycleVariability.map { min(max(Int(mathRound(Double($0) / 2.0)), 1), 7) } ?? 2

    var currentCycleDay: Int? = nil
    var nextPeriod: String? = nil
    var nextPeriodRange: (String, String)? = nil
    var ovulation: String? = nil
    var fertileWindow: (String, String)? = nil
    var phase = Phase.UNKNOWN
    var daysUntilNextPeriod: Int? = nil
    var daysLate: Int? = nil
    var ovulationConfirmed: String? = nil
    var ovulationSource: String? = nil

    // Postpartum: cycles have not restarted yet, so the pre-pregnancy period start is stale by
    // most of a year. Rolling it forward would show a confident cycle day, phase and fertile
    // window derived from nothing — the same trap pregnancy already avoids.
    let postpartum: Bool = {
        guard opts.postpartum else { return false }
        guard let last = lastPeriodStart, let since = opts.postpartumSince else { return true }
        return last < since
    }()

    if opts.pregnant {
        // An active pregnancy suspends the whole cycle: no next period, ovulation or fertile
        // window to predict. Historical stats above still stand.
        phase = .PREGNANCY
    } else if postpartum {
        phase = .POSTPARTUM
    } else if let lastPeriodStart {
        currentCycleDay = daysBetween(today, lastPeriodStart) + 1
        let np = addDaysIso(lastPeriodStart, cycleLen)
        // Past the prediction? Say so. Rolling silently forward hid one of the highest-salience
        // events in cycle tracking — for conception, contraception failure and perimenopause alike.
        let overdueBy = -daysBetween(np, today)
        let grace = max(LATE_GRACE_DAYS, margin)
        if overdueBy > grace { daysLate = overdueBy }
        nextPeriod = np
        nextPeriodRange = (addDaysIso(np, -margin), addDaysIso(np, margin))
        daysUntilNextPeriod = daysBetween(np, today)

        // Ovulation: prefer what was OBSERVED this cycle over the forecast-derived estimate.
        let fromBbt = confirmOvulationFromBbt(logs, lastPeriodStart)
        ovulationConfirmed = fromBbt ?? confirmOvulationFromLh(logs, lastPeriodStart)
        if ovulationConfirmed != nil {
            ovulationSource = fromBbt != nil ? "bbt" : "lh"
        }
        if opts.suppressesOvulation {
            // Hormonal contraception that suppresses ovulation: there is no fertile window to
            // draw, and drawing one anyway is the most consequential thing this page could get
            // wrong.
            ovulation = nil
            fertileWindow = nil
            ovulationConfirmed = nil
            ovulationSource = nil
        } else {
            let ov = ovulationConfirmed ?? addDaysIso(np, -LUTEAL)
            ovulation = ov
            fertileWindow = (addDaysIso(ov, -FERTILE_BEFORE), addDaysIso(ov, FERTILE_AFTER))
        }

        let periodLen = avgPeriodLength ?? opts.expectedPeriodLength ?? 5
        if bleeding.contains(today) || currentCycleDay! <= periodLen {
            phase = .MENSTRUAL
        } else if daysLate != nil {
            phase = .LATE
        } else if let fw = fertileWindow,
                  daysBetween(today, fw.0) >= 0, daysBetween(fw.1, today) >= 0 {
            phase = .FERTILE
        } else if let ov = ovulation, daysBetween(today, ov) > 0 {
            phase = .LUTEAL
        } else if ovulation == nil, Double(currentCycleDay!) > Double(cycleLen) / 2.0 {
            phase = .LUTEAL
        } else {
            phase = .FOLLICULAR
        }
    }

    let insight: String? = (regularity == "irregular" && cycleVariability != nil)
        ? "Your cycle length varies by about \(cycleVariability!) days, so predictions are " +
            "approximate. Irregular cycles are common and often normal, but persistent irregularity " +
            "(especially over 40) can signal perimenopause, PCOS, thyroid or other causes — worth " +
            "discussing with a clinician."
        : nil

    return CycleStats(
        loggedDays: logs.count,
        completedCycles: cycleLengths.count,
        avgCycleLength: avgCycleLength,
        avgPeriodLength: avgPeriodLength,
        cycleLength: cycleLen,
        cycleLengthRange: cycleLengthRange,
        regularity: regularity,
        lastPeriodStart: lastPeriodStart,
        periodStarts: starts,
        currentCycleDay: currentCycleDay,
        phase: phase,
        nextPeriod: nextPeriod,
        nextPeriodRange: nextPeriodRange,
        daysUntilNextPeriod: daysUntilNextPeriod,
        daysLate: daysLate,
        ovulation: ovulation,
        ovulationConfirmed: ovulationConfirmed,
        ovulationSource: ovulationSource,
        fertileWindow: fertileWindow,
        suppressesOvulation: opts.suppressesOvulation,
        predictionIsEstimate: predictionIsEstimate,
        cycleVariability: cycleVariability,
        insight: insight
    )
}

// --- BBT + symptom-pattern analytics -----------------------------------------

/// A basal-body-temperature point for the chart (date + value, °C).
struct BbtPoint {
    let date: String
    let value: Double
}

/// Basal-body-temperature points (date + value), oldest→newest, for the chart — shows the
/// post-ovulation biphasic shift.
func bbtSeries(_ logs: [CycleLogOut]) -> [BbtPoint] {
    logs.filter { $0.bbt != nil }
        .map { BbtPoint(date: $0.logged_on, value: $0.bbt!) }
        .sorted { $0.date < $1.date }
}

struct SymptomPattern {
    let symptom: String
    // Count of logged occurrences per phase (only days we could phase-classify).
    let byPhase: [Phase: Int]
    let total: Int
    // The phase where this symptom most concentrates.
    let topPhase: Phase?
}

/// Which cycle phase a given date falls in, relative to the period starts (for back-dating a
/// symptom to the phase it occurred in). Returns UNKNOWN outside any known cycle. With
/// contraception that stops ovulation there is no fertile phase, and the cycle splits in half as
/// today's phase in `analyzeCycles` does.
/// TWIN: web `lib/cycle.ts` / Android `ui/CycleScreen.kt` `phaseOfDay`.
func phaseOfDay(_ iso: String, _ s: CycleStats) -> Phase {
    let starts = s.periodStarts
    if starts.isEmpty { return .UNKNOWN }
    // Find the period start on/before this date.
    var start: String? = nil
    for ps in starts where daysBetween(iso, ps) >= 0 { start = ps }
    guard let start else { return .UNKNOWN }
    let cycleLen = s.cycleLength
    let day = daysBetween(iso, start) + 1 // 1-based cycle day
    let periodLen = s.avgPeriodLength ?? 5
    let ovDay = cycleLen - LUTEAL // ovulation cycle-day
    if day <= periodLen { return .MENSTRUAL }
    if s.suppressesOvulation { return day * 2 > cycleLen ? .LUTEAL : .FOLLICULAR }
    if day >= ovDay - FERTILE_BEFORE && day <= ovDay { return .FERTILE }
    if day > ovDay { return .LUTEAL }
    return .FOLLICULAR
}

/// The phases symptom patterns are sorted into, in cycle order. TWIN: web / Android `patternPhases`.
func patternPhases(_ s: CycleStats) -> [Phase] {
    s.suppressesOvulation ? [.MENSTRUAL, .FOLLICULAR, .LUTEAL] : [.MENSTRUAL, .FOLLICULAR, .FERTILE, .LUTEAL]
}

/// For each logged symptom, how its occurrences distribute across cycle phases — surfaces
/// patterns like "headaches cluster in your luteal phase".
func symptomPhasePatterns(_ logs: [CycleLogOut], _ s: CycleStats) -> [SymptomPattern] {
    func empty() -> [Phase: Int] {
        [
            .MENSTRUAL: 0, .FOLLICULAR: 0, .FERTILE: 0, .LUTEAL: 0, .LATE: 0,
            .PREGNANCY: 0, .POSTPARTUM: 0, .UNKNOWN: 0,
        ]
    }
    // LinkedHashMap parity: keep first-seen symptom order.
    var order: [String] = []
    var map: [String: [Phase: Int]] = [:]
    for l in logs {
        if l.symptoms.isEmpty { continue }
        let phase = phaseOfDay(l.logged_on, s)
        if phase == .UNKNOWN { continue }
        for sym in l.symptoms {
            if map[sym] == nil {
                map[sym] = empty()
                order.append(sym)
            }
            map[sym]![phase] = (map[sym]![phase] ?? 0) + 1
        }
    }
    var out: [SymptomPattern] = []
    for symptom in order {
        let byPhase = map[symptom]!
        let total = byPhase.values.reduce(0, +)
        if total < 2 { continue } // need a couple of occurrences to call a pattern
        var topPhase: Phase? = nil
        var best = 0
        for p in patternPhases(s) {
            let c = byPhase[p] ?? 0
            if c > best {
                best = c
                topPhase = p
            }
        }
        out.append(SymptomPattern(symptom: symptom, byPhase: byPhase, total: total, topPhase: topPhase))
    }
    return out.sorted { $0.total > $1.total }
}

/// Day classification for a calendar cell, given the logs + computed stats.
enum DayMark: Hashable {
    case PERIOD, PREDICTED_PERIOD, FERTILE, OVULATION, LOGGED
}

func classifyDay(_ iso: String, _ logByDay: [String: CycleLogOut], _ s: CycleStats) -> DayMark? {
    let log = logByDay[iso]
    if let f = log?.flow, !f.isEmpty { return .PERIOD }
    if s.ovulation == iso { return .OVULATION }
    if let fw = s.fertileWindow,
       daysBetween(iso, fw.0) >= 0,
       daysBetween(fw.1, iso) >= 0 {
        return .FERTILE
    }
    // Predicted-period band: nextPeriod for avg period length.
    if let np = s.nextPeriod {
        let len = s.avgPeriodLength ?? 5
        let d = daysBetween(iso, np)
        if d >= 0 && d < len { return .PREDICTED_PERIOD }
    }
    // Fertility-only days (BBT / LH / mucus / activity) count as logged too — a daily BBT
    // tracker's calendar must not read as "not logged".
    if let log,
       log.unreadable != nil || !log.symptoms.isEmpty || !(log.mood ?? "").isEmpty || !(log.notes ?? "").isEmpty
        || log.bbt != nil || !(log.lh_test ?? "").isEmpty
        || !(log.cervical_mucus ?? "").isEmpty || !(log.sexual_activity ?? "").isEmpty {
        return .LOGGED
    }
    return nil
}

// --- mark colours + labels (mirror web MARK_STYLE) ---------------------------
private struct MarkStyle {
    let dot: Color
    let label: String
}

// Ordered (the legend iterates in this order — Kotlin mapOf is insertion-ordered).
private let MARK_STYLE: [(DayMark, MarkStyle)] = [
    // Editorial palette (mirror web MARK_STYLE): period = clay, fertile/ovulation = teal.
    (.PERIOD, MarkStyle(dot: toneColor(.CLAY), label: "Period")),
    (.PREDICTED_PERIOD, MarkStyle(dot: toneColor(.CLAY).opacity(0.5), label: "Predicted period")),
    (.FERTILE, MarkStyle(dot: Color.brandPrimary.opacity(0.5), label: "Fertile window")),
    (.OVULATION, MarkStyle(dot: Color.brandPrimary, label: "Ovulation")),
    (.LOGGED, MarkStyle(dot: toneColor(.MUTED), label: "Logged")),
]

private func markStyle(_ mark: DayMark) -> MarkStyle {
    MARK_STYLE.first { $0.0 == mark }!.1
}

// ===========================================================================
// Screen
// ===========================================================================

struct CycleScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    var preselectMemberId: String? = nil
    var intimacyOnly = false

    @ObservedObject private var activePerson = ActivePerson.shared
    @StateObject private var captures = PendingCaptures()
    @State private var savedCapture: CaptureReceipt?
    // The refused capture opened with "Review day".
    @State private var reviewPick: OfflineQueue.PendingWrite?
    private var reviewDay: OfflineQueue.PendingWrite? { reviewDayFor(reviewPick, memberId: memberId, date: date) }
    @ObservedObject private var offlineState = OfflineState.shared
    // An unsent save of this day opened with "Edit unsent save": the next save takes its place.
    @State private var unsentPick: UnsentCycleDay?
    private var unsentDay: UnsentCycleDay? {
        unsentPick.flatMap { $0.body.member_id == memberId && $0.body.logged_on == date ? $0 : nil }
    }
    @StateObject private var actions = ActionWrites()
    // After a `cycle_day_conflict` or a synced save the editor re-seeds from the next read of
    // the day (not from the refused attempt), so it shows, and sends the revision of, the day
    // as saved now. A conflict also re-seeds at once, in case that read is already on screen.
    @State private var dayReseedOnRead = false
    @State private var dayReseed = 0
    // Days deleted here are gone at once, before the list is read again.
    @State private var deletedDays: Set<String> = []
    @State private var refresh = 0
    // Bumped by "Retry privacy default" to read the family's default again.
    @State private var usageRetry = 0
    // Reminders reuse the calendar/events infra; bump to refetch after create/clear.
    @State private var reminderRefresh = 0
    // The daily reminder's create, keyed per person (twin of Android CycleReminderCard's
    // `createKey`): a retry after a lost answer replays the first create instead of filing a
    // second reminder. The entry goes once the create has landed. It and the day editor's attempt
    // live in the session's CreateSubmitStore: a person switch hides them,
    // returning restores them with the same key; a family switch or session boundary erases them.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private static let reminderRow = "cycle-reminder"
    private static let dayRow = "day"
    private func reminderOwner(_ memberId: String) -> WriteOwner {
        formWriteOwner(repo, fid, memberId, "events", userId: session.me.id)
    }
    private func dayOwner(_ memberId: String) -> WriteOwner { formWriteOwner(repo, fid, memberId, "cycle-logs") }

    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var membersRetry = 0
    @State private var logsState: LoadState<[CycleLogOut]> = .loading
    // Whose logs `logsState` holds: for one render after a person switch it still holds the
    // previous person's, which must never seed the new person's day editor.
    @State private var logsMemberId: String?
    // The shown day read by itself, when it is from before the list (nil: no such read is needed).
    @State private var olderDayState: LoadState<OlderCycleDay?> = .loading
    // Bumped by "Load this day again": the list is not read again, so the day stays held.
    @State private var olderDayRetry = 0
    @State private var eventsState: LoadState<[EventOut]> = .loading
    @State private var pregnanciesState: LoadState<[PregnancyOut]> = .loading
    @State private var prefState: LoadState<CyclePreferenceOut?> = .loading
    // "Keep private" seeds from the unit's default_private setting, the same way a new
    // supplement or record does — so a unit that defaults to private gets private cycle days.
    @State private var usageState: LoadState<UsageOut> = .loading

    // --- day-log editor (upsert) ---------------------------------------------
    @State private var date = cycleTodayIso()
    @State private var daySaving = false
    // A day DossierMD refused, said in the editor that still holds it.
    @State private var dayError: String?
    private var daySubmit: CreateSubmit {
        get { submitStore[dayOwner(memberId ?? ""), row: Self.dayRow] }
        nonmutating set { submitStore[dayOwner(memberId ?? ""), row: Self.dayRow] = newValue }
    }

    private var repo: DossierMDRepository { vm.repo }
    private var fid: String { session.activeFamilyId }
    private var editable: Bool { canEdit(session) } // read-only viewers get no write affordances

    private var members: [MemberDto] { membersState.value ?? [] }

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    /// The ONE sender for Save and Retry (a closure, so both resend this exact frozen day through
    /// the keyed wrapper). A reviewed, refused capture of this day is replaced by this new intent
    /// (its own key); it is never retried under the refused key. TWIN: Android CycleScreen dayWrite.
    /// `replaces`: the unsent save this one takes the place of, as the editor showed it.
    private var dispatchDay: (WriteSnapshot, String?) -> Void { { proposal, replaces in
        var write = submitStore[proposal.owner, row: Self.dayRow]
        guard formWriteCurrent(proposal, repo: repo), let frozen = write.begin(snapshot: proposal) else { return }
        submitStore[proposal.owner, row: Self.dayRow] = write
        let attempt = write.attempt
        // By the day being sent: the date on screen can move while its save is unresolved.
        let sent = try? frozen.decoded(CycleLogCreate.self)
        let unsent = unsentPick.flatMap { $0.body.member_id == sent?.member_id && $0.body.logged_on == sent?.logged_on ? $0 : nil }
        let refused = sent.flatMap { reviewDayFor(reviewPick, memberId: $0.member_id, date: $0.logged_on) }
            ?? captures.current(repo).writes.first { [savedCapture?.key, unsent?.key].contains($0.idempotencyKey) && $0.failureStatus != nil }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                do {
                    return try await replaceReviewed(repo, refused) {
                        try await repo.logCycleDay(snapshot.owner.familyId, try snapshot.decoded(CycleLogCreate.self), idempotencyKey: snapshot.key, replaces: replaces)
                    }
                } catch is UnsentEntryGone {
                    throw LocalWriteRefusal(message: CYCLE_DAY_BEING_SENT)
                } catch where isCycleDayPrivate(error) {
                    throw LocalWriteRefusal(message: CYCLE_DAY_PRIVATE)
                } catch where isCycleDayConflict(error) {
                    // Nothing was stored: correctable under the same key.
                    throw LocalWriteRefusal(message: CYCLE_DAY_CONFLICT)
                } catch where isCycleDayUnreadable(error) {
                    throw LocalWriteRefusal(message: JournalUnreadableCopy.REFUSED)
                }
            }
            // A day hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo),
                  submitStore.settle(frozen, row: Self.dayRow, attempt: attempt, result) else { return }
            if let refusal = (result.error as? LocalWriteRefusal)?.message, [CYCLE_DAY_CONFLICT, JournalUnreadableCopy.REFUSED].contains(refusal) {
                // Show the saved day again for the person to review, not the refused capture or
                // the refused attempt (nothing was stored, so dropping it loses nothing saved).
                reviewPick = nil
                unsentPick = nil
                daySubmit.clear()
                dayError = refusal
                dayReseedOnRead = true
                dayReseed += 1
                refresh += 1
            }
            if let outcome = result.outcome {
                savedCapture = CaptureReceipt(key: frozen.key, outcome: outcome)
                refresh += 1
                if outcome == .SYNCED { reviewPick = nil }
                if unsent != nil {
                    // Still unsent: the editor goes on with the save that took its place.
                    unsentPick = outcome == .SYNCED ? nil : sent.map { UnsentCycleDay(key: frozen.key, body: $0) }
                }
                // Sent (not only queued offline): adopt the day's new revision from the next read.
                if outcome == .SYNCED || (outcome == .CAPTURED && unsent == nil) { dayReseedOnRead = true }
            }
        }
    } }

    /// For a Retry: the opened unsent save of the day being sent, while it still waits.
    private func replacedOnRetry(_ snapshot: WriteSnapshot) -> String? {
        guard let save = unsentPick, let sent = try? snapshot.decoded(CycleLogCreate.self),
              save.body.member_id == sent.member_id, save.body.logged_on == sent.logged_on,
              captures.current(repo).writes.contains(where: { $0.idempotencyKey == save.key && $0.willReplay }) else { return nil }
        return save.key
    }

    /// Leaves an unsent save that was opened: a fresh editor, never its fields over the saved day.
    private func closeUnsent() {
        guard unsentPick != nil else { return }
        unsentPick = nil
        dayReseed += 1
    }

    /// The open day's form empties with the day, before the next read: what is typed after that is a
    /// new day's. TWIN: Android `dayDeleted`.
    private func dayDeleted(_ day: CycleLogOut, memberId deletedMember: String?) {
        deletedDays.insert(day.id)
        guard date == day.logged_on, memberId == deletedMember else { return }
        dayError = nil
        dayReseedOnRead = false
        if !daySubmit.editsLocked { daySubmit.clear() }
        // A review that still waits stays, also one of another day.
        if let pick = reviewPick, !stillRefused(pick) { reviewPick = nil }
        dayReseed += 1
    }

    /// The reviewed refusal still waits: after Discard or "Retry sync" nothing is under review.
    private var reviewOpen: Bool { reviewDay.map(stillRefused) ?? false }

    private func stillRefused(_ write: OfflineQueue.PendingWrite) -> Bool {
        captures.current(repo).writes.contains { $0.idempotencyKey == write.idempotencyKey && $0.failureStatus != nil }
    }

    /// The editor holds something that builds on a saved day: the list doesn't delete it meanwhile.
    /// TWIN: Android `openEntry`.
    private func deleteBlocked(_ day: CycleLogOut) -> Bool {
        if day.logged_on == date && (reviewOpen || unsentDay != nil) { return true }
        guard daySubmit.editsLocked, let held = try? daySubmit.snapshot?.decoded(CycleLogCreate.self) else { return false }
        return held.logged_on == day.logged_on
    }

    /// The saves of the shown day this phone will still send, the newest last.
    private func unsentSaves() -> [UnsentCycleDay] {
        captures.current(repo).writes
            .filter { $0.familyId == fid && $0.kind == "cycle_log" && $0.willReplay }
            .sorted { $0.capturedAtEpochMs < $1.capturedAtEpochMs }
            .compactMap { write -> UnsentCycleDay? in
                guard let body = try? JSONDecoder().decode(CycleLogCreate.self, from: Data(write.bodyJson.utf8)),
                      body.member_id == memberId, body.logged_on == date else { return nil }
                return UnsentCycleDay(key: write.idempotencyKey, body: body)
            }
    }

    private var memberId: String? {
        preselectMemberId
            ?? activePerson.memberId
            ?? session.selfMemberId
            ?? members.first?.id
    }

    var body: some View {
        if intimacyOnly {
            IntimacyHistory(vm: vm, session: session, memberId: memberId)
        } else {
            cycleBody
        }
    }

    @ViewBuilder
    private var cycleBody: some View {
        // HealthKit cycle import (the Health Connect substitution): available whenever the
        // device has a health store. iOS keeps read-permission status opaque, so the manager
        // requests authorization lazily during the read — no separate permission launcher.
        let hcAvailable = HKHealthStore.isHealthDataAvailable()
        let logsRead: [CycleLogOut]? = logsMemberId == memberId
            ? logsState.value?.filter { !deletedDays.contains($0.id) } : nil
        let logs = logsRead ?? []
        // Unknown while the family's settings load or after that read failed: the editor holds
        // Save until it is known or the person chooses. TWIN: Android `privacyReady`.
        let defaultPrivate: Bool? = usageState.value?.default_private
        // TWIN: Android CycleScreen statsBasis. A failed preference read would tell someone on the
        // pill about a "Fertile window", a failed pregnancy read predict a period during one. No
        // answer from all three reads, no phase and no prediction.
        let statsBasis = zipKnown(logsState, zipKnown(pregnanciesState, prefState).map { cycleOptionsFor($0.0, $0.1) })
        let logByDay = Dictionary(logs.map { ($0.logged_on, $0) }, uniquingKeysWith: { _, b in b })
        let basis = statsBasis.value ?? ([], CycleOptions())
        let stats = analyzeCycles(basis.0, cycleTodayIso(), basis.1)
        // A day from before the list is read by itself, so the editor shows it and names its
        // revision. Only the read made for this person, day and refresh counts.
        let olderDayNeeded = editable && logsRead != nil && cycleDayNeedsRead(date, logs, cycleTodayIso())
        let olderDay: OlderCycleDay? = olderDayNeeded
            ? (olderDayState.value ?? nil).flatMap { $0.memberId == memberId && $0.date == date && $0.refresh == refresh ? $0 : nil }
            : nil
        let current = logByDay[date] ?? olderDay?.log
        // The shown day as the last landed read has it: nil while the day is being read (a read
        // shows no logs until it lands, so `current` is nil then), "" for no saved day, else its
        // revision, marked when it can't be opened (a day found damaged may keep its revision). The
        // editor follows only a landed read.
        let dayLanded: String? = logsRead == nil || (olderDayNeeded && olderDay == nil) ? nil
            : (current?.updated_at ?? "") + (current?.unreadable ?? "")
        let unsentChange = unsentDay.flatMap { unsentDayChange($0, captures.current(repo).writes, current, read: dayLanded != nil && !offlineState.offline) }
        let unsentSaves = self.unsentSaves()
        let dayHeld: String? = unsentDay != nil ? (unsentChange == nil ? CYCLE_DAY_BEING_SENT : nil)
            : (unsentSaves.isEmpty ? nil : CYCLE_DAY_SENDING)

        ScreenColumn("Cycle") {
            if let text = savedCapture?.text(captures.current(repo).writes) { MutedText(text) }
            ForEach(captures.current(repo).writes.filter { $0.familyId == fid && $0.kind == "cycle_log" && $0.failureStatus != nil }, id: \.idempotencyKey) { write in
                if let body = try? JSONDecoder().decode(CycleLogCreate.self, from: Data(write.bodyJson.utf8)), body.member_id == memberId {
                    RefusedCaptureReceipt(repo: repo, write: write, title: "Cycle day refused: \(fmtDate(body.logged_on))", noun: "day",
                        reviewLabel: "Review day", onReview: { date = body.logged_on; reviewPick = write; closeUnsent() })
                }
            }
            MutedText("Track periods, symptoms and mood — and predict your next period and fertile window.")

            if memberId == nil {
                ListState(state: membersState, empty: "Add a person to start tracking.",
                          onRetry: { membersRetry += 1 }) { _ in CenteredLoader() }
            } else {
                if hcAvailable && editable {
                    SectionCard("Import from Apple Health") {
                        MutedText(
                            "Pull periods, basal body temperature and fertility signs (LH tests, cervical " +
                                "mucus, sexual activity) from Apple Health — the last 180 days. Your phone " +
                                "reads them on-device; existing manual entries are preserved."
                        )
                        if let msg = vm.cycleImportMessage {
                            Text(msg)
                                .font(.subheadline)
                                .foregroundStyle(Color.brandPrimary)
                        }
                        Button {
                            if let memberId {
                                vm.startCycleImport(session: session, memberId: memberId) {
                                    // HealthKit shows its own authorization sheet lazily on the
                                    // first read (read status is opaque on iOS — the Android
                                    // permission launcher has no equivalent), so import directly;
                                    // the health manager requests access as part of the read.
                                    vm.importCycle(session: session, memberId: memberId)
                                }
                            }
                        } label: {
                            if vm.cycleImporting {
                                ProgressView()
                                    .controlSize(.small)
                                    .frame(maxWidth: .infinity)
                            } else {
                                Text("Import from Apple Health")
                                    .frame(maxWidth: .infinity)
                            }
                        }
                        .buttonStyle(.brandProminent)
                        .disabled(vm.cycleImporting)
                    }
                }

                statusSection(logs: logs, stats: stats, basisKnown: statsBasis.value != nil, basisFailed: statsBasis.error != nil)

                if editable {
                    DayEditorCard(
                        date: date,
                        personName: members.count > 1 ? members.first { $0.id == memberId }?.display_name : nil,
                        current: current,
                        landed: dayLanded,
                        held: dayHeld,
                        editingUnsent: unsentDay != nil,
                        replacesUnsent: unsentChange?.replaces != nil,
                        onEditUnsent: {
                            guard !daySubmit.editsLocked, let save = unsentSaves.last else { return }
                            daySubmit.clear()
                            dayError = nil
                            dayReseedOnRead = false
                            reviewPick = nil
                            unsentPick = save
                            dayReseed += 1
                            // It may have arrived with only its answer lost: read the day before it is changed.
                            if !OfflineState.shared.offline { refresh += 1 }
                        },
                        onReload: { refresh += 1 },
                        // A reviewed refusal, else this person's retained attempt for the shown day.
                        draft: reviewDay.flatMap { try? JSONDecoder().decode(CycleLogCreate.self, from: Data($0.bodyJson.utf8)) }
                            ?? (try? daySubmit.snapshot?.decoded(CycleLogCreate.self)).flatMap { $0.logged_on == date ? $0 : nil }
                            ?? unsentDay?.body,
                        // An unsent save too, when the person saw the saved day it names: its privacy was their choice.
                        draftIsAttempt: reviewDay == nil && (daySubmit.snapshot != nil ||
                            unsentDay.map { $0.body.expected_updated_at == current?.updated_at } == true),
                        defaultPrivate: defaultPrivate,
                        privacyFailed: usageState.error != nil,
                        onRetryPrivacy: { usageRetry += 1 },
                        dayUnread: olderDayNeeded && olderDay == nil,
                        dayFailed: (logsRead == nil && logsState.error != nil) || (olderDayNeeded && olderDayState.error != nil),
                        onRetryDay: { if olderDayNeeded { olderDayRetry += 1 } else { refresh += 1 } },
                        saving: daySaving,
                        clearingDay: current.map { actions.busy("day|\($0.id)") } == true,
                        error: dayError,
                        submit: daySubmit,
                        onRetry: { if let snapshot = daySubmit.snapshot { dispatchDay(snapshot, replacedOnRetry(snapshot)) } },
                        onStartNew: { daySubmit.startNewAfterReview() },
                        onSelectDate: { selected in
                            guard !daySubmit.editsLocked else { return }
                            date = selected
                            closeUnsent()
                            dayError = nil
                            dayReseedOnRead = false
                            daySubmit.clear()
                        },
                        onSave: { create in
                            guard !daySaving, let memberId else { return }
                            var body = create
                            body.member_id = memberId
                            body.logged_on = date
                            if unsentDay != nil { body.expected_updated_at = unsentChange?.revision }
                            guard let snapshot = try? formWriteSnapshot(body,
                                owner: dayOwner(memberId), submit: daySubmit) else { return }
                            dispatchDay(snapshot, unsentChange?.replaces)
                        },
                        onClear: { seen in
                            if let c = current {
                                let clearedMember = memberId
                                actions.run("day|\(c.id)", "Couldn't clear this day.", deleting: true, canRetry: { !($0 is LocalWriteRefusal) }) {
                                    do {
                                        // Filled from a refused capture, or before any day was saved: the person has not seen this one.
                                        guard let seen else { throw LocalWriteRefusal(message: CYCLE_DAY_DELETE_CONFLICT) }
                                        try await repo.deleteCycle(fid, c.id, expectedUpdatedAt: seen)
                                    } catch where error is LocalWriteRefusal || isCycleDayConflict(error) {
                                        // Nothing was deleted: show the day as it is saved now, for review. The
                                        // editor stays usable meanwhile, so it resets only while it shows this day.
                                        await MainActor.run {
                                            refresh += 1
                                            guard date == c.logged_on, memberId == clearedMember else { return }
                                            reviewPick = nil
                                            daySubmit.clear()
                                            dayReseedOnRead = true
                                            dayReseed += 1
                                        }
                                        throw LocalWriteRefusal(message: CYCLE_DAY_DELETE_CONFLICT)
                                    }
                                } onLanded: { dayDeleted(c, memberId: clearedMember) } onDone: { refresh += 1 }
                            }
                        }
                    )
                    // Kotlin `remember(date, current)`: recreate the editor state whenever the
                    // selected day (or its stored log) changes — and once the unit's
                    // default_private lands, so a new day seeds "Keep private" from it.
                    // The person too: another person's day is a fresh editor, and returning reseeds
                    // it from that person's retained attempt.
                    .id("editor|\(memberId ?? "")|\(date)|\(reviewDay?.idempotencyKey ?? "")|\(dayReseed)")
                    // Sent and read back: the editor shows the saved day again, keeping what was typed.
                    .onChange(of: unsentChange?.landed == true && !daySubmit.editsLocked, initial: true) { _, landed in
                        guard landed else { return }
                        // A change refused while the save was on its way is typed input again.
                        daySubmit.clear()
                        unsentPick = nil
                    }
                    // Opened offline: the day is read again before the change is saved online.
                    .onChange(of: offlineState.offline) { _, offline in if !offline && unsentPick != nil { refresh += 1 } }
                    .onChange(of: memberId) { _, _ in dayReseedOnRead = false }
                    // Only a landed read re-seeds: while the day reloads it reads nil, and an editor
                    // made then would lose the day it shows (and its privacy) until the read lands.
                    .onChange(of: dayLanded) { _, landed in
                        guard dayReseedOnRead, landed != nil else { return }
                        dayReseedOnRead = false
                        dayReseed += 1
                    }
                }

                CycleCalendarCard(
                    logByDay: logByDay,
                    stats: stats,
                    selected: date,
                    onSelect: { date = $0; closeUnsent() }
                )

                if editable, let memberId {
                    CycleReminderCard(
                        existing: eventsState.map { list in
                            list.filter { $0.event_type == "cycle" && $0.status == "scheduled" }
                        },
                        onRetryExisting: { reminderRefresh += 1 },
                        write: submitStore.peek(reminderOwner(memberId), row: Self.reminderRow),
                    onRetry: { if let snapshot = submitStore.peek(reminderOwner(memberId), row: Self.reminderRow)?.snapshot { dispatchReminder(snapshot) } },
                    onStartNewAfterReview: { submitStore[reminderOwner(memberId), row: Self.reminderRow].startNewAfterReview() },
                        onCreate: { create in createReminder(create, memberId: memberId) },
                        onClear: { event in
                            actions.run("reminder|\(event.id)", "Couldn't remove this reminder.", deleting: true) {
                                try await repo.api.deleteEvent(fid, event.id)
                            } onDone: { reminderRefresh += 1 }
                        },
                        onTurnOn: { event in
                            actions.run("reminder|\(event.id)", "Couldn't turn this reminder on.") {
                                try await repo.api.setEventReminder(fid, event.id, true)
                            } onDone: { reminderRefresh += 1 }
                        },
                        memberId: memberId
                    )
                }

                // Saving replaces the stored settings, so the form opens only on the ones that were read.
                if editable, prefState.value == nil {
                    SectionCard("Expected cycle length") {
                        ReadFactSection(prefState, subject: "your cycle settings", onRetry: { refresh += 1 }) { _ in EmptyView() }
                    }
                } else if editable, let memberId, let pref = prefState.value {
                    CycleSettingsCard(pref: pref, saving: actions.busy("settings|\(memberId)")) { cycleLen, periodLen, suppresses in
                        actions.run("settings|\(memberId)", "Couldn't save cycle settings.") {
                            _ = try await repo.api.setCyclePreference(
                                fid,
                                memberId: memberId,
                                CyclePreferenceUpdate(
                                    expected_cycle_length: cycleLen,
                                    expected_period_length: periodLen,
                                    suppresses_ovulation: suppresses
                                )
                            )
                        } onDone: { refresh += 1 }
                    }
                    .id("cyclepref|\(pref?.hashValue ?? 0)")
                }

                if statsBasis.value != nil { InsightsCard(stats: stats) }

                BbtChartCard(logs: logs, stats: stats)

                SymptomPatternsCard(logs: logs, stats: stats)

                // Its "No entries yet" is about the person; the card at the top says a read failed.
                if logsState.value != nil { RecentEntriesCard(
                    logs: logs,
                    onSelectDay: { date = $0; closeUnsent() },
                    // Deleting an entry is a write — viewers get the read-only list.
                    onDelete: !editable ? nil : { day in
                        deleteDay(day, repo: repo, familyId: fid, actions: actions, blocked: { deleteBlocked(day) },
                                  onDeleted: { [shown = memberId] in dayDeleted(day, memberId: shown) }) { refresh += 1 }
                    }
                ) }

                MutedText(
                    "Predictions are estimates from your logged history, not medical advice or " +
                        "contraception guidance. Cycles vary — consult a clinician with any concerns."
                )
            }
        }
        .actionWriteErrors(actions)
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)")
        // A person switch hides the reminder and day attempts; returning restores them, and the
        // editor moves to the day the retained attempt was for (CreateSubmitStore).
        .retainsCreateSubmit(owner: reminderOwner(memberId ?? ""), row: Self.reminderRow)
        .retainsCreateSubmit(owner: dayOwner(memberId ?? ""), row: Self.dayRow, onShow: { restored in
            if let sent = try? restored?.decoded(CycleLogCreate.self) { date = sent.logged_on }
            dayError = nil
        })
        // Quick add → "Cycle day": the day editor is always on screen here, so landing on it means
        // putting it on TODAY (not a day picked earlier) for this person. Twin: Android
        // ConsumeQuickAdd("cycle"), which opens its collapsible editor on today. Inline: no
        // presentation claims the shell's Add launch, so the arrival heading takes focus.
        .consumeQuickAdd("cycle", inline: true) {
            if editable && !daySaving {
                date = cycleTodayIso()
                reviewPick = nil
                closeUnsent()
                dayError = nil
            }
        }
        .onChange(of: captures.confirmations) { _, _ in
            if captures.writes.contains(where: { $0.familyId == fid && ["cycle_log"].contains($0.kind) && $0.confirmedId != nil }) {
                refresh += 1
            }
        }
        .loadTask(id: "\(fid)|\(membersRetry)", into: $membersState) { try await repo.api.members(fid) }
        .loadTask(id: "\(fid)|\(usageRetry)", into: $usageState) { try await repo.api.usage(fid) }
        .loadTask(id: "logs|\(fid)|\(memberId ?? "")|\(refresh)", into: $logsState) {
            guard let memberId else { return [] }
            let rows = try await repo.cycleLogs(fid, memberId)
            try Task.checkCancellation()
            logsMemberId = memberId
            return rows
        }
        .loadTask(id: "day|\(fid)|\(memberId ?? "")|\(date)|\(refresh)|\(olderDayRetry)|\(olderDayNeeded)", into: $olderDayState) {
            guard let memberId, olderDayNeeded else { return nil }
            return OlderCycleDay(memberId: memberId, date: date, refresh: refresh, log: try await repo.cycleDay(fid, memberId, date))
        }
        .loadTask(id: "events|\(fid)|\(memberId ?? "")|\(reminderRefresh)", into: $eventsState) {
            guard let memberId else { return [] }
            // The ones turned off too: a second one is never offered beside them.
            return try await repo.api.events(fid, memberId: memberId, includeOff: true)
        }
        // An active pregnancy suspends predictions; the expected lengths (Tier-0) seed predictions
        // before enough cycles are logged to measure the real averages.
        .loadTask(id: "preg|\(fid)|\(memberId ?? "")|\(session.operatorFlag("pregnancy"))|\(refresh)", into: $pregnanciesState) {
            guard let memberId, session.operatorFlag("pregnancy") else { return [] }
            return try await repo.pregnancies(fid, memberId).completeOrThrow()
        }
        .loadTask(id: "cyclepref|\(fid)|\(memberId ?? "")|\(refresh)", into: $prefState) {
            guard let memberId else { return nil }
            return try await repo.api.cyclePreference(fid, memberId: memberId)
        }
        // Refresh the cycle list once an import finishes (the import message flips).
        .onChange(of: vm.cycleImportMessage) { _, msg in
            if msg != nil { refresh += 1 }
        }
    }

    /// The status card, drawn only from reads that landed: `analyzeCycles` over an empty list says
    /// "no period logged yet", which is what a person who never tracked sees. Logging stays available.
    @ViewBuilder private func statusSection(logs: [CycleLogOut], stats: CycleStats, basisKnown: Bool, basisFailed: Bool) -> some View {
        if logsState.error != nil {
            SectionCard {
                SectionReadError(message: "Your cycle history could not be loaded, so the current day, phase and "
                    + "next-period prediction are not shown.") { refresh += 1 }
            }
        } else if basisKnown {
            CurrentStatusCard(stats: stats, editable: editable)
        } else if basisFailed && !logsState.isLoading {
            SectionCard {
                // The day count needs no settings, which never open offline. It does need the
                // pregnancies: there is no cycle day during one, or after it until a period.
                if let pregnancies = pregnanciesState.value {
                    let dayOnly = analyzeCycles(logs, cycleTodayIso(), cycleOptionsFor(pregnancies, nil))
                    if let day = dayOnly.currentCycleDay, let start = dayOnly.lastPeriodStart {
                        MutedText("Day \(day). Your last logged period started \(fmtDate(start)).")
                    }
                }
                SectionReadError(message: "Your pregnancies or cycle settings could not be loaded, so the current phase and "
                    + "next-period prediction are not shown.") { refresh += 1 }
            }
        } else {
            CenteredLoader()
        }
    }

    /// The reminder card's create. A failure stays under the card and keeps its key for the retry.
    private func createReminder(_ create: EventCreate, memberId: String) {
        do {
            let owner = reminderOwner(memberId)
            let proposal = try formWriteSnapshot(create, owner: owner, submit: submitStore[owner, row: Self.reminderRow])
            dispatchReminder(proposal)
        } catch {
            submitStore[reminderOwner(memberId), row: Self.reminderRow].end(formWriteFailureMessage(error, "Could not prepare the reminder."))
        }
    }
    private func dispatchReminder(_ proposal: WriteSnapshot) {
        var write = submitStore[proposal.owner, row: Self.reminderRow]
        let started = write.begin(snapshot: proposal)
        submitStore[proposal.owner, row: Self.reminderRow] = write
        guard let frozen = started else { return }
        let attempt = write.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                _ = try await repo.api.createEvent(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                return .SYNCED
            }
            guard fid == frozen.owner.familyId, formWriteCurrent(frozen, repo: repo),
                  submitStore.settle(frozen, row: Self.reminderRow, attempt: attempt, result) else { return }
            if result.outcome != nil && result.error == nil {
                submitStore.clear(frozen.owner, row: Self.reminderRow); reminderRefresh += 1
            }
        }
    }

}

/// TWIN: Android CycleScreen.kt cycleOptionsFor.
func cycleOptionsFor(_ pregnancies: [PregnancyOut], _ pref: CyclePreferenceOut?) -> CycleOptions {
    let pregnant = pregnancies.contains { $0.active == true }
    // The most recent pregnancy that has ENDED. Until a period is logged after it, cycles have not
    // restarted — predicting from the pre-pregnancy period start would be most of a year stale.
    // `analyzeCycles` lifts the suspension itself once a later period appears.
    let endedOn = pregnancies
        .filter { $0.active != true }
        .compactMap { ($0.ended_on ?? "").isEmpty ? nil : $0.ended_on }
        .max()
    return CycleOptions(
        pregnant: pregnant,
        expectedCycleLength: pref?.expected_cycle_length,
        expectedPeriodLength: pref?.expected_period_length,
        postpartum: !pregnant && endedOn != nil,
        postpartumSince: endedOn,
        suppressesOvulation: pref?.suppresses_ovulation ?? false
    )
}

private struct CurrentStatusCard: View {
    let stats: CycleStats
    let editable: Bool

    var body: some View {
        SectionCard {
            if stats.phase == .PREGNANCY {
                HStack {
                    Spacer(minLength: 0)
                    PhaseBadge(phase: stats.phase)
                    Spacer(minLength: 0)
                }
                MutedText(
                    "Period and fertile-window predictions are paused during pregnancy. Track your " +
                        "pregnancy on the Pregnancy page; cycle predictions resume once it ends."
                )
            } else if stats.phase == .POSTPARTUM {
                HStack {
                    Spacer(minLength: 0)
                    PhaseBadge(phase: stats.phase)
                    Spacer(minLength: 0)
                }
                MutedText(
                    "Predictions are paused until your first period after the birth. Cycles often " +
                        "take months to return, especially while breastfeeding. Log a period day and " +
                        "your cycle picks up from there."
                )
            } else if stats.lastPeriodStart == nil {
                MutedText(
                    // Neutral copy for read-only viewers (no editor to act on).
                    editable
                        ? "Log your most recent period (set the flow on its days) to see your current cycle " +
                            "day, phase and next-period prediction."
                        : "No period logged yet."
                )
            } else {
                // Radial phase ring (design): coloured arcs per phase + the cycle day in the centre.
                HStack {
                    Spacer(minLength: 0)
                    CyclePhaseRing(stats: stats)
                    Spacer(minLength: 0)
                }
                HStack {
                    Spacer(minLength: 0)
                    PhaseBadge(phase: stats.phase)
                    Spacer(minLength: 0)
                }
                .padding(.top, 2)
                let until = stats.daysUntilNextPeriod
                // A late period is the headline, not a negative countdown.
                let nextLine = (stats.daysLate.map { -$0 } ?? until).map { estimateLabel($0, .PERIOD) }
                    ?? "Next period estimate unavailable"
                Text(nextLine)
                    .font(.subheadline)
                    .fontWeight(.semibold)
                // The confidence WINDOW, not a false-precise single day — it widens with the
                // user's own variability.
                if let range = stats.nextPeriodRange {
                    MutedText("\(fmtDate(range.0)) – \(fmtDate(range.1))")
                }
                if let fw = stats.fertileWindow {
                    Text("Fertile window")
                        .font(.subheadline)
                        .fontWeight(.semibold)
                    MutedText("\(fmtDate(fw.0)) – \(fmtDate(fw.1))")
                    // Name the ovulation day in words. It used to reach the UI only as a coloured
                    // dot in the calendar grid, so anyone trying to conceive had to hunt for it.
                    if let ov = stats.ovulation {
                        MutedText(
                            "Ovulation \(fmtDate(ov))"
                                + (stats.ovulationConfirmed != nil ? " (confirmed)" : " (est.)")
                        )
                    }
                }
                if stats.phase == .LATE, let late = stats.daysLate {
                    LateCallout(daysLate: late)
                }
                // Phase legend (matches the ring arcs).
                HStack(spacing: 10) {
                    legendItem("Period", toneColor(.CLAY))
                    legendItem("Follicular", toneColor(.STEEL))
                    legendItem("Fertile", Color.brandPrimary)
                    legendItem("Luteal", toneColor(.OCHRE))
                }
                .padding(.top, 4)
                if let insight = stats.insight {
                    InsightCallout(text: insight)
                }
            }
        }
    }

    private func legendItem(_ label: String, _ color: Color) -> some View {
        HStack(spacing: 4) {
            Circle().fill(color).frame(width: 8, height: 8)
            Text(label)
                .font(.caption2)
                .foregroundStyle(Color.brandMutedFg)
        }
    }
}

/// The design's radial cycle gauge: a ring of phase-coloured arcs (period/follicular/fertile/
/// luteal) with a marker at today's position and the cycle day in the centre.
private struct CyclePhaseRing: View {
    let stats: CycleStats

    var body: some View {
        let cycleLen = min(max(stats.avgCycleLength ?? 28, 18), 45)
        let periodLen = min(max(stats.avgPeriodLength ?? 5, 1), cycleLen - 2)
        let ovDay = min(max(cycleLen - 14, periodLen + 1), cycleLen - 1)
        let fertileStart = min(max(ovDay - 5, periodLen + 1), ovDay)
        let day = min(max(stats.currentCycleDay ?? 1, 1), cycleLen)
        let track = Color.brandMuted
        let cardColor = Color.brandCard
        let ink = Color.brandForeground

        ZStack {
            Canvas { ctx, size in
                let stroke: CGFloat = 20
                let center = CGPoint(x: size.width / 2, y: size.height / 2)
                let radius = (min(size.width, size.height) - stroke) / 2
                func seg(_ from: Int, _ to: Int, _ color: Color) {
                    guard to > from else { return }
                    var p = Path()
                    p.addArc(
                        center: center,
                        radius: radius,
                        startAngle: .degrees(-90 + Double(from) / Double(cycleLen) * 360),
                        endAngle: .degrees(-90 + Double(to) / Double(cycleLen) * 360),
                        clockwise: false
                    )
                    ctx.stroke(p, with: .color(color), style: StrokeStyle(lineWidth: stroke, lineCap: .butt))
                }
                // Track ring.
                ctx.stroke(
                    Path(ellipseIn: CGRect(
                        x: center.x - radius, y: center.y - radius,
                        width: radius * 2, height: radius * 2
                    )),
                    with: .color(track),
                    lineWidth: stroke
                )
                seg(0, periodLen, toneColor(.CLAY))
                seg(periodLen, fertileStart - 1, toneColor(.STEEL))
                seg(fertileStart - 1, ovDay, Color.brandPrimary)
                seg(ovDay, cycleLen, toneColor(.OCHRE))
                // Today's marker.
                let ang = (-90.0 + Double(day) / Double(cycleLen) * 360.0) * .pi / 180.0
                let cx = center.x + radius * CGFloat(cos(ang))
                let cy = center.y + radius * CGFloat(sin(ang))
                ctx.fill(
                    Path(ellipseIn: CGRect(
                        x: cx - stroke * 0.62, y: cy - stroke * 0.62,
                        width: stroke * 1.24, height: stroke * 1.24
                    )),
                    with: .color(cardColor)
                )
                ctx.fill(
                    Path(ellipseIn: CGRect(
                        x: cx - stroke * 0.34, y: cy - stroke * 0.34,
                        width: stroke * 0.68, height: stroke * 0.68
                    )),
                    with: .color(ink)
                )
            }
            .frame(width: 190, height: 190)
            // TalkBack/VoiceOver can't see a Canvas: the label carries the same meaning the
            // arcs and marker do, including the phase (which now covers late/postpartum).
            .accessibilityLabel(
                "Cycle ring, day \(day) of \(cycleLen), \((PHASE_LABEL[stats.phase] ?? "").lowercased())"
            )

            VStack(spacing: 0) {
                Text("DAY")
                    .font(.caption)
                    .fontWeight(.medium)
                    .foregroundStyle(Color.brandMutedFg)
                Text("\(day)")
                    .font(.system(.largeTitle, design: .serif))
                    .fontWeight(.bold)
            }
        }
    }
}

/// The late-period banner — a calm, non-alarming clay note (mirrors the web `phase === "late"`
/// callout in CurrentStatus).
private struct LateCallout: View {
    let daysLate: Int

    var body: some View {
        Text(
            "Your period is \(daysLate) days later than predicted. Cycles shift for many ordinary " +
                "reasons — stress, illness, travel, a change in routine. Log a day when it arrives " +
                "and the prediction re-centres itself."
        )
        .font(.footnote)
        .foregroundStyle(toneColor(.CLAY))
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 8).fill(toneTint(.CLAY)))
    }
}

/// An amber low-emphasis note for the irregular-cycle / perimenopause insight (mirrors the
/// web amber callout in CurrentStatus).
private struct InsightCallout: View {
    let text: String

    var body: some View {
        let amber = Color(hex: 0xFFB45309) // amber-700
        Text(text)
            .font(.footnote)
            .foregroundStyle(amber)
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color(hex: 0xFFFFFBEB))) // amber-50
            .overlay(
                RoundedRectangle(cornerRadius: 8)
                    .stroke(Color(hex: 0xFFFCD34D).opacity(0.6), lineWidth: 1) // amber-300
            )
    }
}

private struct PhaseBadge: View {
    let phase: Phase

    var body: some View {
        let tone: Color = {
            switch phase {
            case .MENSTRUAL, .LATE: return toneColor(.CLAY)
            case .FERTILE: return .brandPrimary
            case .PREGNANCY, .POSTPARTUM: return toneColor(.PLUM)
            case .FOLLICULAR, .LUTEAL, .UNKNOWN: return .brandMutedFg
            }
        }()
        Text(PHASE_LABEL[phase] ?? "—")
            .font(.footnote)
            .foregroundStyle(tone)
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
            .overlay(Capsule().stroke(tone, lineWidth: 1))
    }
}

// Twin: android ui/CycleScreen.kt. New days can queue; existing-day edits need a connection.
func cycleDaySubmitAllowed(_ existing: Bool, _ offline: Bool) -> Bool { !existing || !offline }

/// A whole-day save names the revision it replaces; DossierMD refuses a stale one with 409
/// `cycle_day_conflict` and writes nothing. TWIN (copy byte-identical): web `lib/cycle.ts` /
/// Android `ui/CycleScreen.kt` `CYCLE_DAY_CONFLICT`, and the server's message.
/// While this device still has a save of the day to send, another save of it waits (online too):
/// it would name the revision before that save, so on replay the older save would land and the
/// newer one be refused. "Edit unsent save" opens that save to change it instead (`unsentDayChange`).
/// A refused capture doesn't count (saving replaces it). TWIN (copy byte-identical): Android `ui/CycleScreen.kt` `CYCLE_DAY_SENDING`.
let CYCLE_DAY_SENDING = "Your last save of this day hasn't sent yet."
/// Its unsent save was on its way, or had just gone, when a change to it was saved. TWIN (copy byte-identical): Android `CYCLE_DAY_BEING_SENT`.
let CYCLE_DAY_BEING_SENT = "Your last save of this day is being sent. Try again in a moment."
/// TWIN (copy byte-identical): Android `CYCLE_DAY_EDIT_UNSENT`.
let CYCLE_DAY_EDIT_UNSENT = "Edit unsent save"

/// A save of a day this phone had not sent when the person opened it to change it. TWIN: Android `UnsentCycleDay`.
struct UnsentCycleDay: Equatable {
    let key: String
    let body: CycleLogCreate
}

/// How a change to an unsent save goes out: in place of the queued one while it waits
/// (`replaces`), and naming the saved `revision` it was made against.
struct UnsentDayChange: Equatable {
    let replaces: String?
    let revision: String?
    /// The unsent save is the saved day now, so the editor goes back to showing that.
    var landed = false
}

/// While the save waits, the change takes its place and names the revision it named, or, when a read
/// already shows that very save (it arrived and only its answer was lost), the revision it created.
/// Once it was sent, the change waits for the read that shows it: nil until then (`read`: the last read
/// of the day has landed). A read showing anything else, or no day any more, is a change made
/// elsewhere, so the old revision is kept and DossierMD refuses the save for review, as it does when
/// the unsent save itself was refused. One that was discarded was never saved, so the change is made
/// against the same day.
/// TWIN: Android `unsentDayChange`.
func unsentDayChange(_ unsent: UnsentCycleDay, _ pending: [OfflineQueue.PendingWrite], _ current: CycleLogOut?, read: Bool = true) -> UnsentDayChange? {
    let entry = pending.first { $0.idempotencyKey == unsent.key }
    let named = unsent.body.expected_updated_at
    let shown = current.flatMap { $0.updated_at != named && isSentCycleDay($0, unsent.body) ? $0 : nil }
    if entry?.willReplay == true { return UnsentDayChange(replaces: unsent.key, revision: shown != nil ? shown?.updated_at : named) }
    if let entry, entry.confirmedId == nil { return UnsentDayChange(replaces: nil, revision: named) }
    if let shown { return UnsentDayChange(replaces: nil, revision: shown.updated_at, landed: true) }
    if entry != nil, current == nil ? !read : (current?.updated_at == named) { return nil }
    return UnsentDayChange(replaces: nil, revision: named)
}

/// `day` is what saving `sent` stores. A privacy nobody chose follows the family's setting.
private func isSentCycleDay(_ day: CycleLogOut, _ sent: CycleLogCreate) -> Bool {
    func trimmed(_ notes: String?) -> String { (notes ?? "").trimmingCharacters(in: .whitespacesAndNewlines) }
    guard day.unreadable == nil, day.flow == sent.flow, Set(day.symptoms) == Set(sent.symptoms), day.mood == sent.mood,
          trimmed(day.notes) == trimmed(sent.notes), day.lh_test == sent.lh_test,
          day.cervical_mucus == sent.cervical_mucus, day.sexual_activity == sent.sexual_activity,
          sent.exclude_from_processing == nil || day.exclude_from_processing == sent.exclude_from_processing else { return false }
    guard let a = day.bbt, let b = sent.bbt else { return day.bbt == sent.bbt }
    return abs(a - b) < 0.005
}

let CYCLE_DAY_CONFLICT = "This day changed on another device. Review it before saving."
/// Deleting a listed day while the editor holds a reviewed capture, or a save not sent or not
/// confirmed yet. TWIN (copy byte-identical): Android `CYCLE_DAY_ENTRY_OPEN`.
let CYCLE_DAY_ENTRY_OPEN = "An unfinished cycle day is open above. Finish it first, or open another day."
let CYCLE_DAY_DELETE_CONFLICT = "This day changed on another device. Review it before deleting."
/// 409 `cycle_day_private`: the day was left out of what this phone reads, so the editor showed it
/// as empty. Nothing was stored and another try can't help; the editor keeps what was typed.
/// TWIN (copy byte-identical): web `lib/cycle.ts` / Android `CYCLE_DAY_PRIVATE`, and the server's message.
let CYCLE_DAY_PRIVATE = "This day already has a private entry, and this device doesn't have the key for it."
private func isCycleDayRefusal(_ error: Error, _ code: String) -> Bool {
    guard let api = (error as? ApiError)?.httpError,
          OfflinePolicy.isApiRejection(api, statusCodes: [409]) else { return false }
    return api.structuredDetail?["code"] as? String == code
}
func isCycleDayConflict(_ error: Error) -> Bool { isCycleDayRefusal(error, "cycle_day_conflict") }
func isCycleDayPrivate(_ error: Error) -> Bool { isCycleDayRefusal(error, "cycle_day_private") }
/// 409 `cycle_day_unreadable`: the saved day can't be opened, and the save didn't say it means to
/// replace it. Its words are the journal's (`JournalUnreadableCopy.REFUSED`).
func isCycleDayUnreadable(_ error: Error) -> Bool { isCycleDayRefusal(error, "cycle_day_unreadable") }

/// The question before a damaged day is deleted: nobody can say what it holds.
/// TWIN (copy byte-identical): web `lib/cycle.ts` / Android `CYCLE_DAMAGED_DELETE`.
let CYCLE_DAMAGED_DELETE = "What it says can't be shown. Deleting it removes it for good."

extension CycleLogOut {
    var isDamaged: Bool { unreadable == "damaged" }
}

/// What a day that can't be opened says in place of its content. The words are the journal's.
func unreadableNote(_ day: CycleLogOut) -> String? {
    day.unreadable == nil ? nil : day.isDamaged ? JournalUnreadableCopy.DAMAGED : JournalUnreadableCopy.LOCKED
}

/// Whether the day editor must read `day` itself. The list read holds the newest days only (two
/// years, 2,000 rows), so a day before its oldest row may be saved without being listed. An empty
/// list says that of any day before today. TWIN: web `lib/cycle.ts` / Android `ui/CycleScreen.kt`
/// `cycleDayNeedsRead`.
func cycleDayNeedsRead(_ day: String, _ listed: [CycleLogOut], _ today: String) -> Bool {
    day < today && listed.allSatisfy { day < $0.logged_on }
}

/// The refused capture under review, only for the person and day it was made for: another day never
/// takes its fields. TWIN: Android `ui/CycleScreen.kt` `reviewDayFor`.
func reviewDayFor(_ write: OfflineQueue.PendingWrite?, memberId: String?, date: String) -> OfflineQueue.PendingWrite? {
    guard let write, let body = try? JSONDecoder().decode(CycleLogCreate.self, from: Data(write.bodyJson.utf8)),
          body.member_id == memberId, body.logged_on == date else { return nil }
    return write
}

/// "Keep private" for the day on screen: the person's choice here, else private when the day is saved
/// private. A reviewed capture never undoes that: it may have been made offline, where the saved day
/// could not be seen. Then the capture's own, the saved day's, the family default, and private while
/// unknown. TWIN: Android `ui/CycleScreen.kt` `cycleDayPrivacy`.
func cycleDayPrivacy(chosen: Bool?, reviewed: Bool?, stored: Bool?, familyDefault: Bool?) -> Bool {
    if let chosen { return chosen }
    return stored == true ? true : reviewed ?? stored ?? familyDefault ?? true
}

/// Said above the saved day while a refused save of it is reviewed: the fields below are the
/// refused save's, and updating the day replaces everything saved. TWIN (copy byte-identical):
/// Android `ui/CycleScreen.kt` `CYCLE_DAY_REPLACES`.
let CYCLE_DAY_REPLACES = "This day is already saved. If you update it, this is replaced:"

/// What a saved day holds, one line a field, under the editor's own names. TWIN: Android `savedDayLines`.
func savedDayLines(_ day: CycleLogOut) -> [String] {
    var lines: [String] = []
    if let flow = day.flow { lines.append("Flow: \(FLOW_LABEL[flow] ?? flow)") }
    if !day.symptoms.isEmpty { lines.append("Symptoms: \(day.symptoms.joined(separator: ", "))") }
    if let mood = day.mood { lines.append("Mood: \(mood)") }
    if let bbt = day.bbt {
        lines.append("Basal temp: \(bbtText(tidyNumber(metricValueOrNull("temperature", bbt, "°C", tempUnitLabel())!)))\(tempUnitLabel())")
    }
    if let lh = day.lh_test { lines.append("Ovulation (LH) test: \(lh == "positive" ? "Positive" : "Negative")") }
    if let mucus = day.cervical_mucus { lines.append("Cervical mucus: \(MUCUS_LABEL[mucus] ?? mucus)") }
    if let activity = day.sexual_activity { lines.append("Sex: \(ACTIVITY_LABEL[activity] ?? activity)") }
    if let notes = day.notes, !notes.isBlank { lines.append("Notes: \(notes)") }
    return lines.isEmpty ? ["No details"] : lines
}

/// The saved day a reviewed save would replace. TWIN: Android `SavedDayPanel`.
private struct SavedDayPanel: View {
    let day: CycleLogOut

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(CYCLE_DAY_REPLACES)
                .font(.subheadline)
                .fontWeight(.medium)
            ForEach(Array(savedDayLines(day).enumerated()), id: \.offset) { _, line in
                Text(line).font(.subheadline)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.brandBorder, lineWidth: 1))
    }
}

/// One day read by itself, tagged with what it was read for. `log` is nil when none is saved.
private struct OlderCycleDay {
    let memberId: String
    let date: String
    let refresh: Int
    let log: CycleLogOut?
}

private struct DayEditorCard: View {
    @ObservedObject private var offlineState = OfflineState.shared
    let date: String
    /// Whose day, when the family has more than one person.
    let personName: String?
    let current: CycleLogOut?
    // The day as the last landed read has it (nil: not read yet). See CycleScreen `dayLanded`.
    let landed: String?
    let draft: CycleLogCreate?
    // `draft` is this person's own unsettled save, not a reviewed capture: it shows what it sends.
    let draftIsAttempt: Bool
    /// Why Save waits, or nil.
    let held: String?
    /// The fields are an unsent save's (`UnsentCycleDay`), and saving replaces it in the queue.
    let editingUnsent: Bool
    let replacesUnsent: Bool
    let onEditUnsent: () -> Void
    let onReload: () -> Void
    /// The unit's default_private setting — seeds "Keep private" on a day with no log yet. Nil
    /// while unknown: the toggle shows private and Save waits for it or the person's choice.
    let defaultPrivate: Bool?
    let privacyFailed: Bool
    let onRetryPrivacy: () -> Void
    // A day from before the list, not read yet.
    let dayUnread: Bool
    // The day's read failed, so whether a saved day exists is unknown: Save waits for a retry.
    let dayFailed: Bool
    let onRetryDay: () -> Void
    let saving: Bool
    /// "Clear this day" is being sent: a refusal shows the saved day in place of these fields.
    let clearingDay: Bool
    let error: String?
    let submit: CreateSubmit
    let onRetry: (() -> Void)?
    let onStartNew: (() -> Void)?
    let onSelectDate: (String) -> Void
    let onSave: (CycleLogCreate) -> Void
    /// Deletes the day, given the revision the person has seen.
    let onClear: (String?) -> Void

    // Form mirrors the selected day's existing log; the caller resets this card's state
    // whenever the day changes (`.id(date, current)` — the Kotlin remember(date, current)).
    @State private var flow: String?
    @State private var symptoms: Set<String>
    @State private var mood: String?
    @State private var notes: String
    // Fertility-awareness fields. BBT is stored canonically in °C; show/enter in the pref unit.
    @State private var bbt: String
    @State private var lhTest: String?
    @State private var mucus: String?
    @State private var activity: String?
    // Tier-2 opt-out for this day (the same "Keep private" medications and records have).
    // The person's own choice; nil until they set it. "Keep private" is derived live from it,
    // the day as stored or reviewed, then the family default (private while unknown), so no
    // late answer ever overwrites a choice.
    @State private var chosenPrivacy: Bool?
    /// While a save has no confirmed answer the editor shows what that save sent.
    private var keepPrivate: Bool {
        if submit.editsLocked, let sent = try? submit.snapshot?.decoded(CycleLogCreate.self) {
            return sent.exclude_from_processing ?? false
        }
        return cycleDayPrivacy(chosen: chosenPrivacy ?? (draftIsAttempt ? draft?.exclude_from_processing : nil), reviewed: draft?.exclude_from_processing,
                               stored: dayShown?.exclude_from_processing, familyDefault: defaultPrivate)
    }
    /// The privacy already recorded: the reviewed capture's own choice, else the saved day's. Nil on
    /// a new day, which follows the family's "Private by default".
    private var storedPrivacy: Bool? { draft?.exclude_from_processing ?? dayShown?.exclude_from_processing }
    // The day as the last landed read showed it. While the day reloads `current` is nil, so a
    // saved private day keeps showing (and saving) private instead of falling to the default.
    @State private var shownDay: CycleLogOut?
    /// The stored day this editor shows: the landed read's, else (while the day reloads) the last
    /// one shown. Whether the day exists, and its privacy, follow it.
    private var dayShown: CycleLogOut? { landed != nil ? current : shownDay }
    // The saved day's revision this editor was seeded from (nil: none was saved). It moves only
    // with `followLandedRead`, so a newer day read under typed input never lends it its revision.
    @State private var revision: String?
    // That day was damaged. It moves with `revision`: a day that opens after all is never replaced by
    // a form that couldn't show it.
    @State private var damaged: Bool
    @State private var askReplace = false
    // The fields as last seeded: while they are untouched the editor follows each landed read.
    @State private var seededFields: DayFields
    // Made before any read of the day landed: a draft editor takes the first landed revision.
    @State private var awaitingRead: Bool
    // Clearing a day wipes flow, symptoms, mood, temperature and fertility notes at once, so
    // it asks first (the twin of the web ConfirmDialog).
    @State private var confirmClear = false
    // The revision on screen when the question was asked; nil for a reviewed capture, whose fields
    // are not the saved day's.
    @State private var clearing: String?

    init(
        date: String,
        personName: String?,
        current: CycleLogOut?,
        landed: String?,
        held: String?,
        editingUnsent: Bool,
        replacesUnsent: Bool,
        onEditUnsent: @escaping () -> Void,
        onReload: @escaping () -> Void,
        draft: CycleLogCreate? = nil,
        draftIsAttempt: Bool = false,
        defaultPrivate: Bool?,
        privacyFailed: Bool = false,
        onRetryPrivacy: @escaping () -> Void = {},
        dayUnread: Bool = false,
        dayFailed: Bool = false,
        onRetryDay: @escaping () -> Void = {},
        saving: Bool,
        clearingDay: Bool = false,
        error: String?,
        submit: CreateSubmit,
        onRetry: (() -> Void)?,
        onStartNew: (() -> Void)?,
        onSelectDate: @escaping (String) -> Void,
        onSave: @escaping (CycleLogCreate) -> Void,
        onClear: @escaping (String?) -> Void
    ) {
        self.date = date
        self.personName = personName
        self.current = current
        self.landed = landed
        self.draft = draft
        self.draftIsAttempt = draftIsAttempt
        self.held = held
        self.editingUnsent = editingUnsent
        self.replacesUnsent = replacesUnsent
        self.onEditUnsent = onEditUnsent
        self.onReload = onReload
        self.defaultPrivate = defaultPrivate
        self.privacyFailed = privacyFailed
        self.onRetryPrivacy = onRetryPrivacy
        self.dayUnread = dayUnread
        self.dayFailed = dayFailed
        self.onRetryDay = onRetryDay
        self.saving = saving
        self.clearingDay = clearingDay
        self.error = error
        self.submit = submit
        self.onRetry = onRetry
        self.onStartNew = onStartNew
        self.onSelectDate = onSelectDate
        self.onSave = onSave
        self.onClear = onClear
        let seed = draft.map { DayFields(draft: $0, defaultPrivate: defaultPrivate) }
            ?? DayFields(day: current, defaultPrivate: defaultPrivate)
        self._flow = State(initialValue: seed.flow)
        self._symptoms = State(initialValue: seed.symptoms)
        self._mood = State(initialValue: seed.mood)
        self._notes = State(initialValue: seed.notes)
        self._bbt = State(initialValue: seed.bbt)
        self._lhTest = State(initialValue: seed.lhTest)
        self._mucus = State(initialValue: seed.mucus)
        self._activity = State(initialValue: seed.activity)
        self._seededFields = State(initialValue: seed)
        self._shownDay = State(initialValue: current)
        self._awaitingRead = State(initialValue: landed == nil)
        // Always the saved day's revision, a reviewed capture included: the person opened the
        // refusal that says the day changed elsewhere and chose to save their capture over it.
        self._revision = State(initialValue: current?.updated_at)
        self._damaged = State(initialValue: current?.isDamaged == true)
    }

    /// Until a day from before the list is first read nobody knows whether it was saved: nothing is
    /// filled in. TWIN: Android `dayHeld`, web `dayUnread`.
    private var fieldsHeld: Bool { dayUnread && awaitingRead && !offlineState.offline }

    /// Listed only: its key isn't here, so the day is neither replaced nor deleted.
    private var dayLocked: Bool { dayShown?.unreadable != nil && dayShown?.isDamaged != true }

    /// Nothing is typed into a day whose unsent save is not on screen: "Edit unsent save" shows it.
    private var unsentUnopened: Bool { held != nil && !editingUnsent }

    // TWIN: Android `privacyReady`: a chosen, stored or reviewed privacy, or a known default.
    // Offline before any read: a new day saves private (the fallback) and the server refuses it
    // as create-only if the day was saved elsewhere.
    private var privacyReady: Bool {
        chosenPrivacy != nil || storedPrivacy != nil || defaultPrivate != nil ||
            (offlineState.offline && landed == nil)
    }

    /// Nothing typed or chosen since seeding. Privacy is derived, so it counts once chosen (as on
    /// Android): a choice then keeps the old revision unless the landed day shows it.
    private var untouched: Bool {
        var now = fieldsNow, seeded = seededFields
        now.keepPrivate = false; seeded.keepPrivate = false
        return chosenPrivacy == nil && now == seeded
    }

    private var fieldsNow: DayFields {
        DayFields(flow: flow, symptoms: symptoms, mood: mood, notes: notes, bbt: bbt, lhTest: lhTest,
                  mucus: mucus, activity: activity, keepPrivate: keepPrivate)
    }

    /// A landed read of the day. An untouched editor shows it and takes its revision (so an
    /// editor made while the day was still being read never saves a saved day under none). An
    /// edited editor keeps what was typed, and takes the revision only when what it shows is
    /// exactly the saved day: its own save, sent from the offline queue or online, has landed.
    /// Anything else keeps the old revision, so a save is refused for review, never replacing a
    /// day changed elsewhere. Never while a form write holds the fields.
    private func followLandedRead() {
        guard landed != nil, !submit.editsLocked else { return }
        shownDay = current
        let saved = DayFields(day: current, defaultPrivate: defaultPrivate)
        let firstRead = awaitingRead
        awaitingRead = false
        if draft != nil {
            // A draft keeps the revision it was opened against: a newer day landing under it is
            // a change elsewhere for the person to review, never one to replace unseen.
            if firstRead && untouched { revision = current?.updated_at; damaged = current?.isDamaged == true }
            return
        }
        if untouched {
            revision = current?.updated_at
            damaged = current?.isDamaged == true
            flow = saved.flow; symptoms = saved.symptoms; mood = saved.mood; notes = saved.notes; bbt = saved.bbt
            lhTest = saved.lhTest; mucus = saved.mucus; activity = saved.activity
            seededFields = saved
        } else if let current, current.unreadable == nil, fieldsNow.showsSameDay(as: saved) {
            revision = current.updated_at
            damaged = false
            seededFields = saved
        }
    }

    /// The unsent save these fields came from is the saved day now: typed input stays, and replaces
    /// that day. TWIN: Android DayEditorCard's seeding effect.
    private func adoptLandedSave() {
        guard draft == nil, landed != nil, let current else { return }
        shownDay = current
        revision = current.updated_at
        damaged = current.isDamaged
        seededFields = DayFields(day: current, defaultPrivate: defaultPrivate)
    }

    private func save() {
        let trimmedNotes = notes.trimmingCharacters(in: .whitespacesAndNewlines)
        onSave(
            CycleLogCreate(
                member_id: "", // filled by caller
                logged_on: date,
                flow: flow,
                symptoms: Array(symptoms),
                mood: mood,
                notes: trimmedNotes.isEmpty ? nil : trimmedNotes,
                // Convert the entered value back to °C for storage (the schema bound is °C).
                bbt: parseNumber(bbt)
                    .flatMap { metricValueOrNull("temperature",$0,tempUnitLabel(),"°C") },
                lh_test: lhTest,
                cervical_mucus: mucus,
                sexual_activity: activity,
                // An "off" nobody chose is left out: the server applies the setting as it
                // is when the day is saved, however long it waited in the queue.
                exclude_from_processing: keepPrivate || chosenPrivacy != nil || storedPrivacy != nil ? keepPrivate : nil,
                expected_updated_at: revision,
                // Only the confirmation leads here for a damaged day.
                replace_unreadable: damaged ? true : nil
            )
        )
    }

    var body: some View {
        SectionCard("Log a day") {
            if let personName { MutedText("For \(personName).") }
            FormActionMessage(error: submit.error, onRetry: submit.canRetry ? onRetry : nil,
                retryEnabled: submit.canRetry, failureRevision: submit.failureRevision, onStartNewAfterReview: onStartNew)
            Group {
                // A day can't be logged before it happens: a future-dated flow entry forges a
                // phantom period start that corrupts every derived average.
                DateField("Date", value: date, max: cycleTodayIso()) { onSelectDate($0) }
                if let held, !editingUnsent {
                    MutedText(held)
                    Button(CYCLE_DAY_EDIT_UNSENT, action: onEditUnsent).frame(minHeight: 44)
                }
                if fieldsHeld && !dayFailed { CenteredLoader() }
                if draft != nil, !draftIsAttempt, !editingUnsent, let dayShown, dayShown.unreadable == nil { SavedDayPanel(day: dayShown) }
                if let note = dayShown.flatMap({ unreadableNote($0) }) { MutedText(note) }

                Group {
                Text("Flow")
                    .font(.subheadline)
                    .fontWeight(.medium)
                ChipRow(
                    options: [("", "None")] + FLOW_OPTIONS.map { ($0, FLOW_LABEL[$0] ?? $0) },
                    selected: flow ?? "",
                    onSelect: { flow = $0.isEmpty ? nil : $0 }
                )

                Text("Symptoms")
                    .font(.subheadline)
                    .fontWeight(.medium)
                MultiChipRow(
                    options: COMMON_SYMPTOMS.map { ($0, $0) },
                    selected: symptoms,
                    onToggle: { s in
                        if symptoms.contains(s) { symptoms.remove(s) } else { symptoms.insert(s) }
                    }
                )

                Text("Mood")
                    .font(.subheadline)
                    .fontWeight(.medium)
                ChipRow(
                    options: COMMON_MOODS.map { ($0, $0) },
                    selected: mood ?? "",
                    onSelect: { m in mood = (mood == m) ? nil : m }
                )

                // Fertility-awareness (TTC + ovulation confirmation).
                FertilitySection(
                    bbt: bbt,
                    onBbt: { bbt = $0 },
                    lhTest: lhTest,
                    onLhTest: { lhTest = $0 },
                    mucus: mucus,
                    onMucus: { mucus = $0 },
                    activity: activity,
                    onActivity: { activity = $0 }
                )
                }
                .disabled(fieldsHeld || unsentUnopened || dayLocked)

                // "Keep private" — the same Tier-2 opt-out medications have. A private day is
                // filtered from the physician report, the caregiver digest and the assistant's
                // context; it still rides your own archive.
                // Chosen once the day's read has landed, so a choice never lands on a stored day
                // the person had not seen (the lock the medication form has too). Offline with no
                // day shown it is open: a new day there saves create-only.
                ToggleRow(label: "Keep this day private", checked: keepPrivate,
                          enabled: !unsentUnopened && !dayLocked && (landed != nil || (offlineState.offline && shownDay == nil))) { chosenPrivacy = $0 }
                if !privacyReady {
                    MutedText(privacyFailed ? "Couldn't load the privacy default. Choose privacy for this day or retry."
                        : "Loading privacy default. You can choose privacy for this day.")
                    if privacyFailed && !offlineState.offline { Button("Retry privacy default", action: onRetryPrivacy).frame(minHeight: 44) }
                }
                if dayFailed && !offlineState.offline {
                    MutedText("Couldn't load this day, so it can't be saved yet.")
                    Button("Load this day again", action: onRetryDay).frame(minHeight: 44)
                }
                MutedText(
                    "Excluded from shared reports, the caregiver digest and the assistant. Still yours, " +
                        "and still in your own backups and exports."
                )

                Field("Notes", text: $notes).disabled(fieldsHeld || unsentUnopened || dayLocked)

                if submit.error == nil, let error {
                    Text(error)
                        .font(.footnote)
                        .foregroundStyle(Color.brandDestructive)
                }
                if let held, editingUnsent {
                    MutedText(held)
                    Button("Load this day again", action: onReload).frame(minHeight: 44)
                } else if dayShown != nil && offlineState.offline && !replacesUnsent { MutedText("Connect to update or delete an existing cycle day.") }
                HStack(spacing: 8) {
                    Button(saving ? "Saving…" : damaged ? JournalUnreadableCopy.REPLACE_CONFIRM : dayShown != nil ? "Update day" : "Save day") {
                        if damaged { askReplace = true } else { save() }
                    }
                    .buttonStyle(.brandProminent)
                    .disabled(saving || (!bbt.isBlank && parseNumber(bbt) == nil) || held != nil || dayLocked || (landed == nil && !offlineState.offline) || !privacyReady || !(replacesUnsent || cycleDaySubmitAllowed(dayShown != nil, offlineState.offline)))
                    if current != nil && !editingUnsent && !dayLocked {
                        Button("Clear this day") { clearing = draft == nil ? revision : nil; confirmClear = true }
                            .font(.subheadline)
                            .disabled(offlineState.offline)
                    }
                }
            }
            .disabled(submit.editsLocked || clearingDay)
        }
        .confirmDialog(
            "Delete this day?",
            isPresented: $confirmClear,
            message: dayShown?.unreadable != nil ? CYCLE_DAMAGED_DELETE
                : "Everything logged on \(fmtDate(date)) — flow, symptoms, mood, temperature and "
                + "fertility notes — is removed. This can't be undone.",
            confirmLabel: "Delete day"
        ) {
            guard !offlineState.offline else { return }
            onClear(clearing)
        }
        .confirmDialog(
            JournalUnreadableCopy.REPLACE_TITLE,
            isPresented: Binding(get: { askReplace && damaged }, set: { askReplace = $0 }),
            message: JournalUnreadableCopy.REPLACE_BODY,
            confirmLabel: JournalUnreadableCopy.REPLACE_CONFIRM
        ) { save() }
        .onChange(of: landed) { _, _ in followLandedRead() }
        .onChange(of: editingUnsent) { _, editing in if !editing { adoptLandedSave() } }
        .onChange(of: submit.editsLocked) { _, _ in followLandedRead() }
    }
}

/// A day editor's fields, as shown. Equal fields mean the editor shows that day.
struct DayFields: Equatable {
    var flow: String?, symptoms: Set<String>, mood: String?, notes: String, bbt: String
    var lhTest: String?, mucus: String?, activity: String?, keepPrivate: Bool

    init(flow: String?, symptoms: Set<String>, mood: String?, notes: String, bbt: String,
         lhTest: String?, mucus: String?, activity: String?, keepPrivate: Bool) {
        self.flow = flow; self.symptoms = symptoms; self.mood = mood; self.notes = notes; self.bbt = bbt
        self.lhTest = lhTest; self.mucus = mucus; self.activity = activity; self.keepPrivate = keepPrivate
    }

    init(day: CycleLogOut?, defaultPrivate: Bool?) {
        self.init(flow: day?.flow, symptoms: Set(day?.symptoms ?? []), mood: day?.mood, notes: day?.notes ?? "",
                  bbt: Self.shownBbt(day?.bbt), lhTest: day?.lh_test, mucus: day?.cervical_mucus,
                  activity: day?.sexual_activity, keepPrivate: day?.exclude_from_processing ?? defaultPrivate ?? true)
    }

    init(draft: CycleLogCreate, defaultPrivate: Bool?) {
        self.init(flow: draft.flow, symptoms: Set(draft.symptoms), mood: draft.mood, notes: draft.notes ?? "",
                  bbt: Self.shownBbt(draft.bbt), lhTest: draft.lh_test, mucus: draft.cervical_mucus,
                  activity: draft.sexual_activity, keepPrivate: draft.exclude_from_processing ?? defaultPrivate ?? true)
    }

    /// The same day as `saved`, allowing for what a save normalises: notes are trimmed and a
    /// temperature is a number however it was typed ("36,5", "36.50"), converted back from the
    /// shown unit (to the two decimals the editor shows).
    func showsSameDay(as saved: DayFields) -> Bool {
        var mine = self, theirs = saved
        mine.notes = mine.notes.trimmingCharacters(in: .whitespacesAndNewlines)
        theirs.notes = theirs.notes.trimmingCharacters(in: .whitespacesAndNewlines)
        let a = parseNumber(mine.bbt), b = parseNumber(theirs.bbt)
        guard (a == nil) == (b == nil), a.map({ abs($0 - b!) < 0.005 }) ?? true else { return false }
        mine.bbt = ""; theirs.bbt = ""
        return mine == theirs
    }

    // BBT is stored canonically in °C; the editor shows it in the preferred unit.
    private static func shownBbt(_ celsius: Double?) -> String {
        celsius.map { formatDecimalInput(tidyNumber(metricValueOrNull("temperature", $0, "°C", tempUnitLabel())!)) } ?? ""
    }
}

/// Display text for a stored BBT value (drops a trailing ".0", like web's String(number)).
private func bbtText(_ v: Double) -> String {
    v == v.rounded(.towardZero) && abs(v) < Double(Int64.max)
        ? String(Int64(v))
        : String(v)
}

/// The "Fertility & temperature (optional)" block of the day editor: basal temp, LH test,
/// cervical mucus, and sexual activity. Mirrors the web CyclePage fertility section.
private struct FertilitySection: View {
    let bbt: String
    let onBbt: (String) -> Void
    let lhTest: String?
    let onLhTest: (String?) -> Void
    let mucus: String?
    let onMucus: (String?) -> Void
    let activity: String?
    let onActivity: (String?) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            MutedText("Fertility & temperature (optional)")

            DecimalField("Basal temp (\(tempUnitLabel()))", text: Binding(get: { bbt }, set: onBbt),
                placeholder: tempUnitLabel() == "°F" ? "97.70" : "36.50",
                error: !bbt.isBlank && parseNumber(bbt) == nil ? "Enter a number." : nil) { _, _ in }

            Text("Ovulation (LH) test")
                .font(.subheadline)
                .fontWeight(.medium)
            ChipRow(
                options: [("", "—"), ("positive", "Positive"), ("negative", "Negative")],
                selected: lhTest ?? "",
                onSelect: { onLhTest($0.isEmpty ? nil : $0) }
            )

            Text("Cervical mucus")
                .font(.subheadline)
                .fontWeight(.medium)
            ChipRow(
                options: [("", "—")] + MUCUS_OPTIONS.map { ($0, MUCUS_LABEL[$0] ?? $0) },
                selected: mucus ?? "",
                onSelect: { v in
                    let next = v.isEmpty ? nil : v
                    onMucus(mucus == next ? nil : next)
                }
            )

            Text("Sex")
                .font(.subheadline)
                .fontWeight(.medium)
            ChipRow(
                options: CYCLE_ACTIVITY_OPTIONS.map { ($0, ACTIVITY_LABEL[$0] ?? $0) },
                selected: activity ?? "",
                onSelect: { a in onActivity(activity == a ? nil : a) }
            )
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 8).fill(Color.brandMuted.opacity(0.4)))
    }
}

struct CycleCalendarCard: View {
    let logByDay: [String: CycleLogOut]
    let stats: CycleStats
    let selected: String
    let onSelect: (String) -> Void

    // YYYY-MM anchor, defaults to the selected day's month.
    @State private var anchor: YearMonth
    @State private var activeDate: String?
    @FocusState private var focusedDate: String?

    init(
        logByDay: [String: CycleLogOut],
        stats: CycleStats,
        selected: String,
        onSelect: @escaping (String) -> Void
    ) {
        self.logByDay = logByDay
        self.stats = stats
        self.selected = selected
        self.onSelect = onSelect
        self._anchor = State(initialValue: YearMonth.from(LocalDate.parse(selected) ?? LocalDate.now()))
    }

    private var monthTitle: String {
        fmtCalendarHeading(String(format: "%04d-%02d-01", anchor.year, anchor.month))
    }

    var body: some View {
        SectionCard("Calendar") {
            HStack {
                Button {
                    anchor = anchor.minusMonths(1)
                } label: {
                    Image(systemName: "chevron.left")
                }
                .accessibilityLabel("Previous month")
                Spacer(minLength: 0)
                Text(monthTitle)
                    .font(.body)
                    .fontWeight(.medium)
                Spacer(minLength: 0)
                Button {
                    anchor = anchor.plusMonths(1)
                } label: {
                    Image(systemName: "chevron.right")
                }
                .accessibilityLabel("Next month")
            }

            // Preserve the Sunday-first visual rows; the keyboard twin receives weekStartsOn=0.
            HStack(spacing: 0) {
                ForEach(Array(["S", "M", "T", "W", "T", "F", "S"].enumerated()), id: \.offset) { _, d in
                    MutedText(d)
                        .frame(maxWidth: .infinity)
                }
            }

            let first = anchor.atDay(1)
            let startBlanks = first.dayOfWeek % 7 // Mon=1..Sun=7 → Sun=0
            let daysInMonth = first.plusMonths(1).minusDays(1).dayOfMonth
            let cells: [String?] = Array(repeating: nil, count: startBlanks)
                + (1...daysInMonth).map { anchor.atDay($0).description }
            let today = cycleTodayIso()

            ForEach(Array(cells.chunked(7).enumerated()), id: \.offset) { _, week in
                HStack(spacing: 0) {
                    ForEach(Array(week.enumerated()), id: \.offset) { _, iso in
                        Group {
                            if let iso {
                                dayCell(iso, today: today)
                                    .id(iso) // TWIN: Android CycleCalendarCard key(iso).
                            } else {
                                Color.clear
                            }
                        }
                        .aspectRatio(1, contentMode: .fit)
                        .frame(maxWidth: .infinity)
                    }
                    // Pad short final week so columns stay aligned.
                    ForEach(0..<(7 - week.count), id: \.self) { _ in
                        Color.clear
                            .aspectRatio(1, contentMode: .fit)
                            .frame(maxWidth: .infinity)
                    }
                }
            }

            // Legend.
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 12) {
                    ForEach(Array(MARK_STYLE.enumerated()), id: \.offset) { _, pair in
                        HStack(spacing: 4) {
                            Circle().fill(pair.1.dot).frame(width: 8, height: 8)
                            MutedText(pair.1.label)
                        }
                    }
                }
            }
        }
        .onChange(of: anchor) { _, _ in monthChanged() }
    }

    private func monthChanged() {
        let start: String = anchor.atDay(1).description
        let end: String = anchor.atDay(1).plusMonths(1).minusDays(1).description
        let active: String = dateGridFallback(activeDate ?? cycleTodayIso(), start, end)
        activeDate = active
        if focusedDate != nil { focusedDate = active }
        // TWIN: Android CycleCalendarCard's polite live region; web/viewer Cycle use MonthGrid.
        let announcement: String = "Visible dates: \(fmtDate(start)) to \(fmtDate(end)). Active date: \(fmtDate(active))."
        announce(announcement)
    }

    @ViewBuilder
    private func dayCell(_ iso: String, today: String) -> some View {
        let mark = classifyDay(iso, logByDay, stats)
        let isSel = iso == selected
        let isFuture = daysBetween(iso, today) > 0
        let dayNum: String = Int(iso.suffix(2)).map(String.init) ?? String(iso.suffix(2))
        let monthStart: String = anchor.atDay(1).description
        let monthEnd: String = anchor.atDay(1).plusMonths(1).minusDays(1).description
        let tabStop: String = activeDate ?? dateGridFallback(today, monthStart, monthEnd)
        let ring: Color = isSel ? Color.brandPrimary : (iso == today ? Color.brandBorder : Color.clear)
        let label: String = dayCellLabel(iso, mark: mark, selected: isSel)
        Button {
            // A day can't be logged before it happens — the month picker reaches future
            // months, and a future-dated flow entry forges a phantom period start.
            activeDate = iso
            if !isFuture { onSelect(iso) }
        } label: {
            VStack(spacing: 2) {
                Text(dayNum)
                    .font(.footnote)
                    .foregroundStyle(Color.brandForeground)
                if let mark {
                    Circle()
                        .fill(markStyle(mark).dot)
                        .frame(width: 6, height: 6)
                } else {
                    Color.clear.frame(width: 6, height: 6)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .stroke(ring, lineWidth: isSel ? 2 : 1)
        )
        // TWIN: Android CycleCalendarCard keeps future dates visibly and semantically disabled.
        .disabled(isFuture)
        .focusable(tabStop == iso)
        .focused($focusedDate, equals: iso)
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(focusedDate == iso ? Color.primary : Color.clear, lineWidth: 2))
        .modifier(DateGridKeys { key in
            let next = dateGridMove(iso, key, "month", monthStart, monthEnd, 0)
            activeDate = next
            if key.hasPrefix("Page"), let date = LocalDate.parse(next) { anchor = YearMonth.from(date) }
            focusedDate = next
        })
        // Colour is the visual channel; the label carries the same meaning for VoiceOver
        // ("Period, logged", "Fertile window", …).
        .accessibilityLabel(label)
    }

    private func dayCellLabel(_ iso: String, mark: DayMark?, selected: Bool) -> String {
        var label = fmtDate(iso)
        if let mark {
            label += ", \(markStyle(mark).label)"
            if mark != .LOGGED && logByDay[iso] != nil { label += ", logged" }
        }
        if selected { label += ", selected" }
        return label
    }
}

/// "Log your cycle" daily reminder — a recurring calendar event (event_type "cycle") that
/// nudges the user each day to log their cycle. Decoupled/self-clearing like the sleep
/// reminder: it suppresses itself once that day is logged (backend). Mirrors the web
/// `CycleReminderCard` (web/src/pages/CyclePage.tsx) + the sleep reminder in SleepScreen.swift;
/// reuses the same events repo/API + EventCreate DTO — no new endpoints.
private struct CycleReminderCard: View {
    @ObservedObject private var offlineState = OfflineState.shared
    let existing: LoadState<[EventOut]>
    let onRetryExisting: () -> Void
    // This person's create in flight or failed (nil when there is neither).
    let write: CreateSubmit?
    var onRetry: (() -> Void)? = nil
    var onStartNewAfterReview: (() -> Void)? = nil
    let onCreate: (EventCreate) -> Void
    let onClear: (EventOut) -> Void
    let onTurnOn: (EventOut) -> Void
    let memberId: String

    @State private var time = "20:00"

    var body: some View {
        SectionCard("Daily reminder") {
            // Offering "Remind me daily" is saying there is no reminder yet.
            ReadFactSection(existing, subject: "your cycle reminders", onRetry: onRetryExisting) { reminders in
                if reminders.isEmpty {
                    createForm
                } else {
                    ForEach(reminders) { e in
                        HStack {
                            Text("Daily\(eventTimeLabel(e).map { " at \($0)" } ?? "") — “Log your cycle”\(e.remind ? "" : " · Off")")
                                .font(.body)
                                .frame(maxWidth: .infinity, alignment: .leading)
                            TurnOnReminder(event: e, onTurnOn: onTurnOn)
                                .disabled(offlineState.offline || write?.editsLocked == true)
                            Button("Clear") { onClear(e) }
                                .font(.subheadline)
                                .disabled(offlineState.offline || write?.editsLocked == true)
                        }
                        .padding(.vertical, 6)
                    }
                }
            }
                FormActionMessage(error: write?.error,
                    onRetry: write?.canRetry == true ? onRetry : nil,
                    retryEnabled: write?.saving != true && !offlineState.offline,
                    failureRevision: write?.failureRevision ?? 0,
                    onStartNewAfterReview: write?.phase == .PARKED ? onStartNewAfterReview : nil)
            if offlineState.offline { MutedText("Connect to create or remove cycle reminders.") }
            MutedText("We'll nudge you to log each day; the reminder clears itself once you've logged that day.")
        }
    }

    @ViewBuilder private var createForm: some View {
        TimeField("Time", value: time) { time = $0 }.disabled(write?.editsLocked == true)
        Button {
            onCreate(
                EventCreate(
                    member_id: memberId,
                    event_type: "cycle",
                    scheduled_for: cycleTodayIso(),
                    scheduled_time: time.trimmingCharacters(in: .whitespaces),
                    timezone: eventTimezone(time),
                    title: "Log your cycle",
                    recurrence_interval: 1,
                    recurrence_unit: "day",
                    reminder_days_before: 0
                )
            )
        } label: {
            Text(write?.saving == true ? "Saving…" : "Remind me daily")
                .frame(maxWidth: .infinity)
        }
        .buttonStyle(.brandProminent)
        .disabled(time.trimmingCharacters(in: .whitespaces).isEmpty || write?.saving == true || write?.editsLocked == true || offlineState.offline)
        .padding(.top, 8)
    }
}

/// Expected typical cycle/period length — seeds predictions before enough cycles are logged to
/// measure the real averages (Tier-0). TWIN: web CyclePage `CycleSettingsCard`.
private struct CycleSettingsCard: View {
    @ObservedObject private var offlineState = OfflineState.shared
    let pref: CyclePreferenceOut?
    let saving: Bool
    let onSave: (Int?, Int?, Bool) -> Void

    @State private var cycle: String
    @State private var period: String
    @State private var suppresses: Bool

    init(pref: CyclePreferenceOut?, saving: Bool, onSave: @escaping (Int?, Int?, Bool) -> Void) {
        self.pref = pref
        self.saving = saving
        self.onSave = onSave
        self._cycle = State(initialValue: pref?.expected_cycle_length.map(String.init) ?? "")
        self._period = State(initialValue: pref?.expected_period_length.map(String.init) ?? "")
        self._suppresses = State(initialValue: pref?.suppresses_ovulation ?? false)
    }

    var body: some View {
        SectionCard("Expected cycle length") {
            HStack(alignment: .top, spacing: 12) {
                Field(
                    "Cycle (days)",
                    text: Binding(get: { cycle }, set: { cycle = $0.filter(\.isNumber) }),
                    placeholder: "e.g. 28",
                    keyboard: .numberPad
                )
                Field(
                    "Period (days)",
                    text: Binding(get: { period }, set: { period = $0.filter(\.isNumber) }),
                    placeholder: "e.g. 5",
                    keyboard: .numberPad
                )
            }
            if offlineState.offline { MutedText("Connect to save cycle settings.") }
            Button {
                onSave(
                    Int(cycle.trimmingCharacters(in: .whitespaces)),
                    Int(period.trimmingCharacters(in: .whitespaces)),
                    suppresses
                )
            } label: {
                Text(saving ? "Saving…" : "Save")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.brandProminent)
            .disabled(saving || offlineState.offline)
            .padding(.top, 8)
            MutedText(
                "Used to predict your next period and fertile window from your very first logged " +
                    "cycle. Once you've logged a few cycles, your measured average takes over. Leave " +
                    "blank to use the 28-day default."
            )
            // Ovulation-suppressing contraception. Asked, never inferred from your medication
            // list: deriving contraception use from a supplement name is exactly the inference
            // the reproductive threat model refuses to make.
            Divider()
            ToggleRow(label: "My contraception stops ovulation", checked: suppresses) {
                suppresses = $0
            }
            MutedText(
                "For a continuous pill, hormonal IUD or implant. Periods and symptoms are still " +
                    "tracked; the fertile window and ovulation day are hidden, because there isn't " +
                    "one to predict. Remember to press Save."
            )
        }
    }
}

private struct InsightsCard: View {
    let stats: CycleStats

    var body: some View {
        SectionCard("Cycle insights") {
            if stats.completedCycles == 0 {
                MutedText(
                    "Log a few periods and your average cycle length, period length and predictions " +
                        "will appear here."
                )
            } else {
                let regularity: String = {
                    switch stats.regularity {
                    case "regular": return "Regular"
                    case "irregular": return "Irregular"
                    default: return "—"
                    }
                }()
                let tiles: [(String, String)] = [
                    ("Avg cycle length", stats.avgCycleLength.map { "\($0)d" } ?? "—"),
                    ("Avg period length", stats.avgPeriodLength.map { "\($0)d" } ?? "—"),
                    ("Regularity", regularity),
                    ("Cycles logged", "\(stats.completedCycles)"),
                ]
                LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], alignment: .leading, spacing: 12) {
                    ForEach(Array(tiles.enumerated()), id: \.offset) { _, tile in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(tile.1)
                                .font(.headline)
                                .fontWeight(.semibold)
                            MutedText(tile.0)
                        }
                        .padding(.vertical, 4)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                if let range = stats.cycleLengthRange {
                    MutedText("Cycle length range: \(range.0)–\(range.1)d")
                }
            }
        }
    }
}

/// Basal body temperature chart — shows the post-ovulation biphasic shift. Reuses the shared
/// [MeasurementChart] (same as the insulin chart) by mapping BBT points into its measurement
/// shape. Self-hides below 2 points. Mirrors the web "Basal body temperature" card.
private struct BbtChartCard: View {
    let logs: [CycleLogOut]
    let stats: CycleStats

    var body: some View {
        let series = bbtSeries(logs)
        if series.count >= 2 {
            SectionCard("Basal body temperature") {
                // Stored in °C; chart in the user's preferred unit.
                let pts = series.compactMap { p -> MeasurementOut? in
                    guard let value = metricValueOrNull("temperature",p.value,"°C",tempUnitLabel()) else { return nil }
                    return MeasurementOut(
                        id: p.date,
                        member_id: "",
                        metric_type: "other",
                        unit: tempUnitLabel(),
                        measured_at: civilNoonIso(p.date),
                        value: value,
                        value2: nil,
                        custom_metric: "BBT"
                    )
                }
                MeasurementChart(points: pts, refLow: nil, refHigh: nil, yLabel: "BBT (\(tempUnitLabel()))", trendCaption: true)
                MutedText(
                    "A sustained rise of ~0.3°C usually follows ovulation — the biphasic pattern confirms " +
                        "ovulation has occurred (it doesn't predict it in advance)."
                        + (stats.ovulationSource == "bbt" && stats.ovulationConfirmed != nil
                            ? " Your chart shows that shift, so ovulation is marked as confirmed on "
                                + "\(fmtDate(stats.ovulationConfirmed!))."
                            : "")
                )
            }
        }
    }
}

// Per-phase bar colours (mirror web PHASE_BAR_COLOR: clay/steel/teal/ochre).
private let PHASE_BAR_COLOR: [Phase: Color] = [
    .MENSTRUAL: toneColor(.CLAY),
    .FOLLICULAR: toneColor(.STEEL),
    .FERTILE: Color.brandPrimary,
    .LUTEAL: toneColor(.OCHRE),
    .LATE: toneColor(.CLAY),
    .PREGNANCY: toneColor(.PLUM),
    .POSTPARTUM: toneColor(.PLUM),
    .UNKNOWN: Color.brandMuted,
]

/// Symptom patterns by phase — per symptom, a horizontal stacked bar of its per-phase
/// distribution + a "mostly in <phase>" caption, with a phase legend. Self-hides when no
/// symptom recurs ≥2 times in classifiable cycles. Mirrors the web PhasePatterns.
private struct SymptomPatternsCard: View {
    let logs: [CycleLogOut]
    let stats: CycleStats

    var body: some View {
        let patterns = symptomPhasePatterns(logs, stats)
        if !patterns.isEmpty {
            let phases = patternPhases(stats)
            let shown = Array(patterns.prefix(8))
            // Bar LENGTH encodes how often the symptom occurs, scaled to the most frequent one;
            // the phase split rides inside that length. Normalising every bar to full width made
            // a 14-day symptom and a 4-day symptom identical, so the chart implied everything was
            // equally common.
            let busiest = max(1, shown.map { $0.total }.max() ?? 1)
            SectionCard("Symptom patterns by phase") {
                ForEach(Array(shown.enumerated()), id: \.offset) { _, p in
                    HStack {
                        Text(p.symptom)
                            .font(.subheadline)
                        Spacer(minLength: 0)
                        MutedText(
                            "\(p.total) day\(p.total == 1 ? "" : "s")"
                                + (p.topPhase.map { " · mostly in \((PHASE_LABEL[$0] ?? "").lowercased())" } ?? "")
                        )
                    }
                    // Stacked distribution bar — each phase a width-weighted segment.
                    let desc = "\(p.symptom): \(p.total) days — " + phases
                        .filter { (p.byPhase[$0] ?? 0) > 0 }
                        .map { "\(PHASE_LABEL[$0] ?? "") \(p.byPhase[$0] ?? 0)" }
                        .joined(separator: ", ")
                    GeometryReader { g in
                        HStack(spacing: 0) {
                            ForEach(phases, id: \.self) { ph in
                                let c = p.byPhase[ph] ?? 0
                                if c > 0 {
                                    Rectangle()
                                        .fill(PHASE_BAR_COLOR[ph] ?? Color.brandMutedFg)
                                        .frame(width: g.size.width * CGFloat(c) / CGFloat(busiest))
                                }
                            }
                            Spacer(minLength: 0)
                        }
                    }
                    .frame(height: 8)
                    .background(Capsule().fill(Color.brandMuted))
                    .clipShape(Capsule())
                    .accessibilityLabel(desc)
                    .padding(.bottom, 4)
                }
                // Phase legend.
                HStack(spacing: 12) {
                    ForEach(phases, id: \.self) { ph in
                        HStack(spacing: 4) {
                            Circle()
                                .fill(PHASE_BAR_COLOR[ph] ?? Color.brandMutedFg)
                                .frame(width: 8, height: 8)
                            MutedText(PHASE_LABEL[ph] ?? "")
                        }
                    }
                }
            }
        }
    }
}

// TWIN: Android CycleScreen.kt intimacyHistory. Keep period fields out of the focused view.
func intimacyHistory(_ logs: [CycleLogOut]) -> [CycleLogOut] {
    // A day that can't be opened may be one of them, so it is listed.
    logs.filter { ["protected", "unprotected"].contains($0.sexual_activity ?? "") || $0.unreadable != nil }.map { log in
        var day = log
        day.flow = nil
        day.symptoms = []
        day.mood = nil
        day.notes = nil
        day.bbt = nil
        day.lh_test = nil
        day.cervical_mucus = nil
        return day
    }.sorted { $0.logged_on > $1.logged_on }
}

// TWIN: Android CycleScreen.kt intimacyCaptureStatus. A failed read cannot undo a saved receipt.
func intimacyCaptureStatus(_ write: OfflineQueue.PendingWrite) -> String {
    if write.failureStatus != nil { return "Needs review" }
    if write.confirmedId != nil { return "Saved" }
    return "Waiting to send"
}

@MainActor
private func deleteDay(_ day: CycleLogOut, repo: DossierMDRepository, familyId: String, actions: ActionWrites, blocked: @escaping @MainActor () -> Bool = { false },
                       onDeleted: @escaping @MainActor () -> Void = {}, onChanged: @escaping @MainActor () -> Void) {
    actions.run("day|\(day.id)", "Couldn't delete this day.", deleting: true, canRetry: { !($0 is LocalWriteRefusal) }) {
        if await blocked() { throw LocalWriteRefusal(message: CYCLE_DAY_ENTRY_OPEN) }
        do {
            try await repo.deleteCycle(familyId, day.id, expectedUpdatedAt: day.updated_at ?? "")
        } catch where isCycleDayConflict(error) {
            // Nothing was deleted: the list shows the day as it is saved now.
            await MainActor.run { onChanged() }
            throw LocalWriteRefusal(message: CYCLE_DAY_DELETE_CONFLICT)
        }
    } onLanded: { onDeleted() } onDone: { onChanged() }
}

private struct IntimacyHistory: View {
    let vm: MainViewModel
    let session: Session
    let memberId: String?
    @State private var logsState: LoadState<[CycleLogOut]> = .loading
    @State private var refresh = 0
    @StateObject private var captures = PendingCaptures()
    @StateObject private var actions = ActionWrites()
    @State private var logOpen = false
    @State private var membersState: LoadState<[MemberDto]> = .loading

    private var pendingIntimacy: [OfflineQueue.PendingWrite] {
        let saved: Set<String> = Set((logsState.value ?? []).map(\.id))
        return captures.current(vm.repo).writes.filter { (write: OfflineQueue.PendingWrite) -> Bool in
            guard write.familyId == session.activeFamilyId, write.kind == "intimacy" else { return false }
            guard let confirmed = write.confirmedId else { return true }
            return !saved.contains(confirmed)
        }
    }

    var body: some View {
        ScreenColumn("Intimacy") {
            MutedText("Your logged intimacy days.")
            // The page is the only home for these days, so it logs one too (Cycle may be switched off).
            if canEdit(session), memberId != nil {
                Button("Log intimacy") { logOpen = true }
            }
            ForEach(pendingIntimacy, id: \.idempotencyKey) { write in
                if let day = try? JSONDecoder().decode(IntimacyLogCreate.self, from: Data(write.bodyJson.utf8)),
                   day.member_id == memberId {
                    SectionCard(intimacyCaptureStatus(write)) {
                        Text(fmtDate(day.logged_on))
                        MutedText(ACTIVITY_LABEL[day.sexual_activity ?? ""] ?? "Intimacy")
                    }
                }
            }
            if logsState.isLoading {
                ProgressView()
            } else if logsState.error != nil {
                SectionReadError(message: LIST_READ_ERROR) { refresh += 1 }
            } else {
                RecentEntriesCard(logs: intimacyHistory(logsState.value ?? []),
                    onSelectDay: { _ in },
                    onDelete: !canEdit(session) ? nil : { day in
                        deleteDay(day, repo: vm.repo, familyId: session.activeFamilyId, actions: actions) { refresh += 1 }
                    }, intimacyOnly: true)
            }
        }
        .actionWriteErrors(actions)
        .observeCaptures(vm.repo, captures, "\(session.me.id)|\(session.activeFamilyId)")
        .onChange(of: captures.confirmations) { _, _ in refresh += 1 }
        .loadTask(id: session.activeFamilyId, into: $membersState) { try await vm.repo.api.members(session.activeFamilyId) }
        .loadTask(id: "\(session.activeFamilyId)|\(memberId ?? "")|\(refresh)", into: $logsState) {
            guard let memberId else { return [] }
            return try await vm.repo.api.cycleLogs(session.activeFamilyId, memberId: memberId,
                since: "1900-01-01", limit: 10000, intimacyOnly: true)
        }
        .background {
            if let memberId {
                IntimacyDialog(repo: vm.repo, familyId: session.activeFamilyId, memberId: memberId,
                    memberName: membersState.value?.first { $0.id == memberId }?.display_name, isPresented: $logOpen)
            }
        }
    }
}

private struct RecentEntriesCard: View {
    @ObservedObject private var offlineState = OfflineState.shared
    let logs: [CycleLogOut]
    let onSelectDay: (String) -> Void
    // Null = read-only (viewer): the list renders without delete actions.
    let onDelete: ((CycleLogOut) -> Void)?
    var intimacyOnly = false

    // Deleting a day is irreversible and the trash icon is the only visible affordance on every
    // row, so it asks first (the twin of the web ConfirmDialog). The row is held separately from
    // the presentation flag so the confirm action still sees it after SwiftUI dismisses.
    @State private var pendingDelete: CycleLogOut? = nil
    @State private var confirmDelete = false

    /// The Intimacy list deletes only a damaged day: any other holds more than it shows.
    private func deletable(_ l: CycleLogOut) -> Bool {
        onDelete != nil && (l.isDamaged || !intimacyOnly && l.unreadable == nil)
    }

    var body: some View {
        SectionCard(intimacyOnly ? "Intimacy days" : "Recent entries") {
            if onDelete != nil && offlineState.offline && (!intimacyOnly || logs.contains(where: deletable)) {
                MutedText(intimacyOnly ? "Connect to delete damaged entries." : "Connect to delete cycle entries.")
            }
            if logs.isEmpty {
                MutedText(
                    intimacyOnly
                        ? "No intimacy days yet. Entries are saved here, and never included in reports or shares."
                        : onDelete != nil
                            ? "No entries yet — log a day above to get started."
                            : "No entries yet."
                )
            } else {
                ForEach(intimacyOnly ? logs : Array(logs.prefix(20))) { l in
                    HStack(spacing: 8) {
                        Button {
                            onSelectDay(l.logged_on)
                        } label: {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 6) {
                                    Text(fmtDate(l.logged_on))
                                        .font(.body)
                                        .foregroundStyle(Color.brandForeground)
                                    if let f = l.flow {
                                        TagChip(text: FLOW_LABEL[f] ?? f)
                                    }
                                    if let m = l.mood {
                                        TagChip(text: m)
                                    }
                                    // Compact fertility summary — a BBT-only day must not render as
                                    // a bare date row. BBT is stored in °C; show in the pref unit
                                    // like the editor.
                                    if let b = l.bbt {
                                        TagChip(text: "\(bbtText(tidyNumber(metricValueOrNull("temperature",b, "°C", tempUnitLabel())!)))\(tempUnitLabel())")
                                    }
                                    if let lh = l.lh_test {
                                        TagChip(text: lh == "positive" ? "LH +" : "LH −")
                                    }
                                    if let cm = l.cervical_mucus {
                                        TagChip(text: MUCUS_LABEL[cm] ?? cm)
                                    }
                                    // Intercourse was writable but never readable back — you
                                    // could log it and then only see it again by reopening that
                                    // day's editor. It's a fertility signal people log precisely
                                    // to read against the window.
                                    if let sa = l.sexual_activity, sa != "none" {
                                        TagChip(text: ACTIVITY_LABEL[sa] ?? sa)
                                    }
                                    if l.exclude_from_processing {
                                        TagChip(text: "Private", systemImage: "lock")
                                    }
                                }
                                if let note = unreadableNote(l) { MutedText(note) }
                                if !l.symptoms.isEmpty {
                                    MutedText(l.symptoms.joined(separator: ", "))
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .disabled(intimacyOnly)
                        if deletable(l) {
                            Button {
                                pendingDelete = l
                                confirmDelete = true
                            } label: {
                                Image(systemName: "trash")
                                    .foregroundStyle(Color.brandMutedFg)
                            }
                            .accessibilityLabel("Delete entry")
                            .disabled(offlineState.offline)
                        }
                    }
                    .padding(.vertical, 4)
                }
            }
        }
        .confirmDialog(
            "Delete this day?",
            isPresented: $confirmDelete,
            message: pendingDelete.map {
                $0.unreadable != nil ? CYCLE_DAMAGED_DELETE : "Everything logged on \(fmtDate($0.logged_on)) — flow, symptoms, mood, temperature "
                    + "and fertility notes — is removed. This can't be undone."
            },
            confirmLabel: "Delete day"
        ) {
            guard !offlineState.offline else { return }
            if let l = pendingDelete { onDelete?(l) }
            pendingDelete = nil
        }
    }
}

private struct TagChip: View {
    let text: String
    var systemImage: String? = nil

    var body: some View {
        HStack(spacing: 3) {
            if let systemImage {
                Image(systemName: systemImage)
                    .font(.system(size: 10))
                    .accessibilityHidden(true)
            }
            Text(text)
        }
        .font(.caption2)
        .foregroundStyle(Color.brandMutedFg)
        .padding(.horizontal, 8)
        .padding(.vertical, 2)
        .overlay(Capsule().stroke(Color.brandBorder, lineWidth: 1))
    }
}

/// Compact per-person cycle summary for the profile page — renders ONLY when the person has
/// cycle data (so it doesn't clutter every member's page), mirroring CycleCard.tsx. Reuses the
/// shared [analyzeCycles] so its numbers match the full Cycle screen. [onOpen] navigates there.
struct PersonCycleCard: View {
    let logs: [CycleLogOut]
    let options: CycleOptions
    let onOpen: () -> Void

    var body: some View {
        if !logs.isEmpty { // not a tracker → don't show
            let stats = analyzeCycles(logs, cycleTodayIso(), options)
            let last = logs.first!
            SectionCard {
                HStack {
                    Text("Cycle")
                        .font(.headline)
                        .fontWeight(.semibold)
                    Spacer(minLength: 0)
                    Button("Open", action: onOpen)
                        .font(.subheadline)
                }
                // Postpartum pauses the predictions as a pregnancy does: there is no cycle day to count.
                if stats.phase == .PREGNANCY || stats.phase == .POSTPARTUM {
                    HStack(spacing: 12) {
                        PhaseBadge(phase: stats.phase)
                        MutedText("predictions paused")
                    }
                } else if stats.lastPeriodStart != nil {
                    HStack(spacing: 12) {
                        Text("Day \(stats.currentCycleDay.map(String.init) ?? "—")")
                            .font(.title3)
                            .fontWeight(.bold)
                        PhaseBadge(phase: stats.phase)
                        if let until = stats.daysUntilNextPeriod {
                            MutedText(estimateLabel(until, .PERIOD))
                        }
                    }
                } else {
                    MutedText("No period logged yet.")
                }
                MutedText(
                    "Last entry \(fmtDate(last.logged_on))"
                        + (last.flow.map { " · \(FLOW_LABEL[$0] ?? $0)" } ?? "")
                        + (stats.avgCycleLength.map { " · avg cycle \($0)d" } ?? "")
                )
            }
        }
    }
}

// Kotlin `chunked` parity for the calendar rows.
private extension Array {
    func chunked(_ size: Int) -> [[Element]] {
        guard size > 0 else { return [self] }
        return stride(from: 0, to: count, by: size).map { Array(self[$0..<Swift.min($0 + size, count)]) }
    }
}
