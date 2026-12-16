package com.dossiermd.ui

import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.roundToInt
import kotlin.math.roundToLong

/**
 * Y-axis ticks for the shared measurement chart.
 *
 * The chart drew exactly three ticks at `max`, `(min+max)/2` and `min`, trimmed to one
 * decimal. Two things fall out of that: a step chart's axis reads "14304.4 steps" — a
 * fraction of a discrete thing — and a five-digit label runs back under the rotated Y-axis
 * title, because the left gutter is a fixed 46.dp regardless of how wide the labels are.
 *
 * So: put the ticks on the 1/2/5×10ⁿ ladder, respect the metric's precision, and let the
 * caller size its gutter from the labels it will actually draw.
 *
 * TWIN: web `web/src/lib/chartAxis.ts`, iOS `UI/ChartAxis.swift`. Keep the ladder, the
 * integer rule and the decimal rule identical or the same series is annotated differently
 * per platform.
 */

/** The "nice" step at or above [raw], on the 1/2/5×10ⁿ ladder. */
private fun niceStep(raw: Double): Double {
    if (raw <= 0.0 || !raw.isFinite()) return 1.0
    val mag = 10.0.pow(floor(log10(raw)))
    val norm = raw / mag
    val step = when {
        norm <= 1.0 -> 1.0
        norm <= 2.0 -> 2.0
        norm <= 5.0 -> 5.0
        else -> 10.0
    }
    return step * mag
}

/**
 * Tick values spanning [min, max] on round numbers.
 *
 * [integer] forces a whole-number step, so a count metric never gets a fractional tick.
 * A flat series (min == max) returns a single tick at its value; a range narrower than one
 * step falls back to the extremes so the axis stays readable.
 */
fun niceTicks(min: Double, max: Double, target: Int = 4, integer: Boolean = false): List<Double> {
    if (!min.isFinite() || !max.isFinite()) return emptyList()
    if (min == max) return listOf(min)
    val lo = min(min, max)
    val hi = max(min, max)

    var step = niceStep((hi - lo) / max(1, target - 1).toDouble())
    if (integer) step = max(1.0, step.roundToLong().toDouble())
    val first = ceil(lo / step) * step
    val out = mutableListOf<Double>()
    var i = 0
    // Re-derive from `first + step*i` rather than accumulating, so 0.1 steps don't drift.
    while (i < 64) {
        val v = first + step * i
        if (v > hi + step * 1e-9) break
        out.add(if (abs(v) < step * 1e-9) 0.0 else v)
        i++
    }
    return if (out.size < 2) listOf(lo, hi) else out
}

/** Decimal places a tick set needs so no two labels render identically. */
fun tickDecimals(ticks: List<Double>): Int {
    if (ticks.size < 2) return if (ticks.any { it != floor(it) }) 1 else 0
    val step = abs(ticks[1] - ticks[0])
    if (step == 0.0) return 0
    if (step == floor(step) && ticks.all { it == floor(it) }) return 0
    return min(4, max(0, ceil(-log10(step)).toInt() + 1))
}

/** Format a tick with thousands separators and the right precision. */
fun formatTick(value: Double, decimals: Int): String =
    String.format(java.util.Locale.getDefault(), "%,.${decimals}f", value)

/**
 * The left gutter (in dp) an axis needs so its widest tick label clears the rotated title.
 *
 * Approximates text width at the chart's 10sp label size (~0.62em per tabular digit), then
 * adds the title's own column and the gap the labels sit off the axis. Approximate is fine
 * and deliberate — too wide costs a few dp of plot, too narrow overlaps — so it rounds up.
 */
fun axisLeftPadDp(labels: List<String>, hasTitle: Boolean, minDp: Int = 28): Int {
    val widest = labels.maxOfOrNull { it.length } ?: 0
    val text = ceil(widest * 6.2).toInt()
    return max(minDp, text + 8 + if (hasTitle) 14 else 0)
}

/** True when every plotted value is a whole number — a count metric, so its ticks should be too. */
fun looksIntegral(values: List<Double>): Boolean =
    values.isNotEmpty() && values.all { it == floor(it) && abs(it) < Long.MAX_VALUE.toDouble() }

/** Convenience: the tick labels for a range, already formatted. */
fun tickLabels(min: Double, max: Double, integer: Boolean, format: ((Double) -> String)?): List<String> {
    val ticks = niceTicks(min, max, 5, integer)
    val decimals = tickDecimals(ticks)
    return ticks.map { format?.invoke(it) ?: formatTick(it, decimals) }
}

/** Rounds a value for display when no explicit formatter is supplied. */
fun roundForAxis(v: Double): Double = (v * 10).roundToInt() / 10.0
