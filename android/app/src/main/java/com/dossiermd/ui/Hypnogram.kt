package com.dossiermd.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.dossiermd.data.SleepStage
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.tabular
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint
import java.time.Instant

// Top→bottom order in the per-stage totals table, Deep first and Awake last,
// rather than the physiological Awake→REM→Light→Deep guess.
private val LANES = listOf("Deep", "Light", "REM", "Awake")

/**
 * Stage colours, resolved from theme tokens rather than picked.
 *
 * These were four hard-coded Tailwind hexes (amber-500, violet-500, sky-400, indigo-600), which is
 * the failure the redesign names first: a hex sampled off a screenshot does not move with dark mode
 * or high contrast, so the hypnogram stayed a bright indigo-on-sky chart on a dark card. The
 * assignment is the drawings': deep is plum, light is the app's own primary (teal), REM is steel,
 * and awake is the muted surface TINT rather than the darker muted foreground — a big filled block
 * in the foreground tone read as heavy as Deep, where the drawing keeps Awake nearly as pale as the
 * card behind it.
 */
private val LANE_TONE = mapOf(
    "Deep" to Tone.PLUM,
    "Light" to Tone.TEAL,
    "REM" to Tone.STEEL,
    "Awake" to Tone.MUTED,
)

/**
 * Relative bar height per stage, as a fraction of the plot height — decorative "shape of the
 * night" depth, NOT a time-based encoding (the per-stage totals table below is what carries the
 * real minutes/percentages). Deep draws tallest, Awake barely a nub
 */
private val LANE_HEIGHT_FRACTION = mapOf(
    "Deep" to 1.00f,
    "Light" to 0.62f,
    "REM" to 0.30f,
    "Awake" to 0.14f,
)

private fun laneOf(stage: String): String? {
    val s = stage.lowercase()
    return when {
        "deep" in s -> "Deep"
        "rem" in s -> "REM"
        "light" in s -> "Light"
        "awake" in s || "out_of_bed" in s || s == "wake" -> "Awake"
        else -> null
    }
}

/** One coloured stage segment (start/end epoch ms, its lane) — the pure parse the chart draws
 *  from, extracted so the per-stage totals can be pinned in a unit test without Compose. */
internal data class HypnogramSeg(val lane: String, val t0: Long, val t1: Long)

internal fun hypnogramSegments(stages: List<SleepStage>): List<HypnogramSeg> =
    stages.mapNotNull { st ->
        val lane = laneOf(st.stage) ?: return@mapNotNull null
        val t0 = runCatching { Instant.parse(st.start).toEpochMilli() }.getOrNull() ?: return@mapNotNull null
        val t1 = runCatching { Instant.parse(st.end).toEpochMilli() }.getOrNull() ?: return@mapNotNull null
        if (t1 <= t0) null else HypnogramSeg(lane, t0, t1)
    }.sortedBy { it.t0 }

/** One row of the per-stage totals table: the lane, its formatted duration ("4h 42m", never raw
 *  minutes) and its rounded share of the night, in table order Deep/Light/REM/Awake.
 *  Pure so the worked night in `TwinLogicTest.kt` `hypnogram_lane_totals_match_web_twin_worked_night`
 *  (same input as web `Hypnogram.test.tsx`) can pin it without rendering Compose. TWIN: web
 *  `Hypnogram.tsx` (rendered totals) / iOS `Hypnogram.swift`. */
data class HypnogramLaneTotal(val lane: String, val durationLabel: String, val percentLabel: String)

fun hypnogramLaneTotals(stages: List<SleepStage>): List<HypnogramLaneTotal> {
    val segs = hypnogramSegments(stages)
    if (segs.size < 2) return emptyList()
    val totals = LinkedHashMap<String, Long>()
    segs.forEach { totals[it.lane] = (totals[it.lane] ?: 0L) + (it.t1 - it.t0) }
    val totalMin = (totals.values.sum() / 60000.0).coerceAtLeast(1.0)
    return LANES.filter { totals.containsKey(it) }.map { l ->
        val m = (totals[l] ?: 0L) / 60000.0
        HypnogramLaneTotal(
            lane = l,
            durationLabel = fmtDuration(m),
            percentLabel = "${Math.round((m / totalMin) * 100)}%",
        )
    }
}

/**
 * Hypnogram — sleep stages across the night as coloured stage BLOCKS (a bar per segment, height
 * tiered by stage depth) with per-stage totals below. Renders nothing without stage data. Twin of
 * web `components/Hypnogram.tsx` / iOS `UI/Hypnogram.swift`.
 */
@Composable
fun Hypnogram(stages: List<SleepStage>) {
    val segs = hypnogramSegments(stages)
    if (segs.size < 2) return

    val t0 = segs.first().t0
    val t1 = segs.last().t1
    val span = (t1 - t0).coerceAtLeast(1L)
    val laneColor: Map<String, Color> = LANES.associateWith { l ->
        val tone = LANE_TONE.getValue(l)
        // Awake is a light surface tint (near the card background), never the darker
        // foreground tone a big filled block would otherwise read as.
        if (l == "Awake") toneTint(tone) else toneColor(tone)
    }
    val startLabel = clockLabel(t0)
    val endLabel = clockLabel(t1)

    Column(Modifier.fillMaxWidth().padding(top = 4.dp)) {
        Canvas(
            Modifier.fillMaxWidth().height(96.dp)
                .semantics {
                    contentDescription =
                        "Sleep stages hypnogram, $startLabel to $endLabel; per-stage totals below"
                },
        ) {
            val topPad = 4f
            val botPad = 4f
            val plotH = size.height - topPad - botPad
            val baseline = size.height - botPad
            val gapPx = 3f
            val px = { t: Long -> (t - t0).toFloat() / span * size.width }
            segs.forEach { s ->
                val x0 = px(s.t0)
                val x1 = px(s.t1)
                val gap = if (x1 - x0 > gapPx * 2f) gapPx / 2f else 0f
                val h = LANE_HEIGHT_FRACTION.getValue(s.lane) * plotH
                drawRoundRect(
                    color = laneColor.getValue(s.lane),
                    topLeft = Offset(x0 + gap, baseline - h),
                    size = Size((x1 - x0 - gap * 2f).coerceAtLeast(1f), h),
                    cornerRadius = CornerRadius(3f, 3f),
                )
            }
        }
        // The stage table, which is what is actually read off the chart above it: a swatch that
        // ties the row to its band, the stage, its total (hours + minutes, never raw minutes),
        // and its share of the night. Same pure `hypnogramLaneTotals` the twin test pins.
        Column(
            Modifier.padding(top = 11.dp),
            verticalArrangement = Arrangement.spacedBy(7.dp),
        ) {
            hypnogramLaneTotals(stages).forEach { row ->
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(9.dp),
                ) {
                    Box(
                        Modifier
                            .size(10.dp)
                            .clip(RoundedCornerShape(3.dp))
                            .background(laneColor.getValue(row.lane)),
                    )
                    Text(
                        row.lane,
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurface,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        row.durationLabel,
                        style = MaterialTheme.typography.bodySmall.tabular(),
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Text(
                        row.percentLabel,
                        style = MaterialTheme.typography.bodySmall.tabular(),
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        textAlign = TextAlign.End,
                        modifier = Modifier.width(38.dp),
                    )
                }
            }
        }
    }
}

/** An epoch-ms instant as a wall clock in the account's timezone + 12/24h format. */
private fun clockLabel(millis: Long): String =
    fmtTime(Instant.ofEpochMilli(millis).atZone(displayZone()).toLocalTime())
