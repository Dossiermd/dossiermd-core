package com.dossiermd.ui

import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.data.CorrelationData
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.ResolvedWindow
import com.dossiermd.data.SeriesData
import com.dossiermd.data.SeriesPayload
import com.dossiermd.data.SeriesPoint
import kotlin.math.abs

/**
 * DIY hubs — the two new charts: [OverlayChart] (≤ 4 series on one time axis, left/
 * right titled value axes, bucket min–max bands split at gaps, markers, legend) and [ScatterChart]
 * (paired days, fitted line, r / CI / n, day basis, the fixed caption). Both draw exactly what the
 * resolver returned — no statistic is derived here. TWINS: web `components/hubs/OverlayChart.tsx`
 * / `ScatterChart.tsx`, iOS `UI/HubCharts.swift`. The pure half is pinned by HubChartsTest.
 */

// --- pure geometry + copy -----------------------------------------------------------------------

data class AxisExtent(val min: Double, val max: Double)

/** A value axis's extent; a flat series gets a symmetric pad so it plots mid-axis. */
fun axisExtent(values: List<Double>): AxisExtent? {
    val finite = values.filter { it.isFinite() }
    if (finite.isEmpty()) return null
    var lo = finite.min()
    var hi = finite.max()
    if (lo == hi) {
        val pad = maxOf(1.0, abs(lo) * 0.05)
        lo -= pad
        hi += pad
    }
    return AxisExtent(lo, hi)
}

/** Every drawn value on one axis — points AND bucket bands, so a band is never clipped off. */
fun overlayExtent(series: List<SeriesPayload>): AxisExtent? =
    axisExtent(series.flatMap { s -> s.points.flatMap { p -> listOfNotNull(p.v, p.v2, p.lo, p.hi) } })

fun axisTitle(label: String, unit: String?): String = if (unit.isNullOrBlank()) label else "$label ($unit)"

/** One side's value-axis title: the series itself when alone, a shared unit, else the labels. */
fun overlayAxisTitle(series: List<SeriesPayload>): String {
    if (series.isEmpty()) return ""
    if (series.size == 1) return axisTitle(series[0].label, series[0].unit)
    // A shared unit only when EVERY series on this axis carries that same unit.
    val units = series.map { it.unit?.takeIf { u -> u.isNotBlank() } }.distinct()
    val shared = units.singleOrNull()
    return shared ?: series.joinToString(" · ") { it.label }
}

fun grainOf(grain: String): Grain = when (grain) {
    "hour" -> Grain.HOUR
    "day" -> Grain.DAY
    else -> Grain.RAW
}

/** "Glucose (right axis) — hourly mean, shaded hourly range": a bucketed line is never passed off
 *  as readings. */
fun overlayLegendLabel(s: SeriesPayload): String {
    val axis = if (s.axis == "right") " (right axis)" else ""
    val grain = grainLabel(grainOf(s.grain)).takeIf { it.isNotBlank() }?.let { " — $it" } ?: ""
    val values = if (s.points.any { it.v2 != null }) {
        if (s.ref.domain == "measurement" && s.ref.key == "blood_pressure")
            " — systolic (solid), diastolic (dashed)"
        else " — first value (solid), second value (dashed)"
    } else ""
    return s.label + axis + grain + values
}

/** Break wider than this → a new run (no line or band across a period with no data). */
fun gapThresholdMs(grain: String): Long = when (grain) {
    "hour" -> 90 * 60_000L
    "day" -> 36 * 3_600_000L
    else -> Long.MAX_VALUE
}

/** Points with a value, in time order, split into runs at gaps wider than [gapMs]. */
fun pointRuns(points: List<SeriesPoint>, gapMs: Long, secondary: Boolean = false): List<List<SeriesPoint>> {
    val runs = mutableListOf<MutableList<SeriesPoint>>()
    var last: Long? = null
    for (source in points.sortedBy { hubInstantMs(it.t) }) {
        val p = if (secondary) source.copy(v = source.v2) else source
        if (p.v == null) { last = null; continue }
        val t = hubInstantMs(p.t)
        val prev = last
        if (prev == null || t - prev > gapMs) runs.add(mutableListOf(p)) else runs.last().add(p)
        last = t
    }
    return runs
}

val HUB_MARKER_LABELS: Map<String, String> = mapOf(
    "episode" to "Episode",
    "regimen_start" to "Medication started",
    "regimen_stop" to "Medication stopped",
    "annotation" to "Chart note",
)

/** The fitted line's two ends across the x extent, or null without a fit. */
fun fitLine(c: CorrelationData, xMin: Double, xMax: Double): Pair<Pair<Double, Double>, Pair<Double, Double>>? {
    val m = c.slope ?: return null
    val b = c.intercept ?: return null
    return (xMin to (m * xMin + b)) to (xMax to (m * xMax + b))
}

/** "r = 0.42 (95% CI 0.12 to 0.66) · 38 days" — rounded half away from zero ([hubFixed]).
 *  The lag is stated by its own sentence ([HubCopy.lagSentence]). */
fun correlationStatsLine(c: CorrelationData): String {
    val parts = mutableListOf<String>()
    c.r?.let { r ->
        val lo = c.ci_low
        val hi = c.ci_high
        val ci = if (lo != null && hi != null) " (95% CI ${hubFixed(lo, 2)} to ${hubFixed(hi, 2)})" else ""
        parts += "r = ${hubFixed(r, 2)}$ci"
    }
    parts += "${c.n} day${if (c.n == 1) "" else "s"}"
    return parts.joinToString(" · ")
}

fun dayBasisLine(basis: String): String =
    if (basis == "local") HubCopy.DAY_BASIS_LOCAL else HubCopy.DAY_BASIS_UTC

/** Canonical server SeriesPayload drawing points (not fetched MeasurementOut DTOs).
 * Shared chart math must not re-project these synthetic shapes. Twin: iOS HubCharts.swift. */
fun seriesPayloadPoints(s: SeriesPayload, memberId: String): List<MeasurementOut> {
    val custom = s.ref.key.startsWith("other:")
    val metric = if (s.ref.domain == "measurement" && !custom) s.ref.key else "other"
    val customName = if (custom) s.ref.key.removePrefix("other:") else if (s.ref.domain != "measurement") s.label else null
    return s.points.mapIndexedNotNull { i, p ->
        val v = p.v ?: return@mapIndexedNotNull null
        MeasurementOut(
            id = "${s.ref.key}-$i",
            member_id = memberId,
            metric_type = metric,
            unit = s.unit,
            measured_at = p.t,
            value = v,
            value2 = p.v2,
            custom_metric = customName,
        )
    }
}

fun seriesPayloadBands(s: SeriesPayload): List<ChartBand> = s.points.mapNotNull { p ->
    val lo = p.lo
    val hi = p.hi
    if (lo != null && hi != null) ChartBand(hubInstantMs(p.t), lo, hi) else null
}

// --- palette ------------------------------------------------------------------------------------

private fun ticksAndLabels(ext: AxisExtent?, integer: Boolean = false): Pair<List<Double>, List<String>> {
    if (ext == null) return emptyList<Double>() to emptyList()
    val ticks = niceTicks(ext.min, ext.max, 5, integer = integer)
    val decimals = tickDecimals(ticks)
    return ticks to ticks.map { formatTick(it, decimals) }
}

private fun DrawScope.drawRotatedTitle(text: String, x: Float, centerY: Float, paint: android.graphics.Paint) {
    val nc = drawContext.canvas.nativeCanvas
    nc.save()
    nc.rotate(-90f, x, centerY)
    nc.drawText(text, x - paint.measureText(text) / 2f, centerY, paint)
    nc.restore()
}

// --- OverlayChart -------------------------------------------------------------------------------

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun OverlayChart(
    data: SeriesData,
    window: ResolvedWindow,
    description: String,
    modifier: Modifier = Modifier,
    height: Dp = 240.dp,
    tz: String = displayZone().id,
) {
    val labelZone = remember(tz) { java.time.ZoneId.of(tz) }
    val left = data.series.filter { it.axis != "right" }
    val right = data.series.filter { it.axis == "right" }
    val leftExt = overlayExtent(left)
    val rightExt = overlayExtent(right)
    val (leftTicks, leftLabels) = ticksAndLabels(leftExt, left.isNotEmpty() && left.all { it.cumulative && it.unit in listOf("steps", "count") })
    val (rightTicks, rightLabels) = ticksAndLabels(rightExt, right.isNotEmpty() && right.all { it.cumulative && it.unit in listOf("steps", "count") })
    val leftTitle = overlayAxisTitle(left)
    val rightTitle = overlayAxisTitle(right)
    val startMs = hubInstantMs(window.start)
    val endMs = maxOf(hubInstantMs(window.end), startMs + 1)
    val axisColor = MaterialTheme.colorScheme.onSurfaceVariant
    val gridColor = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f)
    val density = LocalDensity.current
    val labelPx = with(density) { 10.sp.toPx() }
    val leftPadPx = with(density) { axisLeftPadDp(leftLabels, leftTitle.isNotBlank()).dp.toPx() }
    val rightPadPx = with(density) {
        if (right.isEmpty()) 8.dp.toPx() else axisLeftPadDp(rightLabels, rightTitle.isNotBlank()).dp.toPx()
    }
    val topPadPx = with(density) { 8.dp.toPx() }
    val bottomPadPx = with(density) { 30.dp.toPx() }
    val seriesColors = listOf(toneColor(Tone.TEAL), toneColor(Tone.OCHRE), toneColor(Tone.PLUM), toneColor(Tone.STEEL))
    val episodeColor = toneColor(Tone.CLAY)
    val regimenColor = toneColor(Tone.SAGE)
    val noteColor = toneColor(Tone.MUTED)
    fun markerColor(kind: String) = when (kind) {
        "episode" -> episodeColor
        "regimen_start", "regimen_stop" -> regimenColor
        else -> noteColor
    }
    val markerKinds = data.markers.map { it.kind }.distinct()

    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Canvas(Modifier.fillMaxWidth().height(height).semantics {
            contentDescription = listOf(description, data.series.joinToString("; ") { overlayLegendLabel(it) }).filter { it.isNotBlank() }.joinToString(". ")
        }) {
            val plotW = (size.width - leftPadPx - rightPadPx).coerceAtLeast(1f)
            val plotH = (size.height - topPadPx - bottomPadPx).coerceAtLeast(1f)
            val span = (endMs - startMs).toFloat()
            fun px(t: Long) = leftPadPx + ((t - startMs).toFloat() / span) * plotW
            fun py(v: Double, e: AxisExtent) = topPadPx + plotH - (((v - e.min) / (e.max - e.min)).toFloat() * plotH)
            val paint = android.graphics.Paint().apply {
                color = axisColor.toArgb()
                textSize = labelPx
                isAntiAlias = true
            }
            val titlePaint = android.graphics.Paint(paint).apply { isFakeBoldText = true }
            val nc = drawContext.canvas.nativeCanvas
            // Left ticks + grid; right tick labels.
            leftExt?.let { e ->
                leftTicks.forEachIndexed { i, v ->
                    val y = py(v, e)
                    drawLine(gridColor, Offset(leftPadPx, y), Offset(leftPadPx + plotW, y), strokeWidth = 1f)
                    val s = leftLabels[i]
                    nc.drawText(s, (leftPadPx - 4f - paint.measureText(s)).coerceAtLeast(0f), y + labelPx / 3f, paint)
                }
            }
            rightExt?.let { e ->
                rightTicks.forEachIndexed { i, v ->
                    nc.drawText(rightLabels[i], leftPadPx + plotW + 4f, py(v, e) + labelPx / 3f, paint)
                }
            }
            // X date ticks (start / middle / end) + titles on both axes.
            listOf(startMs, (startMs + endMs) / 2, endMs).forEachIndexed { i, t ->
                val s = fmtShortDate(java.time.Instant.ofEpochMilli(t).atZone(labelZone).toLocalDate().toString())
                val w = paint.measureText(s)
                val x = when (i) {
                    0 -> px(t)
                    2 -> px(t) - w
                    else -> px(t) - w / 2
                }.coerceAtLeast(leftPadPx)
                nc.drawText(s, x, topPadPx + plotH + labelPx + 2f, paint)
            }
            nc.drawText("Date", leftPadPx + (plotW - titlePaint.measureText("Date")) / 2f, size.height - 2f, titlePaint)
            if (leftTitle.isNotBlank()) drawRotatedTitle(leftTitle, labelPx, topPadPx + plotH / 2f, titlePaint)
            if (rightTitle.isNotBlank()) drawRotatedTitle(rightTitle, size.width - 2f, topPadPx + plotH / 2f, titlePaint)
            clipRect(leftPadPx, topPadPx, leftPadPx + plotW, topPadPx + plotH) {
                // Markers: dashed verticals behind the lines.
                data.markers.forEach { m ->
                    val x = px(hubInstantMs(m.at))
                    drawLine(
                        markerColor(m.kind),
                        Offset(x, topPadPx),
                        Offset(x, topPadPx + plotH),
                        strokeWidth = 1.5f,
                        pathEffect = PathEffect.dashPathEffect(floatArrayOf(6f, 6f)),
                    )
                }
                data.series.forEachIndexed { idx, s ->
                    val e = (if (s.axis == "right") rightExt else leftExt) ?: return@forEachIndexed
                    val color = seriesColors[idx % seriesColors.size]
                    pointRuns(s.points, gapThresholdMs(s.grain)).forEach { run ->
                        // The bucket's exact min–max band, one ribbon per run.
                        val bandRuns = pointRuns(run.map { if (it.lo == null || it.hi == null) it.copy(v = null) else it }, gapThresholdMs(s.grain))
                        bandRuns.forEach { banded ->
                            if (banded.size == 1) {
                                val p = banded.single()
                                val x = px(hubInstantMs(p.t))
                                drawLine(color.copy(alpha = 0.35f), Offset(x, py(p.lo!!, e)), Offset(x, py(p.hi!!, e)), strokeWidth = 3.dp.toPx())
                            } else if (banded.size >= 2) {
                                val band = Path()
                                banded.forEachIndexed { j, p ->
                                    val x = px(hubInstantMs(p.t))
                                    val y = py(p.hi!!, e)
                                    if (j == 0) band.moveTo(x, y) else band.lineTo(x, y)
                                }
                                banded.asReversed().forEach { p -> band.lineTo(px(hubInstantMs(p.t)), py(p.lo!!, e)) }
                                band.close()
                                drawPath(band, color.copy(alpha = 0.15f))
                            }
                        }
                        if (run.size == 1) {
                            val p = run[0]
                            drawCircle(color, 3.dp.toPx(), Offset(px(hubInstantMs(p.t)), py(p.v!!, e)))
                        } else {
                            val line = Path()
                            run.forEachIndexed { j, p ->
                                val x = px(hubInstantMs(p.t))
                                val y = py(p.v!!, e)
                                if (j == 0) line.moveTo(x, y) else line.lineTo(x, y)
                            }
                            drawPath(line, color, style = Stroke(width = 2.dp.toPx()))
                        }
                    }
                    pointRuns(s.points, gapThresholdMs(s.grain), secondary = true).forEach { run ->
                        if (run.size == 1) {
                            val p = run.single()
                            drawCircle(color, 3.dp.toPx(), Offset(px(hubInstantMs(p.t)), py(p.v!!, e)), style = Stroke(width = 1.dp.toPx()))
                        } else {
                            val line = Path()
                            run.forEachIndexed { j, p ->
                                val x = px(hubInstantMs(p.t))
                                val y = py(p.v!!, e)
                                if (j == 0) line.moveTo(x, y) else line.lineTo(x, y)
                            }
                            drawPath(line, color, style = Stroke(width = 2.dp.toPx(), pathEffect = PathEffect.dashPathEffect(floatArrayOf(6f, 6f))))
                        }
                    }
                }
            }
        }
        // Legend: series (colour, axis, grain) + marker kinds present.
        FlowRow(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            data.series.forEachIndexed { i, s ->
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    Box(
                        Modifier.size(10.dp).clip(RoundedCornerShape(2.dp))
                            .background(seriesColors[i % seriesColors.size]),
                    )
                    Text(overlayLegendLabel(s), style = MaterialTheme.typography.labelMedium)
                }
            }
            markerKinds.forEach { k ->
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    Box(Modifier.width(2.dp).height(10.dp).background(markerColor(k)))
                    Text(HUB_MARKER_LABELS[k] ?: k, style = MaterialTheme.typography.labelMedium)
                }
            }
        }
        data.series.forEach { s ->
            unitNote(0, s.excluded, s.unit)?.let { MutedText("${s.label}: $it") }
            if (s.fallback_reason == RAW_REFUSED_REASON) {
                // Too dense to read raw: the server answered from buckets (ui/Rollup.kt twin).
                MutedText("${s.label}: ${rawRefusedNote(if (s.grain == "day") Grain.DAY else Grain.HOUR)}")
            } else if (s.fallback_reason != null) {
                MutedText("${s.label}: showing individual readings from a shorter window (${s.fallback_reason}).")
            }
        }
        // every series left out in-app is named — never a silent gap.
        data.omitted.forEach { MutedText(omittedLine(it)) }
    }
}

// --- ScatterChart -------------------------------------------------------------------------------

@Composable
fun ScatterChart(
    data: CorrelationData,
    description: String,
    modifier: Modifier = Modifier,
    height: Dp = 220.dp,
) {
    val xExt = axisExtent(data.points.map { it.x })
    val yExt = axisExtent(data.points.map { it.y })
    val (xTicks, xLabels) = ticksAndLabels(xExt)
    val (yTicks, yLabels) = ticksAndLabels(yExt)
    val xTitle = axisTitle(data.x_label, data.x_unit)
    val yTitle = axisTitle(data.y_label, data.y_unit)
    val axisColor = MaterialTheme.colorScheme.onSurfaceVariant
    val gridColor = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f)
    val dotColor = MaterialTheme.colorScheme.primary
    val lineColor = MaterialTheme.colorScheme.tertiary
    val density = LocalDensity.current
    val labelPx = with(density) { 10.sp.toPx() }
    val leftPadPx = with(density) { axisLeftPadDp(yLabels, true).dp.toPx() }
    val rightPadPx = with(density) { 8.dp.toPx() }
    val topPadPx = with(density) { 8.dp.toPx() }
    val bottomPadPx = with(density) { 32.dp.toPx() }

    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        if (xExt != null && yExt != null) {
            Canvas(Modifier.fillMaxWidth().height(height).semantics { contentDescription = description }) {
                val plotW = (size.width - leftPadPx - rightPadPx).coerceAtLeast(1f)
                val plotH = (size.height - topPadPx - bottomPadPx).coerceAtLeast(1f)
                fun px(x: Double) = leftPadPx + ((x - xExt.min) / (xExt.max - xExt.min)).toFloat() * plotW
                fun py(y: Double) = topPadPx + plotH - ((y - yExt.min) / (yExt.max - yExt.min)).toFloat() * plotH
                val paint = android.graphics.Paint().apply {
                    color = axisColor.toArgb()
                    textSize = labelPx
                    isAntiAlias = true
                }
                val titlePaint = android.graphics.Paint(paint).apply { isFakeBoldText = true }
                val nc = drawContext.canvas.nativeCanvas
                yTicks.forEachIndexed { i, v ->
                    val y = py(v)
                    drawLine(gridColor, Offset(leftPadPx, y), Offset(leftPadPx + plotW, y), strokeWidth = 1f)
                    val s = yLabels[i]
                    nc.drawText(s, (leftPadPx - 4f - paint.measureText(s)).coerceAtLeast(0f), y + labelPx / 3f, paint)
                }
                xTicks.forEachIndexed { i, v ->
                    val s = xLabels[i]
                    val w = paint.measureText(s)
                    nc.drawText(s, (px(v) - w / 2f).coerceAtLeast(leftPadPx), topPadPx + plotH + labelPx + 2f, paint)
                }
                nc.drawText(xTitle, leftPadPx + (plotW - titlePaint.measureText(xTitle)) / 2f, size.height - 2f, titlePaint)
                drawRotatedTitle(yTitle, labelPx, topPadPx + plotH / 2f, titlePaint)
                clipRect(leftPadPx, topPadPx, leftPadPx + plotW, topPadPx + plotH) {
                    fitLine(data, xExt.min, xExt.max)?.let { (a, b) ->
                        drawLine(
                            lineColor,
                            Offset(px(a.first), py(a.second)),
                            Offset(px(b.first), py(b.second)),
                            strokeWidth = 2.dp.toPx(),
                        )
                    }
                    data.points.forEach { p ->
                        drawCircle(dotColor.copy(alpha = 0.7f), 3.dp.toPx(), Offset(px(p.x), py(p.y)))
                    }
                }
            }
        }
        Text(
            correlationStrengthLabel(data.strength, data.direction, data.likely_chance),
            style = MaterialTheme.typography.titleSmall,
            fontWeight = FontWeight.SemiBold,
        )
        MutedText(correlationStatsLine(data))
        if (data.lag_days == 1) MutedText(HubCopy.lagSentence(data.y_label))
        MutedText(dayBasisLine(data.day_basis))
        MutedText(CORRELATION_CAPTION)
    }
}
