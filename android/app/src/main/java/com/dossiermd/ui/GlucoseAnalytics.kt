package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.data.MeasurementOut
import com.dossiermd.ui.theme.glucoseBandTone
import com.dossiermd.ui.theme.toneColor
import java.time.OffsetDateTime
import kotlin.math.sqrt

private data class GlucoseBand(
    val label: String,
    val color: Color,
    val weight: Float,
    val pct: Double,
)

/** The canonical glucose unit: what a card reads in when the account names no other. */
internal const val GLUCOSE_DISPLAY_UNIT = "mmol/L"

/**
 * Convert glucose rows into [unit], the account's, so its own cut-points ([glucoseEdges]) apply.
 *
 * `blood_glucose` is selectable in mmol/L or mg/dL (`Metrics.kt UNIT_OPTIONS`) and mg/dL is the
 * DEFAULT for an imperial account (`IMPERIAL_DEFAULT_UNIT`), while the server canonicalises only
 * the unit's SPELLING and stores the value exactly as entered. Classifying a raw mg/dL value
 * against mmol/L cut-points put every reading in the top band — "Very high: 100%", a ~57% GMI and
 * an AGP target band far below the plot.
 *
 * Current ready canonical receipts are the numeric authority. Original value/unit stay in
 * details; missing receipts and unsupported samples are excluded before any denominator.
 *
 * A reading entered exactly on a cut-point can come back beside it (70 mg/dL as 69.99999999999999),
 * so an exact canonical match is given the cut-point itself. TWIN: Python `_points_in_unit`.
 */
internal fun normaliseGlucoseRows(rows: List<MeasurementOut>, unit: String = GLUCOSE_DISPLAY_UNIT): List<MeasurementOut> {
    val edges = glucoseEdges(unit).associateBy { metricValueOrNull("blood_glucose", it, unit, GLUCOSE_DISPLAY_UNIT) }
    return rows.mapNotNull { row ->
        measurementForDisplay(row, unit)?.let { it.copy(value = edges[row.canonical_value] ?: it.value) }
    }
}

// Literal consensus conventions; never convert these edges with the value-conversion factor.
// TWIN: Python measurement_policy.py, web glucoseSummary.ts, iOS glucoseConsensusBands.
internal data class GlucoseConsensusBand(
    val key: String, val unit: String, val lo: Double?, val hi: Double?,
    val lo_inclusive: Boolean, val hi_inclusive: Boolean,
)

private val MMOL_EDGES = listOf(3.0, 3.9, 10.0, 13.9)
private val MGDL_EDGES = listOf(54.0, 70.0, 180.0, 250.0)

/** The cut-points of an account's glucose unit, which is one of these two. */
internal fun glucoseEdges(unit: String): List<Double> = if (unit == "mg/dL") MGDL_EDGES else MMOL_EDGES

internal fun glucoseConsensusBands(unit: String): List<GlucoseConsensusBand>? {
    val canonicalUnit = normaliseMeasurementUnit("blood_glucose", unit) ?: return null
    val edges = glucoseEdges(canonicalUnit)
    return listOf("very_low", "low", "target", "high", "very_high").mapIndexed { i, key ->
        GlucoseConsensusBand(key, canonicalUnit, edges.getOrNull(i - 1), edges.getOrNull(i),
            i == 1 || i == 2, i == 2 || i == 3)
    }
}

/** The five bands' names with their ranges in [unit], lowest first. TWIN: iOS `glucoseBandLabels`. */
internal fun glucoseBandLabels(unit: String): List<String> =
    if (unit == "mg/dL") {
        listOf("Very low (<54)", "Low (54–69)", "Target (70–180)", "High (181–250)", "Very high (>250)")
    } else {
        listOf("Very low (<3.0)", "Low (3.0–3.8)", "Target (3.9–10.0)", "High (10.1–13.9)", "Very high (>13.9)")
    }

// TWIN: iOS glucoseBandIndex; measurement_summary_policy_v1.json consensus flags.
internal fun glucoseBandIndex(v: Double, unit: String = GLUCOSE_DISPLAY_UNIT): Int {
    val edges = glucoseEdges(unit)
    return when {
        v < edges[0] -> 0
        v < edges[1] -> 1
        v <= edges[2] -> 2
        v <= edges[3] -> 3
        else -> 4
    }
}

internal fun glucoseBandCounts(values: List<Double>, unit: String = GLUCOSE_DISPLAY_UNIT): IntArray =
    IntArray(5).also { counts -> values.forEach { counts[glucoseBandIndex(it, unit)]++ } }

/**
 * Time-weighted time-in-range, ported from the web `timeWeightedTir`.
 * Returns per-band fraction of total weighted time, or null when there
 * isn't enough data to compute (caller falls back to count-based).
 */
internal fun timeWeightedTir(filtered: List<MeasurementOut>, unit: String = GLUCOSE_DISPLAY_UNIT): DoubleArray? {
    val pts: List<Pair<Long, Double>> = filtered
        .mapNotNull { m ->
            runCatching {
                OffsetDateTime.parse(m.measured_at).toInstant().toEpochMilli()
            }.getOrNull()?.let { it to m.value }
        }
        .sortedBy { it.first }

    if (pts.size < 2) return null

    // Internal band boundaries (band 0 lower = -inf, band 4 upper = +inf).
    val boundaries = glucoseEdges(unit)
    val maxGapMs = 30L * 60L * 1000L
    val weightedMs = DoubleArray(5)

    for (i in 0 until pts.size - 1) {
        val (tA, vA) = pts[i]
        val (tB, vB) = pts[i + 1]
        val dt = minOf(tB - tA, maxGapMs)
        if (dt <= 0) continue

        if (vA == vB) {
            weightedMs[glucoseBandIndex(vA, unit)] += dt.toDouble()
        } else {
            val lo = minOf(vA, vB)
            val hi = maxOf(vA, vB)
            val span = hi - lo
            for (k in 0 until 5) {
                val bandLo = if (k == 0) Double.NEGATIVE_INFINITY else boundaries[k - 1]
                val bandHi = if (k == 4) Double.POSITIVE_INFINITY else boundaries[k]
                val overlap = maxOf(0.0, minOf(hi, bandHi) - maxOf(lo, bandLo))
                if (overlap > 0.0) {
                    weightedMs[k] += dt.toDouble() * overlap / span
                }
            }
        }
    }

    val totalMs = weightedMs.sum()
    if (totalMs <= 0.0) return null
    return DoubleArray(5) { weightedMs[it] / totalMs }
}

private fun fmt(value: Double, decimals: Int = 1): String {
    return runCatching { String.format("%.${decimals}f", value) }.getOrElse { value.toString() }
}

/**
 * Time-in-range, GMI and CV over glucose readings. **Pinned to RAW readings over a bounded
 * window**: time-weighted TIR integrates BETWEEN consecutive readings, so it cannot be derived
 * from any aggregate — never pass this rollup buckets (their means would read as a fake, far
 * tighter distribution). Callers bound the fetch (see MeasurementsScreen) and pass [windowNote]
 * so the card says which window it covers. [unit] is the account's glucose unit; every figure,
 * band and the daily pattern read in it. TWIN: web GlucoseAnalytics / iOS GlucoseAnalyticsCard.
 */
@Composable
fun GlucoseAnalyticsCard(points: List<MeasurementOut>, unit: String, windowNote: String? = null, controlledWindow: TimeRangeSel? = null, onWindow: ((TimeRangeSel) -> Unit)? = null) {
    // [onWindow]: the caller reads each window itself, so the choice stays on screen without readings.
    if (points.isEmpty() && onWindow == null) return

    var range by remember { mutableStateOf(TimeRangeSel(preset = "14d")) }

    // Every threshold, tile label and AGP band below is a literal in the account's unit, so the rows
    // are normalised into it once here — see normaliseGlucoseRows for why this is essential rather
    // than tidiness.
    val window = if (controlledWindow == null) editableMeasurementWindow(range) else null
    val filtered = normaliseGlucoseRows(if (controlledWindow != null) points else points.filter { window != null && measurementContains(it.measured_at, window) }, unit)

    SectionCard(title = "Glucose analytics") {
        if (controlledWindow == null) TimeRangeChips(value = range, onChange = { range = it })
        else if (onWindow != null) TimeRangeChips(value = controlledWindow, onChange = onWindow)
        windowNote?.let { MutedText(it) }

        Spacer(Modifier.height(12.dp))

        val originals=if(controlledWindow != null) points else points.filter { window != null && measurementContains(it.measured_at, window) }
        val excluded=originals.size-filtered.size
        MutedText("${filtered.size} included · $excluded excluded from calculations")
        if (filtered.isEmpty()) {
            MutedText(when {
                controlledWindow == null && window == null -> "Choose valid measurement dates."
                originals.isEmpty() -> "No readings in this range."
                else -> "Glucose analytics unavailable — Unit needs review — excluded from calculations"
            })
            return@SectionCard
        }

        val values = filtered.map { it.value }
        val total = values.size

        // Per-band weights (stacked-bar) and percentages: time-weighted when we
        // have enough data, otherwise fall back to count-based.
        val timeWeighted = timeWeightedTir(filtered, unit)
        val weights: FloatArray
        val pcts: DoubleArray
        if (timeWeighted != null) {
            weights = FloatArray(5) { timeWeighted[it].toFloat() }
            pcts = DoubleArray(5) { timeWeighted[it] * 100.0 }
        } else {
            val counts = glucoseBandCounts(values, unit)
            weights = FloatArray(5) { counts[it].toFloat() }
            pcts = DoubleArray(5) { if (total > 0) counts[it] * 100.0 / total else 0.0 }
        }

        // Band fills from tokens, not five hard-coded Material reds and ambers that stayed
        // saturated on a dark card. Clay at both ends, ochre either side of target, sage in range —
        // the bar is stacked in value order, so position says which side of target a band is on and
        // the tone says only how far from it. Every band is labelled with its range as well.
        val bands = glucoseBandLabels(unit).mapIndexed { i, label ->
            GlucoseBand(label, toneColor(glucoseBandTone(i)), weights[i], pcts[i])
        }

        // Stacked bar
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .height(24.dp)
                .clip(RoundedCornerShape(6.dp)),
        ) {
            bands.forEach { band ->
                if (band.weight > 0f) {
                    Box(
                        modifier = Modifier
                            .weight(band.weight)
                            .fillMaxHeight()
                            .background(band.color),
                    )
                }
            }
        }

        Spacer(Modifier.height(6.dp))
        MutedText("% of time in range")

        Spacer(Modifier.height(10.dp))

        // Legend
        Column {
            bands.forEach { band ->
                val pct = band.pct
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(vertical = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Box(
                        modifier = Modifier
                            .size(12.dp)
                            .clip(RoundedCornerShape(3.dp))
                            .background(band.color),
                    )
                    Spacer(Modifier.width(8.dp))
                    Text(
                        text = band.label,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        text = "${fmt(pct, 1)}%",
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                }
            }
        }

        Spacer(Modifier.height(14.dp))

        // Stats
        val mean = values.average()
        val minV = values.min()
        val maxV = values.max()
        val variance = if (values.size > 1) {
            values.sumOf { (it - mean) * (it - mean) } / values.size
        } else 0.0
        val sd = sqrt(variance)
        val cv = if (mean != 0.0) sd / mean * 100.0 else 0.0
        val meanMgdl = if (unit == "mg/dL") mean else mean * 18.0182
        val gmi = 3.31 + 0.02392 * meanMgdl

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            StatTile("Average", "${fmt(mean)} $unit", Modifier.weight(1f))
            StatTile("Min", fmt(minV), Modifier.weight(1f))
            StatTile("Max", fmt(maxV), Modifier.weight(1f))
        }

        Spacer(Modifier.height(8.dp))

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            StatTile("GMI", "${fmt(gmi)}%", Modifier.weight(1f))
            StatTile("CV", "${fmt(cv)}%", Modifier.weight(1f))
            StatTile("Readings", total.toString(), Modifier.weight(1f))
        }

        Spacer(Modifier.height(14.dp))

        // The day overlay — the readable view of a dense CGM trace, and the one that shows the
        // daily pattern a chronological line hides. Computed from
        // `filtered`, the same raw readings the time-in-range bar above uses, never a decimated
        // payload. Half-hour slots: fine enough to show a meal excursion, coarse enough that
        // each slot still holds several readings per day.
        AgpChart(
            profile = agpProfile(filtered, slots = 48),
            unit = unit,
            low = glucoseEdges(unit)[1],
            high = glucoseEdges(unit)[2],
        )

        MedicalDisclaimer(
            "Time-in-range and GMI/eA1c are computed from your readings — informational only, " +
                "not medical advice or a diagnosis.",
        )
    }
}

@Composable
private fun StatTile(label: String, value: String, modifier: Modifier = Modifier) {
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(8.dp))
            .background(MaterialTheme.colorScheme.surfaceVariant)
            .padding(horizontal = 10.dp, vertical = 8.dp),
    ) {
        Text(
            text = label,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Spacer(Modifier.height(2.dp))
        Text(
            text = value,
            fontSize = 16.sp,
            fontWeight = FontWeight.SemiBold,
            color = MaterialTheme.colorScheme.onSurface,
        )
    }
}
