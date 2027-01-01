package com.dossiermd.ui

import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import com.dossiermd.ui.design.DossierScreen
import com.dossiermd.ui.design.ScreenHeader
import com.dossiermd.ui.design.LocalScreenTrailing
import com.dossiermd.ui.design.LocalScreenBelow
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Vaccines
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.key
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.layout.onGloballyPositioned
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.design.recordSectionItems
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.ImmunizationCreate
import com.dossiermd.data.ImmunizationOut
import com.dossiermd.data.Session
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.tabular
import com.dossiermd.ui.theme.toneTint
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.TextButton

// ===========================================================================
// Vaccine catalog + recommended schedule + due/overdue logic.
//
// TWIN: this ports web/src/lib/immunizations.ts byte-for-byte — the curated CDC/childhood
// + adolescent + adult schedule and the "given / due / overdue / upcoming" math are derived
// CLIENT-SIDE from the member's DOB + recorded doses (the server stores only Tier-0 doses).
// Ages and statuses are pinned with web and iOS by tests/fixtures/immunization_schedule_v1.json.
// Change both files together. Curated for tracking convenience, NOT medical advice.
// ===========================================================================

private fun yrs(n: Int): Int = n * 12

data class DoseWait(
    val weeks: Int = 0,
    val months: Int = 0,
    /** Months after the wait ends at which the dose is overdue, 1 when not given. */
    val overdueAfter: Int? = null,
)

/** A dose that finishes its series, whatever doses are left. */
data class CompletingDose(
    /** At least this many doses, this one included. */
    val count: Int,
    /** At least this long after the dose before it, when there is one. */
    val gap: DoseWait,
    /** Given at this age or later. */
    val fromMonths: Int? = null,
    /** The first dose was given at this age or later. */
    val firstFromMonths: Int? = null,
    /** The first dose was given before this age. */
    val firstBeforeMonths: Int? = null,
)

data class LateWait(
    val after: DoseWait,
    /** For a dose that would fall at this age or later. */
    val fromMonths: Int? = null,
    /** For a dose before given at this age or later, and then not before [fromMonths] either. */
    val previousFromMonths: Int? = null,
    /** The same, for a first dose given at this age or later. */
    val firstFromMonths: Int? = null,
)

data class VaccineDose(
    val dose: Int,
    val months: Int,
    /** Human age label. One starting "+" ("+6 months later") counts from the dose before, so age
     *  alone never dates it. */
    val label: String,
    /** Last month of the usual age range ("12–15 months" runs through 15), when it is not [months]. */
    val throughMonths: Int? = null,
    /** Shortest wait after the dose before; [late] replaces it from an age of either dose.
     *  CLINICAL REFERENCE DATA from the CDC catch-up table (ages 18 or younger, July 2025). Where one wait covers
     *  several cases of the table, the longest stands, so a dated dose never brings the next one too early.
     *  Pinned by the shared fixture's `intervals`. */
    val after: DoseWait? = null,
    val late: LateWait? = null,
    /** Age in months before which the wait never ends: a hepatitis A dose given for travel before
     *  the first birthday does not count, so dose 2 is never due before 18 months. */
    val minMonths: Int? = null,
    /** Shortest wait after the FIRST dose, on top of [after]. */
    val afterFirst: DoseWait? = null,
    /** Not needed once two or more doses were given and every one was this brand. CLINICAL REFERENCE
     *  DATA from the CDC child notes (July 2025), pinned by the shared fixture's `brands`. */
    val notAfterBrand: String? = null,
)

data class Vaccine(
    val code: String,
    val name: String,
    val category: String, // "childhood" | "adolescent" | "adult"
    val recurring: Boolean = false,
    /** Age in months from which the ROUTINE schedule no longer applies (`yrs(7)` = closed on the 7th
     *  birthday). null = open-ended.
     *  Without this, `ageMonths >= dose.months + 1` stays true forever and a 47-year-old is told
     *  he is overdue for rotavirus. This catalog is a tracking convenience, not medical advice.
     *
     *  CLINICAL REFERENCE DATA: a routine-schedule default pending clinical review
     *  (tracked as an issue). The tests assert behaviour, never these numbers, so any one of them
     *  can be corrected without breaking the suite. Keep them identical across the web/iOS twins. */
    val maxMonths: Int? = null,
    /** The day [maxMonths] is reached is still open. */
    val openOnMaxDay: Boolean = false,
    /** Last day of life, in days, on which the series may start. Past it, a series with no dose on
     *  record is closed: it is not a missed dose. */
    val lastStartDays: Int? = null,
    /** Any one of these finishes the series, so the doses not given are not needed. CLINICAL
     *  REFERENCE DATA for a healthy child, from the CDC catch-up table and notes (ages 18 or younger,
     *  July 2025) and the CDC's CDSi supporting data 4.66. Pinned by the shared fixture's `complete_when`.
     *  https://www.cdc.gov/vaccines/hcp/imz-schedules/child-adolescent-catch-up.html
     *  https://www.cdc.gov/iis/cdsi/index.html */
    val completeWhen: List<CompletingDose> = emptyList(),
    /** The brands to choose from where one of them changes which doses are needed. */
    val brands: List<String> = emptyList(),
    val doses: List<VaccineDose>,
)

/** Hib and PCV: one dose from [fromMonths], two when both came after the first birthday, or a third
 *  dose after it. */
private fun completeAfterFirstBirthday(fromMonths: Int) = listOf(
    CompletingDose(1, DoseWait(weeks = 8), fromMonths = fromMonths),
    CompletingDose(2, DoseWait(weeks = 8), fromMonths = 12, firstFromMonths = 12),
    CompletingDose(3, DoseWait(weeks = 8), fromMonths = 12),
)

val VACCINES: List<Vaccine> = listOf(
    Vaccine(
        "hepb", "Hepatitis B", "childhood",
        maxMonths = yrs(19), // routine childhood series, catch-up through 18
        doses = listOf(
            VaccineDose(1, 0, "Birth"),
            VaccineDose(2, 1, "1–2 months", throughMonths = 2, after = DoseWait(weeks = 4)),
            VaccineDose(3, 6, "6–18 months", throughMonths = 18, after = DoseWait(weeks = 12)), // 8 weeks, and 16 after dose 1
        ),
    ),
    Vaccine(
        "rv", "Rotavirus", "childhood",
        maxMonths = 8, // the last dose is given by 8 months, 0 days
        openOnMaxDay = true,
        lastStartDays = 104, // 14 weeks, 6 days
        brands = listOf("Rotarix", "RotaTeq"),
        doses = listOf(
            VaccineDose(1, 2, "2 months"),
            VaccineDose(2, 4, "4 months", after = DoseWait(weeks = 4)),
            VaccineDose(3, 6, "6 months", after = DoseWait(weeks = 4), notAfterBrand = "Rotarix"),
        ),
    ),
    Vaccine(
        "dtap", "DTaP (diphtheria, tetanus, pertussis)", "childhood",
        maxMonths = yrs(7), // DTaP is for under-7s; Tdap covers older
        completeWhen = listOf(CompletingDose(4, DoseWait(months = 6), fromMonths = yrs(4))),
        doses = listOf(
            VaccineDose(1, 2, "2 months"),
            VaccineDose(2, 4, "4 months", after = DoseWait(weeks = 4)),
            VaccineDose(3, 6, "6 months", after = DoseWait(weeks = 4)),
            VaccineDose(4, 15, "15–18 months", throughMonths = 18, after = DoseWait(months = 6)),
            VaccineDose(5, yrs(4), "4–6 years", throughMonths = yrs(7) - 1, after = DoseWait(months = 6)),
        ),
    ),
    Vaccine(
        "hib", "Hib (Haemophilus influenzae b)", "childhood",
        maxMonths = 60, // routine series ends at 59 months
        completeWhen = completeAfterFirstBirthday(15),
        brands = listOf("PedvaxHIB"),
        doses = listOf(
            VaccineDose(1, 2, "2 months"),
            VaccineDose(2, 4, "4 months", after = DoseWait(weeks = 4), late = LateWait(DoseWait(weeks = 8), previousFromMonths = 12)),
            VaccineDose(3, 6, "6 months", after = DoseWait(weeks = 4), late = LateWait(DoseWait(weeks = 8), fromMonths = 12, firstFromMonths = 7), notAfterBrand = "PedvaxHIB"),
            VaccineDose(4, 12, "12–15 months", throughMonths = 15, after = DoseWait(weeks = 8)),
        ),
    ),
    Vaccine(
        "pcv", "Pneumococcal (PCV)", "childhood",
        maxMonths = 60, // routine PCV series ends at 59 months
        completeWhen = completeAfterFirstBirthday(24),
        doses = listOf(
            VaccineDose(1, 2, "2 months"),
            VaccineDose(2, 4, "4 months", after = DoseWait(weeks = 4), late = LateWait(DoseWait(weeks = 8), previousFromMonths = 12)),
            VaccineDose(3, 6, "6 months", after = DoseWait(weeks = 4), late = LateWait(DoseWait(weeks = 8), fromMonths = 12, previousFromMonths = 7)),
            VaccineDose(4, 12, "12–15 months", throughMonths = 15, after = DoseWait(weeks = 8)),
        ),
    ),
    Vaccine(
        "ipv", "Polio (IPV)", "childhood",
        maxMonths = yrs(19), // routine childhood series, catch-up through 18
        completeWhen = listOf(CompletingDose(3, DoseWait(months = 6), fromMonths = yrs(4))),
        doses = listOf(
            VaccineDose(1, 2, "2 months"),
            VaccineDose(2, 4, "4 months", after = DoseWait(weeks = 4)),
            VaccineDose(3, 6, "6–18 months", throughMonths = 18, after = DoseWait(weeks = 4), late = LateWait(DoseWait(months = 6), fromMonths = yrs(4))),
            VaccineDose(4, yrs(4), "4–6 years", throughMonths = yrs(7) - 1, after = DoseWait(months = 6)),
        ),
    ),
    Vaccine(
        "mmr", "MMR (measles, mumps, rubella)", "childhood",
        doses = listOf(
            VaccineDose(1, 12, "12–15 months", throughMonths = 15),
            VaccineDose(2, yrs(4), "4–6 years", throughMonths = yrs(7) - 1, after = DoseWait(weeks = 4)),
        ),
    ),
    Vaccine(
        "varicella", "Varicella (chickenpox)", "childhood",
        doses = listOf(
            VaccineDose(1, 12, "12–15 months", throughMonths = 15),
            VaccineDose(2, yrs(4), "4–6 years", throughMonths = yrs(7) - 1, after = DoseWait(months = 3), late = LateWait(DoseWait(weeks = 4), previousFromMonths = yrs(13))),
        ),
    ),
    Vaccine(
        "hepa", "Hepatitis A", "childhood",
        maxMonths = yrs(19), // routine childhood series, catch-up through 18
        doses = listOf(
            VaccineDose(1, 12, "12–23 months", throughMonths = 23),
            VaccineDose(2, 18, "+6 months later", after = DoseWait(months = 6), minMonths = 18),
        ),
    ),
    Vaccine(
        "influenza", "Influenza (flu)", "childhood", recurring = true,
        doses = listOf(VaccineDose(1, 6, "Yearly from 6 months")),
    ),
    Vaccine(
        "tdap", "Tdap booster", "adolescent",
        doses = listOf(VaccineDose(1, yrs(11), "11–12 years", throughMonths = yrs(13) - 1)),
    ),
    Vaccine(
        "hpv", "HPV", "adolescent",
        maxMonths = yrs(27), // routine catch-up through 26
        completeWhen = listOf(CompletingDose(2, DoseWait(months = 5), firstBeforeMonths = yrs(15))),
        doses = listOf(
            VaccineDose(1, yrs(11), "11–12 years", throughMonths = yrs(13) - 1),
            VaccineDose(2, yrs(11) + 6, "+6–12 months, or 1–2 from age 15", after = DoseWait(months = 6, overdueAfter = 7), late = LateWait(DoseWait(weeks = 4, overdueAfter = 2), previousFromMonths = yrs(15))),
            VaccineDose(3, yrs(15) + 6, "+6 months after dose 1", after = DoseWait(weeks = 12), afterFirst = DoseWait(months = 6)),
        ),
    ),
    Vaccine(
        "menacwy", "Meningococcal (MenACWY)", "adolescent",
        maxMonths = yrs(24), // routine series ends at 23
        completeWhen = listOf(CompletingDose(1, DoseWait(weeks = 8), fromMonths = yrs(16))),
        doses = listOf(
            VaccineDose(1, yrs(11), "11–12 years", throughMonths = yrs(13) - 1),
            VaccineDose(2, yrs(16), "16 years", throughMonths = yrs(17) - 1, after = DoseWait(weeks = 8)),
        ),
    ),
    Vaccine(
        "covid", "COVID-19", "adult", recurring = true,
        doses = listOf(VaccineDose(1, 6, "Per current guidance")),
    ),
    Vaccine(
        "td", "Td booster (tetanus/diphtheria)", "adult", recurring = true,
        doses = listOf(VaccineDose(1, yrs(19), "Every 10 years")),
    ),
)

val VACCINE_BY_CODE: Map<String, Vaccine> = VACCINES.associateBy { it.code }

fun vaccineName(code: String): String = VACCINE_BY_CODE[code]?.name ?: code

/** Age in whole months on [today]; null without a date of birth, or for a birth after that day.
 *  TWIN: web `ageInMonths`, iOS `ageInMonths`. */
fun ageInMonths(birthDate: String?, today: java.time.LocalDate): Int? {
    val b = birthDate?.let { runCatching { java.time.LocalDate.parse(it) }.getOrNull() } ?: return null
    if (b.isAfter(today)) return null
    val months = (today.year - b.year) * 12 + (today.monthValue - b.monthValue)
    return if (today.dayOfMonth < b.dayOfMonth) months - 1 else months
}

enum class DoseStatus {
    GIVEN, DUE, OVERDUE, UPCOMING,

    /** A repeating vaccine (flu, COVID, Td) whose only record has no date: given at some point,
     *  but nothing says it is up to date. */
    DATE_UNKNOWN,

    /** An adult with no record of this dose. Many had it before anyone kept a record here, so its
     *  absence is not a missed dose. */
    NO_RECORD,

    /** The doses on record already finish the series, so this one is not needed. */
    NOT_NEEDED,

    /** No date of birth, so nothing about timing can be derived. */
    UNKNOWN,

    /** The routine window for this vaccine has closed for this person, or its series can no longer be
     *  started (rotavirus), or a missing dose before it would finish the series at this age. Spelled like the sibling `ScreeningState` so the two schedule-style features share one vocabulary. */
    NOT_APPLICABLE,
}

data class ScheduleDose(
    val vaccine: Vaccine,
    val dose: VaccineDose,
    val status: DoseStatus,
    val givenOn: String?,
    /** The first day the wait after the dose before allows, counted from the latest earlier dose
     *  with a date. A missing dose between could be given today at the earliest, then adds its own
     *  wait. Null with no dated dose to count from. */
    val spacedOn: java.time.LocalDate?,
    /** An earlier dose is dated in the future, so nothing says yet when this one falls due. */
    val afterBooked: Boolean = false,
)

/** A dose counted from the dose before ("+6 months later"), not from an age. TWIN: web/iOS. */
private fun countsFromDoseBefore(dose: VaccineDose) = dose.label.startsWith("+")

/** From this age a dose that isn't on record reads "No record", never due or overdue. */
const val ADULT_AGE_MONTHS = 18 * 12

private fun java.time.LocalDate.plusWait(w: DoseWait?) =
    plusMonths((w?.months ?: 0).toLong()).plusWeeks((w?.weeks ?: 0).toLong())

/** The CDC counts a dose given up to four days before a minimum age or interval. */
private const val GRACE_DAYS = 4L

/** [days] in order, without a dose sooner than four weeks after the one before: records of one dose
 *  under different dates must not count twice. TWIN: web/iOS. */
private fun distinctDoses(
    days: List<java.time.LocalDate>, graceOn: (java.time.LocalDate) -> Long = { GRACE_DAYS },
): List<java.time.LocalDate> {
    val doses = mutableListOf<java.time.LocalDate>()
    for (day in days.sorted()) {
        if (doses.isEmpty() || day >= doses.last().plusDays(28 - graceOn(day))) doses.add(day)
    }
    return doses
}

/** Whether doses given on [days], and any [planned], finish the series. A planned day gets no grace.
 *  TWIN: web/iOS. */
private fun completes(
    vaccine: Vaccine, days: List<java.time.LocalDate>, born: java.time.LocalDate,
    planned: List<java.time.LocalDate> = emptyList(),
): Boolean {
    fun graceOn(day: java.time.LocalDate) = if (day in planned) 0L else GRACE_DAYS
    fun reached(day: java.time.LocalDate, from: java.time.LocalDate) = day >= from.minusDays(graceOn(day))
    fun age(months: Int) = born.plusMonths(months.toLong())
    val doses = distinctDoses(days + planned, ::graceOn)
    return vaccine.completeWhen.any { c ->
        doses.isNotEmpty() &&
            (c.firstFromMonths == null || reached(doses[0], age(c.firstFromMonths))) &&
            (c.firstBeforeMonths == null || doses[0] < age(c.firstBeforeMonths)) &&
            doses.withIndex().any { (i, day) ->
                i + 1 >= c.count &&
                    (c.fromMonths == null || reached(day, age(c.fromMonths))) &&
                    (i == 0 || reached(day, doses[i - 1].plusWait(c.gap)))
            }
    }
}

private class Spaced(val on: java.time.LocalDate, val overdueOn: java.time.LocalDate)

/** The first day [dose] may follow a dose given on [previousOn] in a series begun on [firstOn]
 *  (null when an earlier dose has no date), and the day it is overdue by that wait. TWIN: web/iOS. */
private fun spacedFrom(
    dose: VaccineDose, previousOn: java.time.LocalDate, firstOn: java.time.LocalDate?,
    born: java.time.LocalDate?, today: java.time.LocalDate,
): Spaced {
    fun spaced(wait: DoseWait?, vararg notBefore: java.time.LocalDate?): Spaced {
        val on = notBefore.filterNotNull().fold(previousOn.plusWait(wait)) { a, b -> maxOf(a, b) }
        return Spaced(on, on.plusMonths((wait?.overdueAfter ?: 1).toLong()))
    }
    val usual = spaced(
        dose.after, dose.minMonths?.let { born?.plusMonths(it.toLong()) }, dose.afterFirst?.let { firstOn?.plusWait(it) },
    )
    val late = dose.late
    if (late == null || born == null) return usual
    val lateFrom = late.fromMonths?.let { born.plusMonths(it.toLong()) }
    if ((late.previousFromMonths != null && previousOn >= born.plusMonths(late.previousFromMonths.toLong())) ||
        (late.firstFromMonths != null && firstOn != null && firstOn >= born.plusMonths(late.firstFromMonths.toLong()))
    ) {
        return spaced(late.after, lateFrom)
    }
    // The age that counts is the one on the day the dose could be given.
    return if (lateFrom != null && maxOf(usual.on, today) >= lateFrom) spaced(late.after) else usual
}

/** Resolve every catalog dose to a status for one person on [today], from their birth date and the
 *  doses already recorded.
 *
 *  Once the dated doses finish the series (`completeWhen`) the others are NOT_NEEDED. A child's
 *  missing dose is planned for its due day, or today when that has passed: if it would finish the
 *  series, the ones after it are NOT_APPLICABLE. An undated dose never finishes anything.
 *
 *  A dose also waits out its interval after the dose before (`spacedOn`), and is overdue only once
 *  its usual age range has passed AND that wait ended a month ago. A "+" dose goes by the
 *  interval alone; with no date to count from it is never overdue, and it stays upcoming until the
 *  dose before is on record. Every catalog dose gets a row, always — an aged-out one carries
 *  NOT_APPLICABLE and the SCREEN drops it, so the maths stays total and only the rendering
 *  is filtered. */
fun scheduleStatus(records: List<ImmunizationOut>, birthDate: String?, today: java.time.LocalDate): List<ScheduleDose> {
    val ageMonths = ageInMonths(birthDate, today)
    // A dose given today can carry tomorrow's date in a time zone further east.
    val tomorrow = today.plusDays(1)
    val born = birthDate?.let { runCatching { java.time.LocalDate.parse(it) }.getOrNull() }
    val givenByCode = records.groupBy { it.vaccine_code }
    val out = mutableListOf<ScheduleDose>()
    for (vaccine in VACCINES) {
        val given = (givenByCode[vaccine.code] ?: emptyList())
            .sortedBy { it.given_on ?: "" }
        // A dose_number the recorder supplied is EVIDENCE; positional order is a fallback for
        // imported rows that carry none. Matching purely by position credited dose 1 for a
        // record explicitly labelled dose 3. First writer wins on a duplicated number, except that
        // a dated record replaces an undated one: they sort first, and are the same dose with less
        // known.
        val byNumber = LinkedHashMap<Int, ImmunizationOut>()
        val unnumbered = mutableListOf<ImmunizationOut>()
        for (r in given) {
            val n = r.dose_number
            val held = byNumber[n]
            val takesNumber = held == null || (held.given_on.isNullOrEmpty() && !r.given_on.isNullOrEmpty())
            if (n != null && takesNumber) byNumber[n] = r else unnumbered.add(r)
        }
        var nextUnnumbered = 0
        val startClosed = born != null && vaccine.lastStartDays != null &&
            today.isAfter(born.plusDays(vaccine.lastStartDays.toLong()))
        val lastOpenDay = vaccine.maxMonths?.let { born?.plusMonths(it.toLong())?.minusDays(if (vaccine.openOnMaxDay) 0 else 1) }
        // A date before birth is a typing mistake and one in the future is only booked, so neither counts.
        fun counted(day: String?) = day?.let { runCatching { java.time.LocalDate.parse(it) }.getOrNull() }
            ?.takeIf { (born == null || it >= born) && it <= tomorrow }
        val givenDays = given.mapNotNull { counted(it.given_on) }
        val complete = born != null && completes(vaccine, givenDays, born)
        // The records of the doses before the one looked at.
        val earlier = mutableListOf<ImmunizationOut>()
        fun brandSkips(dose: VaccineDose) = dose.notAfterBrand != null &&
            earlier.all { it.brand == dose.notAfterBrand } &&
            distinctDoses(earlier.mapNotNull { counted(it.given_on) }).size >= 2
        // The day each missing dose so far could be given.
        val plannedDays = mutableListOf<java.time.LocalDate>()
        var lastPlanned: java.time.LocalDate? = null
        // The latest day an earlier dose was given.
        var lastGivenOn: java.time.LocalDate? = null
        // `lastGivenOn`, or for a missing dose the first day it could be given.
        var previousOn: java.time.LocalDate? = null
        var previousGiven = false
        var afterBooked = false
        for (dose in vaccine.doses) {
            // A repeating vaccine is as current as its latest dose, whatever number that carries.
            val rec = (if (vaccine.recurring) given.lastOrNull() else byNumber[dose.dose])
                ?: unnumbered.getOrNull(nextUnnumbered)?.also { nextUnnumbered++ }
            val undated = earlier.any { it.given_on.isNullOrEmpty() }
            val spaced = previousOn?.let {
                spacedFrom(dose, it, if (undated) null else givenDays.firstOrNull() ?: it, born, today)
            }
            val spacedOn = spaced?.on
            val byInterval = countsFromDoseBefore(dose)
            val byAge = !byInterval || spacedOn == null
            val status = when {
                // A dose that was actually given is a fact, and it outranks any catalog window.
                rec != null ->
                    if (vaccine.recurring && rec.given_on.isNullOrEmpty()) DoseStatus.DATE_UNKNOWN else DoseStatus.GIVEN
                ageMonths == null || born == null -> DoseStatus.UNKNOWN
                complete || brandSkips(dose) -> DoseStatus.NOT_NEEDED
                (lastOpenDay != null && today > lastOpenDay) ||
                    (startClosed && (dose.dose == 1 || given.isEmpty())) -> DoseStatus.NOT_APPLICABLE
                ageMonths < ADULT_AGE_MONTHS && completes(vaccine, givenDays, born, plannedDays) -> DoseStatus.NOT_APPLICABLE
                byAge && ageMonths < dose.months -> DoseStatus.UPCOMING
                ageMonths >= ADULT_AGE_MONTHS -> DoseStatus.NO_RECORD
                afterBooked -> DoseStatus.UPCOMING
                // Closed too when the wait would only end after the routine window has.
                lastOpenDay != null && spacedOn != null && spacedOn > lastOpenDay -> DoseStatus.NOT_APPLICABLE
                spacedOn != null && today < spacedOn -> DoseStatus.UPCOMING
                byInterval && spacedOn == null -> if (previousGiven) DoseStatus.DUE else DoseStatus.UPCOMING
                (byAge && ageMonths <= (dose.throughMonths ?: dose.months)) ||
                    (spaced != null && today < spaced.overdueOn) -> DoseStatus.DUE
                else -> DoseStatus.OVERDUE
            }
            out.add(ScheduleDose(vaccine, dose, status, rec?.given_on, spacedOn, afterBooked))
            if (rec == null && born != null && status != DoseStatus.NOT_NEEDED) {
                val first = if (undated) null else (givenDays + plannedDays).minOrNull()
                val waited = lastPlanned?.let { spacedFrom(dose, it, first, born, today).on }
                val dueDay = born.plusMonths(dose.months.toLong()).takeUnless { byInterval && waited != null }
                val planned = listOfNotNull(dueDay, waited, today).max()
                lastPlanned = planned
                plannedDays.add(planned)
            }
            val givenOn = counted(rec?.given_on)
            if (givenOn != null) {
                lastPlanned = maxOf(givenOn, lastPlanned ?: givenOn)
                lastGivenOn = maxOf(givenOn, lastGivenOn ?: givenOn)
                previousOn = lastGivenOn
            } else if (status != DoseStatus.NOT_NEEDED) {
                previousOn = if (rec == null) spacedOn?.let { maxOf(it, today) } else spacedOn
            }
            previousGiven = rec != null
            if (rec != null) earlier.add(rec)
            rec?.given_on?.let { runCatching { java.time.LocalDate.parse(it) }.getOrNull() }?.let { afterBooked = it > tomorrow }
        }
    }
    return out
}

data class ImmunizationSummary(
    /** Records the person actually HAS — what the "Recorded" tile shows. */
    val recorded: Int,
    /** Catalog doses the schedule credited. A different, smaller number by design. */
    val given: Int,
    val due: Int,
    val overdue: Int,
)

/** [records] is passed as well as the schedule because the "Recorded" tile is a count of what
 *  the person actually HAS, not of what the curated catalog managed to credit. Counting credited
 *  schedule rows put "0 Recorded" above four recorded doses. */
fun summarize(schedule: List<ScheduleDose>, records: List<ImmunizationOut>): ImmunizationSummary =
    ImmunizationSummary(
        recorded = records.size,
        given = schedule.count { it.status == DoseStatus.GIVEN || it.status == DoseStatus.DATE_UNKNOWN },
        due = schedule.count { it.status == DoseStatus.DUE },
        overdue = schedule.count { it.status == DoseStatus.OVERDUE },
    )

val STATUS_LABEL = mapOf(
    DoseStatus.GIVEN to "Given",
    DoseStatus.DATE_UNKNOWN to "Given, date unknown",
    DoseStatus.NO_RECORD to "No record",
    DoseStatus.NOT_NEEDED to "Not needed",
    DoseStatus.DUE to "Due now",
    DoseStatus.OVERDUE to "Overdue",
    DoseStatus.UPCOMING to "Upcoming",
    DoseStatus.UNKNOWN to "Age not recorded",
    DoseStatus.NOT_APPLICABLE to "Not in the routine schedule",
)

/** A row's status in words: a dose recorded without a date says so, whatever its status.
 *  TWIN: web/iOS `doseStatusLabel`. */
fun doseStatusLabel(s: ScheduleDose): String {
    val undated = s.status == DoseStatus.GIVEN && s.givenOn.isNullOrEmpty()
    return STATUS_LABEL.getValue(if (undated) DoseStatus.DATE_UNKNOWN else s.status)
}

/** The day a dose falls due: the birth date plus its age in calendar months, held to the end of a
 *  shorter month, or the day its interval after the dose before allows (`spacedOn`) when that is
 *  later. A "+" dose goes by the interval alone. Null unless the dose is upcoming, due or overdue:
 *  an adult's "No record" is not a missed dose, so it never gets a date, nor does one not needed. Null too for a repeating
 *  vaccine, and for a "+" dose with no dated dose before it. TWIN: web/iOS `doseDueOn`. */
fun doseDueOn(s: ScheduleDose, birthDate: String?): String? {
    if (s.status !in setOf(DoseStatus.UPCOMING, DoseStatus.DUE, DoseStatus.OVERDUE) || s.vaccine.recurring || s.afterBooked) return null
    val born = birthDate?.let { runCatching { java.time.LocalDate.parse(it) }.getOrNull() } ?: return null
    if (countsFromDoseBefore(s.dose)) return s.spacedOn?.toString()
    val day = born.plusMonths(s.dose.months.toLong())
    return (s.spacedOn?.takeIf { it.isAfter(day) } ?: day).toString()
}

/** The one dose to have next: the earliest one overdue or due, else the earliest upcoming one, by
 *  due date (catalog order on a tie). A dose with a due date comes before one without, whose place
 *  in the order is only a guess from its usual age. TWIN: web/iOS `nextDose`. */
fun nextDose(schedule: List<ScheduleDose>, birthDate: String?): ScheduleDose? {
    val open = schedule.filter { it.status == DoseStatus.OVERDUE || it.status == DoseStatus.DUE }
        .ifEmpty { schedule.filter { it.status == DoseStatus.UPCOMING } }
    return open.filter { doseDueOn(it, birthDate) != null }.minByOrNull { doseDueOn(it, birthDate)!! }
        ?: open.minByOrNull { it.dose.months }
}

/** A row's age band, with its due date when it has one: "4–6 years · due 14/03/2027". TWIN: web/iOS. */
fun doseTiming(s: ScheduleDose, birthDate: String?): String =
    s.dose.label + (doseDueOn(s, birthDate)?.let { " · due ${fmtDate(it)}" } ?: "")

/** "Next: <vaccine> dose 2, due 14/03/2027"; a one-dose vaccine has no number, and a dose
 *  without a due date shows none. Null when nothing is to come. TWIN: web/iOS. */
fun nextDoseLine(schedule: List<ScheduleDose>, birthDate: String?): String? {
    val s = nextDose(schedule, birthDate) ?: return null
    val due = doseDueOn(s, birthDate)?.let { ", due ${fmtDate(it)}" } ?: ""
    return "Next: ${s.vaccine.name}${if (s.vaccine.doses.size > 1) " dose ${s.dose.dose}" else ""}$due"
}

/** A recorded dose's brand, who gave it, its lot and its site, when known. TWIN: web/iOS `doseDetails`. */
fun doseDetails(im: ImmunizationOut): String =
    listOf(im.brand, im.provider, im.lot?.takeIf { it.isNotEmpty() }?.let { "lot $it" }, im.site)
        .filterNot { it.isNullOrEmpty() }.joinToString(" · ")

/** The brand choice that stores no brand. TWIN: web/iOS. */
const val NO_BRAND = "Not sure or another brand"

/** The action on a "No record" row: saves the dose with no date. TWIN: web/iOS. */
const val HAD_IT_DATE_UNKNOWN = "I've had this, date unknown"

/** The app-wide tone assignment, not a per-screen palette: sage means done, ochre means due,
 *  clay means overdue, and muted means scheduled and carrying no urgency at all. These were four
 *  hard-coded hexes that neither moved with the theme nor agreed with the rest of the app. */
private fun doseTone(s: DoseStatus): Tone = when (s) {
    DoseStatus.GIVEN -> Tone.SAGE
    DoseStatus.DUE -> Tone.OCHRE
    DoseStatus.OVERDUE -> Tone.CLAY
    DoseStatus.UPCOMING -> Tone.MUTED
    // None carries urgency: a repeating vaccine given at an unknown time is not up to date, a
    // missing record for an adult is not a missed dose, an unrecorded age is a gap, and a closed
    // window is not a claim.
    DoseStatus.DATE_UNKNOWN -> Tone.MUTED
    DoseStatus.NO_RECORD -> Tone.MUTED
    DoseStatus.NOT_NEEDED -> Tone.MUTED
    DoseStatus.UNKNOWN -> Tone.MUTED
    DoseStatus.NOT_APPLICABLE -> Tone.MUTED
}

// ===========================================================================
// Screen
// ===========================================================================

/** TWIN: web `ONBOARDING_KEYS`, iOS `IMMUNIZATIONS_ONBOARDING_KEY`. */
const val IMMUNIZATIONS_ONBOARDING_KEY = "immunizations"

@Composable
fun ImmunizationsScreen(
    repo: DossierMDRepository,
    session: Session,
    preselectMemberId: String? = null,
    currentDay: java.time.LocalDate = todayDate(),
    readClock: () -> Long = System::currentTimeMillis,
    /** Marks the first-run step "done" or "skipped"; null offers no first-run card. */
    onMarkOnboarding: ((String) -> Unit)? = null,
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session)
    val accountScope = session.me.id to fid
    var refresh by remember(accountScope) { mutableStateOf(0) }
    val membersState = scopedRead(accountScope, refresh, now = readClock) { repo.api.members(fid) }
    val members = membersState.data.orEmpty()
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId ?: members.firstOrNull()?.id
    val member = members.firstOrNull { it.id == memberId }
    val immsState = scopedRead(accountScope to memberId, refresh, now = readClock) {
        if (memberId == null) emptyList() else repo.immunizations(fid, memberId)
    }
    val records = immsState.data.orEmpty()
    val failed = if (membersState.error != null) membersState else if (immsState.error != null) immsState else null
    val reading = membersState.loading || immsState.loading
    // Someone who has died has recorded doses and no schedule: nothing is due or upcoming.
    val deceased = member?.is_deceased == true
    val birthDate = member?.birth_date
    // Never group/sort a potentially large record set during composition. Reset on every
    // identity/read revision; the initial header/skeleton gets a frame before projection starts.
    val schedule = if (!reading && failed == null && member != null) {
        key(accountScope, memberId, refresh, immsState.succeededAt, birthDate, currentDay, deceased) {
            val projected by androidx.compose.runtime.produceState<List<ScheduleDose>?>(null) {
                androidx.compose.runtime.withFrameNanos { }
                value = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Default) {
                    if (deceased) emptyList() else scheduleStatus(records, birthDate, currentDay)
                }
            }
            projected
        }
    } else null
    val loading = reading || (failed == null && member != null && schedule == null)
    var showDetails by remember(accountScope, memberId) { mutableStateOf(false) }
    // System back returned to the previous SCREEN from the dose editor, which is the one place a
    // user has unsaved context. Back now closes the editor and leaves the summary standing.
    androidx.activity.compose.BackHandler(enabled = showDetails) { showDetails = false }
    var confirmRemove by remember(accountScope, memberId) { mutableStateOf<ImmunizationOut?>(null) }
    // The scheduled dose being marked as given, and the day and brand chosen for it.
    var marking by remember(accountScope, memberId) { mutableStateOf<Triple<ScheduleDose, String, String>?>(null) }
    val doseWrite = rememberFormWrite(listOf(accountScope, memberId))
    // Either answer opens the page at once, also when it can't be saved (offline): the schedule must
    // never stay behind the card.
    var setupAnswered by rememberSaveable { mutableStateOf(false) }
    val firstRun = !setupAnswered && onMarkOnboarding != null && !loading && failed == null && member != null && !deceased &&
        records.isEmpty() && onboardingActive(session, IMMUNIZATIONS_ONBOARDING_KEY)
    val branch = when {
        failed != null -> "error"
        loading -> "loading"
        member == null -> "no-person"
        showDetails -> "details"
        else -> "summary"
    }
    ImmunizationsBranchTrace(branch)
    // "Mark given" is a create keyed on its tap target — this vaccine's dose — and takes a
    // fresh key once it lands: a dose retried after a lost answer replays the dose instead of
    // filing two. Held here, not in the row: a lazy row scrolled away forgets its state.
    val createMemory = rememberCreateFormMemory(repo, fid, listOf(accountScope, memberId))
    val recordWrite = rememberCreateFormWrite(repo, fid, listOf(memberId, "record-dose"), memory = createMemory)
    var markTargets by createMemory.state("mark-targets") { emptySet<String>() }
    // The Record card's brand: it decides which doses are asked for, so it never carries over to the next dose.
    var recordBrand by createMemory.state("record/brand") { "" }
    // Landed deletes: a delete may remove the very dose a lost create filed under a held key, and
    // a replay of a deleted dose's receipt answers 404 for good — so a landed delete retires every
    // create key on this screen (markKeys, and the Record card's key below).
    fun markGiven(s: ScheduleDose, givenOn: String?, brand: String? = null) {
        if (memberId == null) return
        val target = "${s.vaccine.code}/${s.dose.dose}"
        val write = createMemory.write("mark/$target")
        markTargets = markTargets + target
        write.runKeyed(repo, fid, memberId, "immunizations", ImmunizationCreate(member_id = memberId,
            vaccine_code = s.vaccine.code, dose_number = s.dose.dose, given_on = givenOn, brand = brand),
            write = { frozen -> repo.api.createImmunization(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
            onSuccess = { refresh++ })
    }
    // Error layout keeps the title and retry in a bounded viewport, also at enlarged text.
    if (failed?.error != null) {
        DossierScreen(scrollable = false, header = {
            ScreenHeader(title = "Immunisations", eyebrow = "Records",
                modifier = immunizationsLayoutTrace(branch),
                intro = "The schedule for each person, and what has actually been given.",
                trailing = LocalScreenTrailing.current, below = LocalScreenBelow.current)
        }) {
            BoxWithConstraints(Modifier.fillMaxSize()) {
                ListReadError("Could not load immunisations", "The record could not be read. Try again to see the doses recorded for this person.", failed.error!!, failed.attemptedAt,
                    modifier = Modifier.verticalScroll(rememberScrollState()).heightIn(min = maxHeight)) { refresh++ }
            }
        }
        return
    }
    key(accountScope, memberId, showDetails) {
    LazyScreenColumn("Immunisations", eyebrow = "Records",
        intro = "The schedule for each person, and what has actually been given.",
        itemSpacing = 0.dp,
        footer = if (!loading && member != null && !firstRun) ({
            Column(Modifier.fillMaxWidth()) {
                doseWrite.error?.let { WriteError(it) }
                markTargets.forEach { target ->
                    val write = createMemory.write("mark/$target")
                    FormActionMessage(error = write.error, blockedReason = networkFormBlockReason(OfflineState.offline),
                        onRetry = if (write.canRetry) write::retry else null, retryEnabled = !write.busy, failureRevision = write.failureRevision,
                        onStartNewAfterReview = if (write.phase == WritePhase.PARKED) write::startNewAfterReview else null)
                }
                TextButton(onClick = { showDetails = !showDetails }, modifier = Modifier.fillMaxWidth()) {
                    Text(when {
                        showDetails -> "Hide dose details"
                        deceased -> "Dose details & record a dose"
                        else -> "Schedule details & record a dose"
                    })
                }
            }
        }) else null,
    ) {
        item("layout-trace") { androidx.compose.foundation.layout.Spacer(immunizationsLayoutTrace(branch)) }
        if (loading) {
            item("loading") { ListReadLoading("Loading immunisations") }
        } else if (memberId == null || member == null || schedule == null) {
            item("no-person") { MutedText("Add a person to start tracking.") }
        } else if (firstRun) {
            item("setup") {
                PageSetup(
                    session = session,
                    pageKey = IMMUNIZATIONS_ONBOARDING_KEY,
                    icon = Icons.Outlined.Vaccines,
                    title = "Record a vaccination",
                    description = "Add the doses already given and see what's due next — the schedule fills in like the preview behind this.",
                    primaryLabel = "Record a dose",
                    onPrimary = { onMarkOnboarding?.invoke("done"); setupAnswered = true; showDetails = true },
                    onSkip = { onMarkOnboarding?.invoke("skipped"); setupAnswered = true },
                )
            }
        } else {
        if (deceased) {
            item("has-died") {
                Column(Modifier.padding(bottom = com.dossiermd.ui.theme.Space.cardGap)) { MutedText(hasDiedLine(member.display_name)) }
            }
        } else if (member.birth_date.isNullOrBlank()) {
            item("birth-date") {
                Column(Modifier.padding(bottom = com.dossiermd.ui.theme.Space.cardGap)) {
                    AttentionNote("Add this person's date of birth (on their profile) to see which vaccines are due or overdue by age.")
                }
            }
        }
        nextDoseLine(schedule, member.birth_date)?.let { next ->
            item("next-dose") {
                Text(next, style = MaterialTheme.typography.titleSmall,
                    modifier = Modifier.padding(bottom = com.dossiermd.ui.theme.Space.cardGap))
            }
        }
        if (!showDetails) {
            // The tag word and its tone come from the two shared maps, not a second copy of the
            // mapping: `NOT_APPLICABLE.name` would read "Not_applicable" on this row alone.
            fun scheduleRow(s: ScheduleDose) = RecordRow(s.vaccine.name,
                "Dose ${s.dose.dose} · " + (s.givenOn?.let { fmtDate(it) } ?: doseTiming(s, member.birth_date)),
                RowTrail.Tag(doseStatusLabel(s), doseTone(s.status)),
                onClick = { showDetails = true })
            val attention = schedule.filter { it.status == DoseStatus.OVERDUE || it.status == DoseStatus.DUE }
                .sortedBy { if (it.status == DoseStatus.OVERDUE) 0 else 1 }
            // A dose whose routine window has closed for this person is not a gap and is not
            // actionable — an adult was shown a wall of greyed infant rows. UNKNOWN rows
            // stay: the date-of-birth note above them is the action that resolves them.
            val rest = schedule.filter { it !in attention && it.status != DoseStatus.NOT_APPLICABLE }
            if (attention.isNotEmpty()) recordSectionItems("attention", "Needs attention", attention.size) { scheduleRow(attention[it]) }
            if (!deceased) recordSectionItems("schedule", "Full schedule", rest.size) { scheduleRow(rest[it]) }
            if (deceased && records.isEmpty()) item("no-records") { MutedText("No doses recorded yet.") }
            if (records.isNotEmpty()) recordSectionItems("recorded", "Recorded doses", records.size) { index ->
                val im = records[index]
                RecordRow(vaccineName(im.vaccine_code),
                    listOfNotNull(im.dose_number?.let { "Dose $it" }, doseDetails(im).ifEmpty { null }).joinToString(" · ").ifEmpty { null },
                    RowTrail.Plain(im.given_on?.let { fmtDate(it) } ?: "Date unknown"), onClick = { showDetails = true })
            }
        } else {
            val summary = summarize(schedule, records)
            if (!deceased) item("summary") {
                Row(Modifier.fillMaxWidth().padding(bottom = com.dossiermd.ui.theme.Space.cardGap), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    // "Recorded" counts RECORDS, not credited schedule rows — this tile and the
                    // list of recorded doses under it must not disagree inside one viewport.
                    SummaryTile("Recorded", "${summary.recorded}", null, Modifier.weight(1f))
                    SummaryTile("Due now", "${summary.due}", Tone.OCHRE.takeIf { summary.due > 0 }, Modifier.weight(1f))
                    SummaryTile("Overdue", "${summary.overdue}", Tone.CLAY.takeIf { summary.overdue > 0 }, Modifier.weight(1f))
                }
            }
            if (editable) item("record-form") {
                key(accountScope, memberId) {
                    RecordDoseCard(write = recordWrite, memory = createMemory, today = currentDay.toString(),
                        onSave = { create -> recordWrite.runKeyed(repo, fid, memberId.orEmpty(), "immunizations", create.copy(member_id = memberId.orEmpty()),
                            write = { frozen -> repo.api.createImmunization(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                            onSuccess = { recordBrand = ""; refresh++ }) })
                }
            }
            item("recorded-label") { Text("Recorded doses", modifier = Modifier.padding(vertical = 12.dp), style = MaterialTheme.typography.titleSmall) }
            if (records.isEmpty()) item("no-records") { MutedText("No doses recorded yet.") }
            else items(records.size, key = { "recorded-detail/$it" }) { index ->
                val im = records[index]
                Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Column(Modifier.weight(1f)) {
                        Text(vaccineName(im.vaccine_code) + (im.dose_number?.let { " · dose $it" } ?: ""), style = MaterialTheme.typography.bodyMedium)
                        MutedText(im.given_on?.let { fmtDate(it) } ?: "Date unknown")
                        doseDetails(im).takeIf { it.isNotEmpty() }?.let { MutedText(it) }
                    }
                    // A recorded dose is a medical fact; deleting one asks first (android/CLAUDE.md (UI conventions)
                    // "Delete asks with ConfirmDialog"). This was an immediate, unconfirmed write.
                    if (editable) IconButton(enabled = !doseWrite.busy, onClick = { confirmRemove = im }) {
                        Icon(
                            Icons.Outlined.Delete,
                            contentDescription = "Delete ${vaccineName(im.vaccine_code)} dose",
                        )
                    }
                }
            }
            if (!deceased) {
            item("schedule-label") { Text("Full schedule", modifier = Modifier.padding(vertical = 12.dp), style = MaterialTheme.typography.titleSmall) }
            listOf("childhood" to "Childhood", "adolescent" to "Adolescent", "adult" to "Adult").forEach { (category, label) ->
                // Same rule as the summary list: a closed window is not a gap to show.
                val categoryDoses = schedule.filter {
                    it.vaccine.category == category && it.status != DoseStatus.NOT_APPLICABLE
                }
                item("category/$category") { Text(label, modifier = Modifier.padding(vertical = 8.dp), style = MaterialTheme.typography.titleSmall) }
                items(categoryDoses.size, key = { "schedule-detail/$category/$it" }) { index ->
                    val dose = categoryDoses[index]
                    val open = editable && !createMemory.write("mark/${dose.vaccine.code}/${dose.dose.dose}").editsLocked
                    ScheduleRow(dose, member.birth_date, onMark = if (open) ({ undated ->
                        if (undated) markGiven(dose, null)
                        else {
                            // A refused dose opens again on what was sent.
                            val sent = createMemory.write("mark/${dose.vaccine.code}/${dose.dose.dose}").snapshot
                                ?.decoded<ImmunizationCreate>()
                            marking = Triple(dose, sent?.given_on ?: currentDay.toString(), sent?.brand.orEmpty())
                        }
                    }) else null)
                }
            }
            }
        }
        if (!deceased) item("guidance") {
            MutedText("The schedule shown is a general routine guide, not medical advice — vaccine timing varies by country and individual circumstances, and some health conditions need more doses. Follow your clinician and national immunisation schedule.")
        }
        }
    }
    }
    marking?.let { (dose, givenOn, brand) ->
        FormSheet(
            onDismissRequest = { marking = null },
            title = { Text("Record ${dose.vaccine.name} — ${dose.dose.label}") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    MutedText("When was this dose given?")
                    DateField("Date given", givenOn, maxDate = currentDay.toString()) { marking = Triple(dose, it, brand) }
                    BrandChoice(dose.vaccine, brand) { marking = Triple(dose, givenOn, it) }
                    FormActionMessage(error = null, blockedReason = networkFormBlockReason(OfflineState.offline))
                }
            },
            confirmButton = {
                Button(enabled = givenOn.isNotBlank() && !OfflineState.offline, onClick = {
                    marking = null
                    markGiven(dose, givenOn, brand.ifEmpty { null })
                }) { Text("Record dose") }
            },
            dismissButton = { TextButton(onClick = { marking = null }) { Text("Cancel") } },
        )
    }
    confirmRemove?.let { dose ->
        com.dossiermd.ui.design.ConfirmDialog(
            title = "Delete this dose?",
            body = listOfNotNull(
                vaccineName(dose.vaccine_code),
                dose.dose_number?.let { "dose $it" },
                dose.given_on?.takeIf { it.isNotBlank() }?.let { "given ${fmtDate(it)}" },
            ).joinToString(" · ") + " will be removed from this person's record.",
            confirmLabel = "Delete",
            destructive = true,
            busy = doseWrite.busy,
            error = doseWrite.error,
            onDismiss = { if (!doseWrite.busy) confirmRemove = null },
            onConfirm = {
                doseWrite.run(
                    "Could not remove this dose. Try again.",
                    write = { repo.deleteImmunization(fid, dose.id) },
                    onSuccess = { confirmRemove = null; refresh++ },
                )
            },
        )
    }
}

/** Debug builds only: fixed state words, never identities, counts, dates or medical content. */
@Composable
private fun ImmunizationsBranchTrace(branch: String) {
    if (com.dossiermd.BuildConfig.DEBUG) androidx.compose.runtime.LaunchedEffect(branch) {
        com.dossiermd.DevLog.d("ImmunizationsUi") { "branch:$branch" }
        androidx.compose.runtime.withFrameNanos { }
        com.dossiermd.DevLog.d("ImmunizationsUi") { "frame:$branch" }
    }
}

private fun immunizationsLayoutTrace(branch: String): Modifier = if (com.dossiermd.BuildConfig.DEBUG) {
    Modifier.onGloballyPositioned { com.dossiermd.DevLog.d("ImmunizationsUi") { "layout:$branch" } }
} else Modifier

@Composable
private fun SummaryTile(label: String, value: String, tone: Tone?, modifier: Modifier = Modifier) {
    // The tone rides the tile's fill, never the figure. A count drawn in ochre or clay is both
    // below AA and the wrong emphasis — the number is the thing being read, and it stays in
    // foreground while the surface behind it carries the urgency.
    Column(
        modifier
            .clip(ControlShape)
            .let { if (tone != null) it.background(toneTint(tone)) else it }
            .border(
                1.dp,
                if (tone != null) Color.Transparent else MaterialTheme.colorScheme.outlineVariant,
                ControlShape,
            )
            .padding(12.dp),
    ) {
        Text(
            value,
            style = MaterialTheme.typography.titleLarge.tabular(),
            fontWeight = FontWeight.Bold,
            color = MaterialTheme.colorScheme.onSurface,
        )
        Text(
            label,
            style = MaterialTheme.typography.bodySmall,
            // Text on a tinted fill is foreground at reduced alpha, not muted-foreground.
            color = if (tone != null) {
                MaterialTheme.colorScheme.onSurface.copy(alpha = 0.8f)
            } else {
                MaterialTheme.colorScheme.onSurfaceVariant
            },
        )
    }
}

@Composable
// Null onMark = read-only (viewer): the row renders without the mark-given actions. onMark takes
// whether the dose is saved without a date.
private fun ScheduleRow(s: ScheduleDose, birthDate: String?, onMark: ((undated: Boolean) -> Unit)?) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 3.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Column(Modifier.weight(1f)) {
            Text(s.vaccine.name, style = MaterialTheme.typography.bodyMedium)
            MutedText(doseTiming(s, birthDate))
            if (s.status == DoseStatus.NO_RECORD && onMark != null) {
                TextButton(
                    onClick = { onMark(true) },
                    contentPadding = androidx.compose.foundation.layout.PaddingValues(0.dp),
                    modifier = Modifier.semantics {
                        contentDescription = "${s.vaccine.name}, ${s.dose.label}: $HAD_IT_DATE_UNKNOWN"
                    },
                ) { Text(HAD_IT_DATE_UNKNOWN) }
            }
        }
        val badge = if (s.status == DoseStatus.GIVEN && s.givenOn != null) {
            fmtDate(s.givenOn)
        } else {
            doseStatusLabel(s)
        }
        // A tinted tag rather than tone-coloured text. The tone tokens are mid-lightness fills;
        // as type they measure 2.5-3.3:1, and this row is where a missed booster is read.
        StatusTag(badge, doseTone(s.status))
        if (s.status != DoseStatus.GIVEN && onMark != null) {
            IconButton(onClick = { onMark(false) }) {
                Icon(Icons.Outlined.Check, contentDescription = "Record ${s.vaccine.name} dose ${s.dose.dose} as given")
            }
        }
    }
}

/** The optional brand of a dose, for a vaccine whose brands need different doses. */
@Composable
private fun BrandChoice(vaccine: Vaccine, brand: String, enabled: Boolean = true, onChange: (String) -> Unit) {
    if (vaccine.brands.isEmpty()) return
    MutedText("Brand (optional)")
    ChipRow(vaccine.brands.map { it to it } + ("" to NO_BRAND), brand, enabled = enabled, onSelect = onChange)
}

@Composable
private fun RecordDoseCard(write: FormWriteState, memory: CreateFormMemory, today: String, onSave: (ImmunizationCreate) -> Unit) {
    var code by memory.state("record/code") { VACCINES.first().code }
    var dose by memory.state("record/dose") { "1" }
    var givenOn by memory.state("record/givenOn") { today }
    var provider by memory.state("record/provider") { "" }
    var lot by memory.state("record/lot") { "" }
    var brand by memory.state("record/brand") { "" }

    SectionCard(title = "Record a dose") {
        FormActionMessage(error = write.error, blockedReason = networkFormBlockReason(OfflineState.offline),
            onRetry = if (write.canRetry) write::retry else null, retryEnabled = !write.busy, failureRevision = write.failureRevision,
            onStartNewAfterReview = if (write.phase == WritePhase.PARKED) write::startNewAfterReview else null)
        SearchablePickerField("Vaccine", code, VACCINES.map { it.code to it.name }, enabled = !write.editsLocked,
            keywords = VACCINES.associate { it.code to it.brands },
            onPick = { if (!write.editsLocked && it != code) { code = it; brand = "" } })
        BrandChoice(VACCINE_BY_CODE.getValue(code), brand, enabled = !write.editsLocked) { if (!write.editsLocked) brand = it }
        field(dose, "Dose #", enabled = !write.editsLocked) { if (!write.editsLocked) dose = it.filter { c -> c.isDigit() } }
        DateField("Date given", givenOn, maxDate = today, enabled = !write.editsLocked) { if (!write.editsLocked) givenOn = it }
        if (givenOn.isNotBlank()) {
            TextButton(onClick = { givenOn = "" }, enabled = !write.editsLocked) { Text("Date unknown") }
        }
        field(provider, "Provider (optional)", enabled = !write.editsLocked) { if (!write.editsLocked) provider = it }
        ClinicalTextError(provider)
        field(lot, "Lot # (optional)", enabled = !write.editsLocked) { if (!write.editsLocked) lot = it }
        ClinicalTextError(lot)
        Button(
            enabled = !write.editsLocked,
            onClick = {
                val body = ImmunizationCreate(
                    member_id = "", // filled by caller
                    vaccine_code = code,
                    dose_number = dose.trim().toIntOrNull(),
                    given_on = givenOn.ifBlank { null },
                    brand = brand.ifEmpty { null },
                    provider = provider.trim().ifBlank { null },
                    lot = lot.trim().ifBlank { null },
                )
                // Refused here, draft kept, nothing sent (the inline errors say why).
                if (!immunizationTextTooLarge(body)) onSave(body)
            },
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Record dose") }
    }
}

@Composable
private fun AttentionNote(text: String) {
    // An ochre-tinted fill with foreground text, and no border: a tinted surface carries its own
    // edge, and a hairline on top of it reads as a second one. Replaces a hard-coded amber-50 /
    // amber-300 / amber-700 trio that stayed pale yellow in dark mode.
    Column(
        Modifier
            .fillMaxWidth()
            .clip(ControlShape)
            .background(toneTint(Tone.OCHRE))
            .padding(horizontal = 12.dp, vertical = 8.dp),
    ) {
        Text(
            text,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurface,
        )
    }
}
