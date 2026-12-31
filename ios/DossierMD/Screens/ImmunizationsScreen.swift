import SwiftUI

// Port of android ui/ImmunizationsScreen.kt — keep in lockstep (see ios/PORTING.md).

// ===========================================================================
// Vaccine catalog + recommended schedule + due/overdue logic.
//
// TWIN: this ports web/src/lib/immunizations.ts byte-for-byte — the curated CDC/childhood
// + adolescent + adult schedule and the "given / due / overdue / upcoming" math are derived
// CLIENT-SIDE from the member's DOB + recorded doses (the server stores only Tier-0 doses).
// Ages and statuses are pinned with web and Android by tests/fixtures/immunization_schedule_v1.json.
// Change both files together. Curated for tracking convenience, NOT medical advice.
// ===========================================================================

private func yrs(_ n: Int) -> Int { n * 12 }

struct DoseWait: Hashable {
    var weeks = 0
    var months = 0
    /// Months after the wait ends at which the dose is overdue, 1 when not given.
    var overdueAfter: Int? = nil
}

/// A dose that finishes its series, whatever doses are left.
struct CompletingDose: Hashable {
    /// At least this many doses, this one included.
    let count: Int
    /// At least this long after the dose before it, when there is one.
    let gap: DoseWait
    /// Given at this age or later.
    var fromMonths: Int? = nil
    /// The first dose was given at this age or later.
    var firstFromMonths: Int? = nil
    /// The first dose was given before this age.
    var firstBeforeMonths: Int? = nil
}

struct LateWait: Hashable {
    let after: DoseWait
    /// For a dose that would fall at this age or later.
    var fromMonths: Int? = nil
    /// For a dose before given at this age or later, and then not before `fromMonths` either.
    var previousFromMonths: Int? = nil
    /// The same, for a first dose given at this age or later.
    var firstFromMonths: Int? = nil
}

struct VaccineDose: Hashable {
    let dose: Int
    let months: Int
    /// Human age label. One starting "+" ("+6 months later") counts from the dose before, so age
    /// alone never dates it.
    let label: String
    /// Last month of the usual age range ("12–15 months" runs through 15), when it is not `months`.
    let throughMonths: Int?
    /// Shortest wait after the dose before; `late` replaces it from an age of either dose. CLINICAL REFERENCE DATA
    /// from the CDC catch-up table (ages 18 or younger, July 2025). Where one wait covers
    /// several cases of the table, the longest stands, so a dated dose never brings the next one too early. Pinned by the shared fixture's `intervals`.
    let after: DoseWait?
    let late: LateWait?
    /// Age in months before which the wait never ends: a hepatitis A dose given for travel before
    /// the first birthday does not count, so dose 2 is never due before 18 months.
    let minMonths: Int?
    /// Shortest wait after the FIRST dose, on top of `after`.
    let afterFirst: DoseWait?
    /// Not needed once two or more doses were given and every one was this brand. CLINICAL REFERENCE
    /// DATA from the CDC child notes (July 2025), pinned by the shared fixture's `brands`.
    let notAfterBrand: String?

    init(
        _ dose: Int, _ months: Int, _ label: String, throughMonths: Int? = nil,
        after: DoseWait? = nil, late: LateWait? = nil, minMonths: Int? = nil, afterFirst: DoseWait? = nil,
        notAfterBrand: String? = nil
    ) {
        self.dose = dose
        self.months = months
        self.label = label
        self.throughMonths = throughMonths
        self.after = after
        self.late = late
        self.minMonths = minMonths
        self.afterFirst = afterFirst
        self.notAfterBrand = notAfterBrand
    }
}

struct Vaccine: Hashable {
    let code: String
    let name: String
    let category: String // "childhood" | "adolescent" | "adult"
    let recurring: Bool
    /// Age in months from which the ROUTINE schedule no longer applies (`yrs(7)` = closed on the 7th
    /// birthday). nil = open-ended.
    /// Without this, `ageMonths >= dose.months + 1` stays true forever and a 47-year-old is told
    /// he is overdue for rotavirus. This catalog is a tracking convenience, not medical advice.
    ///
    /// CLINICAL REFERENCE DATA: a routine-schedule default pending clinical review
    /// (tracked as an issue). The twin tests assert behaviour, never these numbers. Keep them
    /// identical across the Android/web twins.
    let maxMonths: Int?
    /// The day `maxMonths` is reached is still open.
    let openOnMaxDay: Bool
    /// Last day of life, in days, on which the series may start. Past it, a series with no dose on
    /// record is closed: it is not a missed dose.
    let lastStartDays: Int?
    /// Any one of these finishes the series, so the doses not given are not needed. CLINICAL
    /// REFERENCE DATA for a healthy child, from the CDC catch-up table and notes (ages 18 or younger,
    /// July 2025) and the CDC's CDSi supporting data 4.66. Pinned by the shared fixture's `complete_when`.
    /// https://www.cdc.gov/vaccines/hcp/imz-schedules/child-adolescent-catch-up.html
    /// https://www.cdc.gov/iis/cdsi/index.html
    let completeWhen: [CompletingDose]
    /// The brands to choose from where one of them changes which doses are needed.
    let brands: [String]
    let doses: [VaccineDose]

    init(
        _ code: String, _ name: String, _ category: String, recurring: Bool = false,
        maxMonths: Int? = nil, openOnMaxDay: Bool = false, lastStartDays: Int? = nil,
        completeWhen: [CompletingDose] = [], brands: [String] = [], doses: [VaccineDose]
    ) {
        self.code = code
        self.name = name
        self.category = category
        self.recurring = recurring
        self.maxMonths = maxMonths
        self.openOnMaxDay = openOnMaxDay
        self.lastStartDays = lastStartDays
        self.completeWhen = completeWhen
        self.brands = brands
        self.doses = doses
    }
}

/// Hib and PCV: one dose from `fromMonths`, two when both came after the first birthday, or a third
/// dose after it.
private func completeAfterFirstBirthday(_ fromMonths: Int) -> [CompletingDose] {
    [
        CompletingDose(count: 1, gap: DoseWait(weeks: 8), fromMonths: fromMonths),
        CompletingDose(count: 2, gap: DoseWait(weeks: 8), fromMonths: 12, firstFromMonths: 12),
        CompletingDose(count: 3, gap: DoseWait(weeks: 8), fromMonths: 12),
    ]
}

let VACCINES: [Vaccine] = [
    Vaccine(
        "hepb", "Hepatitis B", "childhood",
        maxMonths: yrs(19), // routine childhood series, catch-up through 18
        doses: [
            VaccineDose(1, 0, "Birth"),
            VaccineDose(2, 1, "1–2 months", throughMonths: 2, after: DoseWait(weeks: 4)),
            VaccineDose(3, 6, "6–18 months", throughMonths: 18, after: DoseWait(weeks: 12)), // 8 weeks, and 16 after dose 1
        ]
    ),
    Vaccine(
        "rv", "Rotavirus", "childhood",
        maxMonths: 8, // the last dose is given by 8 months, 0 days
        openOnMaxDay: true,
        lastStartDays: 104, // 14 weeks, 6 days
        brands: ["Rotarix", "RotaTeq"],
        doses: [
            VaccineDose(1, 2, "2 months"),
            VaccineDose(2, 4, "4 months", after: DoseWait(weeks: 4)),
            VaccineDose(3, 6, "6 months", after: DoseWait(weeks: 4), notAfterBrand: "Rotarix"),
        ]
    ),
    Vaccine(
        "dtap", "DTaP (diphtheria, tetanus, pertussis)", "childhood",
        maxMonths: yrs(7), // DTaP is for under-7s; Tdap covers older
        completeWhen: [CompletingDose(count: 4, gap: DoseWait(months: 6), fromMonths: yrs(4))],
        doses: [
            VaccineDose(1, 2, "2 months"),
            VaccineDose(2, 4, "4 months", after: DoseWait(weeks: 4)),
            VaccineDose(3, 6, "6 months", after: DoseWait(weeks: 4)),
            VaccineDose(4, 15, "15–18 months", throughMonths: 18, after: DoseWait(months: 6)),
            VaccineDose(5, yrs(4), "4–6 years", throughMonths: yrs(7) - 1, after: DoseWait(months: 6)),
        ]
    ),
    Vaccine(
        "hib", "Hib (Haemophilus influenzae b)", "childhood",
        maxMonths: 60, // routine series ends at 59 months
        completeWhen: completeAfterFirstBirthday(15),
        brands: ["PedvaxHIB"],
        doses: [
            VaccineDose(1, 2, "2 months"),
            VaccineDose(2, 4, "4 months", after: DoseWait(weeks: 4), late: LateWait(after: DoseWait(weeks: 8), previousFromMonths: 12)),
            VaccineDose(3, 6, "6 months", after: DoseWait(weeks: 4), late: LateWait(after: DoseWait(weeks: 8), fromMonths: 12, firstFromMonths: 7), notAfterBrand: "PedvaxHIB"),
            VaccineDose(4, 12, "12–15 months", throughMonths: 15, after: DoseWait(weeks: 8)),
        ]
    ),
    Vaccine(
        "pcv", "Pneumococcal (PCV)", "childhood",
        maxMonths: 60, // routine PCV series ends at 59 months
        completeWhen: completeAfterFirstBirthday(24),
        doses: [
            VaccineDose(1, 2, "2 months"),
            VaccineDose(2, 4, "4 months", after: DoseWait(weeks: 4), late: LateWait(after: DoseWait(weeks: 8), previousFromMonths: 12)),
            VaccineDose(3, 6, "6 months", after: DoseWait(weeks: 4), late: LateWait(after: DoseWait(weeks: 8), fromMonths: 12, previousFromMonths: 7)),
            VaccineDose(4, 12, "12–15 months", throughMonths: 15, after: DoseWait(weeks: 8)),
        ]
    ),
    Vaccine(
        "ipv", "Polio (IPV)", "childhood",
        maxMonths: yrs(19), // routine childhood series, catch-up through 18
        completeWhen: [CompletingDose(count: 3, gap: DoseWait(months: 6), fromMonths: yrs(4))],
        doses: [
            VaccineDose(1, 2, "2 months"),
            VaccineDose(2, 4, "4 months", after: DoseWait(weeks: 4)),
            VaccineDose(3, 6, "6–18 months", throughMonths: 18, after: DoseWait(weeks: 4), late: LateWait(after: DoseWait(months: 6), fromMonths: yrs(4))),
            VaccineDose(4, yrs(4), "4–6 years", throughMonths: yrs(7) - 1, after: DoseWait(months: 6)),
        ]
    ),
    Vaccine(
        "mmr", "MMR (measles, mumps, rubella)", "childhood",
        doses: [
            VaccineDose(1, 12, "12–15 months", throughMonths: 15),
            VaccineDose(2, yrs(4), "4–6 years", throughMonths: yrs(7) - 1, after: DoseWait(weeks: 4)),
        ]
    ),
    Vaccine(
        "varicella", "Varicella (chickenpox)", "childhood",
        doses: [
            VaccineDose(1, 12, "12–15 months", throughMonths: 15),
            VaccineDose(2, yrs(4), "4–6 years", throughMonths: yrs(7) - 1, after: DoseWait(months: 3), late: LateWait(after: DoseWait(weeks: 4), previousFromMonths: yrs(13))),
        ]
    ),
    Vaccine(
        "hepa", "Hepatitis A", "childhood",
        maxMonths: yrs(19), // routine childhood series, catch-up through 18
        doses: [
            VaccineDose(1, 12, "12–23 months", throughMonths: 23),
            VaccineDose(2, 18, "+6 months later", after: DoseWait(months: 6), minMonths: 18),
        ]
    ),
    Vaccine(
        "influenza", "Influenza (flu)", "childhood", recurring: true,
        doses: [VaccineDose(1, 6, "Yearly from 6 months")]
    ),
    Vaccine(
        "tdap", "Tdap booster", "adolescent",
        doses: [VaccineDose(1, yrs(11), "11–12 years", throughMonths: yrs(13) - 1)]
    ),
    Vaccine(
        "hpv", "HPV", "adolescent",
        maxMonths: yrs(27), // routine catch-up through 26
        completeWhen: [CompletingDose(count: 2, gap: DoseWait(months: 5), firstBeforeMonths: yrs(15))],
        doses: [
            VaccineDose(1, yrs(11), "11–12 years", throughMonths: yrs(13) - 1),
            VaccineDose(2, yrs(11) + 6, "+6–12 months, or 1–2 from age 15", after: DoseWait(months: 6, overdueAfter: 7), late: LateWait(after: DoseWait(weeks: 4, overdueAfter: 2), previousFromMonths: yrs(15))),
            VaccineDose(3, yrs(15) + 6, "+6 months after dose 1", after: DoseWait(weeks: 12), afterFirst: DoseWait(months: 6)),
        ]
    ),
    Vaccine(
        "menacwy", "Meningococcal (MenACWY)", "adolescent",
        maxMonths: yrs(24), // routine series ends at 23
        completeWhen: [CompletingDose(count: 1, gap: DoseWait(weeks: 8), fromMonths: yrs(16))],
        doses: [
            VaccineDose(1, yrs(11), "11–12 years", throughMonths: yrs(13) - 1),
            VaccineDose(2, yrs(16), "16 years", throughMonths: yrs(17) - 1, after: DoseWait(weeks: 8)),
        ]
    ),
    Vaccine(
        "covid", "COVID-19", "adult", recurring: true,
        doses: [VaccineDose(1, 6, "Per current guidance")]
    ),
    Vaccine(
        "td", "Td booster (tetanus/diphtheria)", "adult", recurring: true,
        doses: [VaccineDose(1, yrs(19), "Every 10 years")]
    ),
]

let VACCINE_BY_CODE: [String: Vaccine] = Dictionary(uniqueKeysWithValues: VACCINES.map { ($0.code, $0) })

func vaccineName(_ code: String) -> String { VACCINE_BY_CODE[code]?.name ?? code }

/// Age in whole months on `today`; nil without a date of birth, or for a birth after that day.
/// TWIN: web `ageInMonths`, Android `ageInMonths`.
func ageInMonths(_ birthDate: String?, _ today: LocalDate) -> Int? {
    guard let birthDate, let b = LocalDate.parse(birthDate) else { return nil }
    var months = (today.year - b.year) * 12 + (today.month - b.month)
    if today.day < b.day { months -= 1 }
    return months >= 0 ? months : nil
}

enum DoseStatus {
    case GIVEN, DUE, OVERDUE, UPCOMING
    /// A repeating vaccine (flu, COVID, Td) whose only record has no date: given at some point, but
    /// nothing says it is up to date.
    case DATE_UNKNOWN
    /// An adult with no record of this dose. Many had it before anyone kept a record here, so its
    /// absence is not a missed dose.
    case NO_RECORD
    /// The doses on record already finish the series, so this one is not needed.
    case NOT_NEEDED
    /// No date of birth, so nothing about timing can be derived.
    case UNKNOWN
    /// The routine window for this vaccine has closed for this person, or its series can no longer
    /// be started (rotavirus), or a missing dose before it would finish the series at this age.
    case NOT_APPLICABLE
}

struct ScheduleDose: Hashable {
    let vaccine: Vaccine
    let dose: VaccineDose
    let status: DoseStatus
    let givenOn: String?
    /// The first day the wait after the dose before allows, counted from the latest earlier dose
    /// with a date. A missing dose between could be given today at the earliest, then adds its own
    /// wait. Nil with no dated dose to count from.
    let spacedOn: LocalDate?
    /// An earlier dose is dated in the future, so nothing says yet when this one falls due.
    let afterBooked: Bool
}

/// A dose counted from the dose before ("+6 months later"), not from an age. TWIN: web/Android.
private func countsFromDoseBefore(_ dose: VaccineDose) -> Bool { dose.label.hasPrefix("+") }

/// From this age a dose that isn't on record reads "No record", never due or overdue.
let ADULT_AGE_MONTHS = 18 * 12

private extension LocalDate {
    func plusWait(_ w: DoseWait?) -> LocalDate { plusMonths(w?.months ?? 0).plusWeeks(w?.weeks ?? 0) }
}

/// The CDC counts a dose given up to four days before a minimum age or interval.
private let GRACE_DAYS = 4

/// `days` in order, without a dose sooner than four weeks after the one before: records of one dose
/// under different dates must not count twice. TWIN: web/Android.
private func distinctDoses(_ days: [LocalDate], graceOn: (LocalDate) -> Int = { _ in GRACE_DAYS }) -> [LocalDate] {
    var doses: [LocalDate] = []
    for day in days.sorted() {
        if let before = doses.last, day < before.plusDays(28 - graceOn(day)) { continue }
        doses.append(day)
    }
    return doses
}

/// Whether doses given on `days`, and any `planned`, finish the series. A planned day gets no grace.
/// TWIN: web/Android.
private func completes(_ vaccine: Vaccine, _ days: [LocalDate], _ born: LocalDate, planned: [LocalDate] = []) -> Bool {
    func graceOn(_ day: LocalDate) -> Int { planned.contains(day) ? 0 : GRACE_DAYS }
    func reached(_ day: LocalDate, _ from: LocalDate) -> Bool { day >= from.plusDays(-graceOn(day)) }
    let doses = distinctDoses(days + planned, graceOn: graceOn)
    guard let first = doses.first else { return false }
    return vaccine.completeWhen.contains { c in
        if let from = c.firstFromMonths, !reached(first, born.plusMonths(from)) { return false }
        if let before = c.firstBeforeMonths, first >= born.plusMonths(before) { return false }
        return doses.indices.contains { i in
            if i + 1 < c.count { return false }
            if let from = c.fromMonths, !reached(doses[i], born.plusMonths(from)) { return false }
            return i == 0 || reached(doses[i], doses[i - 1].plusWait(c.gap))
        }
    }
}

/// The first day `dose` may follow a dose given on `previousOn` in a series begun on `firstOn`
/// (nil when an earlier dose has no date), and the day it is overdue by that wait. TWIN: web/Android.
private func spacedFrom(
    _ dose: VaccineDose, _ previousOn: LocalDate, _ firstOn: LocalDate?, _ born: LocalDate?, _ today: LocalDate
) -> (on: LocalDate, overdueOn: LocalDate) {
    func spaced(_ wait: DoseWait?, _ notBefore: [LocalDate?] = []) -> (on: LocalDate, overdueOn: LocalDate) {
        let on = notBefore.compactMap { $0 }.reduce(previousOn.plusWait(wait)) { max($0, $1) }
        return (on, on.plusMonths(wait?.overdueAfter ?? 1))
    }
    let earliest = dose.minMonths.flatMap { months in born?.plusMonths(months) }
    let usual = spaced(dose.after, [earliest, dose.afterFirst.flatMap { firstOn?.plusWait($0) }])
    guard let late = dose.late, let born else { return usual }
    let lateFrom = late.fromMonths.map { born.plusMonths($0) }
    let previousLate = late.previousFromMonths.map { previousOn >= born.plusMonths($0) } ?? false
    let firstLate = late.firstFromMonths.map { months in firstOn.map { $0 >= born.plusMonths(months) } ?? false } ?? false
    if previousLate || firstLate { return spaced(late.after, [lateFrom]) }
    // The age that counts is the one on the day the dose could be given.
    guard let lateFrom, max(usual.on, today) >= lateFrom else { return usual }
    return spaced(late.after)
}

/// Resolve every catalog dose to a status for one person on `today`, from their birth date and the
/// doses already recorded.
///
/// Once the dated doses finish the series (`completeWhen`) the others are `.NOT_NEEDED`. A child's
/// missing dose is planned for its due day, or today when that has passed: if it would finish the
/// series, the ones after it are `.NOT_APPLICABLE`. An undated dose never finishes anything.
///
/// A dose also waits out its interval after the dose before (`spacedOn`), and is overdue only once
/// its usual age range has passed AND that wait ended a month ago. A "+" dose goes by the
/// interval alone; with no date to count from it is never overdue, and it stays upcoming until the
/// dose before is on record. Every catalog dose gets a row, always — an aged-out one carries
/// `.NOT_APPLICABLE` and the SCREEN drops it, so the maths stays total and only the rendering
/// is filtered.
func scheduleStatus(_ records: [ImmunizationOut], _ birthDate: String?, _ today: LocalDate) -> [ScheduleDose] {
    let ageMonths = ageInMonths(birthDate, today)
    // A dose given today can carry tomorrow's date in a time zone further east.
    let tomorrow = today.plusDays(1)
    let born = birthDate.flatMap(LocalDate.parse)
    let givenByCode = Dictionary(grouping: records) { $0.vaccine_code }
    var out: [ScheduleDose] = []
    for vaccine in VACCINES {
        // Stable sort by given_on (Kotlin sortedBy parity — ties keep input order).
        let given = (givenByCode[vaccine.code] ?? [])
            .enumerated()
            .sorted { ($0.element.given_on ?? "", $0.offset) < ($1.element.given_on ?? "", $1.offset) }
            .map { $0.element }
        // A dose_number the recorder supplied is EVIDENCE; positional order is a fallback for
        // imported rows that carry none. Matching purely by position credited dose 1 for a
        // record explicitly labelled dose 3. First writer wins on a duplicated number, except that
        // a dated record replaces an undated one: they sort first, and are the same dose with less
        // known.
        var byNumber: [Int: ImmunizationOut] = [:]
        var unnumbered: [ImmunizationOut] = []
        for r in given {
            let held = r.dose_number.flatMap { byNumber[$0] }
            let takesNumber = held == nil || ((held?.given_on ?? "").isEmpty && !(r.given_on ?? "").isEmpty)
            if let n = r.dose_number, takesNumber { byNumber[n] = r } else { unnumbered.append(r) }
        }
        var nextUnnumbered = 0
        var startClosed = false
        if let born, let lastStartDays = vaccine.lastStartDays { startClosed = today > born.plusDays(lastStartDays) }
        var lastOpenDay: LocalDate?
        if let born, let maxMonths = vaccine.maxMonths { lastOpenDay = born.plusMonths(maxMonths).plusDays(vaccine.openOnMaxDay ? 0 : -1) }
        // A date before birth is a typing mistake and one in the future is only booked, so neither counts.
        func counted(_ day: String?) -> LocalDate? {
            day.flatMap(LocalDate.parse).flatMap { $0 >= (born ?? $0) && $0 <= tomorrow ? $0 : nil }
        }
        let givenDays = given.compactMap { counted($0.given_on) }
        let complete = born.map { completes(vaccine, givenDays, $0) } ?? false
        // The records of the doses before the one looked at.
        var earlier: [ImmunizationOut] = []
        func brandSkips(_ dose: VaccineDose) -> Bool {
            guard let brand = dose.notAfterBrand, earlier.allSatisfy({ $0.brand == brand }) else { return false }
            return distinctDoses(earlier.compactMap { counted($0.given_on) }).count >= 2
        }
        // The day each missing dose so far could be given.
        var plannedDays: [LocalDate] = []
        var lastPlanned: LocalDate?
        // The latest day an earlier dose was given.
        var lastGivenOn: LocalDate?
        // `lastGivenOn`, or for a missing dose the first day it could be given.
        var previousOn: LocalDate?
        var previousGiven = false
        var afterBooked = false
        for dose in vaccine.doses {
            // A repeating vaccine is as current as its latest dose, whatever number that carries.
            var rec = vaccine.recurring ? given.last : byNumber[dose.dose]
            if rec == nil && nextUnnumbered < unnumbered.count {
                rec = unnumbered[nextUnnumbered]
                nextUnnumbered += 1
            }
            let undated = earlier.contains { ($0.given_on ?? "").isEmpty }
            let spaced = previousOn.map { spacedFrom(dose, $0, undated ? nil : givenDays.first ?? $0, born, today) }
            let spacedOn = spaced?.on
            let agedOut = lastOpenDay.map { today > $0 } ?? false
            // Closed too when the wait would only end after the routine window has.
            let endsTooLate = lastOpenDay.map { (spacedOn ?? today) > $0 } ?? false
            let byInterval = countsFromDoseBefore(dose)
            let byAge = !byInterval || spacedOn == nil
            let waiting = spacedOn.map { today < $0 } ?? false
            let inGrace = spaced.map { today < $0.overdueOn } ?? false
            let planCompletes = born.map { completes(vaccine, givenDays, $0, planned: plannedDays) } ?? false
            let status: DoseStatus
            // A dose that was actually given is a fact, and it outranks any catalog window.
            if let rec {
                status = vaccine.recurring && (rec.given_on ?? "").isEmpty ? .DATE_UNKNOWN : .GIVEN
            } else if ageMonths == nil {
                status = .UNKNOWN
            } else if complete || brandSkips(dose) {
                status = .NOT_NEEDED
            } else if agedOut || (startClosed && (dose.dose == 1 || given.isEmpty)) {
                status = .NOT_APPLICABLE
            } else if ageMonths! < ADULT_AGE_MONTHS && planCompletes {
                status = .NOT_APPLICABLE
            } else if byAge && ageMonths! < dose.months {
                status = .UPCOMING
            } else if ageMonths! >= ADULT_AGE_MONTHS {
                status = .NO_RECORD
            } else if afterBooked {
                status = .UPCOMING
            } else if endsTooLate {
                status = .NOT_APPLICABLE
            } else if waiting {
                status = .UPCOMING
            } else if byInterval && spacedOn == nil {
                status = previousGiven ? .DUE : .UPCOMING
            } else if (byAge && ageMonths! <= (dose.throughMonths ?? dose.months)) || inGrace {
                status = .DUE
            } else {
                status = .OVERDUE
            }
            out.append(ScheduleDose(
                vaccine: vaccine, dose: dose, status: status, givenOn: rec?.given_on, spacedOn: spacedOn,
                afterBooked: afterBooked
            ))
            if rec == nil, status != .NOT_NEEDED, let born {
                let first = undated ? nil : (givenDays + plannedDays).min()
                let waited = lastPlanned.map { spacedFrom(dose, $0, first, born, today).on }
                let dueDay = byInterval && waited != nil ? today : born.plusMonths(dose.months)
                let planned = max(dueDay, waited ?? today, today)
                lastPlanned = planned
                plannedDays.append(planned)
            }
            if let givenOn = counted(rec?.given_on) {
                lastPlanned = max(givenOn, lastPlanned ?? givenOn)
                lastGivenOn = max(givenOn, lastGivenOn ?? givenOn)
                previousOn = lastGivenOn
            } else if status != .NOT_NEEDED {
                previousOn = rec == nil ? spacedOn.map { max($0, today) } : spacedOn
            }
            previousGiven = rec != nil
            if let rec { earlier.append(rec) }
            if let givenOn = rec?.given_on.flatMap(LocalDate.parse) { afterBooked = givenOn > tomorrow }
        }
    }
    return out
}

struct ImmunizationSummary {
    /// Records the person actually HAS — what the "Recorded" tile shows.
    let recorded: Int
    /// Catalog doses the schedule credited. A different, smaller number by design.
    let given: Int
    let due: Int
    let overdue: Int
}

/// `records` is passed as well as the schedule because the "Recorded" tile is a count of what the
/// person actually HAS, not of what the curated catalog managed to credit. Counting credited
/// schedule rows put "0 Recorded" above four recorded doses.
func summarize(_ schedule: [ScheduleDose], _ records: [ImmunizationOut]) -> ImmunizationSummary {
    ImmunizationSummary(
        recorded: records.count,
        given: schedule.filter { $0.status == .GIVEN || $0.status == .DATE_UNKNOWN }.count,
        due: schedule.filter { $0.status == .DUE }.count,
        overdue: schedule.filter { $0.status == .OVERDUE }.count
    )
}

let STATUS_LABEL: [DoseStatus: String] = [
    .GIVEN: "Given",
    .DATE_UNKNOWN: "Given, date unknown",
    .NO_RECORD: "No record",
    .NOT_NEEDED: "Not needed",
    .DUE: "Due now",
    .OVERDUE: "Overdue",
    .UPCOMING: "Upcoming",
    .UNKNOWN: "Age not recorded",
    .NOT_APPLICABLE: "Not in the routine schedule",
]

/// A row's status in words: a dose recorded without a date says so, whatever its status.
/// TWIN: web/Android `doseStatusLabel`.
func doseStatusLabel(_ s: ScheduleDose) -> String {
    let undated = s.status == .GIVEN && (s.givenOn ?? "").isEmpty
    return STATUS_LABEL[undated ? .DATE_UNKNOWN : s.status] ?? ""
}

/// The day a dose falls due: the birth date plus its age in calendar months, held to the end of a
/// shorter month, or the day its interval after the dose before allows (`spacedOn`) when that is
/// later. A "+" dose goes by the interval alone. Nil unless the dose is upcoming, due or overdue:
/// an adult's "No record" is not a missed dose, so it never gets a date, nor does one not needed. Nil too for a repeating
/// vaccine, and for a "+" dose with no dated dose before it. TWIN: web/Android `doseDueOn`.
func doseDueOn(_ s: ScheduleDose, _ birthDate: String?) -> String? {
    guard [.UPCOMING, .DUE, .OVERDUE].contains(s.status), !s.vaccine.recurring, !s.afterBooked,
          let birthDate, let born = LocalDate.parse(birthDate) else { return nil }
    if countsFromDoseBefore(s.dose) { return s.spacedOn?.description }
    let day = born.plusMonths(s.dose.months)
    return max(s.spacedOn ?? day, day).description
}

/// The one dose to have next: the earliest one overdue or due, else the earliest upcoming one, by
/// due date (catalog order on a tie). A dose with a due date comes before one without, whose place
/// in the order is only a guess from its usual age. TWIN: web/Android `nextDose`.
func nextDose(_ schedule: [ScheduleDose], _ birthDate: String?) -> ScheduleDose? {
    let missing = schedule.filter { $0.status == .OVERDUE || $0.status == .DUE }
    let open = missing.isEmpty ? schedule.filter { $0.status == .UPCOMING } : missing
    let dated = open.compactMap { s in doseDueOn(s, birthDate).map { (dose: s, on: $0) } }
    return dated.min { $0.on < $1.on }?.dose ?? open.min { $0.dose.months < $1.dose.months }
}

/// A row's age band, with its due date when it has one: "4–6 years · due 14/03/2027". TWIN: web/Android.
func doseTiming(_ s: ScheduleDose, _ birthDate: String?) -> String {
    s.dose.label + (doseDueOn(s, birthDate).map { " · due \(fmtDate($0))" } ?? "")
}

/// "Next: <vaccine> dose 2, due 14/03/2027"; a one-dose vaccine has no number, and a dose
/// without a due date shows none. Nil when nothing is to come. TWIN: web/Android.
func nextDoseLine(_ schedule: [ScheduleDose], _ birthDate: String?) -> String? {
    guard let s = nextDose(schedule, birthDate) else { return nil }
    let number = s.vaccine.doses.count > 1 ? " dose \(s.dose.dose)" : ""
    let due = doseDueOn(s, birthDate).map { ", due \(fmtDate($0))" } ?? ""
    return "Next: \(s.vaccine.name)\(number)\(due)"
}

/// A recorded dose's brand, who gave it, its lot and its site, when known. TWIN: web/Android `doseDetails`.
func doseDetails(_ im: ImmunizationOut) -> String {
    let lot = (im.lot ?? "").isEmpty ? nil : im.lot.map { "lot \($0)" }
    return [im.brand, im.provider, lot, im.site].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
}

/// The brand choice that stores no brand. TWIN: web/Android.
let NO_BRAND = "Not sure or another brand"

/// The action on a "No record" row: saves the dose with no date. TWIN: web/Android.
let HAD_IT_DATE_UNKNOWN = "I've had this, date unknown"

private func statusTone(_ s: DoseStatus) -> Color {
    switch s {
    case .GIVEN: return Color(hex: 0xFF059669)
    case .DUE: return Color(hex: 0xFFB45309)
    case .OVERDUE: return Color(hex: 0xFFE11D48)
    case .UPCOMING: return Color(hex: 0xFF6B7280)
    // None carries urgency: a repeating vaccine given at an unknown time is not up to date, a
    // missing record for an adult is not a missed dose, an unrecorded age is a gap, and a closed
    // window is not a claim.
    case .DATE_UNKNOWN: return Color(hex: 0xFF6B7280)
    case .NO_RECORD: return Color(hex: 0xFF6B7280)
    case .NOT_NEEDED: return Color(hex: 0xFF6B7280)
    case .UNKNOWN: return Color(hex: 0xFF6B7280)
    case .NOT_APPLICABLE: return Color(hex: 0xFF6B7280)
    }
}

// ===========================================================================
// Screen
// ===========================================================================

/// TWIN: web `ONBOARDING_KEYS`, Android `IMMUNIZATIONS_ONBOARDING_KEY`.
let IMMUNIZATIONS_ONBOARDING_KEY = "immunizations"

/// A scheduled dose being marked as given, and the day chosen for it.
private struct DoseMark: Identifiable {
    let dose: ScheduleDose
    let memberId: String
    let givenOn: String
    let brand: String
    var id: String { "\(memberId)|\(dose.vaccine.code)/\(dose.dose.dose)" }
}

struct ImmunizationsScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var preselectMemberId: String? = nil
    /// Marks the first-run step "done" or "skipped"; nil offers no first-run card.
    var onMarkOnboarding: ((String) -> Void)? = nil

    @ObservedObject private var activePerson = ActivePerson.shared
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var deleting: ImmunizationOut?
    @State private var marking: DoseMark?
    // Either answer on the first-run card opens the page at once, also when it can't be saved
    // (offline): the schedule must never stay behind the card. "Record a dose" opens it on its form.
    @State private var setupAnswered = false
    @State private var openForm = false
    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var immsState: LoadState<[ImmunizationOut]> = .loading
    @State private var membersScope: String? = nil
    @State private var dosesScope: String? = nil
    // "Mark given" is a create keyed on its tap target (this person's vaccine dose): a dose
    // retried after a lost answer replays the dose instead of filing two, and the entry goes once
    // the dose has landed. Twin: Android ImmunizationsScreen.kt `markKeys`. Those taps and the
    // Record card keep their attempts in the session's CreateSubmitStore:
    // a person switch hides them, returning restores them with the same key.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private static let recordRow = "record"
    private func doseOwner(_ fid: String, _ memberId: String) -> WriteOwner { formWriteOwner(repo, fid, memberId, "immunizations") }
    @State private var recordCode = VACCINES.first!.code
    @State private var recordDose = "1"
    @State private var recordGivenOn = today()
    @State private var recordProvider = ""
    @State private var recordLot = ""
    @State private var recordBrand = ""


    var body: some View {
        let fid = session.activeFamilyId
        let accountScope = "\(session.me.id)|\(fid)"
        let editable = canEdit(session) // read-only viewers get no write affordances
        let members = membersScope == accountScope ? (membersState.value ?? []) : []

        // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
        let memberId = preselectMemberId ?? activePerson.memberId ?? session.selfMemberId ?? members.first?.id
        let member = members.first { $0.id == memberId }

        let requestedDosesScope = "\(accountScope)|\(memberId ?? "")"
        let records = immsState.value ?? []
        // Someone who has died has recorded doses and no schedule: nothing is due or upcoming.
        let deceased = member?.is_deceased == true
        let schedule = deceased ? [] : scheduleStatus(records, member?.birth_date, LocalDate.now())
        let summary = summarize(schedule, records)
        let firstRun = onMarkOnboarding != nil && !setupAnswered && !deceased && records.isEmpty
            && onboardingActive(session, IMMUNIZATIONS_ONBOARDING_KEY)

        ScrollViewReader { proxy in
        ScreenColumn("Immunisations") {
            if !deceased { MutedText("Track vaccines against the standard schedule — what's given, due, and overdue.") }
            if let memberId {
                let owner = doseOwner(fid, memberId)
                let marks = submitStore.rows(owner).filter { $0.key.hasPrefix("mark|") && $0.value.snapshot != nil }
                ForEach(marks.keys.sorted(), id: \.self) { row in
                    if let write = marks[row] {
                        FormActionMessage(error: write.error, blockedReason: networkFormBlockReason(offline: OfflineState.shared.offline),
                            onRetry: write.canRetry ? { if let snapshot = write.snapshot { dispatchMark(row, snapshot) } } : nil,
                            failureRevision: write.failureRevision,
                            onStartNewAfterReview: write.phase == .PARKED ? { submitStore[owner, row: row].startNewAfterReview() } : nil)
                    }
                }
            }

            if membersScope != accountScope || dosesScope != requestedDosesScope || membersState.isLoading || immsState.isLoading {
                ProgressView("Loading immunisations")
            } else if membersState.error != nil || immsState.error != nil {
                MutedText("Could not load immunisations. Try again to see the recorded doses.")
                Button("Try again") { retryRead { refresh += 1 } }
            } else if member != nil, firstRun {
                PageSetup(
                    session: session,
                    pageKey: IMMUNIZATIONS_ONBOARDING_KEY,
                    title: "Record a vaccination",
                    description: "Add the doses already given and see what's due next — the schedule fills in like the preview behind this.",
                    primaryLabel: "Record a dose",
                    onPrimary: { onMarkOnboarding?("done"); setupAnswered = true; openForm = true },
                    onSkip: { onMarkOnboarding?("skipped"); setupAnswered = true },
                    icon: "syringe"
                )
            } else if let memberId, let member {
                if deceased {
                    MutedText(hasDiedLine(member.display_name))
                } else if (member.birth_date ?? "").isEmpty {
                    AmberNote(
                        "Add this person's date of birth (on their profile) to see which vaccines are due " +
                        "or overdue by age."
                    )
                }

                if let next = nextDoseLine(schedule, member.birth_date) {
                    Text(next).font(.subheadline).fontWeight(.medium)
                }

                if !deceased {
                // Summary tiles.
                HStack(spacing: 8) {
                    // "Recorded" counts RECORDS, not credited schedule rows — this tile and the
                    // recorded-doses list below it must not disagree on one screen.
                    SummaryTile(label: "Recorded", value: "\(summary.recorded)", tone: nil)
                    SummaryTile(label: "Due now", value: "\(summary.due)", tone: summary.due > 0 ? Color(hex: 0xFFB45309) : nil)
                    SummaryTile(label: "Overdue", value: "\(summary.overdue)", tone: summary.overdue > 0 ? Color(hex: 0xFFE11D48) : nil)
                }

                let overdue = schedule.filter { $0.status == .OVERDUE }
                let due = schedule.filter { $0.status == .DUE }
                // Marking a dose given is a write — viewers see the schedule read-only.
                if !overdue.isEmpty || !due.isEmpty {
                    SectionCard("Needs attention") {
                        ForEach(overdue + due, id: \.self) { s in
                            ScheduleRow(
                                s: s,
                                birthDate: member.birth_date,
                                write: submitStore.peek(doseOwner(fid, memberId), row: markRow(s)),
                                onMark: editable ? { undated in mark(s, undated: undated, fid: fid, memberId: memberId) } : nil
                            )
                        }
                    }
                }

                SectionCard("Full schedule") {
                    ForEach(["childhood", "adolescent", "adult"], id: \.self) { cat in
                        // A dose whose routine window has closed for this person is not a gap and
                        // is not actionable — an adult was shown a wall of infant rows.
                        // UNKNOWN rows stay: the date-of-birth note above resolves them.
                        let rows = schedule.filter {
                            $0.vaccine.category == cat && $0.status != .NOT_APPLICABLE
                        }
                        if !rows.isEmpty {
                            MutedText(cat.replaceFirstCharUppercase())
                            ForEach(rows, id: \.self) { s in
                                ScheduleRow(
                                    s: s,
                                    birthDate: member.birth_date,
                                    write: submitStore.peek(doseOwner(fid, memberId), row: markRow(s)),
                                    onMark: editable ? { undated in mark(s, undated: undated, fid: fid, memberId: memberId) } : nil
                                )
                            }
                        }
                    }
                }
                }

                if editable {
                    RecordDoseCard(repo: repo, writeOwner: formWriteOwner(repo, fid, memberId, "immunizations"),
                        onSave: { create, createKey in
                        // A throw keeps the card's fields and says why under it, for a retry
                        // under the same key.
                        var body = create
                        body.member_id = memberId
                        _ = try await repo.api.createImmunization(fid, idempotencyKey: createKey, bodyJson: formWriteBody(body))
                        try formWriteCheckCurrent(repo)
                        // It decides which doses are asked for, so it never carries over to the next dose.
                        recordBrand = ""
                        refresh += 1
                    }, submit: Binding(
                        get: { submitStore[doseOwner(fid, memberId), row: Self.recordRow] },
                        set: { submitStore[doseOwner(fid, memberId), row: Self.recordRow] = $0 }
                    ), code: $recordCode, dose: $recordDose, givenOn: $recordGivenOn, provider: $recordProvider, lot: $recordLot, brand: $recordBrand)
                    // The card's key lives exactly as long as its fields: another person is a
                    // fresh card. Twin: Android `key(accountScope, memberId)` around it.
                    .id(requestedDosesScope)
                }

                SectionCard("Recorded doses") {
                    if records.isEmpty {
                        MutedText("No doses recorded yet.")
                    } else {
                        ForEach(records) { im in
                            HStack(spacing: 8) {
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(
                                        vaccineName(im.vaccine_code) +
                                            (im.dose_number.map { " · dose \($0)" } ?? "")
                                    )
                                    .font(.subheadline)
                                    MutedText(im.given_on.map { fmtDate($0) } ?? "Date unknown")
                                    if !doseDetails(im).isEmpty { MutedText(doseDetails(im)) }
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                // Deleting a dose is a write — viewers get the read-only list.
                                if editable {
                                    Button {
                                        deleting = im
                                    } label: {
                                        Image(systemName: "trash")
                                    }
                                    .accessibilityLabel("Delete dose")
                                }
                            }
                            .padding(.vertical, 2)
                        }
                    }
                }

                if !deceased { MutedText(
                    "The schedule shown is a general routine guide, not medical advice — vaccine timing " +
                    "varies by country and individual circumstances, and some health conditions need more doses. Follow your clinician and national " +
                    "immunisation schedule."
                ) }
            } else {
                MutedText("Add a person to start tracking.")
            }
        }
        .onChange(of: openForm) { _, now in
            // The form exists only once the card has gone, so scroll on the next pass.
            if now { DispatchQueue.main.async { withAnimation { proxy.scrollTo(requestedDosesScope, anchor: .top) } } }
        }
        }
        .actionWriteErrors(actions)
        .confirmDialog(
            "Delete this dose?",
            isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
            message: deleting.map(deleteDosePrompt)
        ) {
            if let im = deleting {
                actions.run("delete|\(im.id)", "Could not remove this dose. Try again.", deleting: true) {
                    try await repo.deleteImmunization(fid, im.id)
                } onDone: { refresh += 1 }
            }
        }
        .sheet(item: $marking) { mark in
            DoseMarkDialog(mark: mark, onDismiss: { marking = nil }) { givenOn, brand in
                marking = nil
                markGiven(mark.dose, givenOn: givenOn, brand: brand, fid: fid, memberId: mark.memberId)
            }
        }
        .onChange(of: requestedDosesScope) { marking = nil }
        // A person switch hides the taps and the Record card's attempt (CreateSubmitStore); the shown
        // person's own Record attempt reseeds the card, else it starts afresh.
        .retainsCreateSubmit(owner: doseOwner(fid, memberId ?? ""), row: Self.recordRow, onShow: { restored in
            if let restored, let sent = try? restored.decoded(ImmunizationCreate.self) {
                recordCode = sent.vaccine_code; recordDose = sent.dose_number.map(String.init) ?? ""
                recordGivenOn = sent.given_on ?? ""; recordProvider = sent.provider ?? ""; recordLot = sent.lot ?? ""; recordBrand = sent.brand ?? ""
                return
            }
            recordCode = VACCINES.first!.code
            recordDose = "1"; recordGivenOn = today(); recordProvider = ""; recordLot = ""; recordBrand = ""
        })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            recordProvider = ""; recordLot = ""; recordBrand = ""
        }
        .task(id: "members|\(accountScope)|\(refresh)") {
            membersScope = accountScope
            membersState = .loading
            do {
                let value = try await repo.api.members(fid)
                try Task.checkCancellation()
                membersState = .loaded(value)
            } catch is CancellationError {} catch {
                guard !Task.isCancelled else { return }
                membersState = .failed(friendlyError(error))
            }
        }
        .task(id: "imms|\(requestedDosesScope)|\(refresh)") {
            dosesScope = requestedDosesScope
            immsState = .loading
            do {
                let value: [ImmunizationOut]
                if let memberId { value = try await repo.immunizations(fid, memberId) } else { value = [] }
                try Task.checkCancellation()
                immsState = .loaded(value)
            } catch is CancellationError {} catch {
                guard !Task.isCancelled else { return }
                immsState = .failed(friendlyError(error))
            }
        }
    }

    private func deleteDosePrompt(_ im: ImmunizationOut) -> String {
        [vaccineName(im.vaccine_code), im.dose_number.map { "dose \($0)" }, im.given_on.map { "given \(fmtDate($0))" }]
            .compactMap { $0 }.joined(separator: " · ") + " will be removed from this person's record."
    }

    /// The tap target's row: this person's vaccine dose (the owner carries the person).
    private func markRow(_ s: ScheduleDose) -> String { "mark|\(s.vaccine.code)/\(s.dose.dose)" }

    /// A dated dose asks for its day first; "date unknown" is saved as it is.
    private func mark(_ s: ScheduleDose, undated: Bool, fid: String, memberId: String) {
        if undated { markGiven(s, givenOn: nil, brand: nil, fid: fid, memberId: memberId) }
        else {
            // A refused dose opens again on the date that was sent.
            let sent = try? submitStore.peek(doseOwner(fid, memberId), row: markRow(s))?.snapshot?.decoded(ImmunizationCreate.self)
            marking = DoseMark(dose: s, memberId: memberId, givenOn: sent?.given_on ?? today(), brand: sent?.brand ?? "")
        }
    }

    private func markGiven(_ s: ScheduleDose, givenOn: String?, brand: String?, fid: String, memberId: String) {
        let owner = doseOwner(fid, memberId), row = markRow(s)
        let body = ImmunizationCreate(member_id: memberId, vaccine_code: s.vaccine.code, dose_number: s.dose.dose, given_on: givenOn, brand: brand)
        do { dispatchMark(row, try formWriteSnapshot(body, owner: owner, submit: submitStore[owner, row: row])) }
        catch { submitStore[owner, row: row].end(formWriteFailureMessage(error, "Could not prepare this dose.")) }
    }
    private func dispatchMark(_ row: String, _ proposal: WriteSnapshot) {
        var write = submitStore[proposal.owner, row: row]
        guard !OfflineState.shared.offline, formWriteCurrent(proposal, repo: repo),
              let frozen = write.begin(snapshot: proposal) else { return }
        submitStore[proposal.owner, row: row] = write
        let attempt = write.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                _ = try await repo.api.createImmunization(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                return .SYNCED
            }
            // A tap hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo),
                  submitStore.settle(frozen, row: row, attempt: attempt, result) else { return }
            if result.outcome == .SYNCED { submitStore.clear(frozen.owner, row: row); refresh += 1 }
        }
    }
}

/// Asks for the day a scheduled dose was given. The date is this view's own state: a sheet's content
/// can be built from the screen's state before the tap, which left "Record dose" disabled.
private struct DoseMarkDialog: View {
    let mark: DoseMark
    let onDismiss: () -> Void
    let onSave: (_ givenOn: String, _ brand: String?) -> Void
    @ObservedObject private var offlineState = OfflineState.shared
    @State private var givenOn: String
    @State private var brand: String

    init(mark: DoseMark, onDismiss: @escaping () -> Void, onSave: @escaping (_ givenOn: String, _ brand: String?) -> Void) {
        self.mark = mark
        self.onDismiss = onDismiss
        self.onSave = onSave
        _givenOn = State(initialValue: mark.givenOn)
        _brand = State(initialValue: mark.brand)
    }

    var body: some View {
        DialogSheet(title: "Record \(mark.dose.vaccine.name) — \(mark.dose.dose.label)", saveLabel: "Record dose",
                    valid: !givenOn.isEmpty, blockedReason: networkFormBlockReason(offline: offlineState.offline),
                    onDismiss: onDismiss, onSave: { onSave(givenOn, brand.isEmpty ? nil : brand) }) {
            MutedText("When was this dose given?")
            DateField("Date given", value: givenOn, max: today()) { givenOn = $0 }
            BrandChoice(vaccine: mark.dose.vaccine, brand: $brand)
        }
    }
}

private struct SummaryTile: View {
    let label: String
    let value: String
    let tone: Color?

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(value)
                .font(.title3)
                .fontWeight(.bold)
                .foregroundStyle(tone ?? Color.brandForeground)
            MutedText(label)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.brandBorder, lineWidth: 1))
    }
}

// Nil onMark = read-only (viewer): the row renders without the mark-given actions. onMark takes
// whether the dose is saved without a date.
private struct ScheduleRow: View {
    let s: ScheduleDose
    let birthDate: String?
    // This dose's "Mark given" in flight or failed; nil when there is none.
    let write: CreateSubmit?
    let onMark: ((_ undated: Bool) -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            row
        }
    }

    private var row: some View {
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                Text(s.vaccine.name).font(.subheadline)
                MutedText(doseTiming(s, birthDate))
                if s.status == .NO_RECORD, let onMark {
                    Button(HAD_IT_DATE_UNKNOWN) { onMark(true) }
                        .font(.footnote)
                        .buttonStyle(.borderless)
                        .disabled(write?.editsLocked == true)
                        .accessibilityLabel("\(s.vaccine.name), \(s.dose.label): \(HAD_IT_DATE_UNKNOWN)")
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            let badge = (s.status == .GIVEN && s.givenOn != nil)
                ? fmtDate(s.givenOn)
                : doseStatusLabel(s)
            Text(badge)
                .font(.caption)
                .fontWeight(.medium)
                .foregroundStyle(statusTone(s.status))
            if s.status != .GIVEN, let onMark {
                Button { onMark(false) } label: {
                    Image(systemName: "checkmark")
                }
                .disabled(write?.editsLocked == true)
                .accessibilityLabel("Record \(s.vaccine.name) dose \(s.dose.dose) as given")
            }
        }
        .padding(.vertical, 3)
    }
}

/// The optional brand of a dose, for a vaccine whose brands need different doses.
private struct BrandChoice: View {
    let vaccine: Vaccine?
    @Binding var brand: String

    var body: some View {
        if let brands = vaccine?.brands, !brands.isEmpty {
            MutedText("Brand (optional)")
            ChipRow(options: brands.map { ($0, $0) } + [("", NO_BRAND)], selected: brand) { brand = $0 }
        }
    }
}

private struct RecordDoseCard: View {
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    @ObservedObject private var offline = OfflineState.shared
    // Throws to keep the fields for a retry under the same key.
    let onSave: @MainActor (ImmunizationCreate, _ createKey: String) async throws -> Void

    // The card's key lives with its fields and rotates once a dose has landed: the next Record is
    // a new create. Twin: Android ImmunizationsScreen.kt `recordKey`.
    @Binding var submit: CreateSubmit
    @Binding var code: String
    @Binding var dose: String
    @Binding var givenOn: String
    @Binding var provider: String
    @Binding var lot: String
    @Binding var brand: String

    var body: some View {
        SectionCard("Record a dose") {
            Group {
            SearchablePickerField(label: "Vaccine", value: code, options: VACCINES.map { ($0.code, $0.name) },
                                  onPick: { if $0 != code { code = $0; brand = "" } },
                                  keywords: Dictionary(uniqueKeysWithValues: VACCINES.map { ($0.code, $0.brands) }))
            BrandChoice(vaccine: VACCINE_BY_CODE[code], brand: $brand)
            Field(
                "Dose #",
                text: Binding(get: { dose }, set: { dose = $0.filter(\.isNumber) }),
                keyboard: .numberPad
            )
            DateField("Date given", value: givenOn, max: today()) { givenOn = $0 }
            if !givenOn.isEmpty {
                Button("Date unknown") { givenOn = "" }
                    .font(.footnote)
                    .buttonStyle(.borderless)
            }
            Field("Provider (optional)", text: $provider)
            ClinicalTextError(value: provider)
            Field("Lot # (optional)", text: $lot)
            ClinicalTextError(value: lot)
            Button(action: save) {
                Text(submit.saving ? "Saving…" : "Record dose").frame(maxWidth: .infinity)
            }
            .buttonStyle(.brandProminent)
            .disabled(offline.offline)
            }.disabled(submit.editsLocked)
            FormActionMessage(error: submit.error, blockedReason: networkFormBlockReason(offline: OfflineState.shared.offline),
                    onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                    failureRevision: submit.failureRevision,
                    onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
        }
    }

    private func save() {
        guard !submit.editsLocked else { return }
        let create = ImmunizationCreate(
            member_id: writeOwner.subjectId,
            vaccine_code: code,
            dose_number: Int(dose.trimmed),
            given_on: givenOn.isEmpty ? nil : givenOn,
            brand: brand.isEmpty ? nil : brand,
            lot: lot.blankToNil,
            provider: provider.blankToNil
        )
        // Refused here, draft kept, nothing sent (the inline errors say why).
        guard !immunizationTextTooLarge(create) else { return }
        do { dispatch(try formWriteSnapshot(create, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this dose.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                let body = try JSONDecoder().decode(ImmunizationCreate.self, from: Data(snapshot.bodyJson.utf8))
                try await onSave(body, snapshot.key)
                return .SYNCED
            }
            // The binding reads this card's person's store entry; a hidden send became UNKNOWN.
            guard formWriteCurrent(frozen, repo: repo), submit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
        }
    }

}

private struct AmberNote: View {
    let text: String

    init(_ text: String) {
        self.text = text
    }

    var body: some View {
        Text(text)
            .font(.footnote)
            .foregroundStyle(Color(hex: 0xFFB45309))
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color(hex: 0xFFFFFBEB)))
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color(hex: 0xFFFCD34D).opacity(0.6), lineWidth: 1))
    }
}

private extension String {
    /// Kotlin `.trim().ifBlank { null }`.
    var blankToNil: String? {
        let t = trimmed
        return t.isEmpty ? nil : t
    }

    /// Kotlin `replaceFirstChar { it.uppercase() }`.
    func replaceFirstCharUppercase() -> String {
        isEmpty ? self : prefix(1).uppercased() + dropFirst()
    }
}
