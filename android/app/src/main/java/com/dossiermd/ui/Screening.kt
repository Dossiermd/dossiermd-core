package com.dossiermd.ui

import com.dossiermd.data.EventOut
import com.dossiermd.data.HereditaryRiskOut
import com.dossiermd.data.MemberDto

/**
 * Screening & prevention planner — catalog + coverage math.
 * TWIN: web `web/src/lib/screening.ts` — keep entries and state logic in lockstep.
 *
 * Privacy design: no Tier-0 screening kind, no server
 * plan endpoint. Matching runs client-side over DECRYPTED events + hereditary risk.
 */
data class ScreeningDef(
    val key: String,
    /** Also the event title "Schedule it" writes — the match anchor. */
    val label: String,
    val description: String,
    val sex: String?, // "male" | "female" | null
    val minAge: Int,
    val maxAge: Int?,
    /** Recall interval; 0 = one-off (AAA). */
    val intervalYears: Int,
    /** Extra lowercase title substrings that count as this screening. */
    val aliases: List<String>,
    /** Lowercase hereditary-risk title substrings that suggest starting earlier. */
    val hereditaryTriggers: List<String> = emptyList(),
    /** Only surfaced by a condition hub that names it (e.g. diabetic eye/foot review) — kept out
     *  of the general Screening screen. */
    val conditionOnly: Boolean = false,
)

val SCREENINGS = listOf(
    ScreeningDef(
        "cervical_smear", "Cervical screening (smear test)",
        "Checks the health of the cervix and prevents cervical cancer.",
        "female", 25, 64, 3, listOf("smear", "cervical"),
    ),
    ScreeningDef(
        "mammogram", "Breast screening (mammogram)",
        "X-ray check for early signs of breast cancer.",
        "female", 50, 70, 3, listOf("mammogram", "breast screening"),
        listOf("breast cancer", "brca"),
    ),
    ScreeningDef(
        "bowel_screening", "Bowel cancer screening",
        "A home stool test (FIT) for early signs of bowel cancer.",
        null, 50, 74, 2, listOf("bowel", "colonoscopy", "colorectal", "fit test"),
        listOf("colorectal cancer", "bowel cancer", "colon cancer", "lynch"),
    ),
    ScreeningDef(
        "psa_discussion", "Prostate (PSA) discussion",
        "An informed-choice conversation about PSA testing — not automatic.",
        "male", 50, null, 2, listOf("psa", "prostate"),
        listOf("prostate cancer", "brca"),
    ),
    ScreeningDef(
        "aaa_screen", "AAA screening (abdominal aortic aneurysm)",
        "A one-off ultrasound of the abdominal aorta.",
        "male", 65, 74, 0, listOf("aaa", "aortic", "aneurysm"),
    ),
    ScreeningDef(
        "dental_check", "Dental check-up",
        "Routine dental examination and recall.",
        null, 2, null, 1, listOf("dental", "dentist"),
    ),
    ScreeningDef(
        "eye_test", "Eye test (sight check)",
        "Routine sight test — also spots glaucoma and diabetes changes.",
        null, 3, null, 2, listOf("eye test", "sight test", "optician", "optometrist"),
    ),
    ScreeningDef(
        "bp_check", "Blood pressure check",
        "A routine blood-pressure review (NHS Health Check cadence).",
        null, 40, null, 5, listOf("blood pressure check", "health check"),
    ),
    // --- Condition-specific annual reviews (surfaced only on the hubs that name them) ---------
    ScreeningDef(
        "diabetic_eye_screening", "Diabetic eye screening (retinopathy)",
        "Annual retinal photography for diabetic retinopathy — separate from a sight test.",
        null, 0, null, 1, listOf("retinopathy", "diabetic eye", "retinal screening"),
        conditionOnly = true,
    ),
    ScreeningDef(
        "diabetic_foot_check", "Diabetic foot check",
        "Annual foot exam for sensation and circulation to catch problems early.",
        null, 0, null, 1, listOf("foot check", "foot assessment", "podiatry", "podiatrist", "monofilament"),
        conditionOnly = true,
    ),
    ScreeningDef(
        "urine_acr", "Urine ACR (kidney check)",
        "Annual urine albumin:creatinine ratio to monitor for diabetic kidney disease.",
        null, 0, null, 1, listOf("urine acr", "albumin creatinine", "microalbumin", "acr test", "kidney check"),
        conditionOnly = true,
    ),
    ScreeningDef(
        "ibd_surveillance_colonoscopy", "IBD surveillance colonoscopy",
        "For Crohn's or colitis affecting the large bowel, usually from 8 years after symptoms began. Your IBD team sets how often.",
        null, 0, null, 3, listOf("colonoscopy", "chromoendoscopy", "ibd surveillance"),
        conditionOnly = true,
    ),
    ScreeningDef(
        "bone_density_scan", "Bone density scan (DEXA)",
        "Checks for thinning bones after long or repeated courses of steroids. Your IBD team decides if you need one.",
        null, 0, null, 0, listOf("dexa", "dxa", "bone density"),
        conditionOnly = true,
    ),
)

/** The general Screening screen's set — everything except condition-only reviews (surfaced via
 *  the matching condition hub instead). TWIN: web `GENERAL_SCREENINGS`. */
val GENERAL_SCREENINGS = SCREENINGS.filter { !it.conditionOnly }

/** Every event, not the server's default last year of them: most screenings recur less often than
 *  that, and one done two years ago is still the last one. TWIN: web/iOS. */
const val SCREENING_EVENTS_START = "1900-01-01"

/** Someone who has died, with nothing done on record. TWIN: web/iOS. */
const val NO_PAST_SCREENINGS = "No past screenings on record."

enum class ScreeningState {
    OVERDUE,
    DUE,
    SCHEDULED,
    DONE,

    /** Done, by someone who has since died: a fact on their record, with nothing planned after it.
     *  TWIN: web `screening.ts` "past", iOS `.PAST`. */
    PAST,
    NOT_APPLICABLE,

    /** Applicable, but nothing completed and nothing booked — so there is no date to derive a
     *  recall from. "Due" here was a clinical claim invented from the absence of evidence.
     *  TWIN: web `screening.ts` "no_record", iOS `.NO_RECORD`. */
    NO_RECORD,
}

data class ScreeningStatus(
    val def: ScreeningDef,
    val state: ScreeningState,
    val lastDone: String?,
    val nextDue: String?,
    val scheduledFor: String?,
    val hereditaryNote: String?,
)

private fun screeningAge(member: MemberDto, today: String): Int? {
    member.birth_date?.let { bd ->
        val b = java.time.LocalDate.parse(bd)
        val t = java.time.LocalDate.parse(today)
        return java.time.Period.between(b, t).years
    }
    member.birth_year?.let { return today.take(4).toInt() - it }
    return null
}

private fun matchesDef(title: String, def: ScreeningDef): Boolean {
    val t = title.lowercase()
    if (t.contains(def.label.lowercase())) return true
    return def.aliases.any { t.contains(it) }
}

private fun addYears(day: String, years: Int): String =
    java.time.LocalDate.parse(day).plusYears(years.toLong()).toString()

/** TWIN: web `screeningPlan`. Someone who has died gets no plan: what they had done is PAST,
 *  everything else NOT_APPLICABLE. */
fun screeningPlan(
    member: MemberDto,
    events: List<EventOut>,
    hereditary: List<HereditaryRiskOut>,
    today: String,
    defs: List<ScreeningDef> = SCREENINGS,
): List<ScreeningStatus> {
    val age = screeningAge(member, today)
    return defs.map { def ->
        val applicable = age != null && age >= def.minAge &&
            (def.maxAge == null || age <= def.maxAge) &&
            (def.sex == null || member.sex == def.sex)

        val mine = events.filter {
            it.event_type in listOf("screening", "test", "appointment") && matchesDef(it.title, def)
        }
        val doneDates = mine
            .filter { it.status == "completed" }
            .map { it.completed_on ?: it.scheduled_for }
            .sorted()
        val lastDone = doneDates.lastOrNull()
        if (member.is_deceased) {
            val state = if (lastDone != null) ScreeningState.PAST else ScreeningState.NOT_APPLICABLE
            return@map ScreeningStatus(def, state, lastDone, null, null, null)
        }
        val scheduledFor = mine
            .filter { it.status == "scheduled" && it.scheduled_for >= today }
            .map { it.scheduled_for }
            .minOrNull()

        val hereditaryNote =
            if (def.hereditaryTriggers.isNotEmpty() &&
                hereditary.any { h ->
                    h.degree == 1 &&
                        def.hereditaryTriggers.any { h.title.lowercase().contains(it) }
                }
            ) {
                "A first-degree relative has a related condition — guidelines often suggest " +
                    "starting earlier; discuss timing with your doctor."
            } else {
                null
            }

        var nextDue: String? = null
        val state = when {
            !applicable && lastDone == null && scheduledFor == null -> ScreeningState.NOT_APPLICABLE
            def.intervalYears == 0 ->
                if (lastDone != null) ScreeningState.DONE
                else if (scheduledFor != null) ScreeningState.SCHEDULED
                else ScreeningState.NO_RECORD
            lastDone != null -> {
                nextDue = addYears(lastDone, def.intervalYears)
                when {
                    scheduledFor != null -> ScreeningState.SCHEDULED
                    nextDue!! <= today -> ScreeningState.OVERDUE
                    else -> ScreeningState.DONE
                }
            }
            scheduledFor != null -> ScreeningState.SCHEDULED
            else -> ScreeningState.NO_RECORD
        }
        ScreeningStatus(def, state, lastDone, nextDue, scheduledFor, hereditaryNote)
    }
}
