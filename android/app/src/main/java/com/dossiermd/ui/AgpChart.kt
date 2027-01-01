package com.dossiermd.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.agpTargetBandFill
import kotlin.math.floor

/**
 * The ambulatory-glucose-profile (AGP) day overlay.
 *
 * TWIN: `web/src/components/AgpChart.tsx`. The slots are the server's own (`_agp_profile` in
 * `app/services/measurement_summary.py`), so the same fortnight reads the same on every platform.
 *
 * A CGM's chronological line is unreadable at any real width, and the daily *pattern* —
 * "my mornings run high" — is exactly what it hides. So collapse every day in the window
 * onto ONE 24-hour axis and draw the percentile envelope: the median inside a 25–75 band
 * inside a 5–95 band (Battelino 2019).
 *
 * Honesty rules, and they are why this is trustworthy:
 *  - A slot with too few readings or days is a GAP, never interpolated across. Missing data is
 *    information (the sensor was off), and a smooth line over it is a lie.
 *  - Readings that cover too little of the day draw no pattern at all ([agpPattern]).
 *  - The server computes it over EVERY reading in the window, in the person's own timezone.
 */
data class AgpSlot(
    val slot: Int,
    val fromMinute: Int,
    val toMinute: Int,
    val n: Int,
    /** Distinct account-zone dates with a reading in this slot. */
    val daysObserved: Int,
    val p5: Double,
    val p25: Double,
    val p50: Double,
    val p75: Double,
    val p95: Double,
)

/**
 * The server summary's wire profile as the renderer's slots. A slot missing any
 * percentile is a gap, never a forced value; no quantile is recomputed here.
 * TWIN: iOS UI/AgpChart.swift reads the wire `AgpSlot` directly; web passes it through.
 */
fun agpSlotsFromSummary(profile: List<com.dossiermd.data.AgpSlot>?): List<AgpSlot> =
    (profile ?: emptyList()).sortedBy { it.slot }.mapNotNull { w ->
        val p5 = w.p5 ?: return@mapNotNull null
        val p25 = w.p25 ?: return@mapNotNull null
        val p50 = w.p50 ?: return@mapNotNull null
        val p75 = w.p75 ?: return@mapNotNull null
        val p95 = w.p95 ?: return@mapNotNull null
        AgpSlot(w.slot, w.from_minute, w.to_minute, w.n, w.days_observed, p5, p25, p50, p75, p95)
    }

/** Shown in place of the daily glucose pattern. TWIN: web lib/agp.ts ↔ iOS UI/AgpChart.swift. */
internal const val AGP_NOT_ENOUGH =
    "Not enough readings across the day to show a daily pattern. This view works best with frequent readings " +
        "over several days. Your recorded readings are shown in the chart above."

/**
 * The slots the daily glucose pattern may draw, in slot order, or null when the readings cover too
 * little of the day to show one. A slot is usable with at least 3 readings on at least 3 different
 * days; usable slots must fill half the day, with 3 in a row somewhere. These say how much of the day
 * was recorded; they are not a clinical standard.
 * TWIN: web lib/agp.ts ↔ iOS UI/AgpChart.swift `agpPattern`; vectors in
 * tests/fixtures/measurement_summary_policy_v1.json "agp.coverage".
 */
internal fun agpPattern(profile: List<AgpSlot>, slots: Int = 48): List<AgpSlot>? {
    val usable = profile.filter { it.n >= 3 && it.daysObserved >= 3 }.sortedBy { it.slot }
    val threeInARow = usable.windowed(3).any { it[2].slot == it[0].slot + 2 }
    return usable.takeIf { it.size * 2 >= slots && threeInARow }
}

/** Split the profile into runs of consecutive slots, so a gap renders as a gap. */
internal fun agpRuns(profile: List<AgpSlot>): List<List<AgpSlot>> {
    val runs = mutableListOf<List<AgpSlot>>()
    var run = mutableListOf<AgpSlot>()
    var prev: Int? = null
    for (p in profile) {
        if (prev != null && p.slot != prev + 1) {
            if (run.isNotEmpty()) runs.add(run)
            run = mutableListOf()
        }
        run.add(p)
        prev = p.slot
    }
    if (run.isNotEmpty()) runs.add(run)
    return runs
}

/**
 * Where a run's outline is drawn, in minutes: each slot at its MIDPOINT, because the value describes
 * the whole slot, not its edge. A slot with no neighbour spans its own width instead: one point draws
 * nothing, and someone testing at fixed times of day would see an empty chart.
 * TWIN: web components/AgpChart.tsx ↔ iOS UI/AgpChart.swift `agpRunPoints`.
 */
internal fun agpRunPoints(run: List<AgpSlot>): List<Pair<AgpSlot, Float>> =
    if (run.size == 1) {
        listOf(run[0] to run[0].fromMinute.toFloat(), run[0] to run[0].toMinute.toFloat())
    } else {
        run.map { it to (it.fromMinute + it.toMinute) / 2f }
    }

/** The Y-axis title. TWIN: web components/AgpChart.tsx ↔ iOS UI/AgpChart.swift `agpYAxisTitle`. */
fun agpYAxisTitle(unit: String?): String = unit?.trim()?.takeIf { it.isNotEmpty() }?.let { "Glucose ($it)" } ?: "Glucose"

@Composable
fun AgpChart(
    profile: List<AgpSlot>,
    unit: String? = null,
    low: Double? = null,
    high: Double? = null,
    label: String = "Daily pattern",
) {
    val pattern = agpPattern(profile)
    if (pattern == null) {
        MutedText(AGP_NOT_ENOUGH)
        return
    }

    val primary = MaterialTheme.colorScheme.primary
    val onSurface = MaterialTheme.colorScheme.onSurfaceVariant

    var minV = pattern.minOf { it.p5 }
    var maxV = pattern.maxOf { it.p95 }
    if (low != null) minV = minOf(minV, low)
    if (high != null) maxV = maxOf(maxV, high)
    if (minV == maxV) {
        minV -= 1.0
        maxV += 1.0
    }
    val pad = (maxV - minV) * 0.08
    minV -= pad
    maxV += pad

    val medians = pattern.map { it.p50 }
    val peak = pattern[medians.indexOf(medians.max())]
    val u = if (unit.isNullOrBlank()) "" else " $unit"
    val peakHour = fmtTime(java.time.LocalTime.MIDNIGHT.plusMinutes(peak.fromMinute.toLong()))
    val desc = "$label: every day in this window overlaid on one 24-hour clock. " +
        "Median ${fmtAgp(medians.min())}$u to ${fmtAgp(medians.max())}$u, " +
        "highest around $peakHour."

    Column(Modifier.fillMaxWidth()) {
        MutedText(label)
        Spacer(Modifier.height(4.dp))
        // The in-target band, shaded behind the day overlay. Read here because a Canvas draw
        // scope is not composable; sage, from a token, rather than a hard-coded green.
        val targetBand = agpTargetBandFill()
        Canvas(
            modifier = Modifier
                .fillMaxWidth()
                .height(150.dp)
                .semantics { contentDescription = desc },
        ) {
            val padLeft = AGP_PAD
            val padRight = AGP_PAD
            val padTop = AGP_PAD
            val padBottom = AGP_PAD
            val plotW = size.width - padLeft - padRight
            val plotH = size.height - padTop - padBottom
            fun x(minute: Float) = padLeft + (minute / 1440f) * plotW
            fun y(v: Double) = padTop + (1f - ((v - minV) / (maxV - minV)).toFloat()) * plotH

            if (low != null && high != null) {
                val top = y(high)
                drawRect(
                    color = targetBand,
                    topLeft = Offset(padLeft, top),
                    size = Size(plotW, maxOf(0f, y(low) - top)),
                )
            }

            for (run in agpRuns(pattern)) {
                val points = agpRunPoints(run)
                drawAgpBand(points, ::x, ::y, { it.p5 }, { it.p95 }, primary.copy(alpha = 0.12f))
                drawAgpBand(points, ::x, ::y, { it.p25 }, { it.p75 }, primary.copy(alpha = 0.28f))
                val line = Path()
                points.forEachIndexed { i, (p, minute) ->
                    if (i == 0) line.moveTo(x(minute), y(p.p50)) else line.lineTo(x(minute), y(p.p50))
                }
                drawPath(line, color = primary, style = Stroke(width = 3f))
            }

            drawLine(
                color = onSurface.copy(alpha = 0.35f),
                start = Offset(padLeft, padTop + plotH),
                end = Offset(padLeft + plotW, padTop + plotH),
                strokeWidth = 1f,
            )
        }
        Spacer(Modifier.height(2.dp))
        // Both axes are labelled — the binding chart convention (root CLAUDE.md).
        AgpClockAxis(onSurface)
        // Two titled axes as their own text nodes, then the drawn extent.
        Text(text = "Time of day", style = MaterialTheme.typography.labelSmall, color = onSurface)
        Text(text = agpYAxisTitle(unit), style = MaterialTheme.typography.labelSmall, color = onSurface)
        Text(
            text = "${fmtAgp(minV)}–${fmtAgp(maxV)}${u}".trim(),
            style = MaterialTheme.typography.labelSmall,
            color = onSurface,
        )
        Spacer(Modifier.height(2.dp))
        ColourKey(listOfNotNull(
            primary to "Median",
            // As drawn: the middle half lies over the 5–95% band.
            primary.copy(alpha = 0.37f) to "Middle 50%",
            primary.copy(alpha = 0.12f) to "5–95% of readings",
            (targetBand to "Target range").takeIf { low != null && high != null },
        ))
        MutedText("Every day in this window on one clock. Gaps are times with too few readings.")
    }
}

/** The clock under the plot, each time centred on its own hour. Where five times have no room, the
 *  quarter hours of the day give way. TWIN: iOS `AgpClockAxis`. */
@Composable
private fun AgpClockAxis(color: Color) {
    val minutes = listOf(0, 360, 720, 1080, 1440)
    androidx.compose.ui.layout.Layout(
        content = {
            minutes.forEach {
                Text(fmtTime(java.time.LocalTime.MIDNIGHT.plusMinutes(it.toLong())), style = MaterialTheme.typography.labelSmall, color = color, softWrap = false, maxLines = 1)
            }
        },
        modifier = Modifier.fillMaxWidth(),
    ) { measurables, constraints ->
        val labels = measurables.map { it.measure(constraints.copy(minWidth = 0, minHeight = 0)) }
        val xs = labels.mapIndexed { i, label ->
            val centre = AGP_PAD + minutes[i] / 1440f * (constraints.maxWidth - 2 * AGP_PAD)
            (centre - label.width / 2f).toInt().coerceIn(0, (constraints.maxWidth - label.width).coerceAtLeast(0))
        }
        val fits = (1 until labels.size).all { xs[it - 1] + labels[it - 1].width + 4.dp.roundToPx() <= xs[it] }
        layout(constraints.maxWidth, labels.maxOf { it.height }) {
            labels.forEachIndexed { i, label -> if (fits || i % 2 == 0) label.placeRelative(xs[i], 0) }
        }
    }
}

/** The plot's own inset on every side, in pixels. */
private const val AGP_PAD = 8f

private fun DrawScope.drawAgpBand(
    points: List<Pair<AgpSlot, Float>>,
    x: (Float) -> Float,
    y: (Double) -> Float,
    lo: (AgpSlot) -> Double,
    hi: (AgpSlot) -> Double,
    color: Color,
) {
    val path = Path()
    points.forEachIndexed { i, (p, minute) ->
        if (i == 0) path.moveTo(x(minute), y(hi(p))) else path.lineTo(x(minute), y(hi(p)))
    }
    for ((p, minute) in points.asReversed()) path.lineTo(x(minute), y(lo(p)))
    path.close()
    drawPath(path, color = color)
}

private fun fmtAgp(v: Double): String =
    if (v == floor(v)) v.toInt().toString()
    else runCatching { String.format(java.util.Locale.ROOT, "%.1f", v) }.getOrElse { v.toString() }
