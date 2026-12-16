package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.SleepEntryOut
import java.time.LocalDate
import kotlin.math.abs
import kotlin.math.floor
import kotlin.math.sqrt

// TWIN: web/src/lib/readiness.ts ↔ iOS Readiness.swift

/**
 * Daily readiness — "how recovered are you today, relative to your own normal".
 *
 * Deliberately NOT a proprietary black box. Every sub-signal is scored, weighted and
 * RETURNED alongside the number, so the UI can always answer "why 72?". This mirrors
 * `holisticSleepQuality` in `SleepScreen.kt` — same house style, same contract:
 * degrade to `null` rather than guess when the signal isn't there.
 *
 * Two different scoring strategies, on purpose:
 *
 *  - **HRV and resting heart rate are scored against YOUR OWN trailing baseline** (a z-score).
 *    Population bands for these are meaningless — a resting HR of 45 is excellent in a
 *    trained adult and alarming in an untrained one, and absolute HRV varies several-fold
 *    between healthy people and between measurement methods. Only deviation from your own
 *    normal carries information. This is also why `metricNormalRange` deliberately has no
 *    band for hrv/hrv_sdnn.
 *  - **Sleep duration is scored on an absolute curve.** Unlike HRV there IS a broadly valid
 *    population need (~7-9h for adults), and scoring it against a personal baseline would
 *    hand someone chronically sleeping five hours a perfect sleep score for sleeping five
 *    hours again — exactly the wrong signal.
 *
 * Everything is computed on-device from already-decrypted data; nothing here round-trips
 * to the server.
 *
 * Keep the weights, the z→score mapping, the sleep curve and the band thresholds
 * byte-for-byte identical to the web and iOS twins.
 */

private fun clampN(v: Double, lo: Double, hi: Double): Double = maxOf(lo, minOf(hi, v))

/** Relative weights, keyed by the contributor key (the web twin's object keys are
 *  hrv / restingHr / sleep / subjective — same four weights). Renormalised over whichever
 *  signals are actually present, so a person with no wearable still gets an honest score from
 *  sleep + how they feel. HRV carries the most weight because it carries the most day-to-day
 *  recovery information. */
val READINESS_WEIGHTS = mapOf(
    "hrv" to 0.35,
    "resting_hr" to 0.25,
    "sleep" to 0.25,
    "subjective" to 0.15,
)

/** Trailing days used to build a personal baseline, and the minimum needed to use one.
 *  Below the minimum the signal is SKIPPED rather than scored against a noisy mean —
 *  a readiness score built on three days of history would be invented, not measured. */
const val BASELINE_WINDOW_DAYS = 30
const val BASELINE_MIN_DAYS = 7

/** The subjective `readiness_checkin` questionnaire's maximum score (5 items x 0-3). */
const val SUBJECTIVE_MAX = 15

data class ReadinessContributor(
    /** Stable key so clients can map to an icon without parsing the label. */
    val key: String, // "hrv" | "resting_hr" | "sleep" | "subjective"
    val label: String,
    /** Plain-language reason, e.g. "4 bpm above your 30-day average". */
    val detail: String,
    /** This signal's 0-100 sub-score. */
    val score: Double,
    val weight: Double,
    val tone: String, // "good" | "bad" | "neutral"
)

data class Readiness(
    val score: Int,
    val band: String, // "primed" | "ready" | "steady" | "take_it_easy"
    val headline: String,
    val contributors: List<ReadinessContributor>,
    /** Which signals were available, for a "based on…" line. */
    val sensors: List<String>,
)

data class ReadinessInput(
    /** HRV (RMSSD) readings. Legacy `other:hrv` rows are folded in via [seriesKeyOf]. */
    val hrv: List<MeasurementOut>? = null,
    val restingHr: List<MeasurementOut>? = null,
    val sleep: List<SleepEntryOut>? = null,
    /** Today's subjective readiness_checkin total (0-15), if one was taken. */
    val subjective: Double? = null,
    /** ISO date (YYYY-MM-DD) to score. Defaults to today. */
    val on: String? = null,
)

private fun dayOf(iso: String): String = iso.take(10)

private fun parseDay(iso: String): LocalDate? = runCatching { LocalDate.parse(iso) }.getOrNull()

/** Mean and population SD of a numeric list. */
private fun meanSd(values: List<Double>): Pair<Double, Double> {
    val mean = values.average()
    val sd = sqrt(values.sumOf { (it - mean) * (it - mean) } / values.size)
    return mean to sd
}

/**
 * Map a z-score to 0-100. Sitting exactly ON your baseline scores 70 — "ready", not a
 * mediocre 50: being normal for you IS the healthy default state, and a scale that called
 * it average would make every ordinary day read as a warning.
 */
fun zToScore(z: Double): Double = clampN(70 + z * 18, 0.0, 100.0)

/**
 * Sleep duration (hours) to 0-100 on an absolute curve. Flat 100 at/above 7h — oversleeping
 * is too weak and too confounded a signal to penalise here.
 */
fun sleepDurationScore(hours: Double): Double = when {
    hours >= 7 -> 100.0
    hours >= 6 -> 70 + (hours - 6) * 30
    hours >= 5 -> 40 + (hours - 5) * 30
    hours >= 4 -> 15 + (hours - 4) * 25
    else -> clampN(hours * 3.75, 0.0, 15.0)
}

/** One series' value on the scored day, plus the trailing baseline it is compared against. */
private data class DayBaseline(val value: Double, val mean: Double, val sd: Double, val days: Int)

/** Readings for one series on a given day (mean if several), plus the trailing baseline. */
private fun dayValueAndBaseline(rows: List<MeasurementOut>, on: String): DayBaseline? {
    val onDate = parseDay(on) ?: return null
    val windowStart = onDate.minusDays(BASELINE_WINDOW_DAYS.toLong())

    val todays = mutableListOf<Double>()
    // Collapsed to ONE value per day before averaging. Today is already a per-day mean, so a
    // baseline over raw readings would compare unlike things — and a day that happened to sync
    // twenty readings would outvote twenty ordinary days.
    val byDay = linkedMapOf<String, MutableList<Double>>()
    for (m in rows) {
        val v = measurementForDisplay(m,metricDefinition(seriesKeyOf(m))?.canonical_unit)?.value ?: continue
        if (!v.isFinite()) continue
        val d = dayOf(m.measured_at)
        val t = parseDay(d) ?: continue
        if (d == on) {
            todays.add(v)
        } else if (t < onDate && t >= windowStart) {
            // Baseline EXCLUDES the scored day, else today's value drags its own reference.
            byDay.getOrPut(d) { mutableListOf() }.add(v)
        }
    }
    if (todays.isEmpty() || byDay.size < BASELINE_MIN_DAYS) return null

    val value = todays.average()
    val dailyMeans = byDay.values.map { it.average() }
    val (mean, sd) = meanSd(dailyMeans)
    return DayBaseline(value, mean, sd, byDay.size)
}

/** Rows belonging to a series, tolerant of the legacy `other:<name>` spelling. */
private fun seriesRows(rows: List<MeasurementOut>?, key: String): List<MeasurementOut> =
    rows.orEmpty().filter { seriesKeyOf(it) == key }

private fun bandFor(score: Int): String = when {
    score >= 85 -> "primed"
    score >= 70 -> "ready"
    score >= 50 -> "steady"
    else -> "take_it_easy"
}

private val READINESS_HEADLINE = mapOf(
    "primed" to "Primed — you're recovered and ready to push",
    "ready" to "Ready — a normal day for you",
    "steady" to "Steady — keep it moderate",
    "take_it_easy" to "Take it easy — your recovery signals are down",
)

private fun toneFor(score: Double): String =
    if (score >= 80) "good" else if (score < 55) "bad" else "neutral"

/** "4 bpm above your 30-day average" / "at your usual level". */
private fun deviationDetail(value: Double, mean: Double, unit: String, days: Int): String {
    val delta = value - mean
    val magnitude = abs(delta)
    val rounded =
        if (magnitude >= 10) Math.round(magnitude).toDouble() else Math.round(magnitude * 10) / 10.0
    if (rounded == 0.0) return "at your $days-day average"
    // Print like JS does: a whole number loses its ".0", one decimal otherwise.
    val n = if (rounded % 1.0 == 0.0) rounded.toInt().toString() else rounded.toString()
    return "$n$unit ${if (delta > 0) "above" else "below"} your $days-day average"
}

private fun contributorOf(key: String, label: String, detail: String, score: Double) =
    ReadinessContributor(
        key = key,
        label = label,
        detail = detail,
        score = score,
        weight = READINESS_WEIGHTS.getValue(key),
        tone = toneFor(score),
    )

/**
 * Compute today's readiness. Returns null unless at least one OBJECTIVE signal (HRV,
 * resting heart rate or sleep) is available — a subjective check-in on its own is just the
 * questionnaire score, and dressing it up as a readiness score would overstate what we know.
 */
fun computeReadiness(input: ReadinessInput): Readiness? {
    val on = input.on ?: LocalDate.now(displayZone()).toString()
    val contributors = mutableListOf<ReadinessContributor>()
    val sensors = mutableListOf<String>()

    // --- HRV (RMSSD): higher than your baseline is better --------------------
    val hrv = dayValueAndBaseline(seriesRows(input.hrv, "hrv"), on)
    if (hrv != null && hrv.sd > 0) {
        val score = zToScore((hrv.value - hrv.mean) / hrv.sd)
        contributors.add(
            contributorOf("hrv", "HRV", deviationDetail(hrv.value, hrv.mean, "ms", hrv.days), score),
        )
        sensors.add("HRV")
    }

    // --- Resting heart rate: LOWER than your baseline is better (z inverted) --
    val rhr = dayValueAndBaseline(seriesRows(input.restingHr, "resting_heart_rate"), on)
    if (rhr != null && rhr.sd > 0) {
        val score = zToScore(-(rhr.value - rhr.mean) / rhr.sd)
        contributors.add(
            contributorOf(
                "resting_hr",
                "Resting heart rate",
                deviationDetail(rhr.value, rhr.mean, " bpm", rhr.days),
                score,
            ),
        )
        sensors.add("resting heart rate")
    }

    // --- Last night's sleep: absolute curve ----------------------------------
    val night = input.sleep.orEmpty().firstOrNull { dayOf(it.night_of) == on }
    // TWIN: web/readiness.ts ↔ iOS UI/Readiness.swift: never feed time in bed to readiness.
    val durationMin = night?.let(::eligibleAsleepMinutes)
    if (durationMin != null && durationMin > 0) {
        val hours = durationMin / 60.0
        val score = sleepDurationScore(hours)
        val h = floor(hours).toInt()
        val mins = Math.round((hours - h) * 60).toInt()
        contributors.add(
            contributorOf("sleep", "Sleep", "${h}h ${"%02d".format(mins)}m last night", score),
        )
        sensors.add("sleep")
    }

    if (contributors.isEmpty()) return null // no objective signal — say nothing

    // --- Subjective check-in: only ever ALONGSIDE an objective signal ---------
    val subjective = input.subjective
    if (subjective != null && subjective.isFinite()) {
        val score = clampN((subjective / SUBJECTIVE_MAX) * 100, 0.0, 100.0)
        contributors.add(
            contributorOf(
                "subjective",
                "How you feel",
                "${Math.round(subjective)}/$SUBJECTIVE_MAX on today's check-in",
                score,
            ),
        )
        sensors.add("check-in")
    }

    val totalWeight = contributors.sumOf { it.weight }
    val score = Math.round(contributors.sumOf { it.score * it.weight } / totalWeight).toInt()
    val band = bandFor(score)
    return Readiness(score, band, READINESS_HEADLINE.getValue(band), contributors, sensors)
}

// --- Resilience (HRV coefficient of variation) --------------------------------------------

/** Nights of HRV the resilience window looks back over, and the minimum VALID nights needed. */
const val RESILIENCE_WINDOW_NIGHTS = 7
const val RESILIENCE_MIN_NIGHTS = 5

data class Resilience(
    val score: Int,
    val band: String, // "steady" | "variable" | "erratic"
    val headline: String,
    /** The raw coefficient of variation, as a percentage. Shown so the number is auditable. */
    val cvPercent: Double,
    val nights: Int,
)

/**
 * How STABLE your autonomic system has been over the last week — distinct from readiness,
 * which is about today. Low night-to-night variation in HRV means your recovery is
 * consistent; a wildly swinging HRV usually means something is being fought (illness,
 * alcohol, erratic sleep, overreaching) even when any single night looks acceptable.
 *
 * The statistic is the **coefficient of variation** (SD / mean) of nightly RMSSD, which is
 * the right choice precisely because absolute HRV is not comparable between people: dividing
 * by the person's own mean makes it self-normalising, so a 20ms-HRV person and a 90ms-HRV
 * person are measured on the same scale.
 *
 * Returns null below [RESILIENCE_MIN_NIGHTS] valid nights rather than reporting a CV over
 * two readings — the SD of a tiny sample is mostly noise.
 *
 * The 0-100 mapping is OURS and deliberately documented rather than tuned: CV of 3% or less
 * reads as fully steady, 20% or more as fully erratic, linear between. Published CV bands for
 * consumer HRV don't exist, so an invented curve is stated plainly instead of implied to be
 * clinical.
 */
fun computeResilience(hrv: List<MeasurementOut>?, on: String? = null): Resilience? {
    val onDate = parseDay(on ?: LocalDate.now(displayZone()).toString()) ?: return null
    val windowStart = onDate.minusDays((RESILIENCE_WINDOW_NIGHTS - 1).toLong())

    // One value per night, same collapse rule as the readiness baseline.
    val byDay = linkedMapOf<String, MutableList<Double>>()
    for (m in seriesRows(hrv, "hrv")) {
        val v = measurementForDisplay(m,metricDefinition(seriesKeyOf(m))?.canonical_unit)?.value ?: continue
        if (!v.isFinite() || v <= 0) continue
        val d = dayOf(m.measured_at)
        val t = parseDay(d) ?: continue
        if (t < windowStart || t > onDate) continue
        byDay.getOrPut(d) { mutableListOf() }.add(v)
    }
    if (byDay.size < RESILIENCE_MIN_NIGHTS) return null

    val nightly = byDay.values.map { it.average() }
    val (mean, sd) = meanSd(nightly)
    if (mean <= 0) return null

    val cvPercent = (sd / mean) * 100
    val score = Math.round(clampN(((20 - cvPercent) / 17) * 100, 0.0, 100.0)).toInt()
    val band = if (score >= 70) "steady" else if (score >= 40) "variable" else "erratic"
    val headline = when (band) {
        "steady" -> "Steady — your recovery has been consistent"
        "variable" -> "Variable — some nights are recovering better than others"
        else -> "Erratic — your recovery is swinging night to night"
    }
    return Resilience(
        score = score,
        band = band,
        headline = headline,
        cvPercent = Math.round(cvPercent * 10) / 10.0,
        nights = byDay.size,
    )
}
