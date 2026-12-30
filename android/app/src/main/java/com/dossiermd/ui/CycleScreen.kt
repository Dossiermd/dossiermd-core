package com.dossiermd.ui

import com.dossiermd.data.AppGson
import com.dossiermd.data.pregnancyHistory
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.focusable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowLeft
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.Delete
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.map
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.ReadFactSection
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.design.zipKnown
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.key
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.tabular
import com.dossiermd.ui.theme.toneColor
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.health.connect.client.PermissionController
import com.dossiermd.data.CycleLogCreate
import com.dossiermd.data.CycleLogOut
import com.dossiermd.data.CyclePreferenceOut
import com.dossiermd.data.CyclePreferenceUpdate
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EventCreate
import com.dossiermd.data.EventOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.PregnancyOut
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.SectionLoading

// ===========================================================================
// Menstrual-cycle labels + analytics.
//
// TWIN: this ports web/src/lib/cycle.ts byte-for-byte in logic — the cycle/period
// lengths, current phase, and next-period / fertile-window predictions are all
// derived CLIENT-SIDE from the decrypted daily logs (the server never reads flow).
// Change both files together (CLAUDE.md "shared client logic twins" rule).
// ===========================================================================

val FLOW_OPTIONS = listOf("spotting", "light", "medium", "heavy")

val FLOW_LABEL = mapOf(
    "spotting" to "Spotting",
    "light" to "Light",
    "medium" to "Medium",
    "heavy" to "Heavy",
)

/** Intensity rank (for colour scaling); spotting < light < medium < heavy. */
val FLOW_RANK = mapOf("spotting" to 1, "light" to 2, "medium" to 3, "heavy" to 4)

val COMMON_SYMPTOMS = listOf(
    "cramps", "headache", "bloating", "tender breasts", "fatigue", "acne",
    "backache", "nausea", "cravings", "insomnia", "diarrhea", "constipation",
    // Perimenopause-relevant symptoms (cycles often turn irregular in the 40s).
    "hot flashes", "night sweats", "mood swings", "low libido", "dizziness",
)

// --- Fertility-awareness fields (TTC + ovulation confirmation) ---------------
// File-private (ExerciseScreen.kt also has a top-level ACTIVITY_OPTIONS); the names still
// mirror the cycle.ts twin (MUCUS_OPTIONS/MUCUS_LABEL, ACTIVITY_OPTIONS/ACTIVITY_LABEL).
private val MUCUS_OPTIONS = listOf("dry", "sticky", "creamy", "eggwhite", "watery")
private val MUCUS_LABEL = mapOf(
    "dry" to "Dry",
    "sticky" to "Sticky",
    "creamy" to "Creamy",
    "eggwhite" to "Egg-white",
    "watery" to "Watery",
)
private val ACTIVITY_OPTIONS = listOf("none", "protected", "unprotected")
private val ACTIVITY_LABEL = mapOf(
    "none" to "None",
    "protected" to "Protected",
    "unprotected" to "Unprotected",
)

val COMMON_MOODS = listOf(
    "happy", "calm", "energetic", "irritable", "anxious", "sad", "tired",
)

// --- "Log a day" chips (design frame v3-61) ---------------------------------
// Each chip opens the SAME day editor on its OWN field rather than on a blank form: the two
// bleeding chips preselect the flow they name, the rest move the cursor to the control they
// name. Nothing is guessed on the user's behalf beyond the chip's own word — "LH test" and
// "Intimacy" have no default answer, so they only take you there.

/** What one chip preselects/focuses in the day editor. [focus] names a control, not a value. */
data class CycleDayPrefill(val flow: String? = null, val focus: String? = null)

val CYCLE_LOG_CHIPS = listOf(
    "bleeding" to "Bleeding",
    "spotting" to "Spotting",
    "symptoms" to "Symptoms",
    "temperature" to "Temperature",
    "lh_test" to "LH test",
    "intimacy" to "Intimacy",
)

val CYCLE_LOG_CHIP_LABEL = CYCLE_LOG_CHIPS.toMap()

fun cycleChipPrefill(chip: String): CycleDayPrefill = when (chip) {
    "bleeding" -> CycleDayPrefill(flow = "medium", focus = "flow")
    "spotting" -> CycleDayPrefill(flow = "spotting", focus = "flow")
    "symptoms" -> CycleDayPrefill(focus = "symptoms")
    "temperature" -> CycleDayPrefill(focus = "bbt")
    "lh_test" -> CycleDayPrefill(focus = "lh_test")
    "intimacy" -> CycleDayPrefill(focus = "intimacy")
    else -> CycleDayPrefill()
}

enum class Phase { MENSTRUAL, FOLLICULAR, FERTILE, LUTEAL, LATE, PREGNANCY, POSTPARTUM, UNKNOWN }

/** Options that steer prediction (twin: web cycle.ts CycleOptions): an active pregnancy suspends
 *  period/fertile predictions, and user-declared expected lengths seed predictions before enough
 *  cycles are logged to measure the real averages. */
data class CycleOptions(
    val pregnant: Boolean = false,
    val expectedCycleLength: Int? = null,
    val expectedPeriodLength: Int? = null,
    /** True after a pregnancy ends and before the first period back — suspends predictions
     *  rather than rolling a stale pre-pregnancy period start forward. */
    val postpartum: Boolean = false,
    /** ISO date the pregnancy ended. A period logged after it means cycles have resumed, so the
     *  postpartum suspension lifts on its own. */
    val postpartumSince: String? = null,
    /** True when the person uses contraception that suppresses ovulation (continuous pill, IUD,
     *  implant). Periods are still predicted; the fertile window is not drawn. User-declared —
     *  never inferred from a medication name. */
    val suppressesOvulation: Boolean = false,
)

/**
 * Derives [CycleOptions] from the person's live pregnancy + preference reads — the ONE place this
 * happens, so the Cycle screen and the Trends library's `cycleSummary` never disagree about
 * whether a fertile window is safe to show (a person on ovulation-suppressing contraception, or
 * postpartum, must get "no fertile window" everywhere, not just on the screen that remembered to
 * ask).
 */
internal fun cycleOptionsFor(pregnancies: List<PregnancyOut>, pref: CyclePreferenceOut?): CycleOptions {
    val pregnant = pregnancies.any { it.active == true }
    // The most recent pregnancy that has ENDED. Until a period is logged after it, cycles have
    // not restarted — predicting from the pre-pregnancy period start would be most of a year
    // stale. `analyzeCycles` lifts the suspension itself once a later period appears.
    val endedOn = pregnancies.filter { it.active != true }
        .mapNotNull { it.ended_on?.ifBlank { null } }
        .maxOrNull()
    return CycleOptions(
        pregnant = pregnant,
        postpartum = !pregnant && endedOn != null,
        postpartumSince = endedOn,
        suppressesOvulation = pref?.suppresses_ovulation == true,
        expectedCycleLength = pref?.expected_cycle_length,
        expectedPeriodLength = pref?.expected_period_length,
    )
}

val PHASE_LABEL = mapOf(
    Phase.MENSTRUAL to "Period",
    Phase.FOLLICULAR to "Follicular",
    Phase.FERTILE to "Fertile window",
    Phase.LUTEAL to "Luteal",
    Phase.LATE to "Late",
    Phase.PREGNANCY to "Pregnant",
    Phase.POSTPARTUM to "Postpartum",
    Phase.UNKNOWN to "—",
)

data class CycleStats(
    val loggedDays: Int,
    val completedCycles: Int,
    val avgCycleLength: Int?,
    val avgPeriodLength: Int?,
    // The length every phase and prediction uses: measured, else declared, else 28 days.
    val cycleLength: Int,
    val cycleLengthRange: Pair<Int, Int>?,
    val regularity: String, // "regular" | "irregular" | "unknown"
    val lastPeriodStart: String?,
    val periodStarts: List<String>,
    val currentCycleDay: Int?,
    val phase: Phase,
    val nextPeriod: String?,
    // Confidence window for the next period (ISO earliest..latest), widened by how much the
    // user's cycle length varies — so an irregular cycle shows a range, not a false-precise day.
    val nextPeriodRange: Pair<String, String>?,
    val daysUntilNextPeriod: Int?,
    // Days past the predicted date when the period is overdue beyond the confidence window,
    // else null. Non-null ⇒ phase == Phase.LATE.
    val daysLate: Int?,
    // The day ovulation was OBSERVED to have happened (a sustained BBT rise or a positive LH
    // test), or null when neither signal is present. `ovulation` prefers this over the
    // forecast-derived estimate.
    val ovulationConfirmed: String?,
    // Which signal confirmed it, for labelling ("confirmed" vs "est."): "bbt" | "lh" | null.
    val ovulationSource: String?,
    val ovulation: String?,
    val fertileWindow: Pair<String, String>?,
    // The person's contraception stops ovulation: no day of theirs, past ones included, is fertile.
    val suppressesOvulation: Boolean,
    val predictionIsEstimate: Boolean,
    // Spread of observed cycle lengths in days (max−min); drives the confidence range.
    val cycleVariability: Int?,
    // A plain-language note when cycles are irregular. Null when regular/unknown.
    val insight: String?,
)

// --- date helpers (treat the YYYY-MM-DD as a calendar day, TZ-safe) ----------
fun addDaysIso(iso: String, n: Long): String =
    java.time.LocalDate.parse(iso).plusDays(n).toString()

/** daysBetween(a, b) = a − b in whole days (matches web cycle.ts). */
fun daysBetween(aIso: String, bIso: String): Int =
    java.time.temporal.ChronoUnit.DAYS.between(
        java.time.LocalDate.parse(bIso),
        java.time.LocalDate.parse(aIso),
    ).toInt()

fun cycleTodayIso(): String = today()

private const val DEFAULT_CYCLE = 28L
private const val LUTEAL = 14L // ovulation ≈ next period − 14 days
private const val FERTILE_BEFORE = 5L // fertile window opens ~5 days before ovulation
private const val FERTILE_AFTER = 1L // …and closes ~1 day after it (the egg stays viable ~24h)
// Ovulation confirmation from a biphasic BBT chart: N high readings above the mean of the
// preceding M, by at least this many °C. Values are stored canonically in °C.
private const val BBT_BASELINE_DAYS = 6
private const val BBT_HIGH_DAYS = 3
private const val BBT_SHIFT_C = 0.2
private const val LH_SURGE_TO_OVULATION = 1L // a positive LH test precedes ovulation by ~a day
// How far past the predicted date a period is simply "late" rather than a missed log. Scaled by
// the user's own variability, then floored so a very regular cycle still gets a day's grace.
private const val LATE_GRACE_DAYS = 1

/** The days with a flow, and one or two damaged days between two of them: what such a day said is
 *  unknown, and read as "no bleeding" it would split one period in two. A longer gap may be the time
 *  between two periods.
 *  TWIN: web `lib/cycle.ts` / iOS `Screens/CycleScreen.swift` `bleedingDays`, server
 *  `app/services/cycle.py` `bleeding_days`. */
fun bleedingDays(logs: List<CycleLogOut>): Set<String> {
    val bleeding = logs.filter { !it.flow.isNullOrBlank() }.map { it.logged_on }.toMutableSet()
    val unreadable = logs.filter { it.unreadable != null }.map { it.logged_on }.toSet()
    for (day in unreadable.sorted()) {
        val next = addDaysIso(day, 1)
        val gap = if (next in unreadable) listOf(day, next) else listOf(day)
        if (addDaysIso(day, -1) in bleeding && addDaysIso(gap.last(), 1) in bleeding) bleeding += gap
    }
    return bleeding
}

/** Period starts = a bleeding day whose previous calendar day had no bleeding — but spotting
 *  alone doesn't open a period. Ovulation spotting, implantation spotting and breakthrough
 *  bleeding on contraception each forge a false cycle start, which shortens the measured
 *  average, widens the range, and can flip the regularity verdict to "irregular". A start must
 *  reach `light` (FLOW_RANK ≥ 2), or be the first day of a run that does. */
fun detectPeriodStarts(logs: List<CycleLogOut>): List<String> {
    val bleeding = bleedingDays(logs)
    val strong = logs.filter { (FLOW_RANK[it.flow.orEmpty()] ?: 0) >= FLOW_RANK.getValue("light") }
        .map { it.logged_on }.toSet()
    val unreadable = logs.filter { it.unreadable != null }.map { it.logged_on }.toSet()
    fun nextOpen(day: String): String {
        var next = addDaysIso(day, 1)
        while (next in unreadable && next in bleeding) next = addDaysIso(next, 1)
        return next
    }
    val days = bleeding.sorted()
    return days.filter {
        !bleeding.contains(addDaysIso(it, -1)) && (strong.contains(it) || strong.contains(nextOpen(it)))
    }
}

/** The day a sustained BBT rise confirms ovulation already happened, or null.
 *
 *  The classic fertility-awareness rule: three consecutive readings above the mean of the six
 *  before them by at least [BBT_SHIFT_C]. Ovulation is the day BEFORE the first high reading.
 *  This is a confirmation, never a prediction — the shift only shows up after the fact. */
fun confirmOvulationFromBbt(logs: List<CycleLogOut>, since: String?): String? {
    val temps = logs.filter { it.bbt != null && (since == null || it.logged_on >= since) }
        .sortedBy { it.logged_on }
    var i = BBT_BASELINE_DAYS
    while (i + BBT_HIGH_DAYS <= temps.size) {
        val baseline = temps.subList(i - BBT_BASELINE_DAYS, i).map { it.bbt!! }
        val highs = temps.subList(i, i + BBT_HIGH_DAYS).map { it.bbt!! }
        val threshold = baseline.average() + BBT_SHIFT_C
        if (highs.all { it >= threshold }) return addDaysIso(temps[i].logged_on, -1)
        i++
    }
    return null
}

/** The day a positive LH (ovulation) test implies ovulation, or null. A surge precedes
 *  ovulation by roughly a day. */
fun confirmOvulationFromLh(logs: List<CycleLogOut>, since: String?): String? {
    val last = logs.filter { it.lh_test == "positive" && (since == null || it.logged_on >= since) }
        .maxOfOrNull { it.logged_on }
    return last?.let { addDaysIso(it, LH_SURGE_TO_OVULATION) }
}

private fun periodLengthFrom(start: String, bleeding: Set<String>): Int {
    var n = 0
    var cur = start
    while (bleeding.contains(cur)) {
        n += 1
        cur = addDaysIso(cur, 1)
    }
    return n
}

fun analyzeCycles(
    logs: List<CycleLogOut>,
    today: String = cycleTodayIso(),
    opts: CycleOptions = CycleOptions(),
): CycleStats {
    val bleeding = bleedingDays(logs)
    val starts = detectPeriodStarts(logs)

    val cycleLengths = mutableListOf<Int>()
    for (i in 1 until starts.size) cycleLengths.add(daysBetween(starts[i], starts[i - 1]))
    // Period lengths for completed periods (exclude an in-progress current period).
    val periodLengths = starts.map { periodLengthFrom(it, bleeding) }.filter { it > 0 }

    val avgCycleLength = if (cycleLengths.isNotEmpty()) Math.round(cycleLengths.average()).toInt() else null
    val avgPeriodLength = if (periodLengths.isNotEmpty()) Math.round(periodLengths.average()).toInt() else null
    val cycleLengthRange =
        if (cycleLengths.isNotEmpty()) cycleLengths.min() to cycleLengths.max() else null
    val regularity = when {
        cycleLengths.size < 2 -> "unknown"
        cycleLengthRange != null && cycleLengthRange.second - cycleLengthRange.first <= 7 -> "regular"
        else -> "irregular"
    }

    val lastPeriodStart = starts.lastOrNull()
    // Prefer the measured average; fall back to the user's declared expected length (predictions
    // from cycle 1), then the population default only if neither exists.
    val cycleLen = (avgCycleLength ?: opts.expectedCycleLength)?.toLong() ?: DEFAULT_CYCLE
    val predictionIsEstimate = avgCycleLength == null

    // Confidence margin: half the observed spread of cycle lengths, clamped to 1–7 days, so an
    // irregular cycle yields a wider window rather than a false-precise single day.
    val cycleVariability = cycleLengthRange?.let { it.second - it.first }
    val margin: Long =
        if (cycleVariability != null) Math.round(cycleVariability / 2.0).toInt().coerceIn(1, 7).toLong() else 2L

    var currentCycleDay: Int? = null
    var nextPeriod: String? = null
    var nextPeriodRange: Pair<String, String>? = null
    var ovulation: String? = null
    var fertileWindow: Pair<String, String>? = null
    var phase = Phase.UNKNOWN
    var daysUntilNextPeriod: Int? = null
    var daysLate: Int? = null
    var ovulationConfirmed: String? = null
    var ovulationSource: String? = null

    // Postpartum: cycles have not restarted yet, so the pre-pregnancy period start is stale by
    // most of a year. Rolling it forward would show a confident cycle day, phase and fertile
    // window derived from nothing — the same trap pregnancy already avoids.
    val postpartumSince = opts.postpartumSince
    val postpartum = opts.postpartum &&
        (lastPeriodStart == null || postpartumSince == null || lastPeriodStart < postpartumSince)

    if (opts.pregnant) {
        // An active pregnancy suspends the whole cycle: no next period, ovulation or fertile
        // window to predict. Historical stats above still stand.
        phase = Phase.PREGNANCY
    } else if (postpartum) {
        phase = Phase.POSTPARTUM
    } else if (lastPeriodStart != null) {
        currentCycleDay = daysBetween(today, lastPeriodStart) + 1
        val np = addDaysIso(lastPeriodStart, cycleLen)
        nextPeriod = np
        // Past the prediction? Say so. Rolling silently forward hid one of the highest-salience
        // events in cycle tracking — for conception, contraception failure and perimenopause alike.
        val overdueBy = -daysBetween(np, today)
        val grace = maxOf(LATE_GRACE_DAYS, margin.toInt())
        if (overdueBy > grace) daysLate = overdueBy
        nextPeriodRange = addDaysIso(np, -margin) to addDaysIso(np, margin)
        daysUntilNextPeriod = daysBetween(np, today)

        // Ovulation: prefer what was OBSERVED this cycle over the forecast-derived estimate.
        val fromBbt = confirmOvulationFromBbt(logs, lastPeriodStart)
        ovulationConfirmed = fromBbt ?: confirmOvulationFromLh(logs, lastPeriodStart)
        if (ovulationConfirmed != null) ovulationSource = if (fromBbt != null) "bbt" else "lh"
        if (opts.suppressesOvulation) {
            // Hormonal contraception that suppresses ovulation: there is no fertile window to
            // draw, and drawing one anyway is the most consequential thing this page could get
            // wrong.
            ovulation = null
            fertileWindow = null
            ovulationConfirmed = null
            ovulationSource = null
        } else {
            val ov = ovulationConfirmed ?: addDaysIso(np, -LUTEAL)
            ovulation = ov
            fertileWindow = addDaysIso(ov, -FERTILE_BEFORE) to addDaysIso(ov, FERTILE_AFTER)
        }

        val periodLen = (avgPeriodLength ?: opts.expectedPeriodLength ?: 5)
        val fw = fertileWindow
        val ov = ovulation
        phase = when {
            bleeding.contains(today) || currentCycleDay <= periodLen -> Phase.MENSTRUAL
            daysLate != null -> Phase.LATE
            fw != null && daysBetween(today, fw.first) >= 0 && daysBetween(fw.second, today) >= 0 -> Phase.FERTILE
            ov != null && daysBetween(today, ov) > 0 -> Phase.LUTEAL
            ov == null && currentCycleDay > cycleLen / 2 -> Phase.LUTEAL
            else -> Phase.FOLLICULAR
        }
    }

    val insight: String? =
        if (regularity == "irregular" && cycleVariability != null) {
            "Your cycle length varies by about $cycleVariability days, so predictions are " +
                "approximate. Irregular cycles are common and often normal, but persistent irregularity " +
                "(especially over 40) can signal perimenopause, PCOS, thyroid or other causes — worth " +
                "discussing with a clinician."
        } else {
            null
        }

    return CycleStats(
        loggedDays = logs.size,
        completedCycles = cycleLengths.size,
        avgCycleLength = avgCycleLength,
        avgPeriodLength = avgPeriodLength,
        cycleLength = cycleLen.toInt(),
        cycleLengthRange = cycleLengthRange,
        regularity = regularity,
        lastPeriodStart = lastPeriodStart,
        periodStarts = starts,
        currentCycleDay = currentCycleDay,
        phase = phase,
        nextPeriod = nextPeriod,
        nextPeriodRange = nextPeriodRange,
        daysUntilNextPeriod = daysUntilNextPeriod,
        daysLate = daysLate,
        ovulationConfirmed = ovulationConfirmed,
        ovulationSource = ovulationSource,
        ovulation = ovulation,
        fertileWindow = fertileWindow,
        suppressesOvulation = opts.suppressesOvulation,
        predictionIsEstimate = predictionIsEstimate,
        cycleVariability = cycleVariability,
        insight = insight,
    )
}

// --- BBT + symptom-pattern analytics -----------------------------------------

/** A basal-body-temperature point for the chart (date + value, °C). */
data class BbtPoint(val date: String, val value: Double)

/** Basal-body-temperature points (date + value), oldest→newest, for the chart — shows the
 *  post-ovulation biphasic shift. */
fun bbtSeries(logs: List<CycleLogOut>): List<BbtPoint> =
    logs.filter { it.bbt != null }
        .map { BbtPoint(it.logged_on, it.bbt!!) }
        .sortedBy { it.date }

data class SymptomPattern(
    val symptom: String,
    // Count of logged occurrences per phase (only days we could phase-classify).
    val byPhase: Map<Phase, Int>,
    val total: Int,
    // The phase where this symptom most concentrates.
    val topPhase: Phase?,
)

/** Which cycle phase a given date falls in, relative to the period starts (for back-dating a
 *  symptom to the phase it occurred in). Returns UNKNOWN outside any known cycle. With
 *  contraception that stops ovulation there is no fertile phase, and the cycle splits in half as
 *  today's phase in [analyzeCycles] does.
 *  TWIN: web `lib/cycle.ts` / iOS `Screens/CycleScreen.swift` `phaseOfDay`. */
fun phaseOfDay(iso: String, s: CycleStats): Phase {
    val starts = s.periodStarts
    if (starts.isEmpty()) return Phase.UNKNOWN
    // Find the period start on/before this date.
    var start: String? = null
    for (ps in starts) if (daysBetween(iso, ps) >= 0) start = ps
    if (start == null) return Phase.UNKNOWN
    val cycleLen = s.cycleLength
    val day = daysBetween(iso, start) + 1 // 1-based cycle day
    val periodLen = s.avgPeriodLength ?: 5
    val ovDay = cycleLen - LUTEAL.toInt() // ovulation cycle-day
    return when {
        day <= periodLen -> Phase.MENSTRUAL
        s.suppressesOvulation -> if (day > cycleLen / 2.0) Phase.LUTEAL else Phase.FOLLICULAR
        day >= ovDay - FERTILE_BEFORE.toInt() && day <= ovDay -> Phase.FERTILE
        day > ovDay -> Phase.LUTEAL
        else -> Phase.FOLLICULAR
    }
}

/** The phases symptom patterns are sorted into, in cycle order. TWIN: web / iOS `patternPhases`. */
fun patternPhases(s: CycleStats): List<Phase> =
    if (s.suppressesOvulation) listOf(Phase.MENSTRUAL, Phase.FOLLICULAR, Phase.LUTEAL)
    else listOf(Phase.MENSTRUAL, Phase.FOLLICULAR, Phase.FERTILE, Phase.LUTEAL)

/** For each logged symptom, how its occurrences distribute across cycle phases — surfaces
 *  patterns like "headaches cluster in your luteal phase". */
fun symptomPhasePatterns(logs: List<CycleLogOut>, s: CycleStats): List<SymptomPattern> {
    fun empty(): MutableMap<Phase, Int> = mutableMapOf(
        Phase.MENSTRUAL to 0,
        Phase.FOLLICULAR to 0,
        Phase.FERTILE to 0,
        Phase.LUTEAL to 0,
        Phase.LATE to 0,
        Phase.PREGNANCY to 0,
        Phase.POSTPARTUM to 0,
        Phase.UNKNOWN to 0,
    )
    val map = LinkedHashMap<String, MutableMap<Phase, Int>>()
    for (l in logs) {
        if (l.symptoms.isEmpty()) continue
        val phase = phaseOfDay(l.logged_on, s)
        if (phase == Phase.UNKNOWN) continue
        for (sym in l.symptoms) {
            val m = map.getOrPut(sym) { empty() }
            m[phase] = (m[phase] ?: 0) + 1
        }
    }
    val out = mutableListOf<SymptomPattern>()
    for ((symptom, byPhase) in map) {
        val total = byPhase.values.sum()
        if (total < 2) continue // need a couple of occurrences to call a pattern
        var topPhase: Phase? = null
        var best = 0
        for (p in patternPhases(s)) {
            val c = byPhase[p] ?: 0
            if (c > best) {
                best = c
                topPhase = p
            }
        }
        out.add(SymptomPattern(symptom, byPhase, total, topPhase))
    }
    return out.sortedByDescending { it.total }
}

/** Day classification for a calendar cell, given the logs + computed stats. */
enum class DayMark { PERIOD, PREDICTED_PERIOD, FERTILE, OVULATION, LOGGED }

fun classifyDay(iso: String, logByDay: Map<String, CycleLogOut>, s: CycleStats): DayMark? {
    val log = logByDay[iso]
    if (!log?.flow.isNullOrBlank()) return DayMark.PERIOD
    if (s.ovulation == iso) return DayMark.OVULATION
    if (s.fertileWindow != null &&
        daysBetween(iso, s.fertileWindow.first) >= 0 &&
        daysBetween(s.fertileWindow.second, iso) >= 0
    ) {
        return DayMark.FERTILE
    }
    // Predicted-period band: nextPeriod for avg period length.
    if (s.nextPeriod != null) {
        val len = s.avgPeriodLength ?: 5
        if (daysBetween(iso, s.nextPeriod) in 0 until len) return DayMark.PREDICTED_PERIOD
    }
    // Fertility-only days (BBT / LH / mucus / activity) count as logged too — a daily BBT
    // tracker's calendar must not read as "not logged".
    if (log != null && (
            log.unreadable != null ||
                log.symptoms.isNotEmpty() ||
                !log.mood.isNullOrBlank() ||
                !log.notes.isNullOrBlank() ||
                log.bbt != null ||
                !log.lh_test.isNullOrBlank() ||
                !log.cervical_mucus.isNullOrBlank() ||
                !log.sexual_activity.isNullOrBlank()
            )
    ) {
        return DayMark.LOGGED
    }
    return null
}

// --- mark colours + labels (mirror web MARK_STYLE) ---------------------------
private data class MarkStyle(
    val dotTone: Tone,
    val label: String,
    val dotAlpha: Float = 1f,
    val tileTone: Tone? = null,
    val tileAlpha: Float = 1f,
) {
    val dot: Color @Composable get() = toneColor(dotTone).copy(alpha = dotAlpha)
}

private val MARK_STYLE = mapOf(
    // Editorial palette (mirror web MARK_STYLE): period = clay, fertile/ovulation = teal.
    DayMark.PERIOD to MarkStyle(Tone.CLAY, "Period", tileTone = Tone.CLAY),
    DayMark.PREDICTED_PERIOD to MarkStyle(Tone.CLAY, "Predicted period", 0.5f, Tone.CLAY, 0.5f),
    DayMark.FERTILE to MarkStyle(Tone.TEAL, "Fertile window", 0.5f, Tone.TEAL),
    DayMark.OVULATION to MarkStyle(Tone.TEAL, "Ovulation", tileTone = Tone.TEAL),
    DayMark.LOGGED to MarkStyle(Tone.MUTED, "Logged"),
)

// ===========================================================================
// Screen
// ===========================================================================

@Composable
fun CycleScreen(
    vm: MainViewModel,
    session: Session,
    preselectMemberId: String? = null,
    currentDay: String = cycleTodayIso(),
    intimacyOnly: Boolean = false,
) {
    key(session.me.id, session.activeFamilyId, preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId) {
        if (intimacyOnly) IntimacyHistory(vm, session, preselectMemberId)
        else CycleContent(vm, session, preselectMemberId, currentDay)
    }
}

// TWIN: iOS CycleScreen.swift intimacyHistory. Vault rows may contain the whole cycle day.
internal fun intimacyHistory(logs: List<CycleLogOut>): List<CycleLogOut> = logs
    // A day that can't be opened may be one of them, so it is listed.
    .filter { it.sexual_activity in setOf("protected", "unprotected") || it.unreadable != null }
    .map { it.copy(flow = null, symptoms = emptyList(), mood = null, notes = null,
        bbt = null, lh_test = null, cervical_mucus = null) }
    .sortedByDescending { it.logged_on }

// TWIN: iOS CycleScreen.swift intimacyCaptureStatus. A failed read cannot undo a saved receipt.
internal fun intimacyCaptureStatus(write: OfflineQueue.PendingWrite): String = when {
    write.failureStatus != null -> "Needs review"
    write.confirmedId != null -> "Saved"
    else -> "Waiting to send"
}

@Composable
private fun IntimacyHistory(vm: MainViewModel, session: Session, preselectMemberId: String?) {
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId
    val fid = session.activeFamilyId
    var refresh by remember { mutableStateOf(0) }
    val pending = rememberPendingCaptures(vm.repo, fid, session.me.id).writes
    OnCaptureConfirmed(pending, fid, setOf("intimacy")) { refresh++ }
    val state by load(Triple(fid, memberId, refresh)) {
        if (memberId == null) emptyList() else vm.repo.api.cycleLogs(
            fid, memberId, since = "1900-01-01", limit = 10000, intimacyOnly = true,
        )
    }
    val editable = canEdit(session) // read-only viewers get no write affordances
    var logOpen by remember { mutableStateOf(false) }
    val membersState by load(fid) { vm.repo.api.members(fid) }
    ScreenColumn("Intimacy") {
        MutedText("Your logged intimacy days.")
        // The page is the only home for these days, so it logs one too (Cycle may be switched off).
        if (editable && memberId != null) Button(onClick = { logOpen = true }) { Text("Log intimacy") }
        if (logOpen && memberId != null) IntimacyDialog(
            repo = vm.repo, familyId = fid, memberId = memberId, onDismiss = { logOpen = false },
            // Read-safe: without the roster the form opens unnamed.
            memberName = membersState?.getOrNull()?.find { it.id == memberId }?.display_name,
        )
        if (memberId != null) queuedIntimacyLogs(
            // Read-safe: ids already synced; none known keeps every queued row.
            pending.filter { it.confirmedId !in state?.getOrNull().orEmpty().map { row -> row.id } }, fid, memberId,
        ).forEach { q ->
            val write = pending.first { it.idempotencyKey == q.idempotencyKey }
            SectionCard(intimacyCaptureStatus(write)) {
                Text(fmtDate(q.body.logged_on))
                MutedText(ACTIVITY_LABEL[q.body.sexual_activity.orEmpty()] ?: "Intimacy")
            }
        }
        ListState(state, empty = "No intimacy days yet. Entries are saved here, and never included in reports or shares.", onRetry = { refresh++ }) { logs ->
            RecentEntriesCard(logs = intimacyHistory(logs), selectionEnabled = false,
                onSelectDay = {}, onDelete = if (!editable) null else { day -> deleteDay(vm.repo, fid, day) { refresh++ } },
                intimacyOnly = true)
        }
    }
}

@Composable
private fun CycleContent(vm: MainViewModel, session: Session, preselectMemberId: String?, currentDay: String) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers get no write affordances
    var refresh by remember { mutableStateOf(0) }
    // Reminders reuse the calendar/events infra; bump to refetch after create/clear.
    var reminderRefresh by remember { mutableStateOf(0) }

    var membersRetry by remember { mutableStateOf(0) }
    val membersState by load(fid to membersRetry) { repo.api.members(fid) }
    // Read-safe: who is on screen; the screen shows its own error when people fail to load.
    val members = (membersState?.getOrNull()) ?: emptyList()

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    val memberId = preselectMemberId
        ?: ActivePerson.memberId
        ?: session.selfMemberId
        ?: members.firstOrNull()?.id

    // Health Connect cycle import (on-device companion). Reuses the same permission-launcher +
    // ViewModel plumbing as the vitals sync (see VitalsScreen), but with the cycle-only set.
    val hcAvailable = remember { runCatching { repo.health.isAvailable() }.getOrDefault(false) }
    val cyclePermissionLauncher = rememberLauncherForActivityResult(
        contract = PermissionController.createRequestPermissionResultContract(),
    ) {
        // Import with whatever cycle permissions were granted (each record read is isolated).
        memberId?.let { vm.importCycle(session, it) }
    }
    // Refresh the cycle list once an import finishes (the import message flips).
    LaunchedEffect(vm.cycleImportMessage) {
        if (vm.cycleImportMessage != null) refresh++
    }

    // The last list that landed, and whose: a later read that is running or failed doesn't change
    // which days it can't speak for.
    var lastList by remember { mutableStateOf<Pair<String, List<CycleLogOut>>?>(null) }
    // The `refresh` each landed read answered: `load` keeps the last answer while the next one is read.
    var listRead by remember { mutableStateOf<Int?>(null) }
    var olderDayRead by remember { mutableStateOf<Int?>(null) }
    val logsState by load(Triple(fid, memberId, refresh)) {
        val asked = refresh
        if (memberId == null) emptyList() else repo.cycleLogs(fid, memberId).also { lastList = memberId to it; listRead = asked }
    }
    val eventsState by load(Triple(fid, memberId, reminderRefresh)) {
        // The ones turned off too: a second one is never offered beside them.
        if (memberId == null) emptyList() else repo.api.events(fid, memberId, includeOff = true)
    }
    // An active pregnancy suspends predictions; the expected lengths (Tier-0) seed predictions
    // before enough cycles are logged to measure the real averages.
    val pregnancyOperatorOn = session.operatorFlag("pregnancy")
    val pregnanciesState by load(listOf(fid, memberId, "preg", pregnancyOperatorOn, refresh)) {
        if (memberId == null || !pregnancyOperatorOn) emptyList() else repo.api.pregnancyHistory(fid, memberId).completeOrThrow()
    }
    val prefState by load(Triple(fid, memberId, "cyclepref-$refresh")) {
        if (memberId == null) null else repo.api.cyclePreference(fid, memberId)
    }
    // Days deleted here are gone at once: `load` keeps the last answer while the list is read again.
    var deletedDays by remember { mutableStateOf(emptySet<String>()) }
    // Read-safe: the status card shows a failed read, and the cards that say "none" are not drawn.
    val logs = logsState?.getOrNull()?.filterNot { it.id in deletedDays } ?: emptyList()
    val prefFact = prefState.readFact()
    // The Person page's rule: a failed preference read is a "Fertile window" told to someone on the
    // pill, a failed pregnancy read a period predicted for someone pregnant. No answer from all
    // three, no phase and no prediction.
    val statsBasis = zipKnown(logsState.readFact(), zipKnown(pregnanciesState.readFact(), prefFact) { preg, pref -> cycleOptionsFor(preg, pref) }) {
            known, opts -> known to opts
    }
    val logByDay = remember(logs) { logs.associateBy { it.logged_on } }
    val stats = remember(statsBasis, currentDay) {
        val (known, opts) = (statsBasis as? ReadFact.Known)?.value ?: (emptyList<CycleLogOut>() to CycleOptions())
        analyzeCycles(known, today = currentDay, opts = opts)
    }
    // "Keep private" seeds from the unit's default_private setting, the same way a new
    // supplement or record does — so a unit that defaults to private gets private cycle days.
    var privacyRefresh by remember { mutableStateOf(0) }
    val privacyDefault by load(fid to privacyRefresh) { repo.api.usage(fid).default_private }

    var date by remember { mutableStateOf(currentDay) }
    var editorOpen by remember { mutableStateOf(false) }
    // A day from before the list is read by itself, so the editor shows it and names its revision.
    val olderDayNeeded = memberId != null && editorOpen &&
        lastList?.takeIf { it.first == memberId }?.let { cycleDayNeedsRead(date, it.second, currentDay) } == true
    var olderDayRetry by remember { mutableStateOf(0) }
    val olderDayState by load(listOf(fid, memberId, date, olderDayNeeded, refresh, olderDayRetry)) {
        val asked = refresh
        if (memberId == null || !olderDayNeeded) null
        else OlderCycleDay(memberId, date, repo.cycleDay(fid, memberId, date)).also { olderDayRead = asked }
    }
    // `load` keeps the last answer while the next one is read: only this person's day counts.
    val olderDay = olderDayState?.getOrNull()?.takeIf { olderDayNeeded && it.memberId == memberId && it.date == date }

    // Days captured on this device and not yet sent. The editor and the calendar both read
    // them so a logged day is visible where it was logged.
    val pending = rememberPendingCaptures(repo, fid, session.me.id).writes
    OnCaptureConfirmed(pending, fid, setOf("cycle_log")) { refresh++ }
    val queuedLogs = remember(pending, fid, memberId, logs) {
        if (memberId == null) emptyList() else unsentCycleDays(pending, logs, fid, memberId, currentDay)
    }
    val queuedByDay = remember(queuedLogs) {
        queuedLogs.groupBy { it.body.logged_on }.mapValues { (_, day) -> day.maxByOrNull { it.capturedAtEpochMs }!! }
    }
    // Days with ANY capture this device will still send (not only the newest): CYCLE_DAY_SENDING.
    val sendingDays = remember(queuedLogs) { queuedLogs.filter { it.willReplay }.map { it.body.logged_on }.toSet() }

    // --- day-log editor (upsert) ---------------------------------------------
    var reviewDayKey by remember { mutableStateOf<String?>(null) }
    val reviewDay = reviewDayFor(pending, reviewDayKey, date)
    // An unsent save of this day opened with "Edit unsent save": the next save takes its place.
    var unsentPick by remember { mutableStateOf<UnsentCycleDay?>(null) }
    val unsentDay = unsentPick?.takeIf { it.body.member_id == memberId && it.body.logged_on == date }
    var toolsOpen by remember { mutableStateOf(false) }
    // Which "Log a day" chip opened the editor — "" when the calendar or a row opened it.
    var logChip by remember { mutableStateOf("") }
    val current = logByDay[date] ?: olderDay?.log?.takeIf { it.id !in deletedDays }
    // TWIN: iOS CycleScreen `dayLanded`.
    val dayRead = listRead == refresh && logsState?.isSuccess == true && (!olderDayNeeded || (olderDay != null && olderDayRead == refresh))
    val unsentChange = unsentDay?.let { unsentDayChange(it, pending, current, dayRead && !OfflineState.offline) }
    // Sent and read back: the editor shows the saved day again, keeping what was typed (DayEditorCard).
    LaunchedEffect(unsentChange?.landed) { if (unsentChange?.landed == true) unsentPick = null }
    // Opened offline: the day is read again before the change is saved online.
    LaunchedEffect(OfflineState.offline) { if (!OfflineState.offline && unsentPick != null) refresh++ }
    val dayMemory = rememberCreateFormMemory(repo, fid, listOf(memberId, "cycle-day"))
    // Memory is per person: rotation keeps an unresolved day, and a person switch hides an
    // unresolved attempt until that person is shown again (rememberCreateFormMemory); a plain
    // draft for the person left behind starts afresh.
    val dayWrite = dayMemory.write("cycle-day")
    // Set after a sent save and after a `cycle_day_conflict`: the editor re-seeds from the day
    // once a read brings a newer revision than the one it holds (DayEditorCard).
    var dayReseed by dayMemory.state("reseed") { false }
    // Set when the open day was deleted here: the editor lets go of it (DayEditorCard).
    var dayGone by dayMemory.state("gone") { false }
    // The open day's form empties with the day, before the next read: what is typed after that is a
    // new day's. TWIN: iOS `dayDeleted`.
    val dayDeleted = { day: CycleLogOut ->
        deletedDays = deletedDays + day.id
        // Under a held save of another day the form is that day's, and stays.
        if (day.logged_on == date && !dayWrite.editsLocked) dayGone = true
        refresh++
    }
    val reminderWrite = rememberCreateFormWrite(repo, fid, "cycle-reminder/$memberId")
    val settingsWrite = rememberFormWrite("cycle-settings/$memberId")
    // The add sheet's "Cycle day" (and Today's way in) lands here with PendingAdd.target = "cycle":
    // open today's day editor the way a plain "Log a day" would. Twin: iOS .consumeQuickAdd("cycle").
    // The editor is an inline card, not a presentation: the arrival heading takes focus (Inline).
    ConsumeQuickAdd("cycle") { resolve ->
        if (editable && !dayWrite.editsLocked) {
            date = currentDay
            logChip = ""
            reviewDayKey = null
            unsentPick = null
            dayMemory.resetFields()
            dayWrite.clear()
            editorOpen = true
            resolve(QuickAddResolution.Inline)
        } else resolve(QuickAddResolution.Declined)
    }

    ScreenColumn("Cycle", eyebrow = "Track · Cycle") {

        if (memberId == null) {
            ListState(membersState, empty = "Add a person to start tracking.", onRetry = { membersRetry++ }) { SectionLoading() }
            return@ScreenColumn
        }

        // The status card is derived from the cycle history, so it can only be drawn from a
        // history that was actually read. `analyzeCycles` over an empty list says "no period
        // logged yet" and blanks every prediction — indistinguishable from a person who has
        // never tracked, and reachable from one tap: a day captured offline marks the app
        // known-offline, so the very next read of this page fails. Logging stays available
        // below either way; it is the ANSWER that is withheld, not the ability to record one.
        val logsFailure = logsState?.exceptionOrNull()
        when {
            logsState == null -> SectionLoading()
            logsFailure != null -> SectionCard {
                SectionReadError(
                    "Your cycle history could not be loaded, so the current day, phase and " +
                        "next-period prediction are not shown.",
                    onRetry = { refresh++ },
                )
            }
            statsBasis is ReadFact.Known -> CurrentStatusCard(stats, editable)
            statsBasis is ReadFact.Unavailable -> SectionCard {
                // The day count needs no settings, which never open offline. It does need the
                // pregnancies: there is no cycle day during one, or after it until a period.
                val pregnancies = pregnanciesState.readFact()
                if (pregnancies is ReadFact.Known) {
                    val dayOnly = remember(logs, pregnancies.value, currentDay) {
                        analyzeCycles(logs, today = currentDay, opts = cycleOptionsFor(pregnancies.value, null))
                    }
                    val start = dayOnly.lastPeriodStart
                    if (dayOnly.currentCycleDay != null && start != null) {
                        MutedText("Day ${dayOnly.currentCycleDay}. Your last logged period started ${fmtDate(start)}.")
                    }
                }
                SectionReadError(
                    "Your pregnancies or cycle settings could not be loaded, so the current phase and " +
                        "next-period prediction are not shown.",
                    onRetry = { refresh++ },
                )
            }
            else -> SectionLoading()
        }

        if (editable) {
            SectionCard("Log a day") {
                ChipRow(CYCLE_LOG_CHIPS, logChip, enabled = !dayWrite.editsLocked) { chip ->
                    if (dayWrite.editsLocked) return@ChipRow
                    logChip = chip
                    reviewDayKey = null
                    if (unsentDay != null) dayMemory.resetFields()
                    unsentPick = null
                    dayWrite.clear()
                    editorOpen = true
                }
                if (editorOpen) TextButton(enabled = !dayWrite.editsLocked, onClick = { editorOpen = false; logChip = ""; reviewDayKey = null; if (unsentDay != null) dayMemory.resetFields(); unsentPick = null; dayWrite.clear() }) { Text("Close day editor") }
            }
            queuedCycleLogs(pending.filter { it.failureStatus != null }, fid, memberId).forEach { q ->
                val refused = pending.first { it.idempotencyKey == q.idempotencyKey }
                RefusedCaptureReceipt(repo, refused, "Cycle day refused: ${fmtDate(q.body.logged_on)}", "day",
                    reviewLabel = "Review day", onReview = { if (unsentDay != null) dayMemory.resetFields(); date = q.body.logged_on; reviewDayKey = q.idempotencyKey; unsentPick = null; logChip = ""; editorOpen = true })
            }
            if (editorOpen) key(reviewDayKey) { DayEditorCard(
                write = dayWrite,
                personName = members.takeIf { it.size > 1 }?.find { it.id == memberId }?.display_name,
                date = date,
                today = currentDay,
                current = current,
                draft = reviewDay?.let { AppGson.fromJson(it.bodyJson, CycleLogCreate::class.java) } ?: unsentDay?.body,
                prefill = cycleChipPrefill(logChip),
                chipLabel = CYCLE_LOG_CHIP_LABEL[logChip],
                queued = queuedByDay[date],
                held = when {
                    unsentDay != null -> CYCLE_DAY_BEING_SENT.takeIf { unsentChange == null }
                    date in sendingDays -> CYCLE_DAY_SENDING
                    else -> null
                },
                editingUnsent = unsentDay != null,
                unsentUnread = unsentDay != null && !dayRead && !OfflineState.offline,
                replacesUnsent = unsentChange?.replaces != null,
                // The person saw the saved day when they made that save, so its privacy was their choice.
                unsentPrivacy = unsentDay?.body?.takeIf { it.expected_updated_at == current?.updated_at }?.exclude_from_processing,
                onReload = { refresh++ },
                onEditUnsent = {
                    queuedLogs.filter { it.willReplay && it.body.logged_on == date }.maxByOrNull { it.capturedAtEpochMs }?.let {
                        dayMemory.resetFields()
                        dayWrite.clear()
                        logChip = ""
                        reviewDayKey = null
                        unsentPick = UnsentCycleDay(it.idempotencyKey, it.body)
                        // It may have arrived with only its answer lost: read the day before it is changed.
                        if (!OfflineState.offline) refresh++
                    }
                },
                defaultPrivate = privacyDefault?.getOrNull(),
                privacyFailed = privacyDefault?.isFailure == true,
                onRetryPrivacy = { privacyRefresh++ },
                dayUnread = olderDayNeeded && olderDay == null,
                dayFailed = olderDayState?.isFailure == true || logsState?.isFailure == true,
                onRetryDay = { olderDayRetry++ },
                memory = dayMemory,
                onSelectDate = { dayMemory.resetFields(); dayWrite.clear(); date = it; reviewDayKey = null; unsentPick = null },
                onSave = { create ->
                    val body = create.copy(member_id = memberId,
                        expected_updated_at = if (unsentDay == null) create.expected_updated_at else unsentChange?.revision)
                    // A reviewed, refused capture of this day is replaced by this new intent (its own
                    // key); it is never retried under the refused key.
                    val refused = reviewDay ?: pending.firstOrNull { it.idempotencyKey == queuedByDay[date]?.idempotencyKey && it.failureStatus != null }
                    val attempt = dayWrite.snapshotFor(repo, fid, memberId, "cycle-logs", body)
                    dayWrite.runKeyed(attempt, write = { frozen ->
                        try {
                            replaceReviewed(repo, refused) {
                                repo.logCycleDay(frozen.owner.familyId, frozen.decoded<CycleLogCreate>(), idempotencyKey = frozen.key, replaces = unsentChange?.replaces)
                            }
                        } catch (_: com.dossiermd.data.offline.UnsentEntryGone) {
                            throw LocalWriteRefusal(CYCLE_DAY_BEING_SENT)
                        } catch (e: retrofit2.HttpException) {
                            if (isCycleDayPrivate(e)) throw LocalWriteRefusal(CYCLE_DAY_PRIVATE)
                            val unreadable = isCycleDayUnreadable(e)
                            if (!unreadable && !isCycleDayConflict(e)) throw e
                            // Nothing was stored: show the saved day again for review (not the
                            // refused capture), under the same key.
                            dayReseed = true
                            reviewDayKey = null
                            unsentPick = null
                            refresh++
                            throw LocalWriteRefusal(if (unreadable) JournalUnreadableCopy.REFUSED else CYCLE_DAY_CONFLICT)
                        }
                    }, onSuccess = { outcome ->
                        if (outcome == com.dossiermd.data.QuickLogOutcome.SYNCED) {
                            refresh++
                            editorOpen = false
                            logChip = ""
                            reviewDayKey = null
                            unsentPick = null
                            dayMemory.resetFields()
                        } else if (unsentDay != null) {
                            // Still unsent: the editor goes on with the save that took its place.
                            unsentPick = UnsentCycleDay(attempt.key, body)
                            refresh++
                        } else {
                            // Sent while the editor stays open: adopt the day's new revision.
                            if (outcome == com.dossiermd.data.QuickLogOutcome.CAPTURED) dayReseed = true
                            refresh++
                        }
                    })
                },
                onClear = { seen ->
                    current?.let { c ->
                        try {
                            // Filled from a refused capture, or before any day was saved: the person has not seen this one.
                            if (seen == null) throw LocalWriteRefusal(CYCLE_DAY_DELETE_CONFLICT)
                            deleteSavedDay(repo, fid, c.id, seen)
                        } catch (e: Exception) {
                            if (e !is LocalWriteRefusal && !isCycleDayConflict(e)) throw e
                            // Nothing was deleted: show the day as it is saved now, for review.
                            dayReseed = true
                            reviewDayKey = null
                            refresh++
                            throw LocalWriteRefusal(CYCLE_DAY_DELETE_CONFLICT)
                        }
                        dayDeleted(c)
                    }
                },
            ) }
        }

        CycleCalendarCard(
            enabled = !dayWrite.editsLocked,
            today = currentDay,
            logByDay = logByDay,
            stats = stats,
            selected = date,
            queuedDays = queuedByDay.keys,
            onSelect = {
                if (!dayWrite.editsLocked) {
                    dayMemory.resetFields()
                    dayWrite.clear()
                    date = it
                    logChip = ""
                    reviewDayKey = null
                    unsentPick = null
                    editorOpen = editable
                }
            },
        )

        if (statsBasis is ReadFact.Known) InsightsCard(stats)
        TextButton(enabled = !reminderWrite.busy && !settingsWrite.busy, onClick = { toolsOpen = !toolsOpen }, modifier = Modifier.fillMaxWidth()) {
            Text(if (toolsOpen) "Hide cycle tools" else "Cycle tools")
        }
        if (toolsOpen) {
        if (hcAvailable && editable) {
            SectionCard(title = "Import from Health Connect") {
                MutedText(
                    "Pull periods, basal body temperature and fertility signs (LH tests, cervical " +
                        "mucus, sexual activity) from Health Connect — the last 180 days. Your phone " +
                        "reads them on-device; existing manual entries are preserved.",
                )
                vm.cycleImportMessage?.let {
                    Text(it, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodyMedium)
                }
                if (OfflineState.offline) MutedText("Connect to import cycle data from Health Connect.")
                Button(
                    onClick = {
                        vm.startCycleImport(session, memberId) {
                            cyclePermissionLauncher.launch(repo.health.cyclePermissions)
                        }
                    },
                    enabled = !vm.cycleImporting && !OfflineState.offline,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    if (vm.cycleImporting) {
                        CircularProgressIndicator(
                            Modifier.size(18.dp),
                            color = MaterialTheme.colorScheme.onPrimary,
                            strokeWidth = 2.dp,
                        )
                    } else {
                        Text("Import from Health Connect")
                    }
                }
            }
        }


        if (editable) {
            // Saving replaces the stored settings, so the form opens only on the ones that were read.
            if (prefFact !is ReadFact.Known) SectionCard(title = "Expected cycle length") {
                ReadFactSection(prefFact, "your cycle settings", onRetry = { refresh++ }) {}
            } else CycleSettingsCard(
                write = settingsWrite,
                pref = prefFact.value,
                onSave = { cycleLen, periodLen, suppresses ->
                    repo.api.setCyclePreference(fid, memberId, CyclePreferenceUpdate(
                        expected_cycle_length = cycleLen,
                        expected_period_length = periodLen,
                        suppresses_ovulation = suppresses,
                    ))
                    refresh++
                },
            )
        }

        BbtChartCard(logs)

        SymptomPatternsCard(logs, stats)

        }

        if (editable) {
            CycleReminderCard(
                open = toolsOpen,
                repo = repo, familyId = fid, onCreated = { reminderRefresh++ },
                write = reminderWrite,
                existing = eventsState.readFact().map { list -> list.filter { it.event_type == "cycle" && it.status == "scheduled" } },
                onRetryExisting = { reminderRefresh++ },
                onCreate = { frozen -> repo.api.createEvent(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                onClear = { event ->
                    repo.api.deleteEvent(fid, event.id)
                    reminderRefresh++
                },
                onTurnOn = { event ->
                    repo.api.updateEvent(fid, event.id, remindBody(true))
                    reminderRefresh++
                },
                memberId = memberId,
                currentDay = currentDay,
            )
        }

        // Its "No entries yet" is about the person; the card at the top already says a read failed.
        if (logsState?.isSuccess == true) RecentEntriesCard(
            selectionEnabled = !dayWrite.busy,
            logs = logs,
            onSelectDay = { if (unsentDay != null) dayMemory.resetFields(); date = it; unsentPick = null },
            // Deleting an entry is a write — viewers get the read-only list.
            onDelete = if (!editable) {
                null
            } else {
                { day ->
                    // The editor holds something that builds on a saved day. TWIN: iOS `deleteBlocked`.
                    val openEntry = day.logged_on == date && (reviewDay != null || unsentDay != null)
                    val heldDay = dayWrite.snapshot?.takeIf { dayWrite.editsLocked }?.decoded<CycleLogCreate>()?.logged_on
                    if (openEntry || heldDay == day.logged_on) throw LocalWriteRefusal(CYCLE_DAY_ENTRY_OPEN)
                    deleteDay(repo, fid, day) { refresh++ }
                    dayDeleted(day)
                }
            },
        )

        MutedText(
            "Predictions are estimates from your logged history, not medical advice or " +
                "contraception guidance. Cycles vary — consult a clinician with any concerns.",
        )
    }
}

@Composable
private fun CurrentStatusCard(stats: CycleStats, editable: Boolean) {
    SectionCard {
        if (stats.phase == Phase.PREGNANCY) {
            Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) { PhaseBadge(stats.phase) }
            MutedText(
                "Period and fertile-window predictions are paused during pregnancy. Track your " +
                    "pregnancy on the Pregnancy page; cycle predictions resume once it ends.",
            )
            return@SectionCard
        }
        if (stats.phase == Phase.POSTPARTUM) {
            Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) { PhaseBadge(stats.phase) }
            MutedText(
                "Predictions are paused until your first period after the birth. Cycles often " +
                    "take months to return, especially while breastfeeding. Log a period day and " +
                    "your cycle picks up from there.",
            )
            return@SectionCard
        }
        if (stats.lastPeriodStart == null) {
            MutedText(
                // Neutral copy for read-only viewers (no editor to act on).
                if (editable) {
                    "Log your most recent period (set the flow on its days) to see your current cycle " +
                        "day, phase and next-period prediction."
                } else {
                    "No period logged yet."
                },
            )
            return@SectionCard
        }
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(9.dp)) {
            Text("Day ${stats.currentCycleDay ?: "—"}", style = MaterialTheme.typography.headlineLarge.tabular())
            PhaseBadge(stats.phase)
        }
        val until = stats.daysUntilNextPeriod
        val late = stats.daysLate
        // A late period is the headline, not a negative countdown.
        val nextLine = (late?.let { -it } ?: until)?.let { estimateLabel(it, EstimateKind.PERIOD) }
            ?: "Next period estimate unavailable"
        Text(
            nextLine,
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.SemiBold,
        )
        // The confidence WINDOW, not a false-precise single day — it widens with the user's own
        // variability, and the prediction stays put when the period is late.
        stats.nextPeriodRange?.let { (a, b) -> MutedText("Likely ${fmtDate(a)} – ${fmtDate(b)}. The range reflects variation in your logged cycles.") }
        stats.ovulationConfirmed?.let { day ->
            val signal = when (stats.ovulationSource) { "bbt" -> "a sustained temperature rise"; "lh" -> "an LH test"; else -> "logged signs" }
            MutedText("Ovulation confirmed ${fmtDate(day)} from $signal.")
        }
        if (late != null) {
            CycleCallout(
                "Your period is $late days later than predicted. Cycles shift for many ordinary " +
                    "reasons — stress, illness, travel, a change in routine. Log a day when it " +
                    "arrives and the prediction re-centres itself.",
                Tone.CLAY,
            )
        }
        var phaseDetails by remember { mutableStateOf(false) }
        TextButton(onClick = { phaseDetails = !phaseDetails }) { Text(if (phaseDetails) "Hide phase details" else "Phase details") }
        if (phaseDetails) {
        stats.fertileWindow?.let { (a, b) ->
            Text("Fertile window", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            MutedText("${fmtDate(a)} – ${fmtDate(b)}")
            // Name the ovulation day in words. It used to reach the UI only as a coloured dot in
            // the calendar grid, so anyone trying to conceive had to hunt for it.
            stats.ovulation?.let { ov ->
                val certainty = if (stats.ovulationConfirmed != null) "confirmed" else "est."
                MutedText("Ovulation ${fmtDate(ov)} ($certainty)")
            }
        }
            Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) { CyclePhaseRing(stats) }
        // Phase legend (matches the ring arcs).
        Row(
            Modifier.fillMaxWidth().padding(top = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            listOf(
                "Period" to Tone.CLAY,
                "Follicular" to Tone.STEEL,
                "Fertile" to Tone.TEAL,
                "Luteal" to Tone.OCHRE,
            ).forEach { (label, tone) ->
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Box(Modifier.size(8.dp).clip(RoundedCornerShape(50)).background(toneColor(tone)))
                    Text(
                        label,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
        }
        stats.insight?.let { CycleCallout(it, Tone.OCHRE) }
    }
}

/** The design's radial cycle gauge: a ring of phase-coloured arcs (period/follicular/fertile/
 *  luteal) with a marker at today's position and the cycle day in the centre. */
@Composable
private fun CyclePhaseRing(stats: CycleStats) {
    val cycleLen = (stats.avgCycleLength ?: 28).coerceIn(18, 45)
    val periodLen = (stats.avgPeriodLength ?: 5).coerceIn(1, cycleLen - 2)
    val ovDay = (cycleLen - 14).coerceIn(periodLen + 1, cycleLen - 1)
    val fertileStart = (ovDay - 5).coerceIn(periodLen + 1, ovDay)
    val day = (stats.currentCycleDay ?: 1).coerceIn(1, cycleLen)
    val track = MaterialTheme.colorScheme.surfaceVariant
    val cardColor = MaterialTheme.colorScheme.surface
    val ink = MaterialTheme.colorScheme.onSurface
    val (period, follicular, fertile, luteal) =
        listOf(Tone.CLAY, Tone.STEEL, Tone.TEAL, Tone.OCHRE).map { toneColor(it) }
    // A Canvas is opaque to TalkBack, so the ring carries its own text alternative (the binding
    // chart-a11y convention). TWIN: web `role="img"` + aria-label, iOS `.accessibilityLabel`.
    val ringDesc = "Cycle ring, day $day of $cycleLen, ${(PHASE_LABEL[stats.phase] ?: "").lowercase()}"
    Box(Modifier.size(190.dp), contentAlignment = Alignment.Center) {
        Canvas(Modifier.fillMaxSize().semantics { contentDescription = ringDesc }) {
            val stroke = 20.dp.toPx()
            val tl = Offset(stroke / 2f, stroke / 2f)
            val arcSize = Size(size.width - stroke, size.height - stroke)
            fun seg(from: Int, to: Int, color: Color) {
                if (to <= from) return
                drawArc(
                    color,
                    -90f + from.toFloat() / cycleLen * 360f,
                    (to - from).toFloat() / cycleLen * 360f,
                    false, tl, arcSize,
                    style = Stroke(stroke, cap = StrokeCap.Butt),
                )
            }
            drawArc(track, 0f, 360f, false, tl, arcSize, style = Stroke(stroke))
            seg(0, periodLen, period)
            seg(periodLen, fertileStart - 1, follicular)
            seg(fertileStart - 1, ovDay, fertile)
            seg(ovDay, cycleLen, luteal)
            // Today's marker.
            val ang = Math.toRadians(-90.0 + day.toFloat() / cycleLen * 360.0)
            val radius = (size.minDimension - stroke) / 2f
            val cx = size.width / 2f + (radius * Math.cos(ang)).toFloat()
            val cy = size.height / 2f + (radius * Math.sin(ang)).toFloat()
            drawCircle(cardColor, stroke * 0.62f, Offset(cx, cy))
            drawCircle(ink, stroke * 0.34f, Offset(cx, cy))
        }
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Text(
                "DAY",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text("$day", style = MaterialTheme.typography.displaySmall, fontWeight = FontWeight.Bold)
        }
    }
}

/** A tinted low-emphasis note — the irregular-cycle / perimenopause insight (ochre) and the
 *  late-period banner (clay). Mirrors the web callout paragraphs in CurrentStatus. */
@Composable
private fun CycleCallout(text: String, tone: Tone) {
    val ink = toneColor(tone)
    Box(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(8.dp))
            .background(ink.copy(alpha = 0.10f))
            .border(1.dp, ink.copy(alpha = 0.4f), RoundedCornerShape(8.dp))
            .padding(horizontal = 12.dp, vertical = 8.dp),
    ) {
        Text(text, style = MaterialTheme.typography.bodySmall, color = ink)
    }
}

@Composable
private fun PhaseBadge(phase: Phase) {
    val tone = when (phase) {
        Phase.MENSTRUAL, Phase.LATE -> Tone.CLAY
        Phase.FERTILE -> Tone.SAGE
        Phase.PREGNANCY, Phase.POSTPARTUM -> Tone.PLUM
        else -> Tone.PLUM
    }
    StatusTag(PHASE_LABEL[phase] ?: "—", tone)
}

/** What the day editor's fields were last seeded from (the day/draft/chip) and the field values
 *  that seed produced: fields still equal to them are untouched. */
private data class CycleDaySeed(val source: List<Any?>, val fields: List<Any?>)

/** A whole-day save names the revision it replaces; DossierMD refuses a stale one with 409
 *  `cycle_day_conflict` and writes nothing. TWIN (copy byte-identical): web `lib/cycle.ts` /
 *  iOS `Screens/CycleScreen.swift` `CYCLE_DAY_CONFLICT`, and the server's message. */
/** While this device still has a save of the day to send, another save of it waits (online too):
 *  it would name the revision before that save, so on replay the older save would land and the
 *  newer one be refused. "Edit unsent save" opens that save to change it instead ([unsentDayChange]).
 *  A refused capture doesn't count (saving replaces it). TWIN (copy byte-identical): iOS `Screens/CycleScreen.swift` `CYCLE_DAY_SENDING`. */
internal const val CYCLE_DAY_SENDING = "Your last save of this day hasn't sent yet."
/** Its unsent save was on its way, or had just gone, when a change to it was saved. TWIN (copy byte-identical): iOS `CYCLE_DAY_BEING_SENT`. */
internal const val CYCLE_DAY_BEING_SENT = "Your last save of this day is being sent. Try again in a moment."
/** TWIN (copy byte-identical): iOS `CYCLE_DAY_EDIT_UNSENT`. */
internal const val CYCLE_DAY_EDIT_UNSENT = "Edit unsent save"

/** A save of a day this phone had not sent when the person opened it to change it. TWIN: iOS `UnsentCycleDay`. */
internal data class UnsentCycleDay(val key: String, val body: CycleLogCreate)

/** How a change to an unsent save goes out: in place of the queued one while it waits
 *  ([replaces]), and naming the saved [revision] it was made against. [landed]: the unsent save is
 *  the saved day now, so the editor goes back to showing that. */
internal data class UnsentDayChange(val replaces: String?, val revision: String?, val landed: Boolean = false)

/**
 * While the save waits, the change takes its place and names the revision it named, or, when a read
 * already shows that very save (it arrived and only its answer was lost), the revision it created.
 * Once it was sent, the change waits for the read that shows it: null until then ([read]: the last read
 * of the day has landed). A read showing anything else, or no day any more, is a change made elsewhere,
 * so the old revision is kept and DossierMD refuses the save for review, as it does when the unsent
 * save itself was refused. One that was discarded was never saved, so the change is made against the
 * same day.
 * TWIN: iOS `unsentDayChange`.
 */
internal fun unsentDayChange(
    unsent: UnsentCycleDay, pending: List<com.dossiermd.data.offline.OfflineQueue.PendingWrite>, current: CycleLogOut?, read: Boolean = true,
): UnsentDayChange? {
    val entry = pending.firstOrNull { it.idempotencyKey == unsent.key }
    val named = unsent.body.expected_updated_at
    val shown = current?.takeIf { it.updated_at != named && isSentCycleDay(it, unsent.body) }
    return when {
        entry?.willReplay == true -> UnsentDayChange(unsent.key, if (shown != null) shown.updated_at else named)
        entry != null && entry.confirmedId == null -> UnsentDayChange(null, named)
        shown != null -> UnsentDayChange(null, shown.updated_at, landed = true)
        entry != null && (if (current == null) !read else current.updated_at == named) -> null
        else -> UnsentDayChange(null, named)
    }
}

/** [day] is what saving [sent] stores. A privacy nobody chose follows the family's setting. */
internal fun isSentCycleDay(day: CycleLogOut, sent: CycleLogCreate): Boolean {
    val a = day.bbt
    val b = sent.bbt
    return day.unreadable == null && day.flow == sent.flow && day.symptoms.toSet() == sent.symptoms.toSet() && day.mood == sent.mood &&
        (day.notes ?: "").trim() == (sent.notes ?: "").trim() && day.lh_test == sent.lh_test &&
        day.cervical_mucus == sent.cervical_mucus && day.sexual_activity == sent.sexual_activity &&
        (if (a == null || b == null) a == b else kotlin.math.abs(a - b) < 0.005) &&
        (sent.exclude_from_processing == null || day.exclude_from_processing == sent.exclude_from_processing)
}

internal const val CYCLE_DAY_CONFLICT = "This day changed on another device. Review it before saving."
/** Deleting a listed day while the editor holds a reviewed capture, or a save not sent or not
 *  confirmed yet. TWIN (copy byte-identical): iOS `CYCLE_DAY_ENTRY_OPEN`. */
internal const val CYCLE_DAY_ENTRY_OPEN = "An unfinished cycle day is open above. Finish it first, or open another day."
internal const val CYCLE_DAY_DELETE_CONFLICT = "This day changed on another device. Review it before deleting."
/** 409 `cycle_day_private`: the day was left out of what this phone reads, so the editor showed it
 *  as empty. Nothing was stored and another try can't help; the editor keeps what was typed.
 *  TWIN (copy byte-identical): web `lib/cycle.ts` / iOS `CYCLE_DAY_PRIVATE`, and the server's message. */
internal const val CYCLE_DAY_PRIVATE = "This day already has a private entry, and this device doesn't have the key for it."
private fun isCycleDayRefusal(e: Throwable, code: String): Boolean {
    val http = e as? retrofit2.HttpException ?: return false
    return com.dossiermd.data.offline.OfflinePolicy.isApiRejection(http, setOf(409)) &&
        httpDetailCode(http) == code
}
internal fun isCycleDayConflict(e: Throwable): Boolean = isCycleDayRefusal(e, "cycle_day_conflict")
internal fun isCycleDayPrivate(e: Throwable): Boolean = isCycleDayRefusal(e, "cycle_day_private")
/** 409 `cycle_day_unreadable`: the saved day can't be opened, and the save didn't say it means to
 *  replace it. Its words are the journal's ([JournalUnreadableCopy.REFUSED]). */
internal fun isCycleDayUnreadable(e: Throwable): Boolean = isCycleDayRefusal(e, "cycle_day_unreadable")

/** The question before a damaged day is deleted: nobody can say what it holds.
 *  TWIN (copy byte-identical): web `lib/cycle.ts` / iOS `CYCLE_DAMAGED_DELETE`. */
internal const val CYCLE_DAMAGED_DELETE = "What it says can't be shown. Deleting it removes it for good."
internal val CycleLogOut.isDamaged: Boolean get() = unreadable == "damaged"

/** What a day that can't be opened says in place of its content. The words are the journal's. */
internal fun unreadableNote(day: CycleLogOut): String? = when {
    day.isDamaged -> JournalUnreadableCopy.DAMAGED
    day.unreadable != null -> JournalUnreadableCopy.LOCKED
    else -> null
}

// Twin: ios/DossierMD/Screens/CycleScreen.swift. New days can queue; existing-day edits need a connection.
internal fun cycleDaySubmitAllowed(existing: Boolean, offline: Boolean): Boolean = !existing || !offline

/** The editor's fields show `day`, allowing for what a save normalises: notes are trimmed and a
 *  temperature is a number however it was typed ("36,5", "36.50"), converted back from the shown
 *  unit (to the two decimals the editor shows). TWIN: iOS `DayFields.showsSameDay`. */
internal fun showsSameCycleDay(
    day: CycleLogOut, flow: String?, symptoms: Set<String>, mood: String?, notes: String, bbt: String,
    lhTest: String?, mucus: String?, activity: String?, keepPrivate: Boolean,
): Boolean {
    val typed = parseNumber(bbt)
    val saved = day.bbt?.let { metricValueOrNull("temperature", it, "°C", tempUnitLabel()) }
    if ((typed == null) != (saved == null) || (typed != null && saved != null && kotlin.math.abs(typed - saved) >= 0.005)) return false
    return day.unreadable == null && flow == day.flow && symptoms == day.symptoms.toSet() && mood == day.mood &&
        notes.trim() == (day.notes ?: "").trim() && lhTest == day.lh_test && mucus == day.cervical_mucus &&
        activity == day.sexual_activity && keepPrivate == day.exclude_from_processing
}

/** Whether the day editor must read [day] itself. The list read holds the newest days only (two
 *  years, 2,000 rows), so a day before its oldest row may be saved without being listed. An empty
 *  list says that of any day before today. TWIN: web `lib/cycle.ts` / iOS
 *  `Screens/CycleScreen.swift` `cycleDayNeedsRead`. */
internal fun cycleDayNeedsRead(day: String, listed: List<CycleLogOut>, today: String): Boolean =
    day < today && listed.all { day < it.logged_on }

/** The days captured on this device that no read shows as saved yet. A sent day from before the
 *  list never shows up in it, so its confirmation alone settles it. */
internal fun unsentCycleDays(
    pending: List<com.dossiermd.data.offline.OfflineQueue.PendingWrite>, logs: List<CycleLogOut>,
    familyId: String, memberId: String, today: String,
): List<QueuedWrite<CycleLogCreate>> {
    val listed = logs.map { it.id }.toSet()
    val confirmed = pending.filter { it.confirmedId != null }.map { it.idempotencyKey }.toSet()
    return queuedCycleLogs(pending.filter { it.confirmedId !in listed }, familyId, memberId).filterNot {
        it.idempotencyKey in confirmed && logs.isNotEmpty() && cycleDayNeedsRead(it.body.logged_on, logs, today)
    }
}

/** "Keep private" for the day on screen: the person's choice here, else private when the day is saved
 *  private. A reviewed capture never undoes that: it may have been made offline, where the saved day
 *  could not be seen. Then the capture's own, the saved day's, the family default, and private while
 *  unknown. TWIN: iOS `Screens/CycleScreen.swift` `cycleDayPrivacy`. */
internal fun cycleDayPrivacy(chosen: Boolean?, reviewed: Boolean?, stored: Boolean?, familyDefault: Boolean?): Boolean =
    chosen ?: if (stored == true) true else reviewed ?: stored ?: familyDefault ?: true

/** Said above the saved day while a refused save of it is reviewed: the fields below are the
 *  refused save's, and updating the day replaces everything saved. TWIN (copy byte-identical): iOS
 *  `Screens/CycleScreen.swift` `CYCLE_DAY_REPLACES`. */
internal const val CYCLE_DAY_REPLACES = "This day is already saved. If you update it, this is replaced:"

/** What a saved day holds, one line a field, under the editor's own names. TWIN: iOS `savedDayLines`. */
internal fun savedDayLines(day: CycleLogOut): List<String> = listOfNotNull(
    day.flow?.let { "Flow: ${FLOW_LABEL[it] ?: it}" },
    day.symptoms.takeIf { it.isNotEmpty() }?.let { "Symptoms: ${it.joinToString(", ")}" },
    day.mood?.let { "Mood: $it" },
    day.bbt?.let { "Basal temp: ${bbtText(tidyNumber(metricValueOrNull("temperature", it, "°C", tempUnitLabel())!!))}${tempUnitLabel()}" },
    day.lh_test?.let { "Ovulation (LH) test: ${if (it == "positive") "Positive" else "Negative"}" },
    day.cervical_mucus?.let { "Cervical mucus: ${MUCUS_LABEL[it] ?: it}" },
    day.sexual_activity?.let { "Sex: ${ACTIVITY_LABEL[it] ?: it}" },
    day.notes?.takeIf { it.isNotBlank() }?.let { "Notes: $it" },
).ifEmpty { listOf("No details") }

/** One day read by itself, tagged with what it was read for; [log] is null when none is saved. */
private data class OlderCycleDay(val memberId: String, val date: String, val log: CycleLogOut?)

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun DayEditorCard(
    write: FormWriteState,
    /** Whose day, when the family has more than one person. */
    personName: String?,
    memory: CreateFormMemory,
    date: String,
    today: String = cycleTodayIso(),
    current: CycleLogOut?,
    draft: CycleLogCreate? = null,
    prefill: CycleDayPrefill = CycleDayPrefill(),
    chipLabel: String? = null,
    queued: QueuedWrite<CycleLogCreate>? = null,
    /** Why Save waits, or null. */
    held: String? = null,
    // Its first send may have arrived: Save waits for the read that tells (online).
    unsentUnread: Boolean = false,
    /** The fields are an unsent save's ([UnsentCycleDay]), and saving replaces it in the queue. */
    editingUnsent: Boolean = false,
    replacesUnsent: Boolean = false,
    unsentPrivacy: Boolean? = null,
    onReload: () -> Unit = {},
    onEditUnsent: () -> Unit = {},
    defaultPrivate: Boolean?,
    privacyFailed: Boolean,
    onRetryPrivacy: () -> Unit,
    dayUnread: Boolean,
    dayFailed: Boolean,
    onRetryDay: () -> Unit,
    onSelectDate: (String) -> Unit,
    onSave: (CycleLogCreate) -> Unit,
    /** Deletes the day, given the revision the person has seen. */
    onClear: suspend (String?) -> Unit,
) {
    val seed = draft?.let { CycleLogOut("review", it.member_id, it.logged_on, it.flow, it.symptoms, it.mood, it.notes,
        it.bbt, it.lh_test, it.cervical_mucus, it.sexual_activity) } ?: current
    // Form mirrors the selected day's existing log; reset whenever the day changes. A chip's
    // preselection wins over the stored value — tapping "Spotting" on a day already logged
    // heavy is the user saying it is spotting now.
    var flow by memory.state("flow") { prefill.flow ?: seed?.flow }
    var symptoms by memory.state("symptoms") { seed?.symptoms?.toSet() ?: emptySet() }
    var mood by memory.state("mood") { seed?.mood }
    var notes by memory.state("notes") { seed?.notes ?: "" }
    // Fertility-awareness fields. BBT is stored canonically in °C; show/enter in the pref unit.
    var bbt by memory.state("bbt") {
        seed?.bbt?.let { formatDecimalInput(tidyNumber(metricValueOrNull("temperature",it, "°C", tempUnitLabel())!!)) } ?: ""
    }
    var lhTest by memory.state("lh-test") { seed?.lh_test }
    var mucus by memory.state("mucus") { seed?.cervical_mucus }
    var activity by memory.state("activity") { seed?.sexual_activity }
    // "Keep private" — the same Tier-2 opt-out medications have. Seeds from the unit default.
    var chosenPrivacy by memory.state<Boolean?>("privacy") { null }
    // Re-seed from the selected day when the day, review draft or chip changes, and when the
    // stored day (re)arrives — another device's newer content included — while the fields still
    // hold exactly what was last seeded; never over typed input, an attempt in flight or an
    // unresolved one (Save upserts the whole day, so a stale untouched seed would clobber the
    // newer day). What was seeded lives in the form's memory, so a rotation keeps a typed draft.
    var seeded by memory.state<CycleDaySeed?>("seeded") { null }
    // The saved day these fields were seeded from (null: none was saved), for its revision and
    // its privacy: a read that fails, or an offline copy that doesn't reach this day, never turns
    // a private day under typed input into an ordinary one. It moves
    // only with a re-seed, so a newer day read under typed input never lends it its revision.
    // Always the saved day's revision, a reviewed capture included: the person opened the
    // refusal that says the day changed elsewhere and chose to save their capture over it.
    var base by memory.state("base") { current }
    // Set after a sent save or a `cycle_day_conflict`: the first read with a newer revision
    // re-seeds over typed input, so the editor shows, and replaces, the day as saved now.
    val reseed by memory.state("reseed") { false }
    // The open day was deleted here: its form empties, and the next save names no revision.
    val gone by memory.state("gone") { false }
    fun fieldsNow() = listOf<Any?>(flow, symptoms, mood, notes, bbt, lhTest, mucus, activity, chosenPrivacy)
    LaunchedEffect(date, current, draft, prefill, reseed, gone, write.busy) {
        if (write.editsLocked || write.busy) return@LaunchedEffect
        val source = listOf<Any?>(date, draft, prefill)
        if (gone) {
            memory.resetFields()
            seeded = CycleDaySeed(source, fieldsNow())
            return@LaunchedEffect
        }
        val from = seeded
        // The unsent save these fields came from is the saved day now: typed input stays, and
        // replaces that day. TWIN: iOS `adoptLandedSave`.
        val sent = from?.source?.getOrNull(1) as? CycleLogCreate
        if (from != null && sent != null && draft == null && from.source.first() == date && from.source.last() == prefill && current != null && isSentCycleDay(current, sent)) {
            base = current
            seeded = CycleDaySeed(source, from.fields)
            return@LaunchedEffect
        }
        // A day found damaged, or readable after all, may keep its revision.
        val newer = reseed && (current?.updated_at != base?.updated_at || current?.unreadable != base?.unreadable)
        val edited = from != null && from.source == source && from.fields != fieldsNow()
        if (!newer && edited) {
            // Typed input stays. It takes the read's revision only when it shows exactly the
            // saved day: its own save, sent from the offline queue, has landed. Anything else
            // keeps the old revision, so a save is refused for review, never replacing a day
            // changed elsewhere. TWIN: iOS DayEditorCard `followLandedRead`.
            val keepPrivate = cycleDayPrivacy(chosenPrivacy ?: unsentPrivacy, draft?.exclude_from_processing, (current ?: base)?.exclude_from_processing, defaultPrivate)
            if (draft == null && current != null && current.updated_at != base?.updated_at &&
                showsSameCycleDay(current, flow, symptoms, mood, notes, bbt, lhTest, mucus, activity, keepPrivate)
            ) base = current
            return@LaunchedEffect
        }
        memory.resetFields()
        seeded = CycleDaySeed(source, fieldsNow())
    }
    // The privacy already recorded: the reviewed capture's own choice, else the saved day's. Null on a
    // new day, which follows the family's "Private by default".
    val storedPrivacy = draft?.exclude_from_processing ?: (current ?: base)?.exclude_from_processing
    // While a save has no confirmed answer the editor shows what that save sent.
    val keepPrivate = write.sentPrivacy
        ?: cycleDayPrivacy(chosenPrivacy ?: unsentPrivacy, draft?.exclude_from_processing, (current ?: base)?.exclude_from_processing, defaultPrivate)
    val dayExists = current != null || base != null
    val privacyReady = chosenPrivacy != null || storedPrivacy != null || defaultPrivate != null
    var confirmClear by remember(date) { mutableStateOf(false) }
    // The revision on screen when the question was asked; null for a reviewed capture, whose fields
    // are not the saved day's.
    var clearing by remember(date) { mutableStateOf<String?>(null) }
    // Until the day is read nobody knows whether it was saved: nothing is filled in or sent.
    // Offline the save is create-only, so it can't replace a saved day.
    val dayHeld = dayUnread && !OfflineState.offline
    // Nothing is typed into a day whose unsent save is not on screen: "Edit unsent save" shows it.
    // Listed only: its key isn't here, so the day is neither replaced nor deleted.
    val dayLocked = current?.unreadable != null && !current.isDamaged
    // The day these fields were filled from: one that opens after all is never replaced by a form
    // that couldn't show it.
    val damaged = base?.isDamaged == true
    var askReplace by remember(date) { mutableStateOf(false) }
    val fieldsEnabled = !write.editsLocked && !dayHeld && !dayLocked && (held == null || editingUnsent)

    SectionCard(title = if (chipLabel != null) "Log a day · $chipLabel" else "Log a day") {
        personName?.let { MutedText("For $it.") }
        // A day can't be logged before it happens: a future-dated flow entry forges a phantom
        // period start that corrupts every derived average (and the API rejects it anyway).
        FormActionMessage(write.error, onRetry = if (write.canRetry) ({ write.retry() }) else null, retryEnabled = write.canRetry, failureRevision = write.failureRevision, onStartNewAfterReview = if (write.phase == WritePhase.PARKED) ({ write.startNewAfterReview() }) else null)
        // Said where the person is looking, for as long as the day is waiting to send.
        queued?.let { q ->
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                StatusTag(q.statusLabel, q.tone)
                MutedText(
                    // See REFUSED_ENTRY_RECEIPT: a refused entry never sends by itself.
                    if (q.failureStatus != null) REFUSED_ENTRY_RECEIPT
                    else OFFLINE_RECEIPT,
                )
            }
        }
        if (write.busy) MutedText("Date: ${fmtDate(date)}")
        else DateField("Date", date, maxDate = today) { onSelectDate(it) }
        if (held != null && !editingUnsent) {
            MutedText(held)
            TextButton(enabled = !write.editsLocked, onClick = onEditUnsent) { Text(CYCLE_DAY_EDIT_UNSENT) }
        }
        if (dayHeld) {
            if (dayFailed) {
                MutedText("Couldn't load this day, so it can't be saved yet.")
                TextButton(onClick = onRetryDay) { Text("Load this day again") }
            } else SectionLoading()
        }
        if (draft != null && !editingUnsent && current != null && current.unreadable == null) SavedDayPanel(current)
        current?.let(::unreadableNote)?.let { Announced(it) }

        Text(
            "Flow",
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.Medium,
            modifier = Modifier.sectionFocus(prefill.focus == "flow"),
        )
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            FilterChip(enabled = fieldsEnabled, selected = flow == null, onClick = { flow = null }, label = { Text("None") })
            FLOW_OPTIONS.forEach { f ->
                FilterChip(
                    enabled = fieldsEnabled,
                    selected = flow == f,
                    onClick = { flow = f },
                    label = { Text(FLOW_LABEL[f] ?: f) },
                )
            }
        }

        Text(
            "Symptoms",
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.Medium,
            modifier = Modifier.sectionFocus(prefill.focus == "symptoms"),
        )
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            COMMON_SYMPTOMS.forEach { s ->
                FilterChip(
                    enabled = fieldsEnabled,
                    selected = s in symptoms,
                    onClick = { symptoms = if (s in symptoms) symptoms - s else symptoms + s },
                    label = { Text(s) },
                )
            }
        }

        Text("Mood", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            COMMON_MOODS.forEach { m ->
                FilterChip(
                    enabled = fieldsEnabled,
                    selected = mood == m,
                    onClick = { mood = if (mood == m) null else m },
                    label = { Text(m) },
                )
            }
        }

        // Fertility-awareness (TTC + ovulation confirmation).
        FertilitySection(
            enabled = fieldsEnabled,
            focus = prefill.focus,
            bbt = bbt,
            onBbt = { bbt = it },
            lhTest = lhTest,
            onLhTest = { lhTest = it },
            mucus = mucus,
            onMucus = { mucus = it },
            activity = activity,
            onActivity = { activity = it },
        )

        if (write.busy) MutedText("Keep this day private: ${if (keepPrivate) "Yes" else "No"}")
        else ToggleRow("Keep this day private", keepPrivate, enabled = fieldsEnabled) {
            chosenPrivacy = it
        }
        if (!privacyReady) {
            MutedText(if (privacyFailed) "Couldn't load the privacy default. Choose privacy for this day or retry."
                else "Loading privacy default. You can choose privacy for this day.")
            if (privacyFailed) TextButton(onClick = onRetryPrivacy) { Text("Retry privacy default") }
        }
        MutedText(
            "Excluded from shared reports, the caregiver digest and the assistant. Still yours, " +
                "and still in your own backups and exports.",
        )

        OutlinedTextField(
            enabled = fieldsEnabled,
            value = notes,
            onValueChange = { notes = it },
            label = { Text("Notes") },
            modifier = Modifier.fillMaxWidth(),
        )

        if (held != null && editingUnsent) {
            MutedText(held)
            TextButton(onClick = onReload) { Text("Load this day again") }
        } else if (unsentUnread) {
            if (dayFailed) {
                MutedText("Couldn't load this day, so it can't be saved yet.")
                TextButton(onClick = onReload) { Text("Load this day again") }
            }
        } else if (dayExists && OfflineState.offline && !replacesUnsent) MutedText("Connect to update or delete an existing cycle day.")
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            fun save() {
                // An "off" nobody chose is left out: the server applies the setting as it is when the
                // day is saved, however long it waited in the queue.
                val privacy = keepPrivate.takeIf { it || chosenPrivacy != null || storedPrivacy != null }
                chosenPrivacy = privacy
                val captured = CycleLogCreate(
                        member_id = "", // filled by caller
                        logged_on = date,
                        flow = flow,
                        symptoms = symptoms.toList(),
                        mood = mood,
                        notes = notes.trim().ifBlank { null },
                        // Convert the entered value back to °C for storage (the schema bound is °C).
                        bbt = parseNumber(bbt)
                            ?.let { metricValueOrNull("temperature",it,tempUnitLabel(),"°C") },
                        lh_test = lhTest,
                        cervical_mucus = mucus,
                        sexual_activity = activity,
                        exclude_from_processing = privacy,
                        expected_updated_at = base?.updated_at,
                        // Only the confirmation leads here for a damaged day.
                        replace_unreadable = true.takeIf { damaged },
                    )
                onSave(captured)
            }
            Button(enabled = fieldsEnabled && (bbt.isBlank() || parseNumber(bbt) != null) && privacyReady && held == null && !unsentUnread && (replacesUnsent || cycleDaySubmitAllowed(dayExists, OfflineState.offline)), onClick = { if (damaged) askReplace = true else save() }) { Text(if (write.busy) "Saving…" else if (damaged) JournalUnreadableCopy.REPLACE_CONFIRM else if (dayExists) "Update day" else "Save day") }
            if (askReplace && damaged) ReplaceDamagedDialog(onConfirm = { askReplace = false; save() }, onDismiss = { askReplace = false })
            if (current != null && !editingUnsent && !dayLocked) {
                // Clearing a day wipes flow, symptoms, mood, temperature and fertility notes —
                // irreversible, so it asks first.
                TextButton(enabled = !write.editsLocked && !OfflineState.offline, onClick = { write.clear(); clearing = base?.updated_at.takeIf { draft == null }; confirmClear = true }) { Text("Clear this day") }
            }
        }
    }

    if (confirmClear) {
        FormDialog(
            onDismissRequest = { if (!write.editsLocked) { confirmClear = false; write.clear() } },
            confirmButton = {
                TextButton(enabled = !write.editsLocked && !OfflineState.offline, onClick = {
                    write.run("Couldn't clear this day.", write = {
                        // A refusal shows the newer day in the form: this question was about the old one.
                        try { onClear(clearing) } catch (e: LocalWriteRefusal) { confirmClear = false; throw e }
                    }, onSuccess = { confirmClear = false })
                }) {
                    Text("Delete day", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = { TextButton(enabled = !write.editsLocked, onClick = { confirmClear = false; write.clear() }) { Text("Cancel") } },
            title = { Text("Delete this day?") },
            text = { Column {
                FormActionMessage(write.error, onRetry = if (write.canRetry) ({ write.retry() }) else null, retryEnabled = write.canRetry, failureRevision = write.failureRevision, onStartNewAfterReview = if (write.phase == WritePhase.PARKED) ({ write.startNewAfterReview() }) else null)
                if (OfflineState.offline) MutedText("Connect to delete this cycle day.")
                MutedText(
                    if (current?.unreadable != null) CYCLE_DAMAGED_DELETE
                    else "Everything logged on ${fmtDate(date)} — flow, symptoms, mood, temperature " +
                        "and fertility notes — is removed. This can't be undone.",
                )
            } },
        )
    }
}

/** The saved day a reviewed save would replace. TWIN: iOS `SavedDayPanel`. */
@Composable
private fun SavedDayPanel(day: CycleLogOut) {
    Column(
        Modifier
            .fillMaxWidth()
            .border(1.dp, MaterialTheme.colorScheme.outlineVariant, RoundedCornerShape(8.dp))
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Text(CYCLE_DAY_REPLACES, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
        savedDayLines(day).forEach { Text(it, style = MaterialTheme.typography.bodyMedium) }
    }
}

/** Puts the cursor on the control a "Log a day" chip names: the focus system scrolls it into
 *  view and TalkBack announces it, so the chip lands you at its own field instead of at the top
 *  of a blank form. Inert unless the chip asked for it, so no extra keyboard stops are added.
 *  [makeFocusable] is false for controls that are already focusable (a text field), where an
 *  extra focusable wrapper would swallow the focus instead of opening the keyboard. */
@Composable
private fun Modifier.sectionFocus(active: Boolean, makeFocusable: Boolean = true): Modifier {
    if (!active) return this
    val requester = remember { FocusRequester() }
    // Effects run after the node is placed; a chip tapped while the editor is being torn down
    // must not crash the screen.
    LaunchedEffect(requester) { runCatching { requester.requestFocus() } }
    return if (makeFocusable) focusRequester(requester).focusable() else focusRequester(requester)
}

/** Display text for a stored BBT value (drops a trailing ".0", like web's String(number)). */
private fun bbtText(v: Double): String =
    if (v == v.toLong().toDouble()) v.toLong().toString() else v.toString()

/** The "Fertility & temperature (optional)" block of the day editor: basal temp, LH test,
 *  cervical mucus, and sexual activity. Mirrors the web CyclePage fertility section. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun FertilitySection(
    enabled: Boolean = true,
    focus: String? = null,
    bbt: String,
    onBbt: (String) -> Unit,
    lhTest: String?,
    onLhTest: (String?) -> Unit,
    mucus: String?,
    onMucus: (String?) -> Unit,
    activity: String?,
    onActivity: (String?) -> Unit,
) {
    Column(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(8.dp))
            .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.4f))
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        MutedText("Fertility & temperature (optional)")

        DecimalField(value = bbt, label = "Basal temp (${tempUnitLabel()})", onChange = { raw, _ -> onBbt(raw) },
            error = if (bbt.isNotBlank() && parseNumber(bbt) == null) "Enter a number." else null,
            modifier = Modifier.fillMaxWidth(), enabled = enabled, fieldModifier = Modifier.sectionFocus(focus == "bbt", makeFocusable = false))

        Text(
            "Ovulation (LH) test",
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.Medium,
            modifier = Modifier.sectionFocus(focus == "lh_test"),
        )
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            FilterChip(enabled = enabled, selected = lhTest == null, onClick = { onLhTest(null) }, label = { Text("—") })
            FilterChip(enabled = enabled, selected = lhTest == "positive", onClick = { onLhTest("positive") }, label = { Text("Positive") })
            FilterChip(enabled = enabled, selected = lhTest == "negative", onClick = { onLhTest("negative") }, label = { Text("Negative") })
        }

        Text("Cervical mucus", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            FilterChip(enabled = enabled, selected = mucus == null, onClick = { onMucus(null) }, label = { Text("—") })
            MUCUS_OPTIONS.forEach { m ->
                FilterChip(
                    enabled = enabled,
                    selected = mucus == m,
                    onClick = { onMucus(if (mucus == m) null else m) },
                    label = { Text(MUCUS_LABEL[m] ?: m) },
                )
            }
        }

        Text(
            "Sex",
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.Medium,
            modifier = Modifier.sectionFocus(focus == "intimacy"),
        )
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            ACTIVITY_OPTIONS.forEach { a ->
                FilterChip(
                    enabled = enabled,
                    selected = activity == a,
                    onClick = { onActivity(if (activity == a) null else a) },
                    label = { Text(ACTIVITY_LABEL[a] ?: a) },
                )
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun CycleCalendarCard(
    enabled: Boolean = true,
    today: String = cycleTodayIso(),
    logByDay: Map<String, CycleLogOut>,
    stats: CycleStats,
    selected: String,
    queuedDays: Set<String> = emptySet(),
    onSelect: (String) -> Unit,
) {
    // YYYY-MM anchor, defaults to the selected day's month.
    var anchor by remember { mutableStateOf(java.time.YearMonth.from(java.time.LocalDate.parse(selected))) }
    val gridFocus = rememberDateGridFocus(anchor.atDay(1).toString(), anchor.atEndOfMonth().toString(), today)

    SectionCard(title = "Calendar") {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            IconButton(onClick = { anchor = anchor.minusMonths(1) }) {
                Icon(
                    Icons.AutoMirrored.Outlined.KeyboardArrowLeft,
                    contentDescription = "Previous month",
                )
            }
            Box {
                Text(
                    fmtCalendarHeading(anchor.atDay(1).toString()),
                    style = MaterialTheme.typography.bodyLarge,
                    fontWeight = FontWeight.Medium,
                )
                // TWIN: iOS CycleCalendarCard anchor announcement; web/viewer Cycle use MonthGrid.
                DateGridAnnouncement(gridFocus.announcement)
            }
            IconButton(onClick = { anchor = anchor.plusMonths(1) }) {
                Icon(
                    Icons.AutoMirrored.Outlined.KeyboardArrowRight,
                    contentDescription = "Next month",
                )
            }
        }

        // Days captured on this device say so in words — the tint alone would be a guess.
        if (queuedDays.isNotEmpty()) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                StatusTag("Queued", Tone.OCHRE)
                MutedText(
                    if (queuedDays.size == 1) "1 day is saved on this device, waiting to send."
                    else "${queuedDays.size} days are saved on this device, waiting to send.",
                )
            }
        }

        // Preserve this calendar's Sunday-first visual rows; dateGridMove receives weekStartsOn=0.
        Row(Modifier.fillMaxWidth()) {
            listOf("S", "M", "T", "W", "T", "F", "S").forEach { d ->
                Box(Modifier.weight(1f), contentAlignment = Alignment.Center) { MutedText(d) }
            }
        }

        val first = anchor.atDay(1)
        val startBlanks = first.dayOfWeek.value % 7 // Mon=1..Sun=7 → Sun=0
        val daysInMonth = anchor.lengthOfMonth()
        val cells = buildList<String?> {
            repeat(startBlanks) { add(null) }
            for (d in 1..daysInMonth) add(anchor.atDay(d).toString())
        }
        cells.chunked(7).forEach { week ->
            Row(Modifier.fillMaxWidth()) {
                week.forEach { iso ->
                    Box(Modifier.weight(1f).aspectRatio(1f), contentAlignment = Alignment.Center) {
                        if (iso != null) key(iso) {
                            val mark = classifyDay(iso, logByDay, stats)
                            val isSel = iso == selected
                            val isQueued = iso in queuedDays
                            val style = mark?.let { MARK_STYLE.getValue(it) }
                            // Fill contiguous classified days as the reference's range tiles.
                            // Keep the existing dot/label distinctions, including prediction.
                            // A day still waiting to send takes the ochre queued tint: what the
                            // server knows about it is not yet what this device knows.
                            val fill = if (isQueued) {
                                com.dossiermd.ui.theme.toneTint(Tone.OCHRE)
                            } else {
                                style?.tileTone?.let {
                                    com.dossiermd.ui.theme.toneTint(it).copy(alpha = style.tileAlpha)
                                } ?: Color.Transparent
                            }
                            // Colour is the visual channel; this label carries the same meaning
                            // for TalkBack. TWIN: web MonthGrid `dayLabel`.
                            val dayDesc = fmtDate(iso) +
                                (mark?.let { m -> ", ${MARK_STYLE.getValue(m).label}" } ?: "") +
                                (if (isQueued) ", queued" else "") +
                                (if (isSel) ", selected" else "")
                            val cellMod = Modifier
                                .dateGridTarget(gridFocus, iso, anchor.atDay(1).toString(), anchor.atEndOfMonth().toString(), "month", 0) { next ->
                                    anchor = java.time.YearMonth.from(java.time.LocalDate.parse(next))
                                }
                                .then(if (gridFocus.focused == iso) Modifier.border(2.dp, MaterialTheme.colorScheme.onSurface) else Modifier)
                                .fillMaxWidth()
                                .aspectRatio(1f)
                                .padding(2.dp)
                                .clip(RoundedCornerShape(8.dp))
                                .background(fill)
                                .let {
                                    when {
                                        isSel -> it.border(2.dp, MaterialTheme.colorScheme.primary, RoundedCornerShape(8.dp))
                                        iso == today -> it.border(1.dp, MaterialTheme.colorScheme.outlineVariant, RoundedCornerShape(8.dp))
                                        else -> it
                                    }
                                }
                                // A day can't be logged before it happens — the grid must not
                                // open the editor on a future cell either.
                                .clickable(enabled = enabled && daysBetween(iso, today) <= 0) { gridFocus.active = iso; onSelect(iso) }
                                .semantics(mergeDescendants = true) { contentDescription = dayDesc }
                            Column(
                                cellMod,
                                horizontalAlignment = Alignment.CenterHorizontally,
                                verticalArrangement = Arrangement.Center,
                            ) {
                                Text(iso.substring(8).trimStart('0'), style = MaterialTheme.typography.bodySmall)
                                if (mark != null) {
                                    Box(
                                        Modifier.size(6.dp).clip(CircleShape).background(MARK_STYLE.getValue(mark).dot),
                                    )
                                }
                            }
                        }
                    }
                }
                // Pad short final week so columns stay aligned.
                repeat(7 - week.size) { Box(Modifier.weight(1f)) {} }
            }
        }

        // Legend.
        FlowRow(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            MARK_STYLE.values.forEach { v ->
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    Box(Modifier.size(8.dp).clip(CircleShape).background(v.dot))
                    MutedText(v.label)
                }
            }
            if (queuedDays.isNotEmpty()) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    Box(Modifier.size(8.dp).clip(CircleShape).background(toneColor(Tone.OCHRE)))
                    MutedText("Queued")
                }
            }
        }
    }
}

/**
 * "Log your cycle" daily reminder — a recurring calendar event (event_type "cycle") that
 * nudges the user each day to log their cycle. Decoupled/self-clearing like the sleep
 * reminder: it suppresses itself once that day is logged (backend). Mirrors the web
 * `CycleReminderCard` (web/src/pages/CyclePage.tsx) + the sleep reminder in SleepScreen.kt;
 * reuses the same events repo/API + EventCreate DTO — no new endpoints.
 */
@Composable
private fun CycleReminderCard(
    open: Boolean = true,
    repo: com.dossiermd.data.DossierMDRepository,
    familyId: String,
    onCreated: () -> Unit,
    write: FormWriteState,
    existing: ReadFact<List<EventOut>>,
    onRetryExisting: () -> Unit,
    /** Creates the reminder under the card's Idempotency-Key. */
    onCreate: suspend (WriteSnapshot) -> EventOut,
    onClear: suspend (EventOut) -> Unit,
    onTurnOn: suspend (EventOut) -> Unit,
    memberId: String,
    currentDay: String,
) {
    var time by remember { mutableStateOf("20:00") }
    var pending by remember(memberId, time) { mutableStateOf<EventCreate?>(null) }
    // Kept across a time edit (the first create may already be saved, so a retry must replay it);
    // the card outlives a landed create, so that takes a fresh key for the next reminder. So does a
    // landed Clear: it may have removed the reminder a lost create filed under this key, and
    // replaying a deleted reminder's receipt answers 404 for good.
    var createKey by remember(memberId) { mutableStateOf(newCreateKey()) }
    if (open) SectionCard(title = "Daily reminder") {
        FormActionMessage(write.error, onRetry = if (write.canRetry) ({ write.retry() }) else null, failureRevision = write.failureRevision, onStartNewAfterReview = if (write.phase == WritePhase.PARKED) ({ write.startNewAfterReview(); pending = null }) else null)
        // Offering "Remind me daily" is saying there is no reminder yet.
        ReadFactSection(existing, "your cycle reminders", onRetryExisting) { reminders ->
            if (reminders.isNotEmpty()) {
                reminders.forEach { e ->
                    Row(
                        Modifier.fillMaxWidth().padding(vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            "Daily${eventTimeLabel(e)?.let { " at $it" } ?: ""} — “Log your cycle”${if (e.remind) "" else " · Off"}",
                            style = MaterialTheme.typography.bodyLarge,
                            modifier = Modifier.weight(1f),
                        )
                        TurnOnReminder(e, enabled = !write.editsLocked && !OfflineState.offline) {
                            write.run("Couldn't turn this reminder on.", write = { onTurnOn(e) }, onSuccess = {})
                        }
                        TextButton(enabled = !write.editsLocked && !OfflineState.offline, onClick = {
                            write.run("Couldn't remove this reminder.", write = { onClear(e) }, onSuccess = { createKey = newCreateKey() })
                        }) { Text("Clear") }
                    }
                }
            } else {
                TimeField("Time", time, enabled = !write.editsLocked) { time = it; write.clear() }
                Spacer(Modifier.height(8.dp))
                Button(
                    onClick = {
                        val captured = pending ?: EventCreate(
                                member_id = memberId,
                                event_type = "cycle",
                                scheduled_for = currentDay,
                                scheduled_time = time.trim(),
                                timezone = eventTimezone(time),
                                title = "Log your cycle",
                                recurrence_interval = 1,
                                recurrence_unit = "day",
                                reminder_days_before = 0,
                            )
                        pending = captured
                        write.runKeyed(repo, familyId, memberId, "events", captured, write = onCreate,
                            onSuccess = { pending = null; onCreated() })
                    },
                    modifier = Modifier.fillMaxWidth(),
                    enabled = !write.editsLocked && time.isNotBlank() && !OfflineState.offline,
                ) { Text(if (write.busy) "Saving…" else "Remind me daily") }
            }
        }
        if (OfflineState.offline) MutedText("Connect to create or remove cycle reminders.")
        MutedText("We'll nudge you to log each day; the reminder clears itself once you've logged that day.")
    }
}

/** Expected typical cycle/period length — seeds predictions before enough cycles are logged to
 *  measure the real averages (Tier-0). TWIN: web CyclePage `CycleSettingsCard`. */
@Composable
private fun CycleSettingsCard(write: FormWriteState, pref: CyclePreferenceOut?, onSave: suspend (Int?, Int?, Boolean) -> Unit) {
    var cycle by remember(pref) { mutableStateOf(pref?.expected_cycle_length?.toString() ?: "") }
    var period by remember(pref) { mutableStateOf(pref?.expected_period_length?.toString() ?: "") }
    var suppresses by remember(pref) { mutableStateOf(pref?.suppresses_ovulation == true) }
    SectionCard(title = "Expected cycle length") {
        write.error?.let { WriteError(it) }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            OutlinedTextField(
                enabled = !write.busy,
                value = cycle,
                onValueChange = { cycle = it.filter(Char::isDigit) },
                label = { Text("Cycle (days)") },
                placeholder = { Text("e.g. 28") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                modifier = Modifier.weight(1f),
            )
            OutlinedTextField(
                enabled = !write.busy,
                value = period,
                onValueChange = { period = it.filter(Char::isDigit) },
                label = { Text("Period (days)") },
                placeholder = { Text("e.g. 5") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                modifier = Modifier.weight(1f),
            )
        }
        // Ovulation-suppressing contraception. Asked, never inferred from your medication list:
        // deriving contraception use from a supplement name is exactly the inference the
        // reproductive threat model refuses to make.
        if (write.busy) MutedText("My contraception stops ovulation: ${if (suppresses) "Yes" else "No"}")
        else ToggleRow("My contraception stops ovulation", suppresses) { suppresses = it }
        MutedText(
            "For a continuous pill, hormonal IUD or implant. Periods and symptoms are still " +
                "tracked; the fertile window and ovulation day are hidden, because there isn't " +
                "one to predict. Remember to press Save.",
        )
        Spacer(Modifier.height(8.dp))
        if (OfflineState.offline) MutedText("Connect to save cycle settings.")
        Button(
            enabled = !write.busy && !OfflineState.offline,
            onClick = {
                val cycleDays = cycle.trim().toIntOrNull()
                val periodDays = period.trim().toIntOrNull()
                val suppressesCaptured = suppresses
                write.run("Couldn't save cycle settings.", write = { onSave(cycleDays, periodDays, suppressesCaptured) }, onSuccess = {})
            },
            modifier = Modifier.fillMaxWidth(),
        ) { Text(if (write.busy) "Saving…" else "Save") }
        MutedText(
            "Used to predict your next period and fertile window from your very first logged " +
                "cycle. Once you've logged a few cycles, your measured average takes over. Leave " +
                "blank to use the 28-day default.",
        )
    }
}

@Composable
private fun InsightsCard(stats: CycleStats) {
    SectionCard(title = "Cycle insights") {
        if (stats.completedCycles == 0) {
            MutedText(
                "Log a few periods and your average cycle length, period length and predictions " +
                    "will appear here.",
            )
            return@SectionCard
        }
        val tiles = listOf(
            "Avg cycle length" to (stats.avgCycleLength?.let { "${it}d" } ?: "—"),
            "Avg period length" to (stats.avgPeriodLength?.let { "${it}d" } ?: "—"),
            "Regularity" to when (stats.regularity) {
                "regular" -> "Regular"
                "irregular" -> "Irregular"
                else -> "—"
            },
            "Cycles logged" to stats.completedCycles.toString(),
        )
        tiles.chunked(2).forEach { rowTiles ->
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                rowTiles.forEach { (label, value) ->
                    Column(Modifier.weight(1f).padding(vertical = 4.dp)) {
                        Text(value, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                        MutedText(label)
                    }
                }
                if (rowTiles.size == 1) Spacer(Modifier.weight(1f))
            }
        }
        stats.cycleLengthRange?.let { (lo, hi) -> MutedText("Cycle length range: $lo–${hi}d") }
    }
}

/**
 * Basal body temperature chart — shows the post-ovulation biphasic shift. Reuses the shared
 * [MeasurementChart] (same as the insulin chart) by mapping BBT points into its measurement
 * shape. Self-hides below 2 points. Mirrors the web "Basal body temperature" card.
 */
@Composable
private fun BbtChartCard(logs: List<CycleLogOut>) {
    val series = remember(logs) { bbtSeries(logs) }
    if (series.size < 2) return
    SectionCard(title = "Basal body temperature") {
        // Stored in °C; chart in the user's preferred unit.
        val pts = series.mapNotNull { p ->
            val value = metricValueOrNull("temperature",p.value,"°C",tempUnitLabel()) ?: return@mapNotNull null
            MeasurementOut(
                id = p.date,
                member_id = "",
                metric_type = "other",
                custom_metric = "BBT",
                unit = tempUnitLabel(),
                measured_at = civilNoonIso(p.date),
                value = value,
                value2 = null,
            )
        }
        MeasurementChart(points = pts, refLow = null, refHigh = null, trendCaption = true, yLabel = "BBT (${tempUnitLabel()})")
        MutedText(
            "A sustained rise of ~0.3°C usually follows ovulation — the biphasic pattern confirms " +
                "ovulation has occurred (it doesn't predict it in advance).",
        )
    }
}

// Per-phase bar colours (mirror web PHASE_BAR_COLOR: clay/steel/teal/ochre).
private val PHASE_BAR_TONE = mapOf(
    Phase.MENSTRUAL to Tone.CLAY,
    Phase.FOLLICULAR to Tone.STEEL,
    Phase.FERTILE to Tone.TEAL,
    Phase.LUTEAL to Tone.OCHRE,
)

/**
 * Symptom patterns by phase — per symptom, a horizontal stacked bar of its per-phase
 * distribution + a "mostly in <phase>" caption, with a phase legend. Self-hides when no
 * symptom recurs ≥2 times in classifiable cycles. Mirrors the web PhasePatterns.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun SymptomPatternsCard(logs: List<CycleLogOut>, stats: CycleStats) {
    val patterns = remember(logs, stats) { symptomPhasePatterns(logs, stats) }
    if (patterns.isEmpty()) return
    val phases = patternPhases(stats)
    val shown = patterns.take(8)
    // Bar LENGTH encodes how often the symptom occurs, scaled to the most frequent one; the
    // phase split rides inside that length. Normalising every bar to full width made a 14-day
    // symptom and a 4-day symptom identical, so the chart implied everything was equally common.
    val busiest = maxOf(1, shown.maxOf { it.total })
    SectionCard(title = "Symptom patterns by phase") {
        shown.forEach { p ->
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text(p.symptom, style = MaterialTheme.typography.bodyMedium)
                MutedText(
                    "${p.total} day${if (p.total == 1) "" else "s"}" +
                        (p.topPhase?.let { " · mostly in ${(PHASE_LABEL[it] ?: "").lowercase()}" } ?: ""),
                )
            }
            // Per-phase counts belong in the accessible name, not only the visible split.
            val desc = "${p.symptom}: ${p.total} days — " +
                phases.filter { (p.byPhase[it] ?: 0) > 0 }
                    .joinToString(", ") { "${PHASE_LABEL[it]} ${p.byPhase[it]}" }
            Box(
                Modifier
                    .fillMaxWidth()
                    .height(8.dp)
                    .clip(RoundedCornerShape(50))
                    .background(MaterialTheme.colorScheme.surfaceVariant),
            ) {
                Row(
                    Modifier
                        .fillMaxWidth(p.total.toFloat() / busiest)
                        .fillMaxHeight()
                        .semantics { contentDescription = desc },
                ) {
                    phases.forEach { ph ->
                        val c = p.byPhase[ph] ?: 0
                        if (c > 0) {
                            Box(
                                Modifier
                                    .fillMaxHeight()
                                    .weight(c.toFloat())
                                    .background(toneColor(PHASE_BAR_TONE.getValue(ph))),
                            )
                        }
                    }
                }
            }
            Spacer(Modifier.height(4.dp))
        }
        // Phase legend.
        FlowRow(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            phases.forEach { ph ->
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    Box(Modifier.size(8.dp).clip(CircleShape).background(toneColor(PHASE_BAR_TONE.getValue(ph))))
                    MutedText(PHASE_LABEL[ph] ?: "")
                }
            }
        }
    }
}

/** A day that is already gone is deleted: an earlier attempt whose answer was lost, or another
 *  device. TWIN: iOS `ActionWrites.run(deleting:)`. */
private suspend fun deleteSavedDay(repo: DossierMDRepository, familyId: String, id: String, revision: String) {
    try {
        repo.deleteCycle(familyId, id, revision)
    } catch (e: retrofit2.HttpException) {
        val gone = com.dossiermd.data.offline.OfflinePolicy.isApiRejection(e, setOf(404)) &&
            policyDeniedMessage(com.dossiermd.data.errorDetailCode(e)) == null
        if (!gone) throw e
    }
}

private suspend fun deleteDay(repo: DossierMDRepository, familyId: String, day: CycleLogOut, onChanged: () -> Unit) {
    try {
        deleteSavedDay(repo, familyId, day.id, day.updated_at.orEmpty())
    } catch (e: retrofit2.HttpException) {
        if (!isCycleDayConflict(e)) throw e
        // Nothing was deleted: the list shows the day as it is saved now.
        onChanged()
        throw LocalWriteRefusal(CYCLE_DAY_DELETE_CONFLICT)
    }
    onChanged()
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun RecentEntriesCard(
    selectionEnabled: Boolean = true,
    logs: List<CycleLogOut>,
    onSelectDay: (String) -> Unit,
    // Null = read-only (viewer): the list renders without delete actions.
    onDelete: (suspend (CycleLogOut) -> Unit)?,
    intimacyOnly: Boolean = false,
) {
    val write = rememberFormWrite("cycle-history")
    var confirmDelete by remember { mutableStateOf<CycleLogOut?>(null) }
    SectionCard(title = if (intimacyOnly) "Intimacy days" else "Recent entries") {
        // The Intimacy list deletes only a damaged day: any other holds more than it shows.
        val deletable = { l: CycleLogOut -> onDelete != null && (l.isDamaged || !intimacyOnly && l.unreadable == null) }
        if (onDelete != null && OfflineState.offline && (!intimacyOnly || logs.any(deletable))) {
            MutedText(if (intimacyOnly) "Connect to delete damaged entries." else "Connect to delete cycle entries.")
        }
        if (confirmDelete == null) write.error?.let { WriteError(it) }
        if (logs.isEmpty()) {
            MutedText(
                if (onDelete != null && !intimacyOnly) "No entries yet — log a day above to get started."
                else "No entries yet.",
            )
            return@SectionCard
        }
        (if (intimacyOnly) logs else logs.take(20)).forEach { l ->
            Row(
                Modifier.fillMaxWidth().padding(vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Column(Modifier.weight(1f).clickable(enabled = selectionEnabled && !write.busy) { onSelectDay(l.logged_on) }) {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.Center) {
                        Text(fmtDate(l.logged_on), style = MaterialTheme.typography.bodyLarge)
                        l.flow?.let { TagChip(FLOW_LABEL[it] ?: it) }
                        l.mood?.let { TagChip(it) }
                        // Compact fertility summary — a BBT-only day must not render as a bare
                        // date row. BBT is stored in °C; show in the pref unit like the editor.
                        l.bbt?.let {
                            TagChip("${bbtText(tidyNumber(metricValueOrNull("temperature",it, "°C", tempUnitLabel())!!))}${tempUnitLabel()}")
                        }
                        l.lh_test?.let { TagChip(if (it == "positive") "LH +" else "LH −") }
                        l.cervical_mucus?.let { TagChip(MUCUS_LABEL[it] ?: it) }
                        // Intercourse was writable but never readable back — you could log it and
                        // then only see it again by reopening that day's editor. It's a fertility
                        // signal people log precisely to read against the window.
                        l.sexual_activity?.takeIf { it != "none" }?.let { TagChip(ACTIVITY_LABEL[it] ?: it) }
                        if (l.exclude_from_processing) TagChip("Private")
                    }
                    unreadableNote(l)?.let { MutedText(it) }
                    if (l.symptoms.isNotEmpty()) MutedText(l.symptoms.joinToString(", "))
                }
                if (deletable(l)) {
                    IconButton(enabled = !write.busy && !OfflineState.offline, onClick = { write.clear(); confirmDelete = l }) {
                        Icon(
                            Icons.Outlined.Delete,
                            contentDescription = "Delete entry",
                        )
                    }
                }
            }
        }
    }

    // Deleting a day is irreversible and the trash icon is the only visible affordance on every
    // row, so it asks first (mirrors the web ConfirmDialog).
    confirmDelete?.let { l ->
        FormDialog(
            onDismissRequest = { if (!write.busy) { confirmDelete = null; write.clear() } },
            confirmButton = {
                TextButton(enabled = !write.busy && !OfflineState.offline, onClick = {
                    write.run("Couldn't delete this day.", write = {
                        // The question was about the version before: the list shows the newer day.
                        try { onDelete?.invoke(l) } catch (e: LocalWriteRefusal) { confirmDelete = null; throw e }
                    }, onSuccess = { confirmDelete = null })
                }) {
                    Text("Delete day", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = { TextButton(enabled = !write.busy, onClick = { confirmDelete = null; write.clear() }) { Text("Cancel") } },
            title = { Text("Delete this day?") },
            text = { Column {
                write.error?.let { WriteError(it) }
                if (OfflineState.offline) MutedText("Connect to delete this cycle day.")
                MutedText(
                    if (l.unreadable != null) CYCLE_DAMAGED_DELETE
                    else "Everything logged on ${fmtDate(l.logged_on)} — flow, symptoms, mood, " +
                        "temperature and fertility notes — is removed. This can't be undone.",
                )
            } },
        )
    }
}

@Composable
private fun TagChip(text: String) {
    StatusTag(text, Tone.MUTED)
}

/**
 * Compact per-person cycle summary for the profile page — renders ONLY when the person has
 * cycle data (so it doesn't clutter every member's page), mirroring CycleCard.tsx. Reuses the
 * shared [analyzeCycles] so its numbers match the full Cycle screen. [onOpen] navigates there.
 *
 * Its options come from [cycleOptionsFor], the one derivation the Cycle screen and Trends use:
 * built here by hand they dropped ovulation suppression and the postpartum pause, and Today — the
 * landing tab — told someone on ovulation-suppressing contraception they were in a fertile window.
 * [today] is the day the caller shows, so the card counts the same cycle day as the page around it.
 */
@Composable
fun PersonCycleCard(
    logs: List<CycleLogOut>,
    onOpen: () -> Unit,
    pregnancies: List<PregnancyOut> = emptyList(),
    pref: CyclePreferenceOut? = null,
    today: String = cycleTodayIso(),
) {
    if (logs.isEmpty()) return // not a tracker → don't show
    val stats = remember(logs, pregnancies, pref, today) {
        analyzeCycles(logs, today, cycleOptionsFor(pregnancies, pref))
    }
    val last = logs.first()
    SectionCard {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("Cycle", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            TextButton(onClick = onOpen) { Text("Open") }
        }
        // Postpartum pauses the predictions as a pregnancy does: there is no cycle day to count.
        if (stats.phase == Phase.PREGNANCY || stats.phase == Phase.POSTPARTUM) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                PhaseBadge(stats.phase)
                MutedText("predictions paused")
            }
        } else if (stats.lastPeriodStart != null) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("Day ${stats.currentCycleDay}", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
                PhaseBadge(stats.phase)
                stats.daysUntilNextPeriod?.let {
                    MutedText(estimateLabel(it, EstimateKind.PERIOD))
                }
            }
        } else {
            MutedText("No period logged yet.")
        }
        MutedText(
            buildString {
                append("Last entry ${fmtDate(last.logged_on)}")
                last.flow?.let { append(" · ${FLOW_LABEL[it] ?: it}") }
                stats.avgCycleLength?.let { append(" · avg cycle ${it}d") }
            },
        )
    }
}

/** The refused day under review, only while the editor is still on that day — a stale key from an
 * earlier Review must never seed (and on save, delete) a different day's entry. */
internal fun reviewDayFor(pending: List<com.dossiermd.data.offline.OfflineQueue.PendingWrite>, key: String?, date: String) =
    pending.firstOrNull {
        it.idempotencyKey == key && it.failureStatus != null &&
            runCatching { AppGson.fromJson(it.bodyJson, CycleLogCreate::class.java).logged_on }.getOrNull() == date
    }
