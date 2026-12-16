package com.dossiermd.ui

// Body heat map: two solid schematic figures (front + back — muted body base with
// the muscle zones drawn on top, per the design's body-map) whose zones fill from this
// week's hard sets vs the volume landmarks (muscleSetStatus) — plain
// silhouette when untrained, 25% teal below MEV, teal scaled 60–100% through the MEV→MRV
// band, ochre over MRV. The REGION SET + colour rules are the cross-client twin (web
// `components/MuscleBodyMap.tsx`); the silhouette shapes themselves need not be
// byte-identical. Tap a region for its "name — N sets this week (status)" line; the Canvas
// carries a full text alternative via semantics.

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor

// Region → the catalog muscle names it aggregates. The FIRST name is the region's primary
// landmark key (its MEV→MRV band drives the colour). Twin: keep this map identical across
// clients (web MuscleBodyMap.tsx REGION_MUSCLES).
private val REGION_MUSCLES: Map<String, List<String>> = mapOf(
    "chest" to listOf("chest"),
    "back" to listOf("back", "lats", "traps"),
    "shoulders" to listOf("shoulders"),
    "biceps" to listOf("biceps"),
    "triceps" to listOf("triceps"),
    "forearms" to listOf("forearms"),
    "quads" to listOf("quadriceps", "quads"),
    "hamstrings" to listOf("hamstrings"),
    "glutes" to listOf("glutes"),
    "calves" to listOf("calves"),
    "core" to listOf("core", "abs"),
)

private val REGION_LABELS: Map<String, String> = mapOf(
    "chest" to "Chest",
    "back" to "Back",
    "shoulders" to "Shoulders",
    "biceps" to "Biceps",
    "triceps" to "Triceps",
    "forearms" to "Forearms",
    "quads" to "Quads",
    "hamstrings" to "Hamstrings",
    "glutes" to "Glutes",
    "calves" to "Calves",
    "core" to "Core",
)

private val STATUS_WORD: Map<String, String> = mapOf(
    "low" to "below MEV",
    "optimal" to "optimal",
    "high" to "over MRV",
    "unknown" to "",
)

private sealed class BodyShape {
    data class Rect(val x: Float, val y: Float, val w: Float, val h: Float, val r: Float) : BodyShape()
    data class Circle(val cx: Float, val cy: Float, val r: Float) : BodyShape()
    data class Ellipse(val cx: Float, val cy: Float, val rx: Float, val ry: Float) : BodyShape()
}

// The design's schematic figure: a SOLID muted body silhouette (head/neck/torso/arms/legs)
// with the muscle zones drawn on top. One 120×210 figure each for front and back, drawn side
// by side (back figure offset by FIGURE_DX). Same single-figure coordinates as the web twin —
// illustrative only.
private val BODY_BASE: List<BodyShape> = listOf(
    BodyShape.Circle(60f, 20f, 13f), // head
    BodyShape.Rect(52f, 32f, 16f, 8f, 3f), // neck
    BodyShape.Rect(40f, 40f, 40f, 66f, 14f), // torso
    BodyShape.Rect(22f, 44f, 15f, 60f, 7f), // arm L
    BodyShape.Rect(83f, 44f, 15f, 60f, 7f), // arm R
    BodyShape.Rect(44f, 104f, 15f, 82f, 7f), // leg L
    BodyShape.Rect(61f, 104f, 15f, 82f, 7f), // leg R
)

// Muscle zones per figure — every region has exactly one home (front OR back): front =
// shoulders/chest/core/biceps/forearms/quads; back = back/triceps/glutes/hamstrings/calves.
private val FRONT_SHAPES: Map<String, List<BodyShape>> = mapOf(
    "shoulders" to listOf(BodyShape.Ellipse(30f, 45f, 7f, 6f), BodyShape.Ellipse(90f, 45f, 7f, 6f)),
    "chest" to listOf(BodyShape.Ellipse(51f, 56f, 9f, 8f), BodyShape.Ellipse(69f, 56f, 9f, 8f)),
    "core" to listOf(BodyShape.Rect(50f, 70f, 20f, 26f, 6f)),
    "biceps" to listOf(BodyShape.Rect(24f, 56f, 11f, 20f, 5f), BodyShape.Rect(85f, 56f, 11f, 20f, 5f)),
    "forearms" to listOf(BodyShape.Rect(24f, 80f, 11f, 18f, 5f), BodyShape.Rect(85f, 80f, 11f, 18f, 5f)),
    "quads" to listOf(BodyShape.Rect(46f, 112f, 11f, 34f, 5f), BodyShape.Rect(63f, 112f, 11f, 34f, 5f)),
)

private val BACK_SHAPES: Map<String, List<BodyShape>> = mapOf(
    "back" to listOf(BodyShape.Rect(45f, 48f, 30f, 30f, 8f)),
    "triceps" to listOf(BodyShape.Rect(25f, 58f, 11f, 18f, 5f), BodyShape.Rect(84f, 58f, 11f, 18f, 5f)),
    "glutes" to listOf(BodyShape.Rect(48f, 82f, 24f, 18f, 6f)),
    "hamstrings" to listOf(BodyShape.Rect(46f, 112f, 11f, 30f, 5f), BodyShape.Rect(63f, 112f, 11f, 30f, 5f)),
    "calves" to listOf(BodyShape.Rect(46f, 156f, 11f, 24f, 5f), BodyShape.Rect(63f, 156f, 11f, 24f, 5f)),
)

private const val FIGURE_W = 120f
private const val FIGURE_DX = 134f // back-figure x offset (120 + 14 gap)
private const val VIEW_W = 254f
private const val VIEW_H = 210f

/**
 * Status → colour, the twin contract: below MEV → 25% teal; over MRV → ochre;
 * trained-but-no-landmark → 45% teal. Shared with the per-muscle bar list in
 * `ExerciseScreen.kt` (`MuscleSetsCard`) so the two renderers over the SAME `muscleSetStatus`
 * enum, one directly above the other, never disagree on what a status means (the map
 * used to paint "below MEV" dim-teal/"over MRV" ochre while the bars painted the identical
 * statuses ochre/clay).
 */
fun muscleStatusColor(status: String, teal: Color, ochre: Color): Color = when (status) {
    "high" -> ochre
    "low" -> teal.copy(alpha = 0.25f)
    "optimal" -> teal
    else -> teal.copy(alpha = 0.45f) // trained but no landmark
}

/** Colour rule (the twin contract): no sets → plain silhouette (no zone); below MEV → 25%
 *  teal; MEV..MRV → 60–100% teal scaled by position in the band; over MRV → ochre;
 *  trained-but-no-landmark → 45% teal. */
private fun regionFill(primaryMuscle: String, sets: Double, teal: Color, ochre: Color): Color {
    if (sets <= 0) return Color.Transparent
    val status = muscleSetStatus(primaryMuscle, sets)
    if (status != "optimal") return muscleStatusColor(status, teal, ochre)
    val lm = MUSCLE_LANDMARKS[primaryMuscle.lowercase()]
    val span = (lm?.let { maxOf(1, it.second - it.first) } ?: 1).toDouble()
    val pos = lm?.let { ((sets - it.first) / span).coerceIn(0.0, 1.0) } ?: 0.5
    return teal.copy(alpha = (0.6 + 0.4 * pos).toFloat())
}

private data class RegionState(
    val key: String,
    val label: String,
    val sets: Double,
    val word: String,
    val fill: Color,
)

private fun fmtSets(v: Double): String =
    if (v == v.toLong().toDouble()) v.toLong().toString() else v.toString()

private fun regionDetail(r: RegionState): String =
    "${r.label} — ${fmtSets(r.sets)} set${if (r.sets == 1.0) "" else "s"} this week (${r.word.ifEmpty { "no landmark" }})"

private fun BodyShape.contains(x: Float, y: Float): Boolean = when (this) {
    is BodyShape.Rect -> x in this.x..(this.x + w) && y in this.y..(this.y + h)
    is BodyShape.Circle -> {
        val dx = x - cx
        val dy = y - cy
        dx * dx + dy * dy <= r * r
    }
    is BodyShape.Ellipse -> {
        val dx = (x - cx) / rx
        val dy = (y - cy) / ry
        dx * dx + dy * dy <= 1f
    }
}

// Draws a shape at the figure offset. `fill` paints the body/zone; a non-null `stroke`
// outlines it (used only for the selected zone).
private fun DrawScope.drawShape(shape: BodyShape, fill: Color, scale: Float, dx: Float, stroke: Color? = null) {
    when (shape) {
        is BodyShape.Rect -> {
            val tl = Offset((shape.x + dx) * scale, shape.y * scale)
            val sz = Size(shape.w * scale, shape.h * scale)
            val cr = CornerRadius(shape.r * scale)
            if (fill != Color.Transparent) drawRoundRect(fill, topLeft = tl, size = sz, cornerRadius = cr)
            if (stroke != null) drawRoundRect(stroke, topLeft = tl, size = sz, cornerRadius = cr, style = Stroke(width = 1.5f * scale))
        }
        is BodyShape.Circle -> {
            val c = Offset((shape.cx + dx) * scale, shape.cy * scale)
            if (fill != Color.Transparent) drawCircle(fill, radius = shape.r * scale, center = c)
            if (stroke != null) drawCircle(stroke, radius = shape.r * scale, center = c, style = Stroke(width = 1.5f * scale))
        }
        is BodyShape.Ellipse -> {
            val tl = Offset((shape.cx - shape.rx + dx) * scale, (shape.cy - shape.ry) * scale)
            val sz = Size(shape.rx * 2 * scale, shape.ry * 2 * scale)
            if (fill != Color.Transparent) drawOval(fill, topLeft = tl, size = sz)
            if (stroke != null) drawOval(stroke, topLeft = tl, size = sz, style = Stroke(width = 1.5f * scale))
        }
    }
}

/**
 * Front + back body silhouettes coloured by weekly hard sets per muscle region. `sets` is
 * the output of `setsByMuscle` over the current week's sessions (muscle name → weekly hard
 * sets). Tap a region for its detail line; the Canvas carries a full text alternative.
 */
@Composable
fun MuscleBodyMap(sets: List<Pair<String, Double>>) {
    var selected by rememberSaveable { mutableStateOf<String?>(null) }
    val teal = MaterialTheme.colorScheme.primary
    val ochre = toneColor(Tone.OCHRE)
    val baseColor = MaterialTheme.colorScheme.surfaceVariant
    val selectedStroke = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.6f)

    val regions = remember(sets, teal, ochre) {
        val byMuscle = HashMap<String, Double>()
        sets.forEach { (m, v) -> byMuscle[m.lowercase()] = (byMuscle[m.lowercase()] ?: 0.0) + v }
        REGION_MUSCLES.map { (key, muscles) ->
            val total = Math.round(muscles.sumOf { byMuscle[it] ?: 0.0 } * 10) / 10.0
            RegionState(
                key = key,
                label = REGION_LABELS[key] ?: key,
                sets = total,
                word = if (total > 0) STATUS_WORD[muscleSetStatus(muscles[0], total)].orEmpty() else "no sets",
                fill = regionFill(muscles[0], total, teal, ochre),
            )
        }
    }
    val trained = regions.filter { it.sets > 0 }
    val untrained = regions.filter { it.sets <= 0 }
    val summary = buildString {
        append("Weekly training by muscle.")
        trained.forEach { append(" ${it.label}: ${fmtSets(it.sets)} sets (${it.word.ifEmpty { "no landmark" }}).") }
        if (untrained.isNotEmpty()) append(" No sets: ${untrained.joinToString(", ") { it.label }}.")
    }
    fun regionOf(key: String): RegionState = regions.first { it.key == key }

    Column(Modifier.fillMaxWidth()) {
        Canvas(
            Modifier
                .fillMaxWidth()
                .aspectRatio(VIEW_W / VIEW_H)
                .semantics { contentDescription = summary }
                .pointerInput(regions) {
                    detectTapGestures { pos ->
                        val scale = size.width / VIEW_W
                        val x = pos.x / scale
                        val y = pos.y / scale
                        // Front figure at dx=0, back figure at dx=FIGURE_DX — translate the
                        // tap into single-figure coordinates per side.
                        val hit = FRONT_SHAPES.asSequence()
                            .firstOrNull { (_, shapes) -> shapes.any { it.contains(x, y) } }?.key
                            ?: BACK_SHAPES.asSequence()
                                .firstOrNull { (_, shapes) -> shapes.any { it.contains(x - FIGURE_DX, y) } }?.key
                        if (hit != null) selected = if (selected == hit) null else hit
                    }
                },
        ) {
            val scale = size.width / VIEW_W
            // Solid muted body base for each figure, zones painted on top (design-style).
            for (dx in listOf(0f, FIGURE_DX)) {
                BODY_BASE.forEach { drawShape(it, baseColor, scale, dx) }
            }
            FRONT_SHAPES.forEach { (key, shapes) ->
                val fill = regionOf(key).fill
                shapes.forEach { drawShape(it, fill, scale, 0f, if (selected == key) selectedStroke else null) }
            }
            BACK_SHAPES.forEach { (key, shapes) ->
                val fill = regionOf(key).fill
                shapes.forEach { drawShape(it, fill, scale, FIGURE_DX, if (selected == key) selectedStroke else null) }
            }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Box(Modifier.fillMaxWidth(0.5f), contentAlignment = Alignment.Center) { MutedText("Front") }
            Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) { MutedText("Back") }
        }
        Text(
            selected?.let { key -> regions.firstOrNull { it.key == key }?.let(::regionDetail) }
                ?: "Tap a muscle for its weekly sets",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            textAlign = TextAlign.Center,
            modifier = Modifier.fillMaxWidth(),
        )
    }
}
