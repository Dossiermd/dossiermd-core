package com.dossiermd.widget

/**
 * The maths behind the widget charts — rings, gauges, sparklines and their reference bands.
 *
 * Deliberately free of Android so it is unit-tested (`app/src/test/.../WidgetGeometryTest.kt`).
 * `WidgetGraphics.kt` owns the Canvas calls and is a thin shell over this; widget *rendering* is
 * device-only and unverifiable in CI, so anything that can be wrong arithmetically lives here.
 */

/** A point in bitmap pixel space, origin top-left. */
data class Pt(val x: Float, val y: Float)

/** The value window a chart is drawn against, after padding and band inclusion. */
data class Span(val min: Double, val max: Double) {
    val range: Double get() = (max - min).takeIf { it > 0.0 } ?: 1.0
}

/** Fraction of a full turn, clamped — a 130 %-of-goal day draws a full ring, never one and a bit. */
fun ringFraction(value: Number?, target: Number?): Float {
    val v = value?.toDouble() ?: return 0f
    val t = target?.toDouble() ?: return 0f
    if (t <= 0.0 || v <= 0.0) return 0f
    return (v / t).coerceIn(0.0, 1.0).toFloat()
}

/** Sweep in degrees for a ring drawn clockwise from 12 o'clock. */
fun ringSweepDegrees(fraction: Float): Float = 360f * fraction.coerceIn(0f, 1f)


/**
 * The value window a sparkline is drawn against.
 *
 * The reference band is folded in so it is always visible: a fortnight of readings that sit
 * entirely above the normal range must still show the band below them, or the chart silently
 * looks like a normal week. A flat series gets a synthetic ±1 window so it draws as a line through
 * the middle instead of dividing by zero.
 */
fun sparkSpan(values: List<Double>, bandLow: Double? = null, bandHigh: Double? = null): Span {
    val all = values + listOfNotNull(bandLow, bandHigh)
    if (all.isEmpty()) return Span(0.0, 1.0)
    var min = all.min()
    var max = all.max()
    if (max - min < 1e-9) {
        min -= 1.0
        max += 1.0
    }
    // A little headroom so the stroke isn't clipped by the frame at the extremes.
    val pad = (max - min) * 0.08
    return Span(min - pad, max + pad)
}

/** Map a series onto a w×h box (inset by [pad]), oldest at the left. */
fun sparkPoints(values: List<Double>, w: Float, h: Float, pad: Float, span: Span): List<Pt> {
    if (values.isEmpty()) return emptyList()
    val innerW = (w - pad * 2).coerceAtLeast(1f)
    val innerH = (h - pad * 2).coerceAtLeast(1f)
    if (values.size == 1) {
        return listOf(Pt(pad + innerW / 2f, pad + innerH / 2f))
    }
    val step = innerW / (values.size - 1)
    return values.mapIndexed { i, v ->
        val t = ((v - span.min) / span.range).coerceIn(0.0, 1.0)
        Pt(pad + step * i, pad + innerH - (innerH * t).toFloat())
    }
}

/** Top and bottom y of the shaded reference band, or null when the metric isn't banded. */
fun sparkBandRect(
    bandLow: Double?,
    bandHigh: Double?,
    h: Float,
    pad: Float,
    span: Span,
): Pair<Float, Float>? {
    if (bandLow == null || bandHigh == null || bandHigh <= bandLow) return null
    val innerH = (h - pad * 2).coerceAtLeast(1f)
    fun y(v: Double): Float {
        val t = ((v - span.min) / span.range).coerceIn(0.0, 1.0)
        return pad + innerH - (innerH * t).toFloat()
    }
    return y(bandHigh) to y(bandLow)
}

/**
 * Even segment boundaries for the design's dashed goal ring, as (startDeg, sweepDeg) pairs
 * covering a full turn. [filled] is how many leading segments are lit.
 */
fun goalRingSegments(count: Int, gapDegrees: Float = 5f): List<Pair<Float, Float>> {
    if (count <= 0) return emptyList()
    val each = 360f / count
    val sweep = (each - gapDegrees).coerceAtLeast(1f)
    return (0 until count).map { i -> (-90f + each * i) to sweep }
}

/** How many of [count] segments a fraction lights, rounding so 0 % lights none and 100 % all. */
fun litSegments(fraction: Float, count: Int): Int =
    Math.round(fraction.coerceIn(0f, 1f) * count).coerceIn(0, count)
