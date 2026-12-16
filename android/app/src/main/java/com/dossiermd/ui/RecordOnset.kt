package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.RecordOut

// Typed age at onset: the label formatter, the record form's onset model and its copy.
// Twins: web `web/src/lib/recordOnset.ts` ↔ iOS `ios/DossierMD/UI/RecordOnset.swift` (same names, same
// copy). Pinned by RecordOnsetTest.kt ↔ RecordOnsetTests.swift ↔ recordOnset.test.ts.

object OnsetCopy {
    const val FIELD = "Age at onset"
    const val AGE = "Age"
    const val INVALID = "Enter an age from 0 to 130, or choose unknown."
    const val HEREDITARY = "Relevant to blood relatives"
    const val HEREDITARY_EXPLANATION =
        "This can help blood relatives understand their family history. Keep private still controls whether it can be shared."
}

/** The age-at-onset choices: wire precision to label. */
val ONSET_PRECISIONS = listOf(
    "years" to "Exact age",
    "approximate" to "Approximate age",
    "unknown" to "I don't know",
)

/** "Onset at age 42" / "Onset around age 42" / "Onset age unknown". Anything but a whole age 0–130
 *  with an exact or approximate precision reads as unknown; an age is never inferred from a date. */
fun onsetAgeLabel(years: Int?, precision: String?): String {
    if (years == null || years !in 0..130) return "Onset age unknown"
    return when (precision) {
        "years" -> "Onset at age $years"
        "approximate" -> "Onset around age $years"
        else -> "Onset age unknown"
    }
}

/** The editor's onset model. [age] is the text typed; "unknown" ignores it. */
data class OnsetFormState(val precision: String = "unknown", val age: String = "")

/** An edit seeds from the typed output (an old record without it reads unknown). */
fun onsetFormState(record: RecordOut?): OnsetFormState {
    val years = record?.onset_age_years
    val precision = record?.onset_age_precision
    return if (years != null && years in 0..130 && (precision == "years" || precision == "approximate"))
        OnsetFormState(precision, years.toString()) else OnsetFormState()
}

private fun parseOnsetAge(text: String): Int? =
    if (text.isEmpty() || text.length > 3 || !text.all { it in '0'..'9' }) null else text.toInt().takeIf { it in 0..130 }

/** [OnsetCopy.INVALID] or null. Save stays disabled while this is non-null. */
fun onsetError(state: OnsetFormState): String? =
    if (state.precision != "unknown" && parseOnsetAge(state.age) == null) OnsetCopy.INVALID else null

/** The typed pair sent to the server: unknown always sends a null age. */
fun onsetFields(state: OnsetFormState): Pair<Int?, String> =
    if (state.precision == "unknown") null to "unknown" else parseOnsetAge(state.age) to state.precision

/** The form shows the onset fields for a condition or family-history record, or any record that
 *  already holds a known onset (so it can still be read and cleared). Twin: web `showsOnsetField`. */
fun showsOnsetField(type: String, existing: RecordOut?): Boolean =
    type == "condition" || type == "family_history" || onsetFormState(existing).precision != "unknown"

/** The onset pair a save sends, or null to omit it: a create sends it only when known; an edit only
 *  when it changed from [initial] (a clear is null + "unknown"). Twin: web record body builders. */
fun onsetWirePair(state: OnsetFormState, initial: OnsetFormState?, shown: Boolean): Pair<Int?, String>? {
    if (!shown) return null
    val pair = onsetFields(state)
    return when {
        initial == null -> pair.takeIf { it.second != "unknown" }
        pair == onsetFields(initial) -> null
        else -> pair
    }
}

private val RESERVED_ONSET_KEYS = setOf("onset_age_years", "onset_age_precision")

/** `RecordOut.details` echoes the reserved onset keys; a write sends the typed fields instead (an
 *  echoed stale pair beside a changed typed pair is the server's deliberate 422 conflict). */
fun withoutOnsetKeys(details: Map<String, String>?): Map<String, String>? =
    details?.filterKeys { it !in RESERVED_ONSET_KEYS }?.ifEmpty { null }

/** The canonical age-at-onset fields of the record form. Twins: web `RecordForm` onset block, iOS
 *  `RecordOnsetFields` in `UI/RecordOnset.swift`. */
@Composable
fun RecordOnsetFields(state: OnsetFormState, enabled: Boolean, onChange: (OnsetFormState) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(OnsetCopy.FIELD, style = MaterialTheme.typography.labelLarge, modifier = Modifier.semantics { heading() })
        Column(Modifier.selectableGroup()) {
            ONSET_PRECISIONS.forEach { (key, label) ->
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 48.dp)
                        .selectable(selected = state.precision == key, enabled = enabled, role = Role.RadioButton) { onChange(state.copy(precision = key)) },
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    RadioButton(selected = state.precision == key, onClick = null, enabled = enabled)
                    Text(label, modifier = Modifier.padding(start = 8.dp))
                }
            }
        }
        if (state.precision != "unknown") {
            OutlinedTextField(
                value = state.age,
                onValueChange = { onChange(state.copy(age = it)) },
                label = { Text(OnsetCopy.AGE) },
                singleLine = true,
                enabled = enabled,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        onsetError(state)?.let { message ->
            Text(message, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Assertive })
        }
    }
}
