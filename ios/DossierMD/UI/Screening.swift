import Foundation

// Port of android ui/Screening.kt — keep in lockstep (see ios/PORTING.md).

/// Screening & prevention planner — catalog + coverage math.
/// TWIN: web `web/src/lib/screening.ts` — keep entries and state logic in lockstep.
///
/// Privacy design: no Tier-0 screening kind, no server
/// plan endpoint. Matching runs client-side over DECRYPTED events + hereditary risk.
struct ScreeningDef {
    let key: String
    /// Also the event title "Schedule it" writes — the match anchor.
    let label: String
    let description: String
    let sex: String? // "male" | "female" | nil
    let minAge: Int
    let maxAge: Int?
    /// Recall interval; 0 = one-off (AAA).
    let intervalYears: Int
    /// Extra lowercase title substrings that count as this screening.
    let aliases: [String]
    /// Lowercase hereditary-risk title substrings that suggest starting earlier.
    let hereditaryTriggers: [String]
    /// Only surfaced by a condition hub that names it (e.g. diabetic eye/foot review) — kept out
    /// of the general Screening screen.
    let conditionOnly: Bool

    init(
        _ key: String,
        _ label: String,
        _ description: String,
        _ sex: String?,
        _ minAge: Int,
        _ maxAge: Int?,
        _ intervalYears: Int,
        _ aliases: [String],
        _ hereditaryTriggers: [String] = [],
        conditionOnly: Bool = false
    ) {
        self.key = key
        self.label = label
        self.description = description
        self.sex = sex
        self.minAge = minAge
        self.maxAge = maxAge
        self.intervalYears = intervalYears
        self.aliases = aliases
        self.hereditaryTriggers = hereditaryTriggers
        self.conditionOnly = conditionOnly
    }
}

let SCREENINGS = [
    ScreeningDef(
        "cervical_smear", "Cervical screening (smear test)",
        "Checks the health of the cervix and prevents cervical cancer.",
        "female", 25, 64, 3, ["smear", "cervical"]
    ),
    ScreeningDef(
        "mammogram", "Breast screening (mammogram)",
        "X-ray check for early signs of breast cancer.",
        "female", 50, 70, 3, ["mammogram", "breast screening"],
        ["breast cancer", "brca"]
    ),
    ScreeningDef(
        "bowel_screening", "Bowel cancer screening",
        "A home stool test (FIT) for early signs of bowel cancer.",
        nil, 50, 74, 2, ["bowel", "colonoscopy", "colorectal", "fit test"],
        ["colorectal cancer", "bowel cancer", "colon cancer", "lynch"]
    ),
    ScreeningDef(
        "psa_discussion", "Prostate (PSA) discussion",
        "An informed-choice conversation about PSA testing — not automatic.",
        "male", 50, nil, 2, ["psa", "prostate"],
        ["prostate cancer", "brca"]
    ),
    ScreeningDef(
        "aaa_screen", "AAA screening (abdominal aortic aneurysm)",
        "A one-off ultrasound of the abdominal aorta.",
        "male", 65, 74, 0, ["aaa", "aortic", "aneurysm"]
    ),
    ScreeningDef(
        "dental_check", "Dental check-up",
        "Routine dental examination and recall.",
        nil, 2, nil, 1, ["dental", "dentist"]
    ),
    ScreeningDef(
        "eye_test", "Eye test (sight check)",
        "Routine sight test — also spots glaucoma and diabetes changes.",
        nil, 3, nil, 2, ["eye test", "sight test", "optician", "optometrist"]
    ),
    ScreeningDef(
        "bp_check", "Blood pressure check",
        "A routine blood-pressure review (NHS Health Check cadence).",
        nil, 40, nil, 5, ["blood pressure check", "health check"]
    ),
    // --- Condition-specific annual reviews (surfaced only on the hubs that name them) ---------
    ScreeningDef(
        "diabetic_eye_screening", "Diabetic eye screening (retinopathy)",
        "Annual retinal photography for diabetic retinopathy — separate from a sight test.",
        nil, 0, nil, 1, ["retinopathy", "diabetic eye", "retinal screening"],
        conditionOnly: true
    ),
    ScreeningDef(
        "diabetic_foot_check", "Diabetic foot check",
        "Annual foot exam for sensation and circulation to catch problems early.",
        nil, 0, nil, 1, ["foot check", "foot assessment", "podiatry", "podiatrist", "monofilament"],
        conditionOnly: true
    ),
    ScreeningDef(
        "urine_acr", "Urine ACR (kidney check)",
        "Annual urine albumin:creatinine ratio to monitor for diabetic kidney disease.",
        nil, 0, nil, 1, ["urine acr", "albumin creatinine", "microalbumin", "acr test", "kidney check"],
        conditionOnly: true
    ),
    ScreeningDef(
        "ibd_surveillance_colonoscopy", "IBD surveillance colonoscopy",
        "For Crohn's or colitis affecting the large bowel, usually from 8 years after symptoms began. Your IBD team sets how often.",
        nil, 0, nil, 3, ["colonoscopy", "chromoendoscopy", "ibd surveillance"],
        conditionOnly: true
    ),
    ScreeningDef(
        "bone_density_scan", "Bone density scan (DEXA)",
        "Checks for thinning bones after long or repeated courses of steroids. Your IBD team decides if you need one.",
        nil, 0, nil, 0, ["dexa", "dxa", "bone density"],
        conditionOnly: true
    ),
]

/// The general Screening screen's set — everything except condition-only reviews (surfaced via
/// the matching condition hub instead). TWIN: web `GENERAL_SCREENINGS`.
let GENERAL_SCREENINGS = SCREENINGS.filter { !$0.conditionOnly }

/// Every event, not the server's default last year of them: most screenings recur less often than
/// that, and one done two years ago is still the last one. TWIN: web/Android.
let SCREENING_EVENTS_START = "1900-01-01"

/// Someone who has died, with nothing done on record. TWIN: web/Android.
let NO_PAST_SCREENINGS = "No past screenings on record."

enum ScreeningState {
    case OVERDUE
    case DUE
    case SCHEDULED
    case DONE
    /// Done, by someone who has since died: a fact on their record, with nothing planned after it.
    /// TWIN: web `screening.ts` `"past"`, Android `ScreeningState.PAST`.
    case PAST
    case NOT_APPLICABLE
    /// Applicable, but nothing completed and nothing booked — so there is no date to derive a
    /// recall from. `.DUE` here was a clinical claim invented from the absence of evidence.
    /// TWIN: Android `ScreeningState.NO_RECORD`, web `screening.ts` `"no_record"`.
    case NO_RECORD
}

struct ScreeningStatus {
    let def: ScreeningDef
    let state: ScreeningState
    let lastDone: String?
    let nextDue: String?
    let scheduledFor: String?
    let hereditaryNote: String?
}

private func screeningAge(_ member: MemberDto, _ today: String) -> Int? {
    if let bd = member.birth_date, let b = LocalDate.parse(bd), let t = LocalDate.parse(today) {
        return yearsBetween(b, t)
    }
    if let by = member.birth_year, let y = Int(today.prefix(4)) {
        return y - by
    }
    return nil
}

private func matchesDef(_ title: String, _ def: ScreeningDef) -> Bool {
    let t = title.lowercased()
    if t.contains(def.label.lowercased()) { return true }
    return def.aliases.contains { t.contains($0) }
}

private func addYears(_ day: String, _ years: Int) -> String {
    LocalDate.parse(day)?.plusYears(years).description ?? day
}

/// TWIN: web `screeningPlan`. Someone who has died gets no plan: what they had done is `.PAST`,
/// everything else `.NOT_APPLICABLE`.
func screeningPlan(
    _ member: MemberDto,
    _ events: [EventOut],
    _ hereditary: [HereditaryRiskOut],
    _ today: String,
    _ defs: [ScreeningDef] = SCREENINGS
) -> [ScreeningStatus] {
    let age = screeningAge(member, today)
    return defs.map { def in
        let applicable = age != nil && age! >= def.minAge &&
            (def.maxAge == nil || age! <= def.maxAge!) &&
            (def.sex == nil || member.sex == def.sex)

        let mine = events.filter {
            ["screening", "test", "appointment"].contains($0.event_type) && matchesDef($0.title, def)
        }
        let doneDates = mine
            .filter { $0.status == "completed" }
            .map { $0.completed_on ?? $0.scheduled_for }
            .sorted()
        let lastDone = doneDates.last
        if member.is_deceased {
            return ScreeningStatus(
                def: def, state: lastDone != nil ? .PAST : .NOT_APPLICABLE, lastDone: lastDone,
                nextDue: nil, scheduledFor: nil, hereditaryNote: nil
            )
        }
        let scheduledFor = mine
            .filter { $0.status == "scheduled" && $0.scheduled_for >= today }
            .map { $0.scheduled_for }
            .min()

        let hereditaryNote: String? =
            (!def.hereditaryTriggers.isEmpty &&
                hereditary.contains { h in
                    h.degree == 1 &&
                        def.hereditaryTriggers.contains { h.title.lowercased().contains($0) }
                })
            ? "A first-degree relative has a related condition — guidelines often suggest " +
                "starting earlier; discuss timing with your doctor."
            : nil

        var nextDue: String? = nil
        let state: ScreeningState
        if !applicable && lastDone == nil && scheduledFor == nil {
            state = .NOT_APPLICABLE
        } else if def.intervalYears == 0 {
            state = lastDone != nil ? .DONE : (scheduledFor != nil ? .SCHEDULED : .NO_RECORD)
        } else if let lastDone {
            nextDue = addYears(lastDone, def.intervalYears)
            if scheduledFor != nil {
                state = .SCHEDULED
            } else if nextDue! <= today {
                state = .OVERDUE
            } else {
                state = .DONE
            }
        } else if scheduledFor != nil {
            state = .SCHEDULED
        } else {
            // No completed date to count from: "Due" would be a recall this catalog cannot know
            // has been issued. Say what is true — we have nothing recorded either way.
            state = .NO_RECORD
        }
        return ScreeningStatus(
            def: def, state: state, lastDone: lastDone, nextDue: nextDue,
            scheduledFor: scheduledFor, hereditaryNote: hereditaryNote
        )
    }
}
