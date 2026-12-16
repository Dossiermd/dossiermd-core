package com.dossiermd.widget

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF

/**
 * Bitmap renderers for the widget charts.
 *
 * Glance is RemoteViews underneath, so there is **no Canvas composable** — a ring, a gauge or a
 * sparkline has to be rasterised on the app side and handed over as an `ImageProvider`. That is
 * the whole reason this file exists; everything arithmetic lives in `WidgetGeometry.kt` where it
 * can be tested, and these functions stay thin enough to read in one pass.
 *
 * Keep the bitmaps small. RemoteViews has a hard transaction budget and a widget that exceeds it
 * fails to draw at all rather than degrading, so these are sized from the actual widget box (see
 * `px()` at the call sites) and never speculatively large.
 *
 * Text is deliberately NOT drawn into the bitmaps: it is composed on top as Glance `Text`, so it
 * honours the theme, the user's font scale and TalkBack. A number baked into a bitmap is invisible
 * to a screen reader.
 */

private fun bitmap(w: Int, h: Int): Pair<Bitmap, Canvas> {
    val bmp = Bitmap.createBitmap(w.coerceAtLeast(1), h.coerceAtLeast(1), Bitmap.Config.ARGB_8888)
    return bmp to Canvas(bmp)
}

private fun strokePaint(color: Int, width: Float, round: Boolean = true) = Paint().apply {
    isAntiAlias = true
    style = Paint.Style.STROKE
    strokeWidth = width
    strokeCap = if (round) Paint.Cap.ROUND else Paint.Cap.BUTT
    this.color = color
}

/**
 * The progress ring behind water, doses and readiness — a track plus a clockwise arc from 12
 * o'clock. This is the shape Glance genuinely cannot give us: its `CircularProgressIndicator` is
 * indeterminate only (it takes no progress value at all), so a determinate ring has to be drawn.
 */
fun ringBitmap(
    sizePx: Int,
    strokePx: Float,
    fraction: Float,
    trackColor: Int,
    inkColor: Int,
): Bitmap {
    val (bmp, canvas) = bitmap(sizePx, sizePx)
    val inset = strokePx / 2f + 1f
    val box = RectF(inset, inset, sizePx - inset, sizePx - inset)
    canvas.drawArc(box, 0f, 360f, false, strokePaint(trackColor, strokePx, round = false))
    val sweep = ringSweepDegrees(fraction)
    if (sweep > 0f) canvas.drawArc(box, -90f, sweep, false, strokePaint(inkColor, strokePx))
    return bmp
}

/**
 * The segmented goal ring — the design's "overshoot allowed" step dial. Drawn as discrete ticks
 * rather than a smooth arc because a goal is counted, not measured: twelve lit segments out of
 * fourteen reads as progress against a target in a way a continuous sweep does not.
 */
fun goalRingBitmap(
    sizePx: Int,
    strokePx: Float,
    fraction: Float,
    segments: Int,
    trackColor: Int,
    inkColor: Int,
): Bitmap {
    val (bmp, canvas) = bitmap(sizePx, sizePx)
    val inset = strokePx / 2f + 1f
    val box = RectF(inset, inset, sizePx - inset, sizePx - inset)
    val lit = litSegments(fraction, segments)
    goalRingSegments(segments).forEachIndexed { i, (start, sweep) ->
        val paint = strokePaint(if (i < lit) inkColor else trackColor, strokePx, round = false)
        canvas.drawArc(box, start, sweep, false, paint)
    }
    return bmp
}


/**
 * A sparkline with an optional shaded reference band.
 *
 * The band is the point of it: a fortnight of blood-pressure readings means nothing without the
 * normal range drawn behind them, and `sparkSpan` guarantees the band is inside the visible window
 * even when every reading sits above it.
 */
fun sparklineBitmap(
    wPx: Int,
    hPx: Int,
    values: List<Double>,
    inkColor: Int,
    bandColor: Int? = null,
    bandLow: Double? = null,
    bandHigh: Double? = null,
    strokePx: Float = 2f,
): Bitmap {
    val (bmp, canvas) = bitmap(wPx, hPx)
    if (values.isEmpty()) return bmp
    val pad = strokePx + 1f
    val span = sparkSpan(values, bandLow, bandHigh)

    if (bandColor != null) {
        sparkBandRect(bandLow, bandHigh, hPx.toFloat(), pad, span)?.let { (top, bottom) ->
            val fill = Paint().apply {
                isAntiAlias = true
                style = Paint.Style.FILL
                color = bandColor
            }
            canvas.drawRect(0f, top, wPx.toFloat(), bottom, fill)
        }
    }

    val pts = sparkPoints(values, wPx.toFloat(), hPx.toFloat(), pad, span)
    val path = Path()
    pts.forEachIndexed { i, p -> if (i == 0) path.moveTo(p.x, p.y) else path.lineTo(p.x, p.y) }
    canvas.drawPath(path, strokePaint(inkColor, strokePx).apply { strokeJoin = Paint.Join.ROUND })

    // The newest reading gets a dot: on a strip this small the right-hand end is the only part
    // anyone actually reads, so it earns the emphasis.
    pts.lastOrNull()?.let { last ->
        val dot = Paint().apply {
            isAntiAlias = true
            style = Paint.Style.FILL
            color = inkColor
        }
        canvas.drawCircle(last.x, last.y, strokePx * 1.4f, dot)
    }
    return bmp
}

/** A hairline rule — Glance has no divider primitive thin enough to look like the design's. */
fun ruleBitmap(wPx: Int, color: Int): Bitmap {
    val (bmp, canvas) = bitmap(wPx, 1)
    canvas.drawColor(color)
    return bmp
}
