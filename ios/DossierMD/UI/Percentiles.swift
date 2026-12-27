import Foundation

// Port of android ui/Percentiles.kt — keep in lockstep (see ios/PORTING.md).

/// Population reference percentiles — where an adult's typical measurement sits against an
/// age/sex-stratified reference population. Adult generalisation of the pediatric growth charts.
///
/// CURATED, APPROXIMATE reference (US NHANES-style adult distributions), five percentile anchors
/// (p5/p25/p50/p75/p95) per metric × sex × broad age band, percentile estimated by
/// piecewise-linear interpolation. Population context, NOT a diagnosis.
///
/// TWIN: web `src/lib/percentiles.ts` — keep the anchor tables + `percentileFor` + `medianOf`
/// byte-for-byte in sync. Pure client math over the decrypted series; nothing stored.

struct PctAnchors {
    let p5: Double
    let p25: Double
    let p50: Double
    let p75: Double
    let p95: Double

    init(_ p5: Double, _ p25: Double, _ p50: Double, _ p75: Double, _ p95: Double) {
        self.p5 = p5
        self.p25 = p25
        self.p50 = p50
        self.p75 = p75
        self.p95 = p95
    }
}

struct PctBand {
    let minAge: Int
    let maxAge: Int
    let male: PctAnchors
    let female: PctAnchors

    init(_ minAge: Int, _ maxAge: Int, _ male: PctAnchors, _ female: PctAnchors) {
        self.minAge = minAge
        self.maxAge = maxAge
        self.male = male
        self.female = female
    }
}

struct PctMetricDef {
    let metric: String
    let component: String // "value" or "value2"
    let label: String
    let unit: String
    let bands: [PctBand]

    init(_ metric: String, _ component: String, _ label: String, _ unit: String, _ bands: [PctBand]) {
        self.metric = metric
        self.component = component
        self.label = label
        self.unit = unit
        self.bands = bands
    }
}

private let RESTING_HR = [
    PctBand(18, 39, PctAnchors(52.0, 62.0, 69.0, 76.0, 88.0), PctAnchors(56.0, 65.0, 72.0, 80.0, 92.0)),
    PctBand(40, 59, PctAnchors(53.0, 62.0, 69.0, 77.0, 89.0), PctAnchors(56.0, 65.0, 72.0, 79.0, 91.0)),
    PctBand(60, 120, PctAnchors(52.0, 61.0, 68.0, 75.0, 87.0), PctAnchors(55.0, 63.0, 70.0, 77.0, 89.0)),
]

private let SYSTOLIC = [
    PctBand(18, 39, PctAnchors(104.0, 114.0, 121.0, 129.0, 142.0), PctAnchors(96.0, 105.0, 111.0, 119.0, 133.0)),
    PctBand(40, 59, PctAnchors(108.0, 118.0, 125.0, 134.0, 150.0), PctAnchors(103.0, 113.0, 122.0, 132.0, 150.0)),
    PctBand(60, 120, PctAnchors(114.0, 124.0, 133.0, 143.0, 160.0), PctAnchors(115.0, 126.0, 136.0, 147.0, 166.0)),
]

private let DIASTOLIC = [
    PctBand(18, 39, PctAnchors(60.0, 68.0, 74.0, 80.0, 90.0), PctAnchors(58.0, 65.0, 71.0, 77.0, 87.0)),
    PctBand(40, 59, PctAnchors(66.0, 74.0, 80.0, 86.0, 96.0), PctAnchors(62.0, 70.0, 76.0, 82.0, 92.0)),
    PctBand(60, 120, PctAnchors(60.0, 68.0, 73.0, 79.0, 89.0), PctAnchors(58.0, 66.0, 71.0, 77.0, 87.0)),
]

private let BMI = [
    PctBand(18, 39, PctAnchors(20.0, 23.6, 26.6, 30.5, 38.0), PctAnchors(19.2, 22.6, 26.3, 31.6, 41.0)),
    PctBand(40, 59, PctAnchors(21.5, 25.2, 28.4, 32.2, 39.5), PctAnchors(20.6, 24.3, 28.4, 33.6, 43.0)),
    PctBand(60, 120, PctAnchors(21.8, 25.4, 28.3, 31.7, 38.0), PctAnchors(21.0, 24.7, 28.2, 32.7, 41.0)),
]

let PERCENTILE_METRICS = [
    PctMetricDef("heart_rate", "value", "Resting heart rate", "bpm", RESTING_HR),
    PctMetricDef("blood_pressure", "value", "Systolic blood pressure", "mmHg", SYSTOLIC),
    PctMetricDef("blood_pressure", "value2", "Diastolic blood pressure", "mmHg", DIASTOLIC),
    PctMetricDef("bmi", "value", "Body-mass index", "kg/m²", BMI),
]

func percentileDefsFor(_ metric: String) -> [PctMetricDef] {
    PERCENTILE_METRICS.filter { $0.metric == metric }
}

private func anchorsFor(_ def: PctMetricDef, _ sex: String, _ ageYears: Int) -> PctAnchors? {
    guard let band = def.bands.first(where: { ageYears >= $0.minAge && ageYears <= $0.maxAge }) else { return nil }
    switch sex {
    case "male": return band.male
    case "female": return band.female
    default: return nil
    }
}

/// Estimate the percentile (1–99) of `value` against the reference for this metric/sex/age.
/// Piecewise-linear between the five anchors; clamped to [1, 99] in the tails. Nil when there's
/// no band for this age or the sex is not male/female.
func percentileFor(_ def: PctMetricDef, _ sex: String?, _ ageYears: Int?, _ value: Double) -> Int? {
    guard let sex, let ageYears else { return nil }
    guard let a = anchorsFor(def, sex, ageYears) else { return nil }
    let points: [(Double, Int)] = [(a.p5, 5), (a.p25, 25), (a.p50, 50), (a.p75, 75), (a.p95, 95)]
    // Strictly beyond p5/p95 clamps to the tails; a value EXACTLY on an anchor falls into the
    // interpolation loop, returning that anchor's own percentile (value == p5 → 5th). TWIN parity.
    if value < points.first!.0 { return 1 }
    if value > points.last!.0 { return 99 }
    for i in 0..<(points.count - 1) {
        let (v0, p0) = points[i]
        let (v1, p1) = points[i + 1]
        if value >= v0 && value <= v1 {
            let frac = v1 == v0 ? 0.0 : (value - v0) / (v1 - v0)
            return Int(mathRound(Double(p0) + frac * Double(p1 - p0)))
        }
    }
    return 50
}

/// Median of a numeric list (the person's "typical" value), or nil if empty.
func medianOf(_ values: [Double]) -> Double? {
    if values.isEmpty { return nil }
    let sorted = values.sorted()
    let mid = sorted.count / 2
    return sorted.count % 2 == 1 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2.0
}

/// The day an age is measured on: `today`, or the date of death. Nil for a deceased person whose
/// date of death isn't recorded, who has no age. TWIN: web `ageReferenceDay` (`lib/age.ts`), Android.
func ageReferenceDay(_ isDeceased: Bool, _ deceasedOn: String?, _ today: LocalDate) -> LocalDate? {
    isDeceased ? deceasedOn.flatMap { LocalDate.parse(String($0.prefix(10))) } : today
}

/// The line shown in place of a plan. TWIN: web/Android `hasDiedLine`.
func hasDiedLine(_ name: String) -> String { "\(name) has died." }

/// Whole-years age from a birth date (preferred) or birth year — measured at death for the
/// deceased, who have no age without a date of death (never today's). TWIN: web `lib/age.ts`
/// `ageInYears`, which the BMI adult-band gate and percentiles read on web. The ONE age
/// helper on iOS: the person page reads it too. `today` is the account-zone day, a
/// parameter only so tests can pass one (Android `memberAgeYears`'s `today`).
func memberAgeYears(_ birthDate: String?, _ birthYear: Int?,
                    _ isDeceased: Bool = false, _ deceasedOn: String? = nil,
                    _ today: LocalDate = LocalDate.now()) -> Int? {
    guard let ref = ageReferenceDay(isDeceased, deceasedOn, today) else { return nil }
    if let birthDate, !birthDate.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
       let b = LocalDate.parse(birthDate) {
        // An impossible life date (born after the reference) has no age, as on web.
        let years = yearsBetween(b, ref)
        return years >= 0 ? years : nil
    }
    return birthYear.map { ref.year - $0 }.flatMap { $0 >= 0 ? $0 : nil }
}

/// Whether the birth date or the birth year makes someone under 18 today, or at their death (today
/// when that date isn't recorded). Either one is enough, because an edit can leave the other stale.
/// TWIN: server `is_known_minor` (`app/services/measurement_summary.py`), Android `isKnownMinor`.
func isKnownMinor(_ birthDate: String?, _ birthYear: Int?,
                  _ isDeceased: Bool = false, _ deceasedOn: String? = nil,
                  _ today: LocalDate = LocalDate.now()) -> Bool {
    let on = ageReferenceDay(isDeceased, deceasedOn, today) ?? today
    return [memberAgeYears(birthDate, nil, false, nil, on), memberAgeYears(nil, birthYear, false, nil, on)]
        .contains { $0.map { $0 < ADULT_BMI_MIN_AGE } ?? false }
}

/// `isKnownMinor`, or nil while the person's row hasn't been read: no adult category until their age
/// can be checked, and no under-18 note either. TWIN: Android `minorIfRead`.
func minorIfRead(_ member: MemberDto?) -> Bool? {
    guard let member else { return nil }
    return isKnownMinor(member.birth_date, member.birth_year, member.is_deceased, member.deceased_on)
}

/// `minorIfRead`, and true while unread. TWIN: Android `mayBeMinor`.
func mayBeMinor(_ member: MemberDto?) -> Bool { minorIfRead(member) != false }

/// Ordinal suffix for a percentile ("70th", "1st", "22nd").
func ordinal(_ n: Int) -> String {
    let v = n % 100
    let suffix: String
    if v >= 11 && v <= 13 {
        suffix = "th"
    } else if n % 10 == 1 {
        suffix = "st"
    } else if n % 10 == 2 {
        suffix = "nd"
    } else if n % 10 == 3 {
        suffix = "rd"
    } else {
        suffix = "th"
    }
    return "\(n)\(suffix)"
}

/// Java `Math.round` parity (half-up) — matches the Kotlin/web twins.
private func mathRound(_ v: Double) -> Double { (v + 0.5).rounded(.down) }
