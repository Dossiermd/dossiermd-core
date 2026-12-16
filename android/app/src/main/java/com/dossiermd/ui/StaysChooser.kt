package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.OwnerCandidate

// TWIN: web/src/lib/erasure.ts STAYS_OPTIONS ↔ iOS UI/StaysChooser.swift.
// Keep the values, labels and order byte-identical.
val STAYS_OPTIONS: List<Pair<String, String>> = listOf(
    "everything" to "Everything stays with the family",
    "placeholder" to "Only my name stays",
    "placeholder_hereditary" to "My name and hereditary conditions stay",
    "nothing" to "Nothing stays — remove me completely",
)

// TWIN: web/src/components/RetentionChooser.tsx ↔ iOS UI/StaysChooser.swift RETENTION_OPTIONS.
data class RetentionOption(val value: String, val label: String, val hint: String)
val RETENTION_OPTIONS = listOf(
    RetentionOption("full_copy", "Full copy", "This family keeps everything recorded here, as well as a copy moving with them."),
    RetentionOption("placeholder", "Basic profile only", "This family keeps their name, photo and relationships; their medical data moves with them."),
    RetentionOption("placeholder_hereditary", "Basic profile + hereditary conditions", "Same as above, but conditions flagged hereditary stay so family history keeps working."),
)

@Composable
fun StaysChooser(
    selected: String,
    onSelect: (String) -> Unit,
    options: List<Pair<String, String>> = STAYS_OPTIONS,
    enabled: Boolean = true,
    hints: Map<String, String> = emptyMap(),
) {
    Column(Modifier.selectableGroup(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text("What stays in this family?")
        options.forEach { (value, label) ->
            Row(
                Modifier.fillMaxWidth()
                    .selectable(selected = selected == value, enabled = enabled, role = Role.RadioButton, onClick = { onSelect(value) })
                    .semantics { contentDescription = label }
                    .padding(vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                RadioButton(selected = selected == value, onClick = null, enabled = enabled)
                Column {
                    Text(label)
                    hints[value]?.let { MutedText(it) }
                }
            }
        }
    }
}

// Twins: iOS UI/StaysChooser.swift; web components/RetentionChooser.tsx.
fun newOwnerLabel(displayName: String, pendingRole: String?): String =
    if (pendingRoleNote(pendingRole) != null) "$displayName (invited as ${roleLabel(pendingRole!!)}, not confirmed yet)" else displayName

/** The same successor picker is used by leave and account closure. */
@Composable
internal fun NewOwnerPicker(candidates: List<OwnerCandidate>, selected: String?, enabled: Boolean = true, onSelect: (String) -> Unit) {
    Column(Modifier.selectableGroup()) {
        Text("New owner")
        MutedText("Choose someone to own the family after you leave.")
        if (candidates.any { pendingRoleNote(it.pending_role) != null }) {
            MutedText("Choosing someone whose role is still waiting makes them an owner.")
        }
        candidates.forEach { candidate ->
            val label = newOwnerLabel(candidate.display_name, candidate.pending_role)
            Row(
                Modifier.fillMaxWidth()
                    .selectable(selected = selected == candidate.user_id, enabled = enabled, role = Role.RadioButton,
                        onClick = { onSelect(candidate.user_id) })
                    .semantics { contentDescription = label }
                    .padding(vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                RadioButton(selected = selected == candidate.user_id, onClick = null, enabled = enabled)
                Text(label)
            }
        }
    }
}
