package com.dossiermd.ui

import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.material3.ButtonDefaults
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.dossiermd.data.MeasurementOut
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import java.time.Instant
import java.time.ZoneId
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlin.math.sqrt

/**
 * Per-metric analytics shown below the chart. Generic statistics for any series (custom
 * metrics included), plus a bespoke insight block for preset metrics. Twin of web
 * lib/analytics.ts + components/MetricAnalyticsPanel.tsx — keep the definitions in sync.
 * (Glucose has its own richer GlucoseAnalyticsCard, rendered separately.)
 */
data class SeriesStats(
    val count: Int,
    val latest: Double?,
    val min: Double,
    val max: Double,
    val mean: Double,
    val median: Double,
    val stdDev: Double,
    val cv: Double?,
    val p25: Double,
    val p75: Double,
    val trend: Double?,
    val cumulative: Boolean,
    val total: Double = 0.0,
    val dailyMean: Double = 0.0,
    val bestDay: Pair<String, Double>? = null,
    val daysLogged: Int = 0,
)

private fun dailyTotals(series: List<MeasurementOut>): List<Pair<String, Double>> {
    val zone = ZoneId.systemDefault()
    val dayOf = { m: MeasurementOut -> Instant.ofEpochMilli(measuredMillis(m.measured_at)).atZone(zone).toLocalDate().toString() }
    val byDay = LinkedHashMap<String, Double>()
    countedInDayTotal(series, dayOf).forEach { m ->
        val d = dayOf(m)
        byDay[d] = (byDay[d] ?: 0.0) + m.value
    }
    return byDay.entries.map { it.key to it.value }.sortedBy { it.first }
}

private fun median(sortedAsc: List<Double>): Double = quantile(sortedAsc, 0.5)

private fun quantile(sortedAsc: List<Double>, q: Double): Double {
    if (sortedAsc.isEmpty()) return 0.0
    val pos = (sortedAsc.size - 1) * q
    val base = pos.toInt()
    val rest = pos - base
    return if (base + 1 < sortedAsc.size) sortedAsc[base] + rest * (sortedAsc[base + 1] - sortedAsc[base])
    else sortedAsc[base]
}

private fun stdev(values: List<Double>, mean: Double): Double {
    if (values.size < 2) return 0.0
    return sqrt(values.sumOf { (it - mean) * (it - mean) } / (values.size - 1))
}

private fun trendOf(values: List<Double>): Double? {
    if (values.size < 4) return null
    val mid = values.size / 2
    val older = values.subList(0, mid)
    val newer = values.subList(mid, values.size)
    return newer.average() - older.average()
}

fun analyzeSeries(series: List<MeasurementOut>, cumulative: Boolean): SeriesStats? {
    if (series.isEmpty()) return null
    val sorted = series.sortedBy { measuredMillis(it.measured_at) }
    if (cumulative) {
        val days = dailyTotals(sorted)
        val totals = days.map { it.second }
        val asc = totals.sorted()
        val mean = totals.average()
        return SeriesStats(
            count = days.size, latest = days.last().second, min = asc.first(), max = asc.last(),
            mean = mean, median = median(asc), stdDev = stdev(totals, mean),
            cv = if (mean != 0.0) stdev(totals, mean) / mean * 100 else null,
            p25 = quantile(asc, 0.25), p75 = quantile(asc, 0.75), trend = trendOf(totals),
            cumulative = true, total = totals.sum(), dailyMean = mean,
            bestDay = days.maxByOrNull { it.second }, daysLogged = days.size,
        )
    }
    val values = sorted.map { it.value }
    val asc = values.sorted()
    val mean = values.average()
    return SeriesStats(
        count = values.size, latest = sorted.last().value, min = asc.first(), max = asc.last(),
        mean = mean, median = median(asc), stdDev = stdev(values, mean),
        cv = if (mean != 0.0) stdev(values, mean) / mean * 100 else null,
        p25 = quantile(asc, 0.25), p75 = quantile(asc, 0.75), trend = trendOf(values),
        cumulative = false,
    )
}

/**
 * How much of the analytics panel a window can honestly support.
 *
 *  - HIDDEN (n < 2): nothing — "Range 4–4 · spread ±0 · consistency 0%" is arithmetic on one
 *    reading presented as a finding; the headline and chart already say everything true.
 *  - SPARSE (n < [SPARSE_READINGS]): key figures + the plain-language insight only. A median, IQR,
 *    spread, time-in-range share or distribution of 2–4 readings is noise.
 *  - FULL: everything.
 *
 * TWIN: web `lib/analytics.ts` analyticsTier, iOS `UI/Analytics.swift` analyticsTier.
 */
enum class AnalyticsTier { HIDDEN, SPARSE, FULL }

fun analyticsTier(n: Int): AnalyticsTier = when {
    n < 2 -> AnalyticsTier.HIDDEN
    n < SPARSE_READINGS -> AnalyticsTier.SPARSE
    else -> AnalyticsTier.FULL
}

/**
 * The count a tier is decided on: READINGS — or DAYS for a cumulative metric, whose figures are
 * per-day totals (five water readings on one day are one day of data). Prefers the server's count
 * of every reading in the window over a payload that may be decimated. TWIN: web/iOS
 * `analyticsTierCount`.
 */
fun analyticsTierCount(stats: SeriesStats?, summaryN: Int? = null): Int {
    if (stats == null) return 0
    if (!stats.cumulative && summaryN != null) return summaryN
    return stats.count
}

/**
 * The panel's count line — it says what it counts. A bucketed series has N days/hours, not N
 * readings, and a cumulative one N days. A raw one states [readingCount] — the screen's TRUE count
 * of the window (the server summary's n) — when it has one: under a chart reading "n = 4032
 * (showing 1000)" the panel said "1000 readings", the size of the decimated payload.
 * TWIN: iOS `analyticsCountLine`, web MetricAnalyticsPanel (`agg.count`).
 */
fun analyticsCountLine(stats: SeriesStats, grain: Grain, cumulative: Boolean, readingCount: Int?): String = when {
    grain != Grain.RAW -> "${stats.count} ${grainNoun(grain)}" + if (stats.count == 1) "" else "s"
    cumulative -> "${stats.daysLogged} days"
    else -> "${readingCount ?: stats.count} readings"
}

/** The one line a SPARSE panel shows where the statistics would be. TWIN: web/iOS
 *  `sparseStatsHint`. */
fun sparseStatsHint(cumulative: Boolean): String =
    if (cumulative) {
        "Spread and patterns appear once there are $SPARSE_READINGS days in this window."
    } else {
        "Median, spread and patterns appear once there are $SPARSE_READINGS readings in this window."
    }

/**
 * Outlier-robust display: one typo (260 kg among 82s) must not dominate the plain-language
 * average. A reading is EXTREME when it lies beyond Tukey's "far out" fences — more than
 * [EXTREME_IQR_K] spreads outside the box — where the spread is the IQR floored at
 * [EXTREME_SPREAD_FLOOR] of |median|, so a series that barely moves (82, 82, 82, …) doesn't flag
 * 82.1. Strict inequalities: a reading ON a fence is ordinary.
 *
 * TWIN: web `lib/analytics.ts` ↔ iOS `UI/Analytics.swift` (`extremeIqrK`/`extremeSpreadFloor`,
 * `fencesFromQuartiles`, `extremeReadings`, `extremeAverageNote`, `offAxisCaption`) — keep the
 * constants, the inclusion rule, the n ≥ [SPARSE_READINGS] gate and the copy identical.
 */
const val EXTREME_IQR_K = 3.0
const val EXTREME_SPREAD_FLOOR = 0.05

/** The (low, high) fences for a box, or null when it has no spread at all. */
fun fencesFromQuartiles(p25: Double, p75: Double, median: Double): Pair<Double, Double>? {
    val s = maxOf(p75 - p25, EXTREME_SPREAD_FLOOR * abs(median))
    if (!s.isFinite() || !(s > 0)) return null
    return (p25 - EXTREME_IQR_K * s) to (p75 + EXTREME_IQR_K * s)
}

data class ExtremeReadings(
    val low: Double,
    val high: Double,
    val below: Int,
    val above: Int,
    /** The mean of the readings inside the fences — "the average without them". */
    val fencedMean: Double,
    /** The extent of the readings inside the fences — what a focused axis is fitted to. */
    val typicalMin: Double,
    val typicalMax: Double,
)

/** The readings outside the fences of [values], or null when there are none — or fewer than
 *  [SPARSE_READINGS] values, whose quartiles are noise. Order-independent. */
fun extremeReadings(values: List<Double>): ExtremeReadings? {
    if (values.size < SPARSE_READINGS) return null
    val sorted = values.sorted()
    val (low, high) = fencesFromQuartiles(
        quantile(sorted, 0.25),
        quantile(sorted, 0.75),
        quantile(sorted, 0.5),
    ) ?: return null
    val inliers = sorted.filter { it >= low && it <= high }
    val below = sorted.count { it < low }
    val above = sorted.count { it > high }
    if (below + above == 0) return null
    return ExtremeReadings(low, high, below, above, inliers.average(), inliers.first(), inliers.last())
}

/** "1 extreme reading pulls this average up. Without it: 82.5 kg." — [without] arrives formatted
 *  with its unit. */
fun extremeAverageNote(below: Int, above: Int, pullsUp: Boolean, without: String): String {
    val k = below + above
    val one = k == 1
    return "$k extreme reading${if (one) "" else "s"} ${if (one) "pulls" else "pull"} this average " +
        "${if (pullsUp) "up" else "down"}. Without ${if (one) "it" else "them"}: $without."
}

/** What a chart focused on the usual readings leaves off its axis. [noun] is "point" when the
 *  plotted series is a decimated sample, so the count never claims to be of readings. */
fun offAxisCaption(above: Int, below: Int, noun: String = "reading"): String {
    fun counted(n: Int) = "$n $noun${if (n == 1) "" else "s"}"
    val parts = when {
        above > 0 && below > 0 -> "${counted(above)} above and $below below"
        above > 0 -> "${counted(above)} above"
        else -> "${counted(below)} below"
    }
    return "Focused on usual readings: $parts the axis"
}

/** Daily totals for cumulative metrics, else raw values — the set the viz analyses. */
fun seriesValues(series: List<MeasurementOut>, cumulative: Boolean): List<Double> =
    if (!cumulative) series.map { it.value } else dailyTotals(series).map { it.second }

// ---- Blood pressure is a PAIRED series (spec ruling D-bp) --------------------------
// TWIN: web `lib/analytics.ts` ↔ iOS `UI/Analytics.swift` (`diastolicSeries`, `bpFigures`,
// `bpBelowStage1Pct`, `bpRangeDistribution`, `bpRangeCaption`; `rangeDistribution` is web's
// existing helper, new here) — keep the rounding (half-up) and the copy identical.

/** A share of [n] as a whole percentage, half-up — web's `Math.round((count / n) * 100)`. */
private fun pctOf(count: Int, n: Int): Int = (count.toDouble() / n * 100).roundToInt()

/** The diastolic half as its own single-value series (value = value2), so the existing histogram,
 *  pattern and value helpers run on it unchanged. Readings without a diastolic are dropped. */
fun diastolicSeries(series: List<MeasurementOut>): List<MeasurementOut> =
    series.mapNotNull { m -> m.value2?.let { m.copy(value = it, value2 = null) } }

data class BpFigures(
    val latestSys: Double,
    /** The NEWEST reading's diastolic — null when it has none; never another reading's. */
    val latestDia: Double?,
    val meanSys: Int,
    val meanDia: Int,
    val minSys: Double,
    val maxSys: Double,
    val minDia: Double,
    val maxDia: Double,
)

/** Paired key figures, or null when no reading carries a diastolic (the caller falls back to the
 *  single-value tiles). Latest pairs BOTH values of the newest reading; means are whole mmHg;
 *  min/max are per-component extremes. */
fun bpFigures(series: List<MeasurementOut>): BpFigures? {
    val dia = series.mapNotNull { it.value2 }
    if (dia.isEmpty()) return null
    val newest = series.sortedBy { measuredMillis(it.measured_at) }.last()
    val sys = series.map { it.value }
    return BpFigures(
        latestSys = newest.value,
        latestDia = newest.value2,
        meanSys = sys.average().roundToInt(),
        meanDia = dia.average().roundToInt(),
        minSys = sys.min(),
        maxSys = sys.max(),
        minDia = dia.min(),
        maxDia = dia.max(),
    )
}

/** The paired Latest / Average / Range tiles ("120/80 mmHg", "124/81 mmHg", "118/72–132/88 mmHg");
 *  empty when [bpFigures] is null. Web formats the same strings inline. */
internal fun bpKeyFigureTiles(series: List<MeasurementOut>, unit: String?): List<Pair<String, String>> {
    val f = bpFigures(series) ?: return emptyList()
    val u = unit?.let { " $it" } ?: ""
    return listOf(
        "Latest" to "${n(f.latestSys)}/${f.latestDia?.let { n(it) } ?: "—"}$u",
        "Average" to "${f.meanSys}/${f.meanDia}$u",
        "Range" to "${n(f.minSys)}/${n(f.minDia)}–${n(f.maxSys)}/${n(f.maxDia)}$u",
    )
}

/** % of readings below the stage-1 threshold (systolic < 130 AND diastolic < 80) — exactly the
 *  "Normal" and "Elevated" categories. Only readings carrying BOTH values count, in the numerator
 *  and the denominator; null when there are none. */
fun bpBelowStage1Pct(series: List<MeasurementOut>): Int? {
    val both = series.filter { it.value2 != null }
    if (both.isEmpty()) return null
    val below = both.count { it.value < 130 && it.value2!! < 80 }
    return pctOf(below, both.size)
}

data class RangeDist(val below: Int, val within: Int, val above: Int)

/** % of values below / within / above the person's reference band (null when no band or no values).
 *  Half-up shares — the mobile floor division read 2 of 3 as 66% where web said 67%.
 *  (user-owned ranges): a share "within" needs BOTH edges, so a one-sided band gives no share at
 *  all - the server suppresses it as `range_shares/no_reference`. */
fun rangeDistribution(values: List<Double>, low: Double?, high: Double?): RangeDist? {
    if (low == null || high == null || values.isEmpty()) return null
    var below = 0
    var above = 0
    var within = 0
    values.forEach { v ->
        when {
            v < low -> below++
            v > high -> above++
            else -> within++
        }
    }
    return RangeDist(pctOf(below, values.size), pctOf(within, values.size), pctOf(above, values.size))
}

/** BP time-in-range against BOTH bands: a reading is above if EITHER value is above its band,
 *  below if either is below, high winning a split ([bpBandStatus]). Null with no readings or no
 *  systolic band. */
fun bpRangeDistribution(series: List<MeasurementOut>, band: DrawableBand): RangeDist? {
    // ↔ web/iOS bpRangeDistribution, Python measurement_summary: complete pairs only. The
    // caller's explicit numbers as a resolved band: a supplied edge is available and included,
    // an omitted one absent (open) — classified by the one server-policy port.
    // A paired verdict needs BOTH pairs (python `component_band_complete` on value and value2).
    if (band.low == null || band.high == null || band.value2Low == null || band.value2High == null) return null
    fun state(v: Double?) = if (v == null) "absent" else "available"
    val resolved = com.dossiermd.data.ResolvedRangeOut(
        low = band.low, high = band.high, value2_low = band.value2Low, value2_high = band.value2High,
        lo_inclusive = band.low != null, hi_inclusive = band.high != null,
        lo2_inclusive = band.value2Low != null, hi2_inclusive = band.value2High != null, label = "No reference",
        states = com.dossiermd.data.RangeStatesOut(low = state(band.low), high = state(band.high), target = "absent",
            value2_low = state(band.value2Low), value2_high = state(band.value2High)),
    )
    val pairs = series.filter { it.value2 != null }
    if (pairs.isEmpty()) return null
    var below = 0
    var above = 0
    var within = 0
    pairs.forEach { m ->
        when (bpBandStatus(m.value, m.value2, resolved) ?: return null) {
            "high" -> above++
            "low" -> below++
            else -> within++
        }
    }
    return RangeDist(pctOf(below, pairs.size), pctOf(within, pairs.size), pctOf(above, pairs.size))
}

/** ↔ web/iOS bpMeanSufficient, Python measurement_summary: both components need five. */
fun bpMeanSufficient(systolicCount: Int, diastolicCount: Int): Boolean =
    systolicCount >= SPARSE_READINGS && diastolicCount >= SPARSE_READINGS

/** The line under the BP range bar naming both bands, or null without a systolic band. */
fun bpRangeCaption(low: Double?, high: Double?, low2: Double?, high2: Double?, unit: String?): String? {
    if (low == null || high == null) return null
    val dia = if (low2 != null && high2 != null) " · diastolic ${fmtBand(low2, high2)}" else ""
    val u = if (!unit.isNullOrEmpty()) " $unit" else ""
    return "Systolic ${fmtBand(low, high)}$dia$u. A reading counts as above or below if either value is."
}

data class Bucket(val label: String, val mean: Double, val count: Int)

private val PART_OF_DAY = listOf("Night", "Morning", "Afternoon", "Evening")
private val WEEKDAYS = listOf("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

/** Average value by part-of-day (raw readings only). */
fun partOfDayAverages(series: List<MeasurementOut>): List<Bucket> {
    val zone = ZoneId.systemDefault()
    val sums = DoubleArray(4)
    val counts = IntArray(4)
    series.forEach { m ->
        val h = Instant.ofEpochMilli(measuredMillis(m.measured_at)).atZone(zone).hour
        val b = minOf(3, h / 6)
        sums[b] += m.value
        counts[b]++
    }
    return PART_OF_DAY.mapIndexed { i, l -> Bucket(l, if (counts[i] > 0) sums[i] / counts[i] else 0.0, counts[i]) }
}

/** Average by weekday (Mon→Sun); cumulative metrics average each weekday's daily total. */
fun dayOfWeekAverages(series: List<MeasurementOut>, cumulative: Boolean): List<Bucket> {
    val zone = ZoneId.systemDefault()
    data class Day(var sum: Double, var n: Int, val dow: Int)
    val dayOf = { m: MeasurementOut -> Instant.ofEpochMilli(measuredMillis(m.measured_at)).atZone(zone).toLocalDate() }
    val byDay = LinkedHashMap<String, Day>()
    (if (cumulative) countedInDayTotal(series, dayOf) else series).forEach { m ->
        val date = dayOf(m)
        val dow = (date.dayOfWeek.value + 6) % 7 // Mon=0
        val e = byDay.getOrPut(date.toString()) { Day(0.0, 0, dow) }
        e.sum += m.value
        e.n += 1
    }
    val sums = DoubleArray(7)
    val counts = IntArray(7)
    byDay.values.forEach {
        sums[it.dow] += if (cumulative) it.sum else it.sum / it.n
        counts[it.dow] += 1
    }
    return WEEKDAYS.mapIndexed { i, l -> Bucket(l, if (counts[i] > 0) sums[i] / counts[i] else 0.0, counts[i]) }
}

/** Frequency histogram over [buckets] equal-width bins. Empty for < 3 values. */
fun histogramBins(values: List<Double>, buckets: Int = 10): List<Triple<Double, Double, Int>> {
    if (values.size < 3) return emptyList()
    val min = values.min()
    val max = values.max()
    if (min == max) return listOf(Triple(min, max, values.size))
    val width = (max - min) / buckets
    val counts = IntArray(buckets)
    values.forEach { v -> counts[minOf(buckets - 1, ((v - min) / width).toInt())]++ }
    return (0 until buckets).map { Triple(min + it * width, min + (it + 1) * width, counts[it]) }
}

// Locale.ROOT: this copy is twinned byte-for-byte with iOS/web, which always print "." — a German
// phone read "Systolic 92,5–120" beside the chart's "92.5–120".
private fun n(v: Double, dp: Int = 1): String =
    if (v == v.toLong().toDouble()) v.toLong().toString() else String.format(java.util.Locale.ROOT, "%.${dp}f", v)

/**
 * A semantic trend tone, on the app-wide assignment.
 *
 * Named apart from `Metrics.trendTone(dir, trend)`, which is a cross-client twin returning the
 * tone NAME as a string; this maps that name onto the palette.
 *
 * Up is not always bad, and a direction-neutral metric is not a warning: sage means the move is in
 * the metric's good direction, clay means it is not, and steel is categorical and says nothing
 * about severity. This used to return `colorScheme.tertiary` for "bad" — a role this app never
 * sets, so it resolved to Material's baseline mauve — and a hard-coded blue for everything else.
 */
private fun semanticTone(tone: String): Tone = when (tone) {
    "good" -> Tone.SAGE
    "bad" -> Tone.CLAY
    "warn" -> Tone.OCHRE
    else -> Tone.STEEL
}

/**
 * Collapsible sub-section — parity with the web Disclosure (collapsed by default).
 *
 * This is the app's ONE disclosure. Pass [open]/[onOpenChange] when something outside the header
 * also opens the section (a "see all records" link, say); leave them out and the section keeps its
 * own state, which is saveable so a rotation or a sub-tab switch does not collapse it again.
 * A screen reader gets the expanded/collapsed state from the header, which a bare label omits.
 */
@Composable
fun ExpandSection(
    label: String,
    open: Boolean? = null,
    onOpenChange: ((Boolean) -> Unit)? = null,
    defaultOpen: Boolean = false,
    /** Inside a card of left-aligned text the header lines up with it instead of centring. */
    alignStart: Boolean = false,
    content: @Composable () -> Unit,
) {
    var internal by androidx.compose.runtime.saveable.rememberSaveable(label) { mutableStateOf(defaultOpen) }
    val expanded = open ?: internal
    Column(Modifier.fillMaxWidth()) {
        TextButton(
            onClick = { if (open != null) onOpenChange?.invoke(!expanded) else internal = !expanded },
            modifier = Modifier
                .fillMaxWidth()
                .semantics { stateDescription = if (expanded) "Expanded" else "Collapsed" },
            contentPadding = if (alignStart) PaddingValues(0.dp) else ButtonDefaults.TextButtonContentPadding,
        ) {
            Text((if (expanded) "▾  " else "▸  ") + label, modifier = if (alignStart) Modifier.weight(1f) else Modifier)
        }
        if (expanded) content()
    }
}

/** Recent-trend pill, tinted by whether the move is in the metric's good direction. [label] says
 *  which series drives it when that isn't obvious ("Recent trend (systolic)"). */
@Composable
private fun TrendPillRow(dir: String, tone: String, value: String, label: String = "Recent trend") {
    val arrow = when (dir) { "up" -> "↑"; "down" -> "↓"; else -> "→" }
    Row(
        Modifier.fillMaxWidth().padding(top = 2.dp),
        verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        MutedText(label)
        // The shared tag: a tone-tinted fill with foreground text. This was the tone colour at
        // 15% alpha behind the same tone as type, which is the pairing the redesign measured at
        // 2.5-3.3:1 and removed everywhere.
        StatusTag(if (dir == "steady") "Steady" else "$arrow $value", semanticTone(tone))
    }
}

// [tileWidth]/[valueMaxLines] widen a tile whose value is long — a paired BP range
// ("118/72–132/88 mmHg") is clipped at 104dp on one line.
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun StatTiles(tiles: List<Pair<String, String>>, tileWidth: Dp = 104.dp, valueMaxLines: Int = 1) {
    FlowRow(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        tiles.forEach { (label, value) ->
            // Borderless serif-number grid (the design's analytics block), ~3 per row. A MINIMUM
            // width, not a fixed one: at 2× text a fixed 104dp cell clipped "129/82" to "129/8" (its
            // value is one line by design); a wider cell simply wraps to the next row of the flow.
            Column(Modifier.widthIn(min = tileWidth).padding(vertical = 2.dp)) {
                Text(
                    value,
                    style = MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.Medium,
                    maxLines = valueMaxLines,
                )
                MutedText(label)
            }
        }
    }
}

@Composable
fun MetricAnalyticsPanel(
    series: List<MeasurementOut>,
    metric: String,
    customMetric: String?,
    unit: String?,
    low: Double?,
    high: Double?,
    cumulative: Boolean,
    // Optional — enable the population-percentile block. Only shown for metrics with a
    // reference table AND a known age + sex. TWIN: web MetricAnalyticsPanel.
    sex: String? = null,
    ageYears: Int? = null,
    // The resolution `series` was fetched at. DAY/HOUR means each element is a bucket MEAN, not a
    // reading: every reading-level statistic (distribution, median/IQR, percentiles, time-of-day
    // and weekday bars, time-in-range) is then UNCOMPUTABLE, so it is hidden rather than computed
    // over means and presented as reading-level — and what remains is relabelled ("82 days",
    // "Daily range"). TWIN: web MetricAnalyticsPanel / iOS MetricAnalyticsPanel.
    grain: Grain = Grain.RAW,
    // The buckets' own exact extremes (min of mins, max of maxes) — the honest "daily range",
    // which the means' own min/max would understate. Twin: web `bucketExtent`.
    bucketExtent: Pair<Double, Double>? = null,
    // The window's exact mean OF READINGS (Σ bucket totals / Σ bucket counts, `bucketWeightedMean`).
    // The unweighted mean of the bucket MEANS is a different number whenever buckets hold unequal
    // numbers of readings, so a bucketed series must average through this. Twin: web `bucketMean`.
    bucketMean: Double? = null,
    // The window these statistics actually cover, when it is narrower than the chart above.
    windowNote: String? = null,
    // The band for a paired metric's SECOND value (BP diastolic) — `low`/`high` are systolic.
    // TWIN: web MetricAnalyticsPanel `low2`/`high2`, iOS MetricAnalyticsPanel.
    low2: Double? = null,
    high2: Double? = null,
    // The TRUE reading count of a raw window whose `series` may be a max_points-decimated sample
    // (the server summary's n — the count the chart above prints as "n = 4032 (showing 1000)"). It
    // is what the count line, the "Readings" tile and the tier state. Null (every caller
    // but the Measurements screen) keeps the payload count. TWIN: web MetricAnalyticsPanel
    // `summary` (`agg.count`), iOS MetricAnalyticsPanel `readingCount`.
    readingCount: Int? = null,
    // Opens the person's Growth screen, when reachable: a known child's BMI note links there
    // instead of an adult category. TWIN: web `growthHref`, iOS `onOpenGrowth`.
    onOpenGrowth: (() -> Unit)? = null,
    // `isKnownMinor`: no adult blood pressure category or "Below 130/80" share. TWIN: iOS.
    minor: Boolean = false,
) {
    val stats = analyzeSeries(series, cumulative) ?: return
    // Bucketed series (rollup means) — the honesty gate below.
    val bucketed = grain != Grain.RAW
    // Blood pressure is a PAIRED series: raw readings carrying a diastolic get paired
    // figures, a split range bar and separate systolic/diastolic charts. A bucketed BP window (its
    // points are bucket MEANS) or one with no diastolic at all keeps the single-value tiles.
    val bp = if (metric == "blood_pressure" && !bucketed) bpFigures(series) else null
    // Every BP trend / "more statistics" figure is computed over the systolic value — say so.
    val isBp = metric == "blood_pressure"
    // How much a raw window can honestly support (a bucketed one is never tiered — its buckets
    // already hide every reading-level figure). The Measurements screen computes the same tier
    // from the same inputs, so a hidden panel leaves no stray disclaimer behind it.
    val tier = if (bucketed) AnalyticsTier.FULL else analyticsTier(analyticsTierCount(stats, readingCount))
    if (tier == AnalyticsTier.HIDDEN) return
    val sparse = tier == AnalyticsTier.SPARSE
    val adj = grainAdjective(grain)
    val u = unit?.let { " $it" } ?: ""
    // Recent trend, coloured by whether the move is in the metric's GOOD direction.
    val dir = when {
        stats.trend == null || abs(stats.trend) < 1e-9 -> "steady"
        stats.trend > 0 -> "up"
        else -> "down"
    }
    val tone = trendTone(metricGoodDirection(metric, customMetric), dir)

    SectionCard("Analytics") {
        // Counts say what they actually count — a bucketed series has N days/hours, not N
        // readings (the old label overstated a decade of data by ~100×).
        MutedText(analyticsCountLine(stats, grain, cumulative, readingCount))
        windowNote?.let { MutedText(it) }

        // Why this window is summarised. Deliberately NO "narrow the window" affordance: the
        // caller only hands this panel buckets when the bounded RAW window came back empty, so a
        // narrower window is one we already know holds no readings — the button would land the
        // user on an empty chart. TWIN: web/iOS panels.
        if (bucketed) {
            MutedText(
                "This window is summarised as $adj buckets, so reading-level analytics " +
                    "(distribution, median, time of day, time in range) aren't shown.",
            )
        }

        // Lead with the plain-language interpretation (category / % in range / TTR …). Every one
        // of these is a reading-level figure (% of readings in band, TTR interpolated between
        // readings, feverish reading counts) — hidden, never recomputed over bucket means. A
        // sparse window keeps the block but not its percentage shares.
        if (!bucketed) MetricInsights(metric, series, stats, unit, low, high, sparse, ageYears, minor, onOpenGrowth)

        // Key figures — a few, large; raw statistics live under "More statistics". A cumulative
        // metric keeps its own tiles even when bucketed: a bucket's SUM is the day's exact total,
        // so day totals / best day / days logged stay true statements.
        if (cumulative) {
            StatTiles(
                listOf(
                    "Daily average" to "${n(stats.dailyMean, 0)}$u",
                    "Best day${stats.bestDay?.let { " · ${fmtShortDate(it.first)}" } ?: ""}" to "${n(stats.bestDay?.second ?: 0.0, 0)}$u",
                    "Total" to "${n(stats.total, 0)}$u",
                    "Days logged" to stats.daysLogged.toString(),
                ),
            )
        } else if (bp != null) {
            // Both halves of Latest come from the newest reading; whole-mmHg averages; per-component
            // extremes. Wider, two-line tiles so "118/72–132/88 mmHg" is never clipped.
            StatTiles(bpKeyFigureTiles(series, unit), tileWidth = 160.dp, valueMaxLines = 2)
            if (!sparse) stats.trend?.let { TrendPillRow(dir, tone, "${n(abs(it))}$u", "Recent trend (systolic)") }
        } else {
            StatTiles(
                listOf(
                    // The last point of a bucketed series is a bucket MEAN, never a reading.
                    (if (bucketed) "Latest $adj mean" else "Latest") to
                        (stats.latest?.let { "${n(it)}$u" } ?: "—"),
                    // Bucketed: every reading in the window, weighted by how many each bucket
                    // holds — averaging the means would count a 2-reading day like a 288-reading one.
                    "Average" to "${n(bucketMean.takeIf { bucketed } ?: stats.mean)}$u",
                    // Bucketed: the lowest and highest READING in any bucket — not the spread of
                    // the means, which would understate every excursion.
                    (if (bucketed) "${adj.replaceFirstChar { it.uppercase() }} range" else "Range") to (
                        bucketExtent.takeIf { bucketed }?.let { "${n(it.first)}–${n(it.second)}$u" }
                            ?: "${n(stats.min)}–${n(stats.max)}$u"
                        ),
                ),
            )
            // One typo (260 kg among 82s) can drag a plain average a long way — say so, with the
            // average without it. Raw, full-tier, single-value series only: a BP note is
            // a recorded follow-up, and a bucketed or cumulative average has no readings to fence.
            if (!bucketed && !sparse && !isBp) {
                extremeReadings(series.map { it.value })
                    ?.takeIf { n(it.fencedMean) != n(stats.mean) }
                    ?.let { MutedText(extremeAverageNote(it.below, it.above, stats.mean > it.fencedMean, "${n(it.fencedMean)}$u")) }
            }
            if (!sparse) {
                stats.trend?.let {
                    TrendPillRow(dir, tone, "${n(abs(it))}$u", if (isBp) "Recent trend (systolic)" else "Recent trend")
                }
            }
        }

        // A sparse window stops at its key figures: a trend, time-in-range share, median or
        // distribution of 2–4 readings is noise. Say what unlocks the rest instead.
        if (sparse) {
            MutedText(sparseStatsHint(cumulative))
            return@SectionCard
        }

        // Time-in-range stays visible — the most actionable read of a banded metric. It is a
        // per-READING count: over bucket means it systematically overstates (a day averaging
        // 6.5 mmol/L can have spent hours above 10), so it is hidden for a bucketed series
        // rather than quietly redefined.
        // Blood pressure is judged against BOTH bands — a reading is out if either value is — and
        // the caption names them, so the share can't be read as systolic-only.
        if (!bucketed) {
            if (bp != null) {
                RangeBar(
                    bpRangeDistribution(series, DrawableBand(low, high, null, low2, high2)),
                    caption = bpRangeCaption(low, high, low2, high2, unit),
                )
            } else {
                RangeBar(rangeDistribution(seriesValues(series, cumulative), low, high))
            }
        }

        // Progressive disclosure: the statistician's detail, hidden until asked for.
        // Median/IQR/SD/CV are order statistics OF THE MEANS once bucketed — hidden. For blood
        // pressure they stay systolic-only (a recorded follow-up), and the labels say so.
        if (!cumulative && !bucketed) {
            ExpandSection("More statistics") {
                val sfx = if (isBp) " (systolic)" else ""
                val tiles = mutableListOf(
                    "Median$sfx" to "${n(stats.median)}$u",
                    "Middle 50%$sfx" to "${n(stats.p25)}–${n(stats.p75)}$u",
                    "Spread (SD)$sfx" to "±${n(stats.stdDev)}$u",
                )
                stats.cv?.let { tiles.add("Consistency (CV)$sfx" to "${n(it, 0)}%") }
                tiles.add("Readings" to (readingCount ?: stats.count).toString())
                StatTiles(tiles)
            }
        }

        // Progressive disclosure: distribution, timing patterns, population context. Bucketed:
        // the histogram would bin MEANS, "by time of day" collapses (a day bucket has no time of
        // day) and the percentile block ranks means — all hidden, with an affordance to narrow
        // the window and get them back for real.
        if (!bucketed) {
            ExpandSection("Distribution & patterns") {
                if (bp != null) {
                    // Paired: each half gets its own titled chart (the diastolic one shades the
                    // diastolic band), reusing the single-value charts over diastolicSeries.
                    val dia = diastolicSeries(series)
                    HistogramView(seriesValues(series, false), low, high, unit, "Systolic distribution")
                    HistogramView(seriesValues(dia, false), low2, high2, unit, "Diastolic distribution")
                    PatternBars("Systolic by time of day", partOfDayAverages(series))
                    PatternBars("Diastolic by time of day", partOfDayAverages(dia))
                    PatternBars("Systolic by weekday", dayOfWeekAverages(series, false))
                    PatternBars("Diastolic by weekday", dayOfWeekAverages(dia, false))
                } else {
                    HistogramView(seriesValues(series, cumulative), low, high, unit)
                    if (!cumulative) PatternBars("By time of day", partOfDayAverages(series))
                    PatternBars(if (cumulative) "Average by weekday" else "By weekday", dayOfWeekAverages(series, cumulative))
                }
                if (!cumulative) PercentileInsight(metric, series, sex, ageYears)
            }
        }
    }
}

/** Small labelled bar chart for pattern breakdowns (time-of-day, weekday). */
@Composable
private fun PatternBars(title: String, buckets: List<Bucket>) {
    if (buckets.count { it.count > 0 } < 2) return
    val max = (buckets.maxOfOrNull { it.mean } ?: 0.0).coerceAtLeast(1.0)
    val barColor = MaterialTheme.colorScheme.primary.copy(alpha = 0.6f)
    val labelColor = MaterialTheme.colorScheme.onSurfaceVariant
    Column(Modifier.fillMaxWidth().padding(top = 4.dp)) {
        MutedText(title)
        androidx.compose.foundation.Canvas(
            Modifier.fillMaxWidth().height(64.dp)
                .semantics { contentDescription = "$title chart; values listed below" },
        ) {
            val gap = 6f
            val bw = (size.width - gap * (buckets.size - 1)) / buckets.size
            buckets.forEachIndexed { i, b ->
                if (b.count > 0) {
                    val h = size.height * (b.mean / max).toFloat()
                    drawRect(
                        color = barColor,
                        topLeft = androidx.compose.ui.geometry.Offset(i * (bw + gap), size.height - h),
                        size = androidx.compose.ui.geometry.Size(bw, h),
                    )
                }
            }
        }
        MutedText(buckets.filter { it.count > 0 }.joinToString(" · ") { "${it.label.take(3)} ${n(it.mean)}" })
    }
}

/**
 * Population-percentile block — where the person's median (typical) value sits against an
 * age/sex reference. Only shown for a metric with a reference table when age + sex are known.
 * Population context, not a diagnosis (the screen's shared MedicalDisclaimer covers it).
 * TWIN: web MetricAnalyticsPanel PercentileInsight.
 */
@Composable
private fun PercentileInsight(metric: String, series: List<MeasurementOut>, sex: String?, ageYears: Int?) {
    if (sex == null || ageYears == null) return
    val defs = percentileDefsFor(metric)
    if (defs.isEmpty()) return
    val who = "$ageYears-year-old ${if (sex == "male") "man" else "woman"}"
    val rows = defs.mapNotNull { def ->
        val values = series.mapNotNull { if (def.component == "value2") it.value2 else it.value }
        val typical = medianOf(values) ?: return@mapNotNull null
        val pct = percentileFor(def, sex, ageYears, typical) ?: return@mapNotNull null
        Triple(def, typical, pct)
    }
    if (rows.isEmpty()) return
    Column(Modifier.fillMaxWidth().padding(top = 4.dp)) {
        MutedText("Compared with others your age")
        rows.forEach { (def, typical, pct) ->
            Text(
                "${def.label} of ${n(typical)} ${def.unit} is around the ${ordinal(pct)} percentile for a $who.",
                style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier.padding(top = 2.dp),
            )
            androidx.compose.foundation.layout.Box(
                Modifier.fillMaxWidth().height(8.dp).padding(top = 2.dp)
                    .clip(androidx.compose.foundation.shape.RoundedCornerShape(4.dp))
                    .background(MaterialTheme.colorScheme.surfaceVariant)
                    .semantics { contentDescription = "${def.label} at the ${ordinal(pct)} percentile for a $who" },
            ) {
                androidx.compose.foundation.layout.Box(
                    Modifier.fillMaxWidth(pct / 100f).fillMaxHeight()
                        .background(MaterialTheme.colorScheme.primary),
                )
            }
        }
    }
}

/** Horizontal stacked bar: % of readings below / within / above the reference band ([dist] from
 *  [rangeDistribution] / [bpRangeDistribution]; nothing without one). [caption] names the bands
 *  when the rule isn't a single band (blood pressure). */
@Composable
private fun RangeBar(dist: RangeDist?, caption: String? = null) {
    if (dist == null) return
    // Fills, so the tone tokens are used the way they are meant to be. Below and above are not
    // symmetric in meaning — below is steel because for most metrics low is unremarkable, and above
    // is ochre because it is the direction that gets looked at.
    val belowColor = toneColor(Tone.STEEL)
    val withinColor = toneColor(Tone.SAGE)
    val aboveColor = toneColor(Tone.OCHRE)
    Column(Modifier.fillMaxWidth().padding(top = 4.dp)) {
        MutedText("Time in range (by reading)")
        androidx.compose.foundation.layout.Row(
            Modifier.fillMaxWidth().height(12.dp)
                .clip(androidx.compose.foundation.shape.RoundedCornerShape(6.dp)),
        ) {
            if (dist.below > 0) androidx.compose.foundation.layout.Box(Modifier.weight(dist.below.toFloat()).fillMaxHeight().background(belowColor))
            if (dist.within > 0) androidx.compose.foundation.layout.Box(Modifier.weight(dist.within.toFloat()).fillMaxHeight().background(withinColor))
            if (dist.above > 0) androidx.compose.foundation.layout.Box(Modifier.weight(dist.above.toFloat()).fillMaxHeight().background(aboveColor))
        }
        MutedText("Below ${dist.below}% · In range ${dist.within}% · Above ${dist.above}%")
        caption?.let { MutedText(it) }
    }
}

/** Value-distribution histogram, with the reference band highlighted. [title] names the series
 *  when a panel draws more than one ("Systolic distribution"), in the text alternative too. */
@Composable
private fun HistogramView(values: List<Double>, low: Double?, high: Double?, unit: String?, title: String = "Distribution") {
    val bins = histogramBins(values, 10)
    if (bins.size < 2) return
    val maxCount = (bins.maxOfOrNull { it.third } ?: 1).coerceAtLeast(1)
    val peak = bins.maxByOrNull { it.third }
    val inBandColor = toneColor(Tone.SAGE)
    val outColor = MaterialTheme.colorScheme.primary.copy(alpha = 0.5f)
    val hasBand = low != null || high != null
    val unitSuffix = unit?.let { " ($it)" } ?: ""
    Column(Modifier.fillMaxWidth().padding(top = 4.dp)) {
        MutedText(title)
        androidx.compose.foundation.Canvas(
            Modifier.fillMaxWidth().height(72.dp).semantics {
                contentDescription =
                    "$title of ${values.size} readings from ${n(bins.first().first, 0)} to " +
                        "${n(bins.last().second, 0)}$unitSuffix" +
                        (peak?.let { ", most often around ${n(it.first, 0)}–${n(it.second, 0)}" } ?: "")
            },
        ) {
            val gap = 2f
            val bw = (size.width - gap * (bins.size - 1)) / bins.size
            bins.forEachIndexed { i, (x0, x1, count) ->
                val h = size.height * (count.toFloat() / maxCount)
                val inBand = (low == null || x1 >= low) && (high == null || x0 <= high)
                drawRect(
                    color = if (!hasBand) outColor else if (inBand) inBandColor else outColor.copy(alpha = 0.3f),
                    topLeft = androidx.compose.ui.geometry.Offset(i * (bw + gap), size.height - h),
                    size = androidx.compose.ui.geometry.Size(bw, h),
                )
            }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            MutedText(n(bins.first().first, 0))
            MutedText("Value$unitSuffix · taller = more often")
            MutedText(n(bins.last().second, 0))
        }
    }
}

/**
 * Pearson correlation over paired values — null with fewer than 3 pairs or a
 * zero-variance side. Twin: web `web/src/lib/analytics.ts` `pearson`.
 */
fun pearson(xs: List<Double>, ys: List<Double>): Double? {
    val n = minOf(xs.size, ys.size)
    if (n < 3) return null
    val mx = xs.take(n).average()
    val my = ys.take(n).average()
    var num = 0.0
    var dx = 0.0
    var dy = 0.0
    for (i in 0 until n) {
        val a = xs[i] - mx
        val b = ys[i] - my
        num += a * b
        dx += a * a
        dy += b * b
    }
    if (dx == 0.0 || dy == 0.0) return null
    return num / kotlin.math.sqrt(dx * dy)
}

/** Day (YYYY-MM-DD) → value: mean of the day's readings, or the day's SUM for
 *  cumulative tallies. Twin: web `dailySeriesMap`. */
fun dailySeriesMap(series: List<MeasurementOut>, cumulative: Boolean): Map<String, Double> {
    val grouped = series.groupBy { it.measured_at.take(10) }
    return grouped.mapValues { (_, rows) ->
        if (cumulative) countedInDayTotal(rows) { "" }.sumOf { it.value } else rows.map { it.value }.average()
    }
}

/** Pair two day-keyed maps on their shared days. Twin: web `alignByDay`. */
fun alignByDay(
    a: Map<String, Double>,
    b: Map<String, Double>,
): Pair<List<Double>, List<Double>> {
    val xs = mutableListOf<Double>()
    val ys = mutableListOf<Double>()
    for ((day, x) in a) {
        val y = b[day] ?: continue
        xs.add(x)
        ys.add(y)
    }
    return xs to ys
}

/** Plain-language strength for a correlation coefficient. Twin: web `correlationLabel`. */
fun correlationLabel(r: Double): String = when {
    kotlin.math.abs(r) >= 0.7 -> "strong"
    kotlin.math.abs(r) >= 0.4 -> "moderate"
    kotlin.math.abs(r) >= 0.2 -> "weak"
    else -> "very weak"
}


/**
 * Time in Therapeutic Range by the Rosendaal method: linear interpolation between
 * consecutive INR results, fraction of interpolated time inside [low, high]. Segments
 * with more than [maxGapDays] between tests are excluded entirely (the standard clinic
 * convention). Returns (pct, days) or null with fewer than 2 usable points.
 * Twin: web `web/src/lib/analytics.ts` `rosendaalTTR` — keep in sync.
 */
fun rosendaalTTR(
    series: List<MeasurementOut>,
    low: Double,
    high: Double,
    maxGapDays: Int = 56,
): Pair<Int, Int>? {
    val pts = series
        .map { measuredMillis(it.measured_at) to it.value }
        .sortedBy { it.first }
    if (pts.size < 2) return null
    val maxGap = maxGapDays * 86_400_000L
    var total = 0.0
    var inRange = 0.0
    for (i in 1 until pts.size) {
        val t = (pts[i].first - pts[i - 1].first).toDouble()
        if (t <= 0 || t > maxGap) continue
        total += t
        val v1 = pts[i - 1].second
        val v2 = pts[i].second
        if (v1 == v2) {
            if (v1 in low..high) inRange += t
            continue
        }
        // v(t) is linear, so the in-band time is one interval: clip [t(low), t(high)] to [0, t].
        val tAt = { y: Double -> ((y - v1) / (v2 - v1)) * t }
        var a = tAt(low)
        var b = tAt(high)
        if (a > b) { val tmp = a; a = b; b = tmp }
        inRange += (minOf(t, b) - maxOf(0.0, a)).coerceAtLeast(0.0)
    }
    if (total <= 0) return null
    return ((inRange / total) * 100).roundToInt() to (total / 86_400_000.0).roundToInt()
}

@Composable
private fun MetricInsights(
    metric: String,
    series: List<MeasurementOut>,
    stats: SeriesStats,
    unit: String?,
    low: Double?,
    high: Double?,
    sparse: Boolean,
    ageYears: Int?,
    minor: Boolean,
    onOpenGrowth: (() -> Unit)?,
) {
    val tiles = metricInsightTiles(metric, series, stats, unit, low, high, sparse, ageYears, minor)
    if (tiles.isNotEmpty()) StatTiles(tiles)
    // A known child's BMI: the Growth note stands where the adult category would be.
    if (metric == "bmi" && stats.latest?.let { bmiCategory(it, ageYears) == null } == true) {
        BmiChildNote(onOpenGrowth)
    }
}

/**
 * The plain-language insight block's tiles (label to value); empty renders nothing. Pure so the
 * sparse rule is pinned without a Compose UI test (SparseSeriesTest).
 *
 * A [sparse] window keeps the categories, counts, extremes and ratios but drops every
 * percentage-of-readings share — "100% within range" of three readings is the claim the sparse tier
 * removed the time-in-range bar to avoid — and the INR TTR, a Rosendaal interpolation across two to
 * four readings. User-owned ranges: no tile compares readings with a FIXED band any more ("In 60–100
 * bpm", "Feverish readings", "Below 95%", "In 12–20 /min" are gone, as on web); the generic share
 * below judges only against the person's own range. BP's stage line is a recorded exception
 * (tracked as an issue). Twin: web MetricAnalyticsPanel `Insights`, iOS `metricInsightTiles`.
 */
internal fun metricInsightTiles(
    metric: String,
    series: List<MeasurementOut>,
    stats: SeriesStats,
    unit: String?,
    low: Double?,
    high: Double?,
    sparse: Boolean,
    // Adult BMI bands only: a known child (< ADULT_BMI_MIN_AGE) gets no "Category" tile.
    ageYears: Int? = null,
    // The blood pressure stages are adults' too: a minor gets no "Category" or "Below 130/80".
    minor: Boolean = false,
): List<Pair<String, String>> {
    val u = unit?.let { " $it" } ?: ""
    return when (metric) {
        "blood_pressure" -> {
            if (series.isEmpty()) return emptyList()
            // Whole-mmHg means, rounded half-up — a truncated 119.5 read "119/79 Normal" where web
            // said "120/79 Elevated". No diastolic at all: "—", never an invented "/0".
            val f = bpFigures(series)
            val avgSys = f?.meanSys ?: series.map { it.value }.average().roundToInt()
            // Below the stage-1 line (130/80) — "Normal" AND "Elevated", so it can't be called
            // "normal" beside a Category tile that says Elevated. Hidden when sparse or unknowable.
            val below = bpBelowStage1Pct(series)
            listOfNotNull(
                "Average BP" to (if (f != null) "${f.meanSys}/${f.meanDia}" else "$avgSys/—"),
                ("Category" to bpCategory(avgSys, f?.meanDia ?: 0))
                    .takeIf { !minor && bpMeanSufficient(series.size, series.count { it.value2 != null }) },
                below?.let { "Below 130/80" to "$it%" }?.takeUnless { sparse || minor },
            )
        }
        "heart_rate" -> {
            // No fixed "In 60–100 bpm" share: a reading is only compared with a range the person chose.
            listOf(
                "Resting (lowest)" to "${n(stats.min, 0)}$u",
                "Peak" to "${n(stats.max, 0)}$u",
            )
        }
        "weight" -> {
            val sorted = series.sortedBy { measuredMillis(it.measured_at) }
            val change = (sorted.last().value) - (sorted.first().value)
            listOf(
                "Net change" to "${if (change >= 0) "+" else ""}${n(change)}$u",
                "Lowest" to "${n(stats.min)}$u",
            )
        }
        "bmi" -> stats.latest?.let {
            listOfNotNull("Latest BMI" to n(it), bmiCategory(it, ageYears)?.let { cat -> "Category" to cat })
        } ?: emptyList()
        // Temperature / SpO₂ / respiratory rate: no fixed-band tiles ("Feverish readings", "Below 95%",
        // "In 12–20 /min") — web dropped them too. Respiratory rate falls through to the generic
        // personal-range share below.
        "temperature" -> listOf("Highest" to "${n(stats.max)}$u")
        "oxygen_saturation" -> listOf("Lowest SpO₂" to "${n(stats.min)}%")
        "peak_flow" -> {
            // Asthma action-plan zones are % of PERSONAL BEST — computed over the
            // readings in this window (no population "normal" exists for peak flow).
            val best = series.maxOfOrNull { it.value } ?: return emptyList()
            val latest = stats.latest ?: return emptyList()
            val pct = if (best > 0) ((latest / best) * 100).roundToInt() else return emptyList()
            val zone = when {
                pct >= 80 -> "Green zone"
                pct >= 50 -> "Yellow zone"
                else -> "Red zone"
            }
            listOf(
                "Best (this window)" to "${n(best, 0)}$u",
                "Latest vs best" to "$pct%",
                "Zone" to zone,
            )
        }
        "inr" -> {
            // Time in Therapeutic Range (Rosendaal) against the chart's effective band —
            // the per-person override when set, else the 2.0–3.0 default. ≥70% is the
            // usual clinic target.
            if (low == null || high == null) return emptyList()
            val ttr = rosendaalTTR(series, low, high) ?: return emptyList()
            listOfNotNull(
                ("TTR (${fmtBand(low, high)})" to "${ttr.first}%").takeUnless { sparse },
                ("Interpolated over" to "${ttr.second} days").takeUnless { sparse },
                stats.latest?.let { "Latest INR" to n(it, 2) },
            )
        }
        else -> {
            // Custom metrics + presets without a bespoke block: reference-range adherence.
            // Both edges personal: a one-sided band can't say "within" (an open side is not a limit).
            if (sparse || low == null || high == null) return emptyList()
            val ok = series.count { it.value >= low && it.value <= high }
            listOf("Within range" to "${pctOf(ok, series.size)}%")
        }
    }
}

/** Breakdown of workouts by activity type over the loaded window. Twin: web ActivityBreakdownCard. */
@Composable
fun ActivityBreakdownCard(sessions: List<com.dossiermd.data.WorkoutSessionOut>) {
    if (sessions.isEmpty()) return
    val byType = sessions.groupingBy { it.activity_type }.eachCount().entries.sortedByDescending { it.value }
    val max = byType.maxOf { it.value }.coerceAtLeast(1)
    val barColor = MaterialTheme.colorScheme.primary.copy(alpha = 0.7f)
    val track = MaterialTheme.colorScheme.surfaceVariant
    SectionCard("Workout types (90 days)") {
        byType.forEach { (type, count) ->
            Column(Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(
                        type.replace('_', ' ').replaceFirstChar { it.uppercase() },
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    MutedText("$count session${if (count == 1) "" else "s"}")
                }
                androidx.compose.foundation.Canvas(Modifier.fillMaxWidth().height(6.dp)) {
                    drawRect(track, size = size)
                    drawRect(barColor, size = androidx.compose.ui.geometry.Size(size.width * count / max, size.height))
                }
            }
        }
        MutedText("${sessions.size} workouts total.")
    }
}

private fun bpCategory(sys: Int, dia: Int): String = when {
    sys >= 180 || dia >= 120 -> "Crisis"
    sys >= 140 || dia >= 90 -> "Stage 2"
    sys >= 130 || dia >= 80 -> "Stage 1"
    sys >= 120 -> "Elevated"
    else -> "Normal"
}

/** The age from which the adult BMI and body-shape cut-points apply. TWIN: web `ADULT_BMI_MIN_AGE`
 *  (`web/src/lib/analytics.ts`) ↔ iOS `UI/Analytics.swift`. */
internal const val ADULT_BMI_MIN_AGE = 18

/** Shown in place of the BMI category for a known child — byte-identical to web/iOS. */
internal const val BMI_CHILD_NOTE = "Adult BMI bands don't apply under 18 — see Growth for centiles"

/** BMI category on the adult cut-points 18.5/25/30. Null for a KNOWN child (age < 18): a healthy
 *  4-year-old's BMI of 16 is not "Underweight". An unknown age keeps the adult category. The
 *  labels are byte-identical on all three clients — the healthy band is "Healthy weight".
 *  TWIN: web `bmiCategory` ↔ iOS `bmiCategory`. */
internal fun bmiCategory(bmi: Double, ageYears: Int? = null): String? {
    if (ageYears != null && ageYears < ADULT_BMI_MIN_AGE) return null
    return when {
        bmi < 18.5 -> "Underweight"
        bmi < 25 -> "Healthy weight"
        bmi < 30 -> "Overweight"
        else -> "Obese"
    }
}

/** What a known child's BMI shows instead of an adult category — one composable for the
 *  body-composition tile and the analytics panel. The whole sentence is the button (its
 *  accessible name) when Growth can be opened; plain text otherwise. TWIN: web/iOS `BmiChildNote`. */
@Composable
internal fun BmiChildNote(onOpenGrowth: (() -> Unit)?) {
    if (onOpenGrowth == null) {
        MutedText(BMI_CHILD_NOTE)
    } else {
        TextButton(onClick = onOpenGrowth) {
            Text(BMI_CHILD_NOTE, style = MaterialTheme.typography.bodySmall)
        }
    }
}

/** Shown once under the body-shape figures of a known child, which carry no category —
 *  byte-identical to web/iOS. */
internal const val SHAPE_CHILD_NOTE = "Adult waist and body-shape categories don't apply under 18."

// Category bands for the BMI-alternative shape indices: adult cut-points, so null for a KNOWN
// child, like `bmiCategory`. Twin: web `web/src/lib/analytics.ts` ↔ iOS `UI/Analytics.swift`
// whtrCategory/whrCategory/briCategory — keep thresholds in sync.

internal fun whtrCategory(whtr: Double, ageYears: Int? = null): String? = when {
    ageYears != null && ageYears < ADULT_BMI_MIN_AGE -> null
    whtr < 0.4 -> "Lean"
    whtr < 0.5 -> "Healthy"
    whtr < 0.6 -> "Increased risk"
    else -> "High risk"
}

internal fun whrCategory(whr: Double, sex: String?, ageYears: Int? = null): String? {
    if (ageYears != null && ageYears < ADULT_BMI_MIN_AGE) return null
    val cutoff = if (sex == "female") 0.85 else 0.9
    return when {
        whr < cutoff -> "Healthy"
        whr < cutoff + 0.1 -> "Abdominal obesity"
        else -> "High risk"
    }
}

internal fun briCategory(bri: Double, ageYears: Int? = null): String? = when {
    ageYears != null && ageYears < ADULT_BMI_MIN_AGE -> null
    bri < 3.41 -> "Very lean"
    bri < 5.46 -> "Healthy"
    bri < 6.91 -> "Elevated"
    else -> "High"
}

@Composable
private fun categoryColor(cat: String) = when (cat) {
    "Healthy", "Healthy weight", "Lean", "Very lean", "Normal" -> MaterialTheme.colorScheme.primary
    "High", "High risk", "Obese" -> MaterialTheme.colorScheme.error
    else -> MaterialTheme.colorScheme.onSurfaceVariant
}

/**
 * BMI + its body-shape alternatives, derived from the person's latest readings — the
 * Android twin of the web `BodyComposition` component. BMI misses central adiposity;
 * waist/hip circumference indices capture it: waist-to-height (healthy < 0.5),
 * waist-to-hip (sex-specific cutoffs), and Body Roundness Index (visceral-fat estimate).
 * Formula twins live in `ui/Metrics.kt`; category bands above.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun BodyCompositionCard(
    readings: List<MeasurementOut>,
    sex: String?,
    // Same age source as the analytics panel (`memberAgeYears`): adult bands only.
    ageYears: Int? = null,
    onOpenGrowth: (() -> Unit)? = null,
) {
    // TWIN: web BodyComposition.tsx / iOS Analytics.swift. Missing inputs are not rejected
    // inputs; only exclusions among the four body metrics can create an unavailable card.
    val exclusionNote = measurementExclusionNote(readings.filter { it.metric_type in setOf("weight", "height", "waist", "hip") })
    fun latest(m: String) = latestMeasurementForComputation(readings.filter { it.metric_type == m })
    fun cm(r: MeasurementOut?) = r?.let { metricValueOrNull(it.metric_type,it.value,it.unit,"cm") }
    val weightKg = latest("weight")?.let { metricValueOrNull("weight",it.value,it.unit,"kg") }
    val heightCm = cm(latest("height"))
    val waistCm = cm(latest("waist"))
    val hipCm = cm(latest("hip"))

    val bmi = if (weightKg != null && heightCm != null) computeBmi(weightKg, heightCm) else null
    val whtr = if (waistCm != null && heightCm != null) computeWhtr(waistCm, heightCm) else null
    val whr = if (waistCm != null && hipCm != null) computeWhr(waistCm, hipCm) else null
    val bri = if (waistCm != null && heightCm != null) computeBri(waistCm, heightCm) else null

    // `cat` null = a known child: BMI gets the Growth note, the shape figures one line below.
    data class Tile(val label: String, val value: Double, val cat: String?)
    val tiles = buildList {
        if (bmi != null) add(Tile("BMI", bmi, bmiCategory(bmi, ageYears)))
        if (whtr != null) add(Tile("Waist-to-height", whtr, whtrCategory(whtr, ageYears)))
        if (whr != null) add(Tile("Waist-to-hip", whr, whrCategory(whr, sex, ageYears)))
        if (bri != null) add(Tile("Body roundness", bri, briCategory(bri, ageYears)))
    }
    if (tiles.isEmpty()) {
        if (exclusionNote != null) SectionCard("Body composition") { MutedText("Body composition unavailable"); MutedText(exclusionNote) }
        return
    }

    SectionCard("Body composition") {
        exclusionNote?.let { MutedText(it) }
        MutedText("Estimated from latest weight, height & waist")
        FlowRow(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            tiles.forEach { t ->
                Column(Modifier.width(120.dp).padding(vertical = 2.dp)) {
                    Text(
                        n(t.value, if (t.label == "BMI" || t.label == "Body roundness") 1 else 2),
                        style = MaterialTheme.typography.headlineSmall,
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                    )
                    MutedText(t.label)
                    if (t.cat == null) {
                        if (t.label == "BMI") BmiChildNote(onOpenGrowth)
                    } else {
                        Text(
                            t.cat,
                            style = MaterialTheme.typography.bodySmall,
                            color = categoryColor(t.cat),
                            fontWeight = FontWeight.Medium,
                        )
                    }
                }
            }
        }
        if (tiles.any { it.label != "BMI" && it.cat == null }) MutedText(SHAPE_CHILD_NOTE)
        if (whtr == null || whr == null) {
            MutedText("Log waist" + (if (whr == null) " and hip" else "") + " circumference for waist-based indices.")
        }
    }
}

/** Fetched episode factors; custom scales have separate day maps. TWIN: iOS Analytics.swift. */
fun measurementDailyFactors(rows: List<MeasurementOut>): List<Pair<String,Map<String,Double>>> =
    rows.mapNotNull { measurementForComputation(it) }.groupBy { measurementComputationKey(it) }.map { (_,series) ->
        val first=series.first()
        val label=seriesLabel(seriesKeyOf(first)) + if(first.metric_type == "other") " (${first.unit.orEmpty()})" else ""
        label to dailySeriesMap(series,isCumulativeMetric(first.metric_type,first.custom_metric))
    }
