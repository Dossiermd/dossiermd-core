package com.dossiermd.ui

/**
 * Population reference percentiles — where an adult's typical measurement sits against an
 * age/sex-stratified reference population. Adult generalisation of the pediatric growth charts.
 *
 * CURATED, APPROXIMATE reference (US NHANES-style adult distributions), five percentile anchors
 * (p5/p25/p50/p75/p95) per metric × sex × broad age band, percentile estimated by
 * piecewise-linear interpolation. Population context, NOT a diagnosis.
 *
 * TWIN: web `src/lib/percentiles.ts` — keep the anchor tables + `percentileFor` + `medianOf`
 * byte-for-byte in sync. Pure client math over the decrypted series; nothing stored.
 */

data class PctAnchors(val p5: Double, val p25: Double, val p50: Double, val p75: Double, val p95: Double)

data class PctBand(val minAge: Int, val maxAge: Int, val male: PctAnchors, val female: PctAnchors)

data class PctMetricDef(
    val metric: String,
    val component: String, // "value" or "value2"
    val label: String,
    val unit: String,
    val bands: List<PctBand>,
)

private val RESTING_HR = listOf(
    PctBand(18, 39, PctAnchors(52.0, 62.0, 69.0, 76.0, 88.0), PctAnchors(56.0, 65.0, 72.0, 80.0, 92.0)),
    PctBand(40, 59, PctAnchors(53.0, 62.0, 69.0, 77.0, 89.0), PctAnchors(56.0, 65.0, 72.0, 79.0, 91.0)),
    PctBand(60, 120, PctAnchors(52.0, 61.0, 68.0, 75.0, 87.0), PctAnchors(55.0, 63.0, 70.0, 77.0, 89.0)),
)

private val SYSTOLIC = listOf(
    PctBand(18, 39, PctAnchors(104.0, 114.0, 121.0, 129.0, 142.0), PctAnchors(96.0, 105.0, 111.0, 119.0, 133.0)),
    PctBand(40, 59, PctAnchors(108.0, 118.0, 125.0, 134.0, 150.0), PctAnchors(103.0, 113.0, 122.0, 132.0, 150.0)),
    PctBand(60, 120, PctAnchors(114.0, 124.0, 133.0, 143.0, 160.0), PctAnchors(115.0, 126.0, 136.0, 147.0, 166.0)),
)

private val DIASTOLIC = listOf(
    PctBand(18, 39, PctAnchors(60.0, 68.0, 74.0, 80.0, 90.0), PctAnchors(58.0, 65.0, 71.0, 77.0, 87.0)),
    PctBand(40, 59, PctAnchors(66.0, 74.0, 80.0, 86.0, 96.0), PctAnchors(62.0, 70.0, 76.0, 82.0, 92.0)),
    PctBand(60, 120, PctAnchors(60.0, 68.0, 73.0, 79.0, 89.0), PctAnchors(58.0, 66.0, 71.0, 77.0, 87.0)),
)

private val BMI = listOf(
    PctBand(18, 39, PctAnchors(20.0, 23.6, 26.6, 30.5, 38.0), PctAnchors(19.2, 22.6, 26.3, 31.6, 41.0)),
    PctBand(40, 59, PctAnchors(21.5, 25.2, 28.4, 32.2, 39.5), PctAnchors(20.6, 24.3, 28.4, 33.6, 43.0)),
    PctBand(60, 120, PctAnchors(21.8, 25.4, 28.3, 31.7, 38.0), PctAnchors(21.0, 24.7, 28.2, 32.7, 41.0)),
)

val PERCENTILE_METRICS = listOf(
    PctMetricDef("heart_rate", "value", "Resting heart rate", "bpm", RESTING_HR),
    PctMetricDef("blood_pressure", "value", "Systolic blood pressure", "mmHg", SYSTOLIC),
    PctMetricDef("blood_pressure", "value2", "Diastolic blood pressure", "mmHg", DIASTOLIC),
    PctMetricDef("bmi", "value", "Body-mass index", "kg/m²", BMI),
)

fun percentileDefsFor(metric: String): List<PctMetricDef> = PERCENTILE_METRICS.filter { it.metric == metric }

private fun anchorsFor(def: PctMetricDef, sex: String, ageYears: Int): PctAnchors? {
    val band = def.bands.firstOrNull { ageYears in it.minAge..it.maxAge } ?: return null
    return when (sex) {
        "male" -> band.male
        "female" -> band.female
        else -> null
    }
}

/**
 * Estimate the percentile (1–99) of [value] against the reference for this metric/sex/age.
 * Piecewise-linear between the five anchors; clamped to [1, 99] in the tails. Null when there's
 * no band for this age or the sex is not male/female.
 */
fun percentileFor(def: PctMetricDef, sex: String?, ageYears: Int?, value: Double): Int? {
    if (sex == null || ageYears == null) return null
    val a = anchorsFor(def, sex, ageYears) ?: return null
    val points = listOf(a.p5 to 5, a.p25 to 25, a.p50 to 50, a.p75 to 75, a.p95 to 95)
    // Strictly beyond p5/p95 clamps to the tails; a value EXACTLY on an anchor falls into the
    // interpolation loop, returning that anchor's own percentile (value == p5 → 5th). TWIN parity.
    if (value < points.first().first) return 1
    if (value > points.last().first) return 99
    for (i in 0 until points.size - 1) {
        val (v0, p0) = points[i]
        val (v1, p1) = points[i + 1]
        if (value in v0..v1) {
            val frac = if (v1 == v0) 0.0 else (value - v0) / (v1 - v0)
            return Math.round(p0 + frac * (p1 - p0)).toInt()
        }
    }
    return 50
}

/** Median of a numeric list (the person's "typical" value), or null if empty. */
fun medianOf(values: List<Double>): Double? {
    if (values.isEmpty()) return null
    val sorted = values.sorted()
    val mid = sorted.size / 2
    return if (sorted.size % 2 == 1) sorted[mid] else (sorted[mid - 1] + sorted[mid]) / 2.0
}

/** The day an age is measured on: [today], or the date of death. Null for a deceased person whose
 *  date of death isn't recorded, who has no age. TWIN: web `ageReferenceDay` (`lib/age.ts`), iOS. */
fun ageReferenceDay(isDeceased: Boolean, deceasedOn: String?, today: java.time.LocalDate): java.time.LocalDate? =
    if (!isDeceased) today
    else deceasedOn?.let { runCatching { java.time.LocalDate.parse(it.take(10)) }.getOrNull() }

/** The line shown in place of a plan. TWIN: web/iOS `hasDiedLine`. */
fun hasDiedLine(name: String): String = "$name has died."

/** Whole-years age from a birth date (preferred) or birth year — measured at death for the
 *  deceased, who have no age without a date of death (never today's). TWIN: web `lib/age.ts`
 *  `ageInYears`, which the BMI adult-band gate and percentiles read on web. The ONE age
 *  helper on Android: the person page and the People cards read it too. `today` is the
 *  account-zone day, a parameter only so callers holding one (and tests) can pass it. */
fun memberAgeYears(
    birthDate: String?,
    birthYear: Int?,
    isDeceased: Boolean = false,
    deceasedOn: String? = null,
    today: java.time.LocalDate = todayDate(),
): Int? {
    val ref = ageReferenceDay(isDeceased, deceasedOn, today) ?: return null
    if (!birthDate.isNullOrBlank()) {
        runCatching { java.time.LocalDate.parse(birthDate) }.getOrNull()?.let { b ->
            // An impossible life date (born after the reference) has no age, as on web.
            return if (b.isAfter(ref)) null else java.time.Period.between(b, ref).years
        }
    }
    return birthYear?.let { ref.year - it }?.takeIf { it >= 0 }
}

/** Whether the birth date or the birth year makes someone under 18 today, or at their death (today
 *  when that date isn't recorded). Either one is enough, because an edit can leave the other stale.
 *  TWIN: server `is_known_minor` (`app/services/measurement_summary.py`), iOS `isKnownMinor`. */
fun isKnownMinor(
    birthDate: String?,
    birthYear: Int?,
    isDeceased: Boolean = false,
    deceasedOn: String? = null,
    today: java.time.LocalDate = todayDate(),
): Boolean {
    val on = ageReferenceDay(isDeceased, deceasedOn, today) ?: today
    return listOfNotNull(memberAgeYears(birthDate, null, today = on), memberAgeYears(null, birthYear, today = on))
        .any { it < ADULT_BMI_MIN_AGE }
}

/** [isKnownMinor], or null while the person's row hasn't been read: no adult category until their age
 *  can be checked, and no under-18 note either. TWIN: iOS `minorIfRead`. */
fun minorIfRead(member: com.dossiermd.data.MemberDto?): Boolean? =
    member?.let { isKnownMinor(it.birth_date, it.birth_year, it.is_deceased, it.deceased_on) }

/** [minorIfRead], and true while unread. TWIN: iOS `mayBeMinor`. */
fun mayBeMinor(member: com.dossiermd.data.MemberDto?): Boolean = minorIfRead(member) != false

/** Ordinal suffix for a percentile ("70th", "1st", "22nd"). */
fun ordinal(n: Int): String {
    val v = n % 100
    val suffix = when {
        v in 11..13 -> "th"
        n % 10 == 1 -> "st"
        n % 10 == 2 -> "nd"
        n % 10 == 3 -> "rd"
        else -> "th"
    }
    return "$n$suffix"
}
