import Foundation

// TWIN: web/src/lib/readiness.ts ↔ Android ui/Readiness.kt — keep the weights, the z→score
// mapping, the sleep curve and the band thresholds byte-for-byte identical.

/// Daily readiness — "how recovered are you today, relative to your own normal".
///
/// Deliberately NOT a proprietary black box. Every sub-signal is scored, weighted and
/// RETURNED alongside the number, so the UI can always answer "why 72?". This mirrors
/// `holisticSleepQuality` in `Screens/SleepScreen.swift` — same house style, same contract:
/// degrade to `nil` rather than guess when the signal isn't there.
///
/// Two different scoring strategies, on purpose:
///
///  - **HRV and resting heart rate are scored against YOUR OWN trailing baseline** (a z-score).
///    Population bands for these are meaningless — a resting HR of 45 is excellent in a
///    trained adult and alarming in an untrained one, and absolute HRV varies several-fold
///    between healthy people and between measurement methods. Only deviation from your own
///    normal carries information. This is also why `metricNormalRange` deliberately has no
///    band for hrv/hrv_sdnn.
///  - **Sleep duration is scored on an absolute curve.** Unlike HRV there IS a broadly valid
///    population need (~7-9h for adults), and scoring it against a personal baseline would
///    hand someone chronically sleeping five hours a perfect sleep score for sleeping five
///    hours again — exactly the wrong signal.
///
/// Everything is computed on-device from already-decrypted data; nothing here round-trips
/// to the server.

private func clampN(_ v: Double, _ lo: Double, _ hi: Double) -> Double { max(lo, min(hi, v)) }

/// Relative weights. Renormalised over whichever signals are actually present, so a person
/// with no wearable still gets an honest score from sleep + how they feel. HRV carries the
/// most weight because it carries the most day-to-day recovery information.
struct ReadinessWeights {
    let hrv: Double
    let restingHr: Double
    let sleep: Double
    let subjective: Double
}

let READINESS_WEIGHTS = ReadinessWeights(hrv: 0.35, restingHr: 0.25, sleep: 0.25, subjective: 0.15)

/// Trailing days used to build a personal baseline, and the minimum needed to use one.
/// Below the minimum the signal is SKIPPED rather than scored against a noisy mean —
/// a readiness score built on three days of history would be invented, not measured.
let BASELINE_WINDOW_DAYS = 30
let BASELINE_MIN_DAYS = 7

/// The subjective `readiness_checkin` questionnaire's maximum score (5 items x 0-3).
let SUBJECTIVE_MAX = 15

struct ReadinessContributor {
    /// Stable key so clients can map to an icon without parsing the label:
    /// "hrv" | "resting_hr" | "sleep" | "subjective".
    let key: String
    let label: String
    /// Plain-language reason, e.g. "4 bpm above your 30-day average".
    let detail: String
    /// This signal's 0-100 sub-score.
    let score: Double
    let weight: Double
    let tone: String // "good" | "bad" | "neutral"
}

struct Readiness {
    let score: Int
    let band: String // "primed" | "ready" | "steady" | "take_it_easy"
    let headline: String
    let contributors: [ReadinessContributor]
    /// Which signals were available, for a "based on…" line.
    let sensors: [String]
}

struct ReadinessInput {
    /// HRV (RMSSD) readings. Legacy `other:hrv` rows are folded in via the series key.
    var hrv: [MeasurementOut]? = nil
    var restingHr: [MeasurementOut]? = nil
    var sleep: [SleepEntryOut]? = nil
    /// Today's subjective readiness_checkin total (0-15), if one was taken.
    var subjective: Double? = nil
    /// ISO date (YYYY-MM-DD) to score. Defaults to today.
    var on: String? = nil
}

private func dayOf(_ iso: String) -> String { String(iso.prefix(10)) }

/// Mean and population SD of a numeric list.
private func meanSd(_ values: [Double]) -> (mean: Double, sd: Double) {
    let mean = values.reduce(0, +) / Double(values.count)
    let sd = (values.map { ($0 - mean) * ($0 - mean) }.reduce(0, +) / Double(values.count)).squareRoot()
    return (mean: mean, sd: sd)
}

/// Map a z-score to 0-100. Sitting exactly ON your baseline scores 70 — "ready", not a
/// mediocre 50: being normal for you IS the healthy default state, and a scale that called
/// it average would make every ordinary day read as a warning.
func zToScore(_ z: Double) -> Double {
    clampN(70 + z * 18, 0, 100)
}

/// Sleep duration (hours) to 0-100 on an absolute curve. Flat 100 at/above 7h — oversleeping
/// is too weak and too confounded a signal to penalise here.
func sleepDurationScore(_ hours: Double) -> Double {
    if hours >= 7 { return 100 }
    if hours >= 6 { return 70 + (hours - 6) * 30 }
    if hours >= 5 { return 40 + (hours - 5) * 30 }
    if hours >= 4 { return 15 + (hours - 4) * 25 }
    return clampN(hours * 3.75, 0, 15)
}

/// Readings for one series on a given day (mean if several), plus the trailing baseline.
private struct DayBaseline {
    let value: Double
    let mean: Double
    let sd: Double
    let days: Int
}

private func dayValueAndBaseline(_ rows: [MeasurementOut], _ on: String) -> DayBaseline? {
    guard let onDay = LocalDate.parse(on)?.toEpochDay else { return nil }
    let windowStart = onDay - BASELINE_WINDOW_DAYS

    var todays: [Double] = []
    // Collapsed to ONE value per day before averaging. Today is already a per-day mean, so a
    // baseline over raw readings would compare unlike things — and a day that happened to sync
    // twenty readings would outvote twenty ordinary days.
    var byDay: [String: [Double]] = [:]
    for m in rows {
        guard let v = measurementForDisplay(m,metricDefinition(seriesKey(m))?.canonical_unit)?.value else { continue }
        if !v.isFinite { continue }
        let d = dayOf(m.measured_at)
        guard let t = LocalDate.parse(d)?.toEpochDay else { continue }
        if d == on {
            todays.append(v)
        } else if t < onDay && t >= windowStart {
            // Baseline EXCLUDES the scored day, else today's value drags its own reference.
            byDay[d, default: []].append(v)
        }
    }
    if todays.isEmpty || byDay.count < BASELINE_MIN_DAYS { return nil }

    let value = todays.reduce(0, +) / Double(todays.count)
    let dailyMeans = byDay.values.map { $0.reduce(0, +) / Double($0.count) }
    let stats = meanSd(dailyMeans)
    return DayBaseline(value: value, mean: stats.mean, sd: stats.sd, days: byDay.count)
}

/// A reading's series identity, tolerant of the legacy `other:<name>` spelling.
///
/// Rows belonging to a series, tolerant of the legacy `other:<name>` spelling. Uses the
/// app-wide `seriesKey` (UI/MeasurementChart.swift), which folds promoted metrics — one
/// concept, one helper.
private func seriesRows(_ rows: [MeasurementOut]?, _ key: String) -> [MeasurementOut] {
    (rows ?? []).filter { seriesKey($0) == key }
}

private func bandFor(_ score: Int) -> String {
    if score >= 85 { return "primed" }
    if score >= 70 { return "ready" }
    if score >= 50 { return "steady" }
    return "take_it_easy"
}

private let HEADLINE: [String: String] = [
    "primed": "Primed — you're recovered and ready to push",
    "ready": "Ready — a normal day for you",
    "steady": "Steady — keep it moderate",
    "take_it_easy": "Take it easy — your recovery signals are down",
]

private func toneFor(_ score: Double) -> String {
    score >= 80 ? "good" : (score < 55 ? "bad" : "neutral")
}

/// "4 bpm above your 30-day average" / "at your usual level".
private func deviationDetail(_ value: Double, _ mean: Double, _ unit: String, _ days: Int) -> String {
    let delta = value - mean
    let magnitude = abs(delta)
    let rounded = magnitude >= 10 ? mathRound(magnitude) : mathRound(magnitude * 10) / 10
    if rounded == 0 { return "at your \(days)-day average" }
    return "\(trimNum(rounded))\(unit) \(delta > 0 ? "above" : "below") your \(days)-day average"
}

/// Compute today's readiness. Returns nil unless at least one OBJECTIVE signal (HRV,
/// resting heart rate or sleep) is available — a subjective check-in on its own is just the
/// questionnaire score, and dressing it up as a readiness score would overstate what we know.
func computeReadiness(_ input: ReadinessInput) -> Readiness? {
    let on = input.on ?? today()
    var contributors: [ReadinessContributor] = []
    var sensors: [String] = []

    // --- HRV (RMSSD): higher than your baseline is better --------------------
    if let hrv = dayValueAndBaseline(seriesRows(input.hrv, "hrv"), on), hrv.sd > 0 {
        let score = zToScore((hrv.value - hrv.mean) / hrv.sd)
        contributors.append(
            ReadinessContributor(
                key: "hrv",
                label: "HRV",
                detail: deviationDetail(hrv.value, hrv.mean, "ms", hrv.days),
                score: score,
                weight: READINESS_WEIGHTS.hrv,
                tone: toneFor(score)
            )
        )
        sensors.append("HRV")
    }

    // --- Resting heart rate: LOWER than your baseline is better (z inverted) --
    if let rhr = dayValueAndBaseline(seriesRows(input.restingHr, "resting_heart_rate"), on), rhr.sd > 0 {
        let score = zToScore(-(rhr.value - rhr.mean) / rhr.sd)
        contributors.append(
            ReadinessContributor(
                key: "resting_hr",
                label: "Resting heart rate",
                detail: deviationDetail(rhr.value, rhr.mean, " bpm", rhr.days),
                score: score,
                weight: READINESS_WEIGHTS.restingHr,
                tone: toneFor(score)
            )
        )
        sensors.append("resting heart rate")
    }

    // --- Last night's sleep: absolute curve ----------------------------------
    let night = (input.sleep ?? []).first { dayOf($0.night_of) == on }
    // TWIN: web/readiness.ts ↔ Android Readiness.kt: eligible asleep only.
    if let night, let durationMin = eligibleAsleepMinutes(night) {
        let hours = durationMin / 60
        let score = sleepDurationScore(hours)
        let h = Int(hours.rounded(.down))
        let mins = Int(mathRound((hours - Double(h)) * 60))
        let paddedMins = mins < 10 ? "0\(mins)" : "\(mins)" // JS String(mins).padStart(2, "0")
        contributors.append(
            ReadinessContributor(
                key: "sleep",
                label: "Sleep",
                detail: "\(h)h \(paddedMins)m last night",
                score: score,
                weight: READINESS_WEIGHTS.sleep,
                tone: toneFor(score)
            )
        )
        sensors.append("sleep")
    }

    if contributors.isEmpty { return nil } // no objective signal — say nothing

    // --- Subjective check-in: only ever ALONGSIDE an objective signal ---------
    if let subjective = input.subjective, subjective.isFinite {
        let score = clampN(subjective / Double(SUBJECTIVE_MAX) * 100, 0, 100)
        contributors.append(
            ReadinessContributor(
                key: "subjective",
                label: "How you feel",
                detail: "\(Int(mathRound(subjective)))/\(SUBJECTIVE_MAX) on today's check-in",
                score: score,
                weight: READINESS_WEIGHTS.subjective,
                tone: toneFor(score)
            )
        )
        sensors.append("check-in")
    }

    let totalWeight = contributors.map { $0.weight }.reduce(0, +)
    let score = Int(mathRound(contributors.map { $0.score * $0.weight }.reduce(0, +) / totalWeight))
    let band = bandFor(score)
    return Readiness(
        score: score,
        band: band,
        headline: HEADLINE[band] ?? "",
        contributors: contributors,
        sensors: sensors
    )
}

// --- Resilience (HRV coefficient of variation) --------------------------------------------

/// Nights of HRV the resilience window looks back over, and the minimum VALID nights needed.
let RESILIENCE_WINDOW_NIGHTS = 7
let RESILIENCE_MIN_NIGHTS = 5

struct Resilience {
    let score: Int
    let band: String // "steady" | "variable" | "erratic"
    let headline: String
    /// The raw coefficient of variation, as a percentage. Shown so the number is auditable.
    let cvPercent: Double
    let nights: Int
}

/// How STABLE your autonomic system has been over the last week — distinct from readiness,
/// which is about today. Low night-to-night variation in HRV means your recovery is
/// consistent; a wildly swinging HRV usually means something is being fought (illness,
/// alcohol, erratic sleep, overreaching) even when any single night looks acceptable.
///
/// The statistic is the **coefficient of variation** (SD / mean) of nightly RMSSD, which is
/// the right choice precisely because absolute HRV is not comparable between people: dividing
/// by the person's own mean makes it self-normalising, so a 20ms-HRV person and a 90ms-HRV
/// person are measured on the same scale.
///
/// Returns nil below `RESILIENCE_MIN_NIGHTS` valid nights rather than reporting a CV over
/// two readings — the SD of a tiny sample is mostly noise.
///
/// The 0-100 mapping is OURS and deliberately documented rather than tuned: CV of 3% or less
/// reads as fully steady, 20% or more as fully erratic, linear between. Published CV bands for
/// consumer HRV don't exist, so an invented curve is stated plainly instead of implied to be
/// clinical.
func computeResilience(_ hrv: [MeasurementOut]?, _ on: String? = nil) -> Resilience? {
    let onDate = on ?? today()
    guard let onDay = LocalDate.parse(onDate)?.toEpochDay else { return nil }
    let windowStart = onDay - (RESILIENCE_WINDOW_NIGHTS - 1)

    // One value per night, same collapse rule as the readiness baseline.
    var byDay: [String: [Double]] = [:]
    for m in seriesRows(hrv, "hrv") {
        guard let v = measurementForDisplay(m,metricDefinition(seriesKey(m))?.canonical_unit)?.value else { continue }
        if !v.isFinite || v <= 0 { continue }
        let d = dayOf(m.measured_at)
        guard let t = LocalDate.parse(d)?.toEpochDay, t >= windowStart, t <= onDay else { continue }
        byDay[d, default: []].append(v)
    }
    if byDay.count < RESILIENCE_MIN_NIGHTS { return nil }

    let nightly = byDay.values.map { $0.reduce(0, +) / Double($0.count) }
    let stats = meanSd(nightly)
    if stats.mean <= 0 { return nil }

    let cvPercent = (stats.sd / stats.mean) * 100
    let score = Int(mathRound(clampN(((20 - cvPercent) / 17) * 100, 0, 100)))
    let band = score >= 70 ? "steady" : (score >= 40 ? "variable" : "erratic")
    let headline: String
    switch band {
    case "steady": headline = "Steady — your recovery has been consistent"
    case "variable": headline = "Variable — some nights are recovering better than others"
    default: headline = "Erratic — your recovery is swinging night to night"
    }
    return Resilience(
        score: score,
        band: band,
        headline: headline,
        cvPercent: mathRound(cvPercent * 10) / 10,
        nights: byDay.count
    )
}

/// Java `Math.round` parity (half-up) — matches the Kotlin/web twins.
private func mathRound(_ v: Double) -> Double { (v + 0.5).rounded(.down) }

/// JS number-to-string parity for the detail strings: an integral value prints without a
/// decimal point ("4"), everything else keeps its single decimal ("4.5").
private func trimNum(_ v: Double) -> String {
    v.truncatingRemainder(dividingBy: 1.0) == 0.0 ? String(Int(v)) : String(v)
}
