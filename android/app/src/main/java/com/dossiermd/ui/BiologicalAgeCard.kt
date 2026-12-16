package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import kotlin.math.abs

/**
 * Biological age from bloodwork (Levine 2018 PhenoAge) — twin of web
 * `components/BiologicalAgeCard.tsx`.
 *
 * This is the one number here that could most easily become health-anxiety bait, so the copy
 * is deliberately careful: it is presented as a **population mortality-risk model**, the nine
 * inputs and their individual effects are always one tap away, the paper is cited, and the
 * card says in plain words that it is not a diagnosis. Never ship the bare number without the
 * explanation.
 *
 * Renders nothing when the endpoint 404s, which it does whenever any of the nine markers is
 * missing or stale. Absence is the correct output of an honest model, not an error state —
 * so there is no error message and no retry.
 */

/** Under this many years, the gap is noise rather than a finding worth colouring. */
private const val MEANINGFUL_DELTA_YEARS = 1.0

private fun deltaTone(delta: Double): Tone = when {
    abs(delta) < MEANINGFUL_DELTA_YEARS -> Tone.STEEL
    delta < 0 -> Tone.SAGE
    else -> Tone.OCHRE
}

private fun deltaPhrase(delta: Double): String {
    val years = abs(delta)
    if (years < MEANINGFUL_DELTA_YEARS) return "about the same as your actual age"
    val rounded = if (years >= 10) Math.round(years).toDouble() else Math.round(years * 10) / 10.0
    val noun = if (rounded == 1.0) "year" else "years"
    return "${trim(rounded)} $noun ${if (delta < 0) "younger" else "older"} than your actual age"
}

private fun contributorTone(direction: String): Tone = when (direction) {
    "older" -> Tone.OCHRE
    "younger" -> Tone.SAGE
    else -> Tone.MUTED
}

@Composable
fun BiologicalAgeCard(repo: DossierMDRepository, session: com.dossiermd.data.Session, memberId: String) {
    val state by featureLoad(session, listOf("labs"), memberId) { repo.api.biologicalAge(session.activeFamilyId, memberId) }
    // Too much lab history to estimate is an answer — said, never the 404's silence.
    readBudgetMessage(state?.exceptionOrNull())?.let { budget ->
        SectionCard("Biological age") { MutedText(budget) }
        return
    }
    // null = still loading, or a 404 / any other failure — all three render nothing.
    val d = state?.getOrNull() ?: return
    var open by rememberSaveable { mutableStateOf(false) }

    SectionCard(
        "Biological age",
        action = {
            TextButton(
                onClick = { open = !open },
                modifier = Modifier.semantics { stateDescription = if (open) "Expanded" else "Collapsed" },
            ) { Text(if (open) "Hide" else "How?") }
        },
    ) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.Bottom) {
            Text(
                "${Math.round(d.phenotypic_age)}",
                style = MaterialTheme.typography.headlineMedium,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                "vs ${Math.round(d.chronological_age)} actual",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(bottom = 2.dp),
            )
        }
        Text(
            deltaPhrase(d.age_delta),
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.Medium,
            color = toneColor(deltaTone(d.age_delta)),
        )

        if (open) {
            Text(
                "Estimated from nine routine blood markers plus your age, using the PhenoAge " +
                    "model (Levine et al., Aging, 2018, derived on NHANES III). It summarises " +
                    "population-level mortality risk associated with these markers.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            MedicalDisclaimer(
                "This is not a diagnosis and not a measure of how long you will live. " +
                    "Discuss anything that concerns you with a clinician.",
            )
            SectionLabel("What moved it")
            val ranked = remember(d) { d.contributors.sortedByDescending { abs(it.effect_years) } }
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                ranked.forEach { c ->
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            "${c.label} ${trim(c.value)} ${c.unit}",
                            style = MaterialTheme.typography.bodySmall,
                            modifier = Modifier.weight(1f),
                        )
                        Text(
                            (if (c.effect_years > 0) "+" else "") +
                                trim(Math.round(c.effect_years * 10) / 10.0) + "y",
                            style = MaterialTheme.typography.bodySmall,
                            color = toneColor(contributorTone(c.direction)),
                        )
                    }
                }
            }
            Text(
                "Each figure is that marker's own effect, measured by swapping it alone for a " +
                    "healthy reference value. The model is non-linear, so they don't add up to " +
                    "the total.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}
