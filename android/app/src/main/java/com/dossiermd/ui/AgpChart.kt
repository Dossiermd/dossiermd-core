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
import com.dossiermd.data.MeasurementOut
import com.dossiermd.ui.theme.agpTargetBandFill
import java.time.OffsetDateTime
import java.time.ZoneId
import kotlin.math.ceil
import kotlin.math.floor

/**
 * The ambulatory-glucose-profile (AGP) day overlay.
 *
 * TWIN: `web/src/components/AgpChart.tsx` + the server's `_agp_profile`
 * (`app/services/measurement_summary.py`) — keep the slot maths and the percentile ladder
 * identical, or the same fortnight reads differently per platform.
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
 *  - It is computed over EVERY reading in the window, never a decimated payload —
 *    which is why the caller passes the same raw list the time-in-range card uses.
 *  - Slots are cut in the person's own timezone; "time of day" means nothing otherwise.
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

/** Linear-interpolation quantile over a pre-sorted list. Twin of the server's `_quantile`. */
internal fun agpQuantile(sorted: List<Double>, q: Double): Double? {
    if (sorted.isEmpty()) return null
    if (sorted.size == 1) return sorted[0]
    val pos = q * (sorted.size - 1)
    val lo = floor(pos).toInt()
    val hi = ceil(pos).toInt()
    if (lo == hi) return sorted[pos.toInt()]
    return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo)
}

/**
 * Collapse every day onto one 24-hour axis. Empty slots are OMITTED rather than
 * interpolated — see the class doc.
 */
fun agpProfile(
    points: List<MeasurementOut>,
    slots: Int = 48,
    zone: ZoneId = displayZone(),
): List<AgpSlot> {
    if (slots < 1) return emptyList()
    val width = 1440.0 / slots
    val buckets = HashMap<Int, MutableList<Double>>()
    val days = HashMap<Int, MutableSet<java.time.LocalDate>>()
    for (m in points) {
        val local = runCatching {
            OffsetDateTime.parse(m.measured_at).atZoneSameInstant(zone)
        }.getOrNull() ?: continue
        val minute = local.hour * 60 + local.minute
        val slot = minOf(slots - 1, (minute / width).toInt())
        buckets.getOrPut(slot) { mutableListOf() }.add(m.value)
        days.getOrPut(slot) { mutableSetOf() }.add(local.toLocalDate())
    }
    return buckets.keys.sorted().map { slot ->
        val vals = buckets.getValue(slot).sorted()
        AgpSlot(
            slot = slot,
            fromMinute = (slot * width).toInt(),
            toMinute = ((slot + 1) * width).toInt(),
            n = vals.size,
            daysObserved = days.getValue(slot).size,
            p5 = agpQuantile(vals, 0.05)!!,
            p25 = agpQuantile(vals, 0.25)!!,
            p50 = agpQuantile(vals, 0.50)!!,
            p75 = agpQuantile(vals, 0.75)!!,
            p95 = agpQuantile(vals, 0.95)!!,
        )
    }
}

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
            val padLeft = 8f
            val padRight = 8f
            val padTop = 8f
            val padBottom = 8f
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
        Text(
            text = listOf(0, 360, 720, 1080, 1440).joinToString("      ") { fmtTime(java.time.LocalTime.MIDNIGHT.plusMinutes(it.toLong())) },
            style = MaterialTheme.typography.labelSmall,
            color = onSurface,
        )
        // Two titled axes as their own text nodes, then the drawn extent.
        Text(text = "Time of day", style = MaterialTheme.typography.labelSmall, color = onSurface)
        Text(text = agpYAxisTitle(unit), style = MaterialTheme.typography.labelSmall, color = onSurface)
        Text(
            text = "${fmtAgp(minV)}–${fmtAgp(maxV)}${u}".trim(),
            style = MaterialTheme.typography.labelSmall,
            color = onSurface,
        )
        Spacer(Modifier.height(2.dp))
        MutedText(
            "Every day in this window on one clock — median line, with the middle 50% and " +
                "5–95% of readings shaded. Gaps are times with too few readings.",
        )
    }
}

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
    else runCatching { String.format("%.1f", v) }.getOrElse { v.toString() }
