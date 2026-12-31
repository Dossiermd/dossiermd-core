package com.dossiermd.ui

import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.material3.ButtonDefaults
import androidx.compose.foundation.background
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
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.dossiermd.data.HistogramBin
import com.dossiermd.data.HourStat
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.RangePercentagesOut
import com.dossiermd.data.SeriesSummaryOut
import com.dossiermd.data.WeekdayStat
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import kotlin.math.abs
import kotlin.math.roundToInt

/**
 * Per-metric analytics shown below the chart, rendered only from the server's complete window
 * summary. Twin of web lib/analytics.ts + components/MetricAnalyticsPanel.tsx — keep the
 * definitions in sync. (Glucose has its own richer GlucoseAnalyticsCard, rendered separately.)
 */
private fun quantile(sortedAsc: List<Double>, q: Double): Double {
    if (sortedAsc.isEmpty()) return 0.0
    val pos = (sortedAsc.size - 1) * q
    val base = pos.toInt()
    val rest = pos - base
    return if (base + 1 < sortedAsc.size) sortedAsc[base] + rest * (sortedAsc[base + 1] - sortedAsc[base])
    else sortedAsc[base]
}

/** The one line a SPARSE panel shows where the statistics would be. TWIN: iOS `sparseStatsHint`. */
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
 * `fencesFromQuartiles`, `extremeReadings`, `offAxisCaption`) — keep the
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
    return ExtremeReadings(low, high, below, above, inliers.first(), inliers.last())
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

/** Part-of-day bars from the summary's per-hour means, weighted by each hour's count: an hour holding
 *  288 CGM readings must not count the same as one holding 1. TWIN: web/iOS `partOfDayFromSummary`. */
internal fun partOfDayFromSummary(byHour: List<HourStat>): List<Bucket> {
    val sums = DoubleArray(4)
    val counts = IntArray(4)
    byHour.forEach { h ->
        val b = minOf(3, h.hour / 6)
        sums[b] += h.mean * h.n
        counts[b] += h.n
    }
    return PART_OF_DAY.mapIndexed { i, l -> Bucket(l, if (counts[i] > 0) sums[i] / counts[i] else 0.0, counts[i]) }
}

/** Weekday bars (Mon→Sun) from the summary, whose `weekday` 0 is Monday. TWIN: web/iOS `weekdayFromSummary`. */
internal fun weekdayFromSummary(byWeekday: List<WeekdayStat>): List<Bucket> {
    val byIdx = byWeekday.associateBy { it.weekday }
    return WEEKDAYS.mapIndexed { i, l -> Bucket(l, byIdx[i]?.mean ?: 0.0, byIdx[i]?.n ?: 0) }
}

// Locale.ROOT: this copy is twinned byte-for-byte with iOS/web, which always print "." — a German
// phone read "Systolic 92,5–120" beside the chart's "92.5–120".
private fun n(v: Double, dp: Int = 1): String =
    groupThousands(if (v == v.toLong().toDouble()) v.toLong().toString() else String.format(java.util.Locale.ROOT, "%.${dp}f", v))

/** A figure the summary may not carry. */
private fun figure(v: Double?, dp: Int = 1): String = v?.let { n(it, dp) } ?: "—"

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
        StatusTag(
            if (dir == "steady") "Steady" else "$arrow $value",
            semanticTone(tone),
            preserveCase = dir != "steady",
        )
    }
}

/** The one figure that sums the window up, large, with its unit small beside it. TWIN: web `LeadFigure`, iOS `LeadFigure`. */
@Composable
private fun LeadFigure(label: String, value: String) {
    val unitAt = value.indexOf(' ').takeIf { it > 0 } ?: value.length
    Column(Modifier.fillMaxWidth().semantics(mergeDescendants = true) {}, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        MutedText(label)
        Text(
            androidx.compose.ui.text.buildAnnotatedString {
                append(value)
                addStyle(MaterialTheme.typography.bodyMedium.toSpanStyle().copy(color = MaterialTheme.colorScheme.onSurfaceVariant), unitAt, value.length)
            },
            style = MaterialTheme.typography.headlineLarge,
            fontWeight = FontWeight.Medium,
        )
    }
}

/** Figures one under the other, name left and value right, so they line up at every text size and
 *  whatever their length ("118/72–132/88 mmHg"). TWIN: web `FigureRows`, iOS `FigureRows`. */
@Composable
private fun FigureRows(rows: List<Pair<String, String>>) {
    Column(Modifier.fillMaxWidth()) {
        rows.forEachIndexed { i, (label, value) ->
            if (i > 0) androidx.compose.material3.HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            Row(
                Modifier.fillMaxWidth().padding(vertical = 10.dp).semantics(mergeDescendants = true) {},
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
            ) {
                Text(label, Modifier.weight(1f, fill = false).padding(end = 16.dp), style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                Text(value, Modifier.weight(1.2f, fill = false), style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.SemiBold,
                    textAlign = androidx.compose.ui.text.style.TextAlign.End)
            }
        }
    }
}

/** The panel's figures: the one that leads, and the rest in reading order. A figure stands once: "Latest"
 *  and "Range" cover what an insight would repeat. TWIN: web `panelFigures`, iOS `panelFigures`. */
internal fun panelFigures(
    metric: String, s: SeriesSummaryOut, unit: String?, cumulative: Boolean, sparse: Boolean, minor: Boolean,
): Pair<Pair<String, String>?, List<Pair<String, String>>> {
    val u = unit?.takeIf { it.isNotEmpty() }?.let { " $it" } ?: ""
    if (cumulative) {
        val daily = s.daily_totals ?: return null to emptyList()
        return ("Daily average" to "${n(daily.mean, 0)}$u") to
            listOf("Best day" to "${n(daily.max, 0)}$u", "Total" to "${n(daily.total, 0)}$u")
    }
    val insights = metricInsightTiles(metric, s, unit, sparse, minor)
    if (metric == "blood_pressure") return insights.firstOrNull() to insights.drop(1) + bpKeyFigureTiles(s, unit)
    return ("Average" to (s.mean?.let { "${n(it)}$u" } ?: "—")) to insights + listOf(
        "Latest" to (s.latest?.let { "${n(it.value, if (metric == "inr") 2 else 1)}$u" } ?: "—"),
        "Range" to "${figure(s.min)}–${figure(s.max)}$u",
    )
}

/** The panel's count line: readings, or logged days for a cumulative metric. TWIN: web
 *  MetricAnalyticsPanel, iOS `analyticsCountLine`. */
internal fun analyticsCountLine(s: SeriesSummaryOut, cumulative: Boolean): String {
    val count = if (cumulative) s.daily_totals?.days_logged ?: 0 else s.n
    return "${groupThousands(count.toString())} ${if (cumulative) "day" else "reading"}${if (count == 1) "" else "s"}"
}

/** Says that one typo (260 kg among 82s) is dragging the plain average, or null. Full tier,
 *  single-value series only. TWIN: web MetricAnalyticsPanel `extremeNote`, iOS `extremeAverageNote`. */
internal fun extremeAverageNote(s: SeriesSummaryOut, unit: String?): String? {
    val median = s.median ?: return null
    val (low, high) = fencesFromQuartiles(s.p25 ?: return null, s.p75 ?: return null, median) ?: return null
    val mean = s.mean ?: return null
    if ((s.max ?: return null) <= high && (s.min ?: return null) >= low) return null
    val u = unit?.takeIf { it.isNotEmpty() }?.let { " $it" }.orEmpty()
    return "Extreme readings pull this average ${if (mean < median) "down" else "up"}. The median, ${n(median)}$u, is a steadier guide."
}

/** What the panel would say, before any of it is drawn. */
internal sealed class PanelContent {
    /** One reading or none: the headline and chart already say everything true. */
    object Nothing : PanelContent()
    data class Message(val lines: List<String>) : PanelContent()
    data class Figures(val summary: SeriesSummaryOut) : PanelContent()
}

/** Decides what a delivered summary can support. The server's `analytics_tier` gates the figures; no
 *  summary, or one that cannot be shown in [displayUnit], says so instead of a figure worked out on the
 *  phone. TWIN: web MetricAnalyticsPanel, iOS `analyticsPanelContent`. */
internal fun analyticsPanelContent(state: SummaryState, displayUnit: String?): PanelContent {
    val delivered = when (state) {
        is SummaryState.Ready -> state.summary
        is SummaryState.Unavailable -> return PanelContent.Message(listOf(state.message))
        is SummaryState.Unsupported -> return PanelContent.Message(listOf(state.message))
    }
    val s = (if (displayUnit == null) delivered else summaryForDisplay(delivered, displayUnit))
        ?: return PanelContent.Message(listOf(SUMMARY_UNAVAILABLE))
    if (s.n == 0 || s.unavailable_reason != null) {
        return if (s.excluded_unconvertible == 0 && s.unavailable_reason == null) PanelContent.Nothing
        else PanelContent.Message(listOfNotNull(SUMMARY_UNAVAILABLE, summaryExclusionNote(s)))
    }
    if (s.analytics_tier == "hidden") {
        return summaryExclusionNote(s)?.let { PanelContent.Message(listOf(it)) } ?: PanelContent.Nothing
    }
    return PanelContent.Figures(s)
}

/** TWIN: web/iOS, the same words on the panel and the glucose card. */
internal fun summaryExclusionNote(s: SeriesSummaryOut): String? =
    s.excluded_unconvertible.takeIf { it > 0 }?.let { "$it excluded from calculations — Unit needs review." }

/**
 * Below-the-chart analytics for a metric, rendered ONLY from the complete server summary for the exact
 * window on screen. Every figure, share, distribution, pattern and trend is the response's; nothing is
 * worked out from the chart's points, which may be thinned or bucketed. Bands and shares use the
 * response's server-resolved range, so an edge the server could not resolve gives no share at all.
 * TWIN: web MetricAnalyticsPanel, iOS MetricAnalyticsPanel.
 */
@Composable
fun MetricAnalyticsPanel(
    /** The scope-validated canonical summary ([summaryForScope]). */
    summaryState: SummaryState,
    metric: String,
    customMetric: String?,
    /** The unit the account reads this metric in; a custom series' own unit. */
    unit: String?,
    cumulative: Boolean,
    // Optional: the population-percentile block, for metrics with a reference table AND a known age + sex.
    sex: String? = null,
    ageYears: Int? = null,
    // Opens the person's Growth screen, when reachable: a known child's BMI note links there
    // instead of an adult category. TWIN: web `growthHref`, iOS `onOpenGrowth`.
    onOpenGrowth: (() -> Unit)? = null,
    // [minorIfRead]: unless false, no adult category, "Below 130/80" share or adult percentile. TWIN: iOS.
    minor: Boolean? = false,
    // Reads the summary again, offered when it could not be read.
    onRetry: (() -> Unit)? = null,
) {
    val s = when (val content = analyticsPanelContent(summaryState, unit)) {
        PanelContent.Nothing -> return
        is PanelContent.Message -> {
            Column(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) { content.lines.forEach { MutedText(it) } }
            if (summaryState is SummaryState.Unavailable && onRetry != null) SummaryRetryButton(onRetry)
            return
        }
        is PanelContent.Figures -> content.summary
    }
    val sparse = s.analytics_tier != "full"
    val band = drawableBand(s.resolved_range)
    // Every BP trend / "more statistics" figure is computed over the systolic value — say so.
    val isBp = metric == "blood_pressure"
    val v2 = s.value2.takeIf { isBp }
    val u = unit?.takeIf { it.isNotEmpty() }?.let { " $it" } ?: ""
    val daily = s.daily_totals.takeIf { cumulative }
    val of = if (u.isEmpty()) "" else " ($unit)"
    val trend = s.trend.takeUnless { sparse }

    SectionCard("Analytics", action = { MutedText(analyticsCountLine(s, cumulative)) }) {
        summaryExclusionNote(s)?.let { MutedText(it) }

        val (lead, rows) = panelFigures(metric, s, unit, cumulative, sparse, minor != false)
        lead?.let { LeadFigure(it.first, it.second) }
        if (!cumulative && !isBp && !sparse) extremeAverageNote(s, unit)?.let { MutedText(it) }
        if (trend != null && !cumulative) {
            // Coloured by whether the move is in the metric's GOOD direction.
            val dir = when {
                abs(trend.delta) < 1e-9 -> "steady"
                trend.delta > 0 -> "up"
                else -> "down"
            }
            TrendPillRow(dir, trendTone(metricGoodDirection(metric, customMetric), dir), "${n(abs(trend.delta))}$u",
                if (isBp) "Recent trend (systolic)" else "Recent trend")
        }
        FigureRows(rows)
        // A known child's BMI: the Growth note stands where the adult category would be.
        if (metric == "bmi" && s.latest != null && minor == true) BmiChildNote(onOpenGrowth)

        // A sparse window stops at its key figures: a share, median or distribution of 2–4 readings
        // is noise. Say what unlocks the rest instead.
        if (sparse) {
            MutedText(sparseStatsHint(cumulative))
            return@SectionCard
        }

        // Blood pressure is judged against BOTH bands — a reading is out if either value is — and
        // the caption names them, so the share can't be read as systolic-only.
        s.percentages?.let {
            RangeBar(
                it, summaryMethodLabel(s.range_method) ?: SUMMARY_SHARE_OF_READINGS,
                caption = if (isBp) bpRangeCaption(band.low, band.high, band.value2Low, band.value2High, unit) else null,
            )
        }

        // Progressive disclosure: the statistician's detail, hidden until asked for. For blood
        // pressure these are systolic, and the labels say so.
        if (!cumulative) {
            ExpandSection("More statistics", alignStart = true) {
                val sfx = if (isBp) " (systolic)" else ""
                val mean = s.mean
                val sd = s.sd
                FigureRows(
                    listOfNotNull(
                        "Median$sfx" to "${figure(s.median)}$u",
                        "Middle 50%$sfx" to "${figure(s.p25)}–${figure(s.p75)}$u",
                        "Spread (SD)$sfx" to "±${figure(sd)}$u",
                        if (sd != null && mean != null && mean != 0.0 && !isIntervalScale(metric, s.unit)) {
                            "Consistency (CV)$sfx" to "${n(sd / abs(mean) * 100, 0)}%"
                        } else null,
                    ),
                )
            }
        }

        // Progressive disclosure: distribution, timing patterns, population context.
        if (cumulative) PatternBars("Average by weekday$of", weekdayFromSummary(daily?.by_weekday.orEmpty()))
        ExpandSection(if (cumulative) "Distribution" else "Distribution & patterns", alignStart = true) {
            if (v2 != null) {
                // Paired: each half gets its own titled chart; the diastolic one shades its own band.
                HistogramView(s.histogram, s.n, band.low, band.high, unit, "Systolic distribution")
                HistogramView(v2.histogram, v2.n, band.value2Low, band.value2High, unit, "Diastolic distribution")
                PatternBars("Systolic by time of day$of", partOfDayFromSummary(s.by_hour))
                PatternBars("Diastolic by time of day$of", partOfDayFromSummary(v2.by_hour))
                PatternBars("Systolic by weekday$of", weekdayFromSummary(s.by_weekday))
                PatternBars("Diastolic by weekday$of", weekdayFromSummary(v2.by_weekday))
            } else if (cumulative) {
                HistogramView(daily?.histogram.orEmpty(), daily?.days_logged ?: 0, band.low, band.high, unit, noun = "days")
            } else {
                HistogramView(s.histogram, s.n, band.low, band.high, unit)
                PatternBars("By time of day$of", partOfDayFromSummary(s.by_hour))
                PatternBars("By weekday$of", weekdayFromSummary(s.by_weekday))
            }
            // The reference tables are adults' (18 and over).
            if (!cumulative && minor == false) PercentileInsight(metric, s, sex, ageYears)
        }
    }
}

/** One bar per time of day or weekday, each with its name and its value, so every one can be read. The
 *  title says what is measured and its unit. TWIN: web/iOS `PatternBars`. */
@Composable
private fun PatternBars(title: String, buckets: List<Bucket>) {
    val shown = buckets.filter { it.count > 0 }
    if (shown.size < 2) return
    val max = shown.maxOf { it.mean }.coerceAtLeast(1.0)
    val dp = if (max >= 100) 0 else 1
    val barColor = MaterialTheme.colorScheme.primary.copy(alpha = 0.6f)
    val style = MaterialTheme.typography.bodySmall
    val measurer = androidx.compose.ui.text.rememberTextMeasurer()
    val density = androidx.compose.ui.platform.LocalDensity.current
    fun widest(words: List<String>) = with(density) { words.maxOf { measurer.measure(it, style).size.width }.toDp() + 1.dp }
    val names = widest(shown.map { it.label })
    val values = widest(shown.map { n(it.mean, dp) })
    Column(Modifier.fillMaxWidth().padding(top = 4.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        MutedText(title)
        shown.forEach { b ->
            Row(Modifier.fillMaxWidth().semantics(mergeDescendants = true) {}, verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(b.label, Modifier.width(names), style = style, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1)
                androidx.compose.foundation.layout.Box(Modifier.weight(1f)) {
                    androidx.compose.foundation.layout.Box(
                        Modifier.fillMaxWidth((b.mean / max).toFloat().coerceIn(0f, 1f)).height(12.dp)
                            .clip(androidx.compose.foundation.shape.RoundedCornerShape(topEnd = 4.dp, bottomEnd = 4.dp)).background(barColor),
                    )
                }
                Text(n(b.mean, dp), Modifier.width(values), style = style, maxLines = 1, textAlign = androidx.compose.ui.text.style.TextAlign.End)
            }
        }
    }
}

/**
 * Population-percentile block — where the person's median (typical) value sits against an
 * age/sex reference. Only shown for a metric with a reference table when age + sex are known.
 * Population context, not a diagnosis (the screen's shared MedicalDisclaimer covers it).
 * TWIN: web MetricAnalyticsPanel PercentileInsight.
 */
@Composable
private fun PercentileInsight(metric: String, s: SeriesSummaryOut, sex: String?, ageYears: Int?) {
    if (sex == null || ageYears == null) return
    val defs = percentileDefsFor(metric)
    if (defs.isEmpty()) return
    val who = "$ageYears-year-old ${if (sex == "male") "man" else "woman"}"
    val rows = defs.mapNotNull { def ->
        val typical = (if (def.component == "value2") s.value2?.median else s.median) ?: return@mapNotNull null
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

/** Horizontal stacked bar: the server's below / within / above shares of the resolved range. [title] is
 *  the response's own share method; [caption] names the bands when there are two (blood pressure). */
@Composable
private fun RangeBar(shares: RangePercentagesOut, title: String, caption: String? = null) {
    val below = shares.below.roundToInt()
    val within = shares.within.roundToInt()
    val above = shares.above.roundToInt()
    // Fills, so the tone tokens are used the way they are meant to be. Below and above are not
    // symmetric in meaning — below is steel because for most metrics low is unremarkable, and above
    // is ochre because it is the direction that gets looked at.
    val belowColor = toneColor(Tone.STEEL)
    val withinColor = toneColor(Tone.SAGE)
    val aboveColor = toneColor(Tone.OCHRE)
    Column(Modifier.fillMaxWidth().padding(top = 4.dp)) {
        MutedText(title)
        androidx.compose.foundation.layout.Row(
            Modifier.fillMaxWidth().height(12.dp)
                .clip(androidx.compose.foundation.shape.RoundedCornerShape(6.dp)),
        ) {
            if (below > 0) androidx.compose.foundation.layout.Box(Modifier.weight(below.toFloat()).fillMaxHeight().background(belowColor))
            if (within > 0) androidx.compose.foundation.layout.Box(Modifier.weight(within.toFloat()).fillMaxHeight().background(withinColor))
            if (above > 0) androidx.compose.foundation.layout.Box(Modifier.weight(above.toFloat()).fillMaxHeight().background(aboveColor))
        }
        MutedText("Below $below% · In range $within% · Above $above%")
        caption?.let { MutedText(it) }
    }
}

/** The server's value histogram over every reading, with the reference band highlighted. [title] names the series
 *  when a panel draws more than one ("Systolic distribution"), in the text alternative too. */
@Composable
private fun HistogramView(bins: List<HistogramBin>, total: Int, low: Double?, high: Double?, unit: String?, title: String = "Distribution", noun: String = "readings") {
    if (bins.size < 2) return
    val maxCount = bins.maxOf { it.count }.coerceAtLeast(1)
    val peak = bins.maxBy { it.count }
    val inBandColor = toneColor(Tone.SAGE)
    val outColor = MaterialTheme.colorScheme.primary.copy(alpha = 0.5f)
    val hasBand = low != null || high != null
    val unitSuffix = unit?.let { " ($it)" } ?: ""
    Column(Modifier.fillMaxWidth().padding(top = 4.dp)) {
        MutedText(title)
        androidx.compose.foundation.Canvas(
            Modifier.fillMaxWidth().height(72.dp).semantics {
                contentDescription =
                    "$title of $total $noun from ${n(bins.first().lo, 0)} to " +
                        "${n(bins.last().hi, 0)}$unitSuffix, most often around ${n(peak.lo, 0)}–${n(peak.hi, 0)}"
            },
        ) {
            val gap = 2f
            val bw = (size.width - gap * (bins.size - 1)) / bins.size
            bins.forEachIndexed { i, bin ->
                val h = size.height * (bin.count.toFloat() / maxCount)
                val inBand = (low == null || bin.hi >= low) && (high == null || bin.lo <= high)
                drawRect(
                    color = if (!hasBand) outColor else if (inBand) inBandColor else outColor.copy(alpha = 0.3f),
                    topLeft = androidx.compose.ui.geometry.Offset(i * (bw + gap), size.height - h),
                    size = androidx.compose.ui.geometry.Size(bw, h),
                )
            }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            MutedText(n(bins.first().lo, 0))
            MutedText("Value$unitSuffix · taller = more often")
            MutedText(n(bins.last().hi, 0))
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

/** Account day (YYYY-MM-DD) → value: mean of the day's readings, or the day's SUM for
 *  cumulative tallies. Twin: web `dailySeriesMap`. */
fun dailySeriesMap(series: List<MeasurementOut>, cumulative: Boolean): Map<String, Double> {
    val grouped = series.groupBy { accountDay(measuredMillis(it.measured_at)).toString() }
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


/** The paired Latest / Range tiles ("120/80 mmHg", "118/72–132/88 mmHg"); the average is the
 *  "Average BP" insight above them. Both halves of Latest are one reading's; the extremes are each
 *  component's own. TWIN: web MetricAnalyticsPanel, iOS `bpKeyFigureTiles`. */
internal fun bpKeyFigureTiles(s: SeriesSummaryOut, unit: String?): List<Pair<String, String>> {
    val u = unit?.takeIf { it.isNotEmpty() }?.let { " $it" } ?: ""
    return listOf(
        "Latest" to (s.latest?.let { "${n(it.value)}/${figure(it.value2)}$u" } ?: "—"),
        "Range" to "${figure(s.min)}/${figure(s.value2?.min)}–${figure(s.max)}/${figure(s.value2?.max)}$u",
    )
}

/**
 * The plain-language insight block's figures (label to value), from the summary only; empty renders
 * nothing. A [sparse] window keeps the categories, extremes and ratios but drops every share of
 * readings. No tile compares readings with a FIXED band: a share is the server's own, of the range it
 * resolved for this person. BP's stage line is a recorded exception (tracked as an issue).
 * TWIN: web MetricAnalyticsPanel `Insights`, iOS `metricInsightTiles`.
 */
internal fun metricInsightTiles(
    metric: String,
    s: SeriesSummaryOut,
    unit: String?,
    sparse: Boolean,
    // The BMI bands and blood pressure stages are adults': a minor gets no "Category" or "Below 130/80".
    minor: Boolean = false,
): List<Pair<String, String>> {
    val u = unit?.takeIf { it.isNotEmpty() }?.let { " $it" } ?: ""
    val latest = s.latest?.value
    val within = s.percentages?.within?.roundToInt().takeUnless { sparse }
    val band = drawableBand(s.resolved_range)
    return when (metric) {
        "blood_pressure" -> {
            // Whole mmHg, rounded half-up: a truncated 119.5 would read "119/79 Normal" for a mean of 120.
            val sys = s.mean?.roundToInt() ?: return emptyList()
            val dia = s.value2?.mean?.roundToInt()
            // The category needs the server's own window-mean verdict (enough paired readings), and the
            // server sends no share below the stages for someone under 18.
            val stages = s.bp_below_stage1.takeUnless { minor }
            val meanReady = s.verdicts.any { it.basis == "window_mean" }
            listOfNotNull(
                "Average BP" to "$sys/${dia ?: "—"}$u",
                if (dia != null && stages != null && meanReady) "Category" to bpCategory(sys, dia) else null,
                stages?.percentage?.takeUnless { sparse }?.let { "Below 130/80" to "${it.roundToInt()}%" },
            )
        }
        "weight" -> {
            val change = (s.last ?: return emptyList()) - (s.first ?: return emptyList())
            listOf("Net change" to "${if (change >= 0) "+" else ""}${n(change)}$u")
        }
        "bmi" -> listOfNotNull(latest?.let { bmiCategory(it, minor) }?.let { "Category" to it })
        // The average, the latest and the range say it all.
        "heart_rate", "temperature", "oxygen_saturation" -> emptyList()
        "peak_flow" -> {
            // Asthma action-plan zones are % of PERSONAL BEST over this window (no population
            // "normal" exists for peak flow).
            val best = s.max?.takeIf { it > 0 } ?: return emptyList()
            val pct = ((latest ?: return emptyList()) / best * 100).roundToInt()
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
        "inr" -> listOfNotNull(
            // Time in the server-resolved therapeutic range, by the response's own method.
            if (within != null && band.low != null && band.high != null) "In range (${fmtBand(band.low, band.high)})" to "$within%" else null,
        )
        // Custom metrics + presets without a bespoke block: the server's share of the person's own range.
        else -> if (within == null || band.low == null || band.high == null) emptyList()
            else listOf("Within your range (${fmtBand(band.low, band.high)})" to "$within%")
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
internal fun bmiCategory(bmi: Double, minor: Boolean = false): String? {
    if (minor) return null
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

internal fun whtrCategory(whtr: Double, minor: Boolean = false): String? = when {
    minor -> null
    whtr < 0.4 -> "Lean"
    whtr < 0.5 -> "Healthy"
    whtr < 0.6 -> "Increased risk"
    else -> "High risk"
}

internal fun whrCategory(whr: Double, sex: String?, minor: Boolean = false): String? {
    if (minor) return null
    val cutoff = if (sex == "female") 0.85 else 0.9
    return when {
        whr < cutoff -> "Healthy"
        whr < cutoff + 0.1 -> "Abdominal obesity"
        else -> "High risk"
    }
}

internal fun briCategory(bri: Double, minor: Boolean = false): String? = when {
    minor -> null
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
    // [minorIfRead]: every category here is an adult's, so none unless false.
    minor: Boolean? = false,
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

    // `cat` null = no adult category. A known child's BMI gets the Growth note, the shape figures one line below.
    data class Tile(val label: String, val value: Double, val cat: String?)
    val tiles = buildList {
        if (bmi != null) add(Tile("BMI", bmi, bmiCategory(bmi, minor != false)))
        if (whtr != null) add(Tile("Waist-to-height", whtr, whtrCategory(whtr, minor != false)))
        if (whr != null) add(Tile("Waist-to-hip", whr, whrCategory(whr, sex, minor != false)))
        if (bri != null) add(Tile("Body roundness", bri, briCategory(bri, minor != false)))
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
                Column(Modifier.widthIn(min = 120.dp).padding(vertical = 2.dp)) {
                    Text(
                        n(t.value, if (t.label == "BMI" || t.label == "Body roundness") 1 else 2),
                        style = MaterialTheme.typography.headlineSmall,
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                    )
                    MutedText(t.label)
                    if (t.cat == null) {
                        if (t.label == "BMI" && minor == true) BmiChildNote(onOpenGrowth)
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
        if (minor == true && tiles.any { it.label != "BMI" }) MutedText(SHAPE_CHILD_NOTE)
        if (minor != true && (whtr == null || whr == null)) {
            MutedText(
                when {
                    waistCm == null -> "Log waist" + (if (hipCm == null) " and hip" else "") + " circumference for waist-based indices."
                    hipCm == null -> "Log hip circumference for waist-to-hip ratio."
                    else -> "Log height for waist-to-height ratio."
                },
            )
        }
    }
}

/** Fetched episode factors; custom scales have separate day maps. TWIN: iOS Analytics.swift. */
fun measurementDailyFactors(rows: List<MeasurementOut>): List<Pair<String,Map<String,Double>>> =
    rows.mapNotNull { measurementForComputation(it) }.groupBy { measurementComputationKey(it) }.map { (_,series) ->
        val first=series.first()
        val unitTag = first.unit?.takeIf { it.isNotBlank() }?.let { " ($it)" }.orEmpty()
        val label=seriesLabel(seriesKeyOf(first)) + if(first.metric_type == "other") unitTag else ""
        label to dailySeriesMap(series,isCumulativeMetric(first.metric_type,first.custom_metric))
    }
