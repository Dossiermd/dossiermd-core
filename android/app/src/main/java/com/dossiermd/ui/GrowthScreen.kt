package com.dossiermd.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.sp
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.theme.tabular
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.Session
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope

// ===========================================================================
// Pediatric growth-chart reference data + percentile math.
//
// TWIN: this ports web/src/lib/growth.ts byte-for-byte — a curated subset of the WHO (0–5y)
// and CDC (2–20y BMI) standards (P3/P50/P97 bands by age) plus the interpolation/percentile
// math, plotted CLIENT-SIDE against the child's existing measurements. Change both files
// together. For tracking + visualisation, NOT a clinical growth assessment.
// ===========================================================================

data class Band(val m: Double, val p3: Double, val p50: Double, val p97: Double)

data class GrowthChartDef(
    val metric: String, // "weight" | "height" | "head" | "bmi"
    val label: String,
    val unit: String,
    val source: String, // "weight" | "height" | "head_circumference" | "bmi"
    val minMonths: Double,
    val maxMonths: Double,
    val bands: Map<String, List<Band>>, // "male" / "female"
)

// WHO weight-for-age (kg)
private val WHO_WEIGHT_M = listOf(
    Band(0.0, 2.5, 3.3, 4.4), Band(1.0, 3.4, 4.5, 5.8), Band(2.0, 4.4, 5.6, 7.1),
    Band(3.0, 5.1, 6.4, 8.0), Band(6.0, 6.4, 7.9, 9.8), Band(9.0, 7.1, 8.9, 11.0),
    Band(12.0, 7.7, 9.6, 11.8), Band(18.0, 8.8, 10.9, 13.5), Band(24.0, 9.7, 12.2, 15.3),
    Band(36.0, 11.3, 14.3, 18.3), Band(48.0, 12.7, 16.3, 21.2), Band(60.0, 14.1, 18.3, 24.2),
)
private val WHO_WEIGHT_F = listOf(
    Band(0.0, 2.4, 3.2, 4.2), Band(1.0, 3.2, 4.2, 5.5), Band(2.0, 4.0, 5.1, 6.6),
    Band(3.0, 4.6, 5.8, 7.5), Band(6.0, 5.7, 7.3, 9.3), Band(9.0, 6.5, 8.2, 10.5),
    Band(12.0, 7.0, 8.9, 11.5), Band(18.0, 8.1, 10.2, 13.2), Band(24.0, 9.0, 11.5, 14.8),
    Band(36.0, 10.8, 13.9, 18.1), Band(48.0, 12.3, 15.9, 21.5), Band(60.0, 13.7, 18.0, 24.9),
)
// WHO length/height-for-age (cm)
private val WHO_HEIGHT_M = listOf(
    Band(0.0, 46.3, 49.9, 53.4), Band(1.0, 51.1, 54.7, 58.4), Band(2.0, 54.7, 58.4, 62.2),
    Band(3.0, 57.6, 61.4, 65.3), Band(6.0, 63.3, 67.6, 71.9), Band(9.0, 67.5, 72.0, 76.5),
    Band(12.0, 71.0, 75.7, 80.5), Band(18.0, 76.9, 82.3, 87.7), Band(24.0, 81.7, 87.8, 93.9),
    Band(36.0, 88.7, 96.1, 103.5), Band(48.0, 94.9, 103.3, 111.7), Band(60.0, 100.7, 110.0, 119.2),
)
private val WHO_HEIGHT_F = listOf(
    Band(0.0, 45.6, 49.1, 52.7), Band(1.0, 50.0, 53.7, 57.4), Band(2.0, 53.2, 57.1, 61.1),
    Band(3.0, 55.8, 59.8, 63.9), Band(6.0, 61.2, 65.7, 70.3), Band(9.0, 65.3, 70.1, 75.0),
    Band(12.0, 68.9, 74.0, 79.2), Band(18.0, 74.9, 80.7, 86.5), Band(24.0, 80.0, 86.4, 92.9),
    Band(36.0, 87.4, 95.1, 102.7), Band(48.0, 94.1, 102.7, 111.3), Band(60.0, 99.9, 109.4, 118.9),
)
// WHO head-circumference-for-age (cm)
private val WHO_HEAD_M = listOf(
    Band(0.0, 32.1, 34.5, 36.9), Band(1.0, 35.1, 37.3, 39.5), Band(2.0, 36.9, 39.1, 41.3),
    Band(3.0, 38.3, 40.5, 42.7), Band(6.0, 41.5, 43.3, 45.2), Band(9.0, 43.5, 45.2, 46.9),
    Band(12.0, 44.8, 46.1, 47.5), Band(18.0, 45.8, 47.4, 48.6), Band(24.0, 46.6, 48.3, 49.5),
    Band(36.0, 47.6, 49.5, 50.8), Band(48.0, 48.3, 50.2, 51.6), Band(60.0, 48.8, 50.7, 52.2),
)
private val WHO_HEAD_F = listOf(
    Band(0.0, 31.7, 33.9, 36.1), Band(1.0, 34.3, 36.5, 38.4), Band(2.0, 36.0, 38.3, 40.2),
    Band(3.0, 37.4, 39.5, 41.7), Band(6.0, 40.3, 42.2, 44.0), Band(9.0, 42.3, 44.0, 45.8),
    Band(12.0, 43.5, 44.9, 46.3), Band(18.0, 44.6, 46.2, 47.7), Band(24.0, 45.5, 47.2, 48.7),
    Band(36.0, 46.5, 48.3, 49.9), Band(48.0, 47.2, 49.1, 50.7), Band(60.0, 47.7, 49.6, 51.3),
)
// CDC BMI-for-age (kg/m²)
private val CDC_BMI_M = listOf(
    Band(24.0, 14.7, 16.6, 18.4), Band(48.0, 13.9, 15.8, 17.6), Band(72.0, 13.7, 15.5, 18.0),
    Band(96.0, 13.8, 16.0, 20.0), Band(120.0, 14.2, 16.8, 22.6), Band(144.0, 14.9, 17.9, 25.0),
    Band(168.0, 15.7, 19.2, 27.6), Band(192.0, 16.8, 20.5, 29.5), Band(216.0, 17.7, 21.5, 30.9),
    Band(240.0, 18.4, 22.4, 31.9),
)
private val CDC_BMI_F = listOf(
    Band(24.0, 14.4, 16.4, 18.3), Band(48.0, 13.6, 15.5, 18.0), Band(72.0, 13.5, 15.3, 18.8),
    Band(96.0, 13.7, 15.9, 21.0), Band(120.0, 14.2, 16.9, 23.3), Band(144.0, 15.0, 18.0, 25.2),
    Band(168.0, 15.9, 19.0, 27.0), Band(192.0, 16.8, 19.9, 28.9), Band(216.0, 17.5, 20.6, 30.3),
    Band(240.0, 18.0, 21.0, 31.5),
)

val GROWTH_CHARTS = listOf(
    GrowthChartDef("weight", "Weight-for-age", "kg", "weight", 0.0, 60.0, mapOf("male" to WHO_WEIGHT_M, "female" to WHO_WEIGHT_F)),
    GrowthChartDef("height", "Length/height-for-age", "cm", "height", 0.0, 60.0, mapOf("male" to WHO_HEIGHT_M, "female" to WHO_HEIGHT_F)),
    GrowthChartDef("head", "Head circumference-for-age", "cm", "head_circumference", 0.0, 60.0, mapOf("male" to WHO_HEAD_M, "female" to WHO_HEAD_F)),
    GrowthChartDef("bmi", "BMI-for-age", "kg/m²", "bmi", 24.0, 240.0, mapOf("male" to CDC_BMI_M, "female" to CDC_BMI_F)),
)

/**
 * Months between a DOB and a later date (both ISO), as a month difference plus a SIGNED day
 * fraction — e.g. 2024-03-20 → 2024-05-10 is 2 + (10-20)/30 = 1.667 months (true age 51 days).
 *
 * Do NOT reintroduce a `if (t.dayOfMonth < b.dayOfMonth) m -= 1` line above the fraction: that
 * removes the partial month TWICE, and the resulting ~1-month age error moves an infant's
 * percentile by tens of points where the WHO curves are steepest. A p50 5.24 kg boy at 1.68
 * months was reported as ~94th. Twin of web `growth.ts monthsBetween` / iOS `monthsBetween`.
 */
fun monthsBetween(birthIso: String, atIso: String): Double = runCatching {
    val b = java.time.LocalDate.parse(birthIso)
    val t = java.time.LocalDate.parse(atIso)
    val m = (t.year - b.year) * 12 + (t.monthValue - b.monthValue)
    maxOf(0.0, m + (t.dayOfMonth - b.dayOfMonth) / 30.0)
}.getOrDefault(0.0)

private fun lerp(a: Double, b: Double, t: Double): Double = a + (b - a) * t

/** Interpolate a band {p3,p50,p97} at an arbitrary age (months), clamped to the table range. */
fun bandAt(bands: List<Band>, months: Double): Band {
    if (months <= bands.first().m) return bands.first()
    if (months >= bands.last().m) return bands.last()
    for (i in 1 until bands.size) {
        if (months <= bands[i].m) {
            val lo = bands[i - 1]
            val hi = bands[i]
            val t = (months - lo.m) / (hi.m - lo.m)
            return Band(months, lerp(lo.p3, hi.p3, t), lerp(lo.p50, hi.p50, t), lerp(lo.p97, hi.p97, t))
        }
    }
    return bands.last()
}

/** A rough percentile (0–100) for [value] at [months]; null if age is outside the chart range. */
fun estimatePercentile(chart: GrowthChartDef, sex: String, months: Double, value: Double): Int? {
    if (months < chart.minMonths || months > chart.maxMonths) return null
    val b = bandAt(chart.bands[sex] ?: return null, months)
    return when {
        value <= b.p3 -> maxOf(1, Math.round((value / b.p3) * 3).toInt())
        value >= b.p97 -> minOf(99, 97 + Math.round(((value - b.p97) / b.p97) * 3).toInt())
        value < b.p50 -> Math.round(lerp(3.0, 50.0, (value - b.p3) / (b.p50 - b.p3))).toInt()
        else -> Math.round(lerp(50.0, 97.0, (value - b.p50) / (b.p97 - b.p50))).toInt()
    }
}

fun percentileLabel(p: Int?): String {
    if (p == null) return "—"
    val suffix = when {
        p % 10 == 1 && p % 100 != 11 -> "st"
        p % 10 == 2 && p % 100 != 12 -> "nd"
        p % 10 == 3 && p % 100 != 13 -> "rd"
        else -> "th"
    }
    return "$p$suffix percentile"
}

private data class GrowthPt(val months: Double, val value: Double, val day: String? = null)

private fun toPoints(measurements: List<MeasurementOut>, metric: String, birthDate: String, toUnit: String?): List<GrowthPt> =
    measurements
        .filter { it.metric_type == metric && it.measured_at.isNotBlank() }
        .mapNotNull {
            val value = measurementForDisplay(it,toUnit ?: metricDefinition(metric)?.canonical_unit)?.value ?: return@mapNotNull null
            GrowthPt(
                months = monthsBetween(birthDate, it.measured_at.substringBefore("T")),
                day = it.measured_at.substringBefore("T"),
                value = value,
            )
        }
        .sortedBy { it.months }

private fun bmiPoints(measurements: List<MeasurementOut>, birthDate: String): List<GrowthPt> {
    val direct = toPoints(measurements, "bmi", birthDate, null)
    if (direct.isNotEmpty()) return direct
    // Derive from same-day weight (kg) + height (cm).
    val byDay = LinkedHashMap<String, Pair<Double?, Double?>>()
    for (m in measurements.sortedBy { measuredMillis(it.measured_at) }) {
        if (m.measured_at.isBlank()) continue
        val day = m.measured_at.substringBefore("T")
        val e = byDay[day] ?: (null to null)
        byDay[day] = when (m.metric_type) {
            "weight" -> measurementForDisplay(m,"kg")?.value to e.second
            "height" -> e.first to measurementForDisplay(m,"cm")?.value
            else -> e
        }
    }
    return byDay.mapNotNull { (day, wh) ->
        val (w, h) = wh
        if (w != null && h != null && h > 0) {
            GrowthPt(monthsBetween(birthDate, day), w / Math.pow(h / 100.0, 2.0), day)
        } else {
            null
        }
    }.sortedBy { it.months }
}

// ===========================================================================
// Screen
// ===========================================================================

@Composable
fun GrowthScreen(
    repo: DossierMDRepository,
    session: Session,
    preselectMemberId: String? = null,
) {
    val fid = session.activeFamilyId
    var membersRetry by remember { mutableStateOf(0) }
    val membersState by load(fid to membersRetry) { repo.api.members(fid) }
    // Read-safe: who is on screen; the screen shows its own error when people fail to load.
    val members = (membersState?.getOrNull()) ?: emptyList()

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId ?: members.firstOrNull()?.id
    val member = members.firstOrNull { it.id == memberId }

    // Growth standards are sex-specific; default to the member's sex, overridable.
    val memberSex = if (member?.sex == "male") "male" else "female"
    var sexOverride by remember(memberId) { mutableStateOf<String?>(null) }
    val activeSex = sexOverride ?: memberSex

    // Growth charts plot the WHOLE history (birth → now) against percentiles, so this needs an
    // explicit far-past start — the server otherwise defaults to just the last 90 days.
    var measRefresh by remember(memberId) { mutableStateOf(0) }
    val measState by load(listOf(listOf(fid, memberId, "growth", measRefresh), displayZone().id)) {
        if (memberId == null) {
            ObservedRead(emptyList(), ReadObservation())
        } else withReadObservation {
            // Every reading: thinning can drop the weight that a height of the same day needs for BMI.
            // One read per metric, because a sensor's history can pass the size a single read may have.
            val bounds = measurementRequestBounds(start = measurementFetchBounds(TimeRangeSel("all")).start, end = null, tz = null)
            coroutineScope {
                GROWTH_METRICS.map { metric ->
                    async { repo.api.measurements(fid, memberId = memberId, metricType = metric, start = bounds.start, tz = bounds.tz) }
                }.awaitAll().flatten()
            }
        }
    }
    val measurements = remember(member?.birth_date, measState) {
        // Read-safe: the chart is drawn only from a landed read.
        growthReadings(member?.birth_date, (measState?.getOrNull()?.value) ?: emptyList())
    }
    // Read-safe: only a landed read can come from the saved copy.
    val onlyRecent = measState?.getOrNull()?.observation?.failure != null

    ScreenColumn("Growth charts", eyebrow = "Track · Life stages") {
        var selectedMetric by remember(memberId) { mutableStateOf("weight") }
        val adultOnly = measState?.isSuccess == true && member != null && remember(member, measurements) {
            pastGrowthCurves(member.birth_date, member.deceased_on.takeIf { member.is_deceased }, measurements)
        }
        if (!adultOnly) ChipRow(GROWTH_CHARTS.map { it.metric to when (it.metric) {
            "weight" -> "Weight"; "height" -> "Height"; "head" -> "Head"; else -> "BMI"
        } }, selectedMetric) { selectedMetric = it }

        // Without the person, their birth date and sex are unknown, not missing.
        if (memberId == null || membersState?.isSuccess != true) {
            ListState(membersState, empty = "Add a person to start tracking.", onRetry = { membersRetry++ }) { SectionLoading() }
            return@ScreenColumn
        }

        val dob = member?.birth_date
        if (dob.isNullOrBlank()) {
            AttentionNote(
                "Add this person's date of birth (on their profile) to plot growth — the charts are " +
                    "by age, so an exact birth date is needed.",
            )
            return@ScreenColumn
        }

        if (adultOnly) {
            MutedText(
                if (onlyRecent) "Growth curves stop at age 20. $ONLY_RECENT_READINGS" else "Growth curves stop at age 20, and there are no readings from before then to plot. " +
                    "Later readings are in Measurements.",
            )
            return@ScreenColumn
        }

        // "No readings in range yet" is a claim about this child's history. A failed read gives
        // an empty measurement list too, so the chart would draw a blank axis and say the same
        // thing — the one state a parent must be able to tell apart from a real gap.
        if (measState?.isFailure == true) {
            SectionCard {
                SectionReadError(
                    "This person's growth readings could not be loaded, so the chart is not drawn.",
                    onRetry = { measRefresh++ },
                )
            }
        } else {
            if (onlyRecent) MutedText(ONLY_RECENT_READINGS)
            GROWTH_CHARTS.firstOrNull { it.metric == selectedMetric }?.let { chart ->
                GrowthChartCard(chart, activeSex, dob, measurements, onlyRecent)
            }
        }
        var referenceOpen by remember { mutableStateOf(false) }
        TextButton(onClick = { referenceOpen = !referenceOpen }) { Text(if (referenceOpen) "Hide reference settings" else "Reference settings") }
        if (referenceOpen) {
        MutedText("Reference")
        ChipRow(
            options = listOf("female" to "Girls", "male" to "Boys"),
            selected = activeSex,
            onSelect = { sexOverride = it },
        )

        }

        MutedText(
            "Percentiles are an approximate visualisation from a curated subset of the WHO (0–5y) " +
                "and CDC (BMI 2–20y) growth standards — for tracking, not a clinical growth assessment. " +
                "Discuss any concern about growth with your paediatrician.",
        )
    }
}

private val GROWTH_METRICS = listOf("weight", "height", "head_circumference", "bmi")

/** The readings `chart` can plot: those from the ages its curves cover. */
private fun growthPoints(chart: GrowthChartDef, birthDate: String, measurements: List<MeasurementOut>): List<GrowthPt> {
    val raw = if (chart.metric == "bmi") {
        bmiPoints(measurements, birthDate)
    } else {
        toPoints(measurements, chart.source, birthDate, if (chart.unit == "kg") "kg" else "cm")
    }
    return raw.filter { it.months >= chart.minMonths && it.months <= chart.maxMonths }
}

/** The readings the curves can use: from before age 20, and for BMI from age 2, so that a BMI logged
 *  outside those ages does not stand in for the ones that weights and heights give.
 *  TWIN: iOS / web GrowthPage `growthReadings`. */
internal fun growthReadings(birthDate: String?, measurements: List<MeasurementOut>): List<MeasurementOut> {
    val year = birthDate?.take(4)?.toIntOrNull() ?: return emptyList()
    val two = "${year + 2}${birthDate.substring(4)}"
    val twenty = "${year + 20}${birthDate.substring(4)}"
    return measurements.filter {
        val day = it.measured_at.take(10)
        day <= twenty && (it.metric_type != "bmi" || day >= two)
    }
}

/** Every curve ends at 20, so an adult with nothing from before then to plot would get empty charts.
 *  A reading from before then whose unit needs review keeps them: its chart says so.
 *  Someone who died on an unknown day counts as an adult 20 years after their birth.
 *  `measurements` are those of `growthReadings`.
 *  TWIN: iOS / web GrowthPage `pastGrowthCurves`. */
internal fun pastGrowthCurves(birthDate: String?, deceasedOn: String?, measurements: List<MeasurementOut>): Boolean =
    birthDate != null && monthsBetween(birthDate, (deceasedOn ?: todayDate().toString()).take(10)) >= 240 &&
        GROWTH_CHARTS.all { growthPoints(it, birthDate, measurements).isEmpty() } &&
        measurements.all { measurementForComputation(it) != null }

/** TWIN: iOS GrowthScreen.swift / web GrowthPage source-specific newest-original gate. */
internal fun growthLatestUsable(metric: String, source: String, measurements: List<MeasurementOut>): Boolean {
    val sources = if (metric == "bmi") {
        if (measurements.any { it.metric_type == "bmi" }) listOf("bmi") else listOf("weight", "height")
    } else listOf(source)
    return sources.all { type -> latestMeasurementForComputation(measurements.filter { it.metric_type == type }) != null }
}

@Composable
private fun GrowthChartCard(chart: GrowthChartDef, sex: String, birthDate: String, measurements: List<MeasurementOut>, onlyRecent: Boolean) {
    val points = remember(chart.metric, sex, birthDate, measurements) { growthPoints(chart, birthDate, measurements) }
    val relevant=measurements.filter { if(chart.metric == "bmi") it.metric_type in setOf("bmi","weight","height") else it.metric_type == chart.source }
    val latestUsable=growthLatestUsable(chart.metric,chart.source,measurements)
    val latest = points.lastOrNull()?.takeIf { latestUsable }
    val pct = latest?.let { estimatePercentile(chart, sex, it.months, it.value) }

    SectionCard("${chart.label} · ${if (chart.metric == "bmi") "CDC" else "WHO"}") {
        measurementExclusionNote(relevant)?.let { MutedText(it) }
        if(relevant.isNotEmpty() && !latestUsable) MutedText("Latest growth reading unavailable — Unit needs review")
        if (latest != null) {
            Text("%.1f %s".format(latest.value, chart.unit), style = MaterialTheme.typography.titleMedium.tabular(), fontWeight = FontWeight.SemiBold)
            MutedText("Approx. ${percentileLabel(pct)}" + (latest.day?.let { " · measured ${fmtDate(it)}" } ?: ""))
        }
        if (points.isEmpty()) MutedText(if(relevant.isNotEmpty()) "Growth chart unavailable — retained readings need review." else "No ${if (chart.metric == "bmi") chart.label else chart.label.lowercase()} readings ${if (onlyRecent) "saved on this device." else "in range yet."}")
        else GrowthCanvas(chart, sex, points)
        MutedText("The shaded band is the 3rd–97th percentile. Percentiles describe a population, not a target.")
    }
    val enlarged = LocalDensity.current.fontScale > 1.3f
    if (points.isNotEmpty()) SectionCard("Measurements") {
        points.asReversed().take(12).forEach { point ->
            RowItem(
                title = "%.1f %s".format(point.value, chart.unit),
                subtitle = "Approx. ${percentileLabel(estimatePercentile(chart, sex, point.months, point.value))}" +
                    (if (chart.metric == "bmi" && measurements.none { it.metric_type == "bmi" }) " · derived from same-day weight and height" else "") +
                    (if (enlarged) point.day?.let { "\n${fmtDate(it)}" }.orEmpty() else ""),
                trailing = { if (!enlarged) MutedText(point.day?.let { fmtDate(it) } ?: "") },
            )
        }
    }
}

@Composable
private fun GrowthCanvas(chart: GrowthChartDef, sex: String, points: List<GrowthPt>) {
    val bands = chart.bands[sex] ?: return
    val axisColor = MaterialTheme.colorScheme.onSurfaceVariant
    val bandColor = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.45f)
    val medianColor = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.75f)
    val lineColor = MaterialTheme.colorScheme.primary
    val gridColor = MaterialTheme.colorScheme.outlineVariant

    val density = LocalDensity.current
    val axisScale = density.fontScale.coerceAtLeast(1f)
    val labelSize = with(density) { 10.sp.toPx() }
    val latest = points.last()
    val pct = estimatePercentile(chart, sex, latest.months, latest.value)
    val desc = "${chart.label} for $sex. Latest ${"%.1f".format(latest.value)} ${chart.unit}, " +
        "around the ${percentileLabel(pct)}."

    Canvas(
        modifier = Modifier
            .fillMaxWidth()
            .height(if (axisScale > 1.3f) 240.dp else 180.dp)
            .padding(top = 6.dp)
            .semantics { contentDescription = desc },
    ) {
        val w = size.width
        val h = size.height
        val leftPad = (46.dp * axisScale).toPx()
        val bottomPad = (34.dp * axisScale).toPx()
        val topPad = 6.dp.toPx()
        val rightPad = 6.dp.toPx()
        val plotW = (w - leftPad - rightPad).coerceAtLeast(1f)
        val plotH = (h - topPad - bottomPad).coerceAtLeast(1f)

        val xMin = chart.minMonths
        val maxAgePts = points.maxOf { it.months }
        val xMax = minOf(chart.maxMonths, maxOf(bands.getOrNull(2)?.m ?: 12.0, Math.ceil(maxAgePts + 2)))
        val inRange = (listOf(bandAt(bands, xMin)) +
            bands.filter { it.m > xMin && it.m < xMax } +
            bandAt(bands, xMax)).distinctBy { it.m }
        val ys = inRange.flatMap { listOf(it.p3, it.p97) } + points.map { it.value }
        val yMin = (ys.min()) * 0.96
        val yMax = (ys.max()) * 1.04

        fun xOf(m: Double) = leftPad + ((m - xMin) / ((xMax - xMin).takeIf { it != 0.0 } ?: 1.0)).toFloat() * plotW
        fun yOf(v: Double) = topPad + (1 - ((v - yMin) / ((yMax - yMin).takeIf { it != 0.0 } ?: 1.0)).toFloat()) * plotH

        fun bandPath(key: (Band) -> Double): Path {
            val p = Path()
            inRange.forEachIndexed { i, b ->
                val x = xOf(b.m); val y = yOf(key(b))
                if (i == 0) p.moveTo(x, y) else p.lineTo(x, y)
            }
            return p
        }
        val populationBand = Path().apply {
            inRange.forEachIndexed { i, b -> if (i == 0) moveTo(xOf(b.m), yOf(b.p97)) else lineTo(xOf(b.m), yOf(b.p97)) }
            inRange.asReversed().forEach { b -> lineTo(xOf(b.m), yOf(b.p3)) }
            close()
        }
        drawPath(populationBand, color = lineColor.copy(alpha = 0.08f))
        drawPath(bandPath { it.p97 }, color = bandColor, style = Stroke(width = 2f))
        drawPath(bandPath { it.p50 }, color = medianColor, style = Stroke(width = 2f))
        drawPath(bandPath { it.p3 }, color = bandColor, style = Stroke(width = 2f))

        // Individual readings are observations, not an interpolated trajectory (v3-69).
        points.forEach { drawCircle(lineColor, radius = 3.5f, center = Offset(xOf(it.months), yOf(it.value))) }

        // Axes.
        val plotBottom = topPad + plotH
        drawLine(gridColor, Offset(leftPad, plotBottom), Offset(w - rightPad, plotBottom), strokeWidth = 1f)
        drawLine(gridColor, Offset(leftPad, topPad), Offset(leftPad, plotBottom), strokeWidth = 1f)

        val labelPaint = android.graphics.Paint().apply {
            color = axisColor.toArgb()
            textSize = labelSize
            isAntiAlias = true
        }
        val titlePaint = android.graphics.Paint().apply {
            color = axisColor.toArgb()
            textSize = labelSize
            isAntiAlias = true
            isFakeBoldText = true
        }
        val nc = drawContext.canvas.nativeCanvas
        // Y value ticks.
        listOf(yMax, (yMin + yMax) / 2, yMin).forEach { v ->
            val y = yOf(v)
            val s = if (chart.metric == "bmi" || chart.unit == "kg") "%.1f".format(v) else "%.0f".format(v)
            nc.drawText(s, (leftPad - 4f - labelPaint.measureText(s)).coerceAtLeast(0f), y + labelSize / 3f, labelPaint)
        }
        // X age ticks.
        fun ageLabel(m: Double) = if (m >= 24) "${Math.round(m / 12)}y" else "${Math.round(m)}m"
        listOf(xMin, (xMin + xMax) / 2, xMax).forEachIndexed { i, m ->
            val s = ageLabel(m)
            val tw = labelPaint.measureText(s)
            val tx = when (i) {
                0 -> xOf(m)
                2 -> xOf(m) - tw
                else -> xOf(m) - tw / 2
            }
            nc.drawText(s, tx, plotBottom + labelSize + 2.dp.toPx(), labelPaint)
        }
        // Axis titles: X centred ("Age"), Y rotated (unit).
        nc.drawText("Age", leftPad + (plotW - titlePaint.measureText("Age")) / 2f, h - 1f, titlePaint)
        nc.save()
        val cy = topPad + plotH / 2f
        nc.rotate(-90f, labelSize, cy)
        nc.drawText(chart.unit, labelSize - titlePaint.measureText(chart.unit) / 2f, cy, titlePaint)
        nc.restore()
    }
}

@Composable
private fun AttentionNote(text: String) {
    // An ochre-tinted fill with foreground text, and no border: a tinted surface carries its own
    // edge. Replaces a hard-coded amber-50 / amber-300 / amber-700 trio that stayed pale yellow in
    // dark mode and measured below AA in high contrast.
    androidx.compose.foundation.layout.Column(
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
