package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

// TWIN: web/src/components/onboarding/GoalGate.tsx ↔ iOS Screens/OnboardingGoalGate.swift.

const val GOAL_GATE_TITLE = "What do you want to use DossierMD for?"
const val GOAL_GATE_HINT = "Pick any that fit, or none. We'll suggest a few extra steps to match."

/** The wizard's goal gate: one tickable row per goal on offer. Ticking nothing is allowed. */
@Composable
internal fun OnboardGoalGate(
    available: List<String>,
    selected: List<String>,
    enabled: Boolean,
    onToggle: (String) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        available.forEach { id ->
            val copy = GOAL_COPY[id] ?: return@forEach
            val on = id in selected
            Row(
                Modifier.fillMaxWidth().toggleable(value = on, enabled = enabled, role = Role.Checkbox, onValueChange = { onToggle(id) })
                    .padding(vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                // The row is the toggle (one TalkBack target); the checkbox only draws its state.
                Checkbox(checked = on, onCheckedChange = null, enabled = enabled)
                Column {
                    Text(copy.title, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.SemiBold)
                    MutedText(copy.blurb)
                }
            }
        }
    }
}
