package com.dossiermd.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.toneTint
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.ExpandMore
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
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
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AssessmentOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.SleepEntryOut
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import java.time.LocalDate

/**
 * The daily "how recovered are you" card — twin of web `components/ReadinessCard.tsx`.
 *
 * Deliberately NOT a bare number. The header is a tap target that expands into the
 * contributors that produced the score, so "why 72?" is always one tap away and the
 * arithmetic is inspectable. That transparency is the whole differentiator against the
 * closed recovery scores; if the expansion ever gets dropped to save space, the feature has
 * lost its point.
 *
 * Renders NOTHING when there isn't enough signal ([computeReadiness] returns null) rather
 * than an empty gauge or a guessed number — same contract as the score itself, so a user
 * with no wearable simply never sees it.
 *
 * The caller owns the loads (it already has the member's measurements); pass null for a
 * series that hasn't loaded yet.
 */

/** Band → the semantic tone vocabulary the trend pills use (sage good / ochre attention /
 *  steel neutral). Mirrors the web BAND_TONE + BAND_RING maps. */
private fun bandTone(band: String): Tone = when (band) {
    "primed", "ready" -> Tone.SAGE
    "take_it_easy" -> Tone.OCHRE
    else -> Tone.STEEL
}

@Composable
private fun contributorColor(tone: String): Color = when (tone) {
    "good" -> toneColor(Tone.SAGE)
    "bad" -> toneColor(Tone.OCHRE)
    else -> MaterialTheme.colorScheme.onSurfaceVariant
}

/** A dependency-free ring gauge. Decorative — the score beside it is the accessible value,
 *  so the Canvas is deliberately left out of the semantics tree. */
@Composable
private fun ReadinessRing(score: Int, color: Color) {
    val track = MaterialTheme.colorScheme.outlineVariant
    Canvas(Modifier.size(64.dp)) {
        val stroke = 6.dp.toPx()
        val arc = Size(size.width - stroke, size.height - stroke)
        val at = Offset(stroke / 2, stroke / 2)
        drawArc(track, 0f, 360f, false, topLeft = at, size = arc, style = Stroke(stroke))
        drawArc(
            color,
            startAngle = -90f,
            sweepAngle = 360f * (score.coerceIn(0, 100) / 100f),
            useCenter = false,
            topLeft = at,
            size = arc,
            style = Stroke(stroke, cap = StrokeCap.Round),
        )
    }
}

@Composable
fun ReadinessCard(
    measurements: List<MeasurementOut>?,
    sleep: List<SleepEntryOut>?,
    checkins: List<AssessmentOut>?,
    compact: Boolean = false,
    on: String = LocalDate.now(displayZone()).toString(),
) {
    // Still loading: render nothing rather than a skeleton that may resolve to nothing at all.
    if (measurements == null || sleep == null) return
    // `computeReadiness` filters by series key, so the member's whole measurement list serves
    // as both the HRV and the resting-heart-rate input.
    val readiness = remember(measurements, sleep, checkins, on) {
        computeReadiness(
            ReadinessInput(
                hrv = measurements,
                restingHr = measurements,
                sleep = sleep,
                subjective = checkins?.firstOrNull { it.taken_on == on }?.score?.toDouble(),
                on = on,
            ),
        )
    }
    if (readiness == null) {
        measurementExclusionNote(measurements)?.let { SectionCard("Readiness") { MutedText("Readiness unavailable"); MutedText(it) } }
        return
    }
    val resilience = remember(measurements, on) { computeResilience(measurements, on) }
    var open by rememberSaveable { mutableStateOf(false) }
    val tone = toneColor(bandTone(readiness.band))

    ReadinessSurface(compact, bandTone(readiness.band)) {
        measurementExclusionNote(measurements)?.let { MutedText(it) }
        Row(
            Modifier
                .fillMaxWidth()
                .clickable(
                    role = Role.Button,
                    onClickLabel = if (open) "Hide what makes up this score" else "Show what makes up this score",
                ) { open = !open }
                .semantics { stateDescription = if (open) "Expanded" else "Collapsed" },
            horizontalArrangement = Arrangement.spacedBy(14.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(contentAlignment = Alignment.Center) {
                ReadinessRing(readiness.score, tone)
                Text(
                    "${readiness.score}",
                    style = MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = if (compact) MaterialTheme.colorScheme.onSurface else tone,
                )
            }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                SectionLabel(if (compact) "Readiness · ${readiness.band.replace('_', ' ')}" else "Readiness today")
                Text(
                    readiness.headline,
                    style = if (compact) MaterialTheme.typography.bodyMedium else MaterialTheme.typography.titleMedium,
                    fontWeight = if (compact) FontWeight.Normal else FontWeight.SemiBold,
                )
                if (!compact) MutedText("Based on ${readiness.sensors.joinToString(", ")} · tap to see why")
            }
            Icon(
                Icons.Outlined.ExpandMore,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.rotate(if (open) 180f else 0f),
            )
        }

        if (open) {
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                readiness.contributors.forEach { c ->
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            "${c.label} — ${c.detail}",
                            style = MaterialTheme.typography.bodyMedium,
                            modifier = Modifier.weight(1f),
                        )
                        Text(
                            "${Math.round(c.score)}",
                            style = MaterialTheme.typography.bodyMedium,
                            fontWeight = FontWeight.SemiBold,
                            color = contributorColor(c.tone),
                        )
                    }
                }
            }
            Text(
                "Each signal is scored out of 100 against your own recent normal, then weighted " +
                    "and averaged. Sitting exactly at your baseline scores 70 — that's a normal " +
                    "day, not a warning. Computed on this device.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(top = 2.dp),
            )
            resilience?.let { r ->
                Text(
                    "This week: ${r.headline.lowercase()} (HRV varied ${r.cvPercent}% across " +
                        "${r.nights} nights).",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

@Composable
private fun ReadinessSurface(compact: Boolean, tone: Tone, content: @Composable ColumnScope.() -> Unit) {
    if (!compact) SectionCard(content = content)
    else Card(Modifier.fillMaxWidth(), shape = CardShape,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        colors = CardDefaults.cardColors(containerColor = toneTint(tone), contentColor = MaterialTheme.colorScheme.onSurface)) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(11.dp), content = content)
    }
}
