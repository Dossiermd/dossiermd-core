package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.error
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.SupplementSpanOut

// What the medication and supplement forms check before they save: the dose pair and a course's
// length, with the one field group for each. TWIN: web lib/regimenCreation.ts and
// components/RegimenDoseFields.tsx ↔ iOS UI/RegimenCreation.swift, on the same literal vectors
// (RegimenCreationTest). The dose rule is the server's `validate_regimen_dose`
// (app/services/supplement.py).

internal const val DOSE_NOT_KNOWN = "Dose not known"
/** The server's own sentence for a half-filled pair (422 `regimen_dose_invalid`). */
internal const val REGIMEN_DOSE_PROMPT = "Enter an amount and unit, or choose Dose not known."
internal const val COURSE_DAYS_REQUIRED = "Enter how many days the course lasts."

internal data class RegimenDose(val dose: Double?, val dose_unit: String?)

/** The pair to save: a positive amount with a unit, or two nulls when the dose isn't known. Null
 *  when it is neither, which holds Save. */
internal fun regimenDose(amount: String, unit: String, unknown: Boolean): RegimenDose? {
    if (unknown) return RegimenDose(null, null)
    val dose = parseAmount(amount)?.takeIf { it.isFinite() && it > 0 } ?: return null
    return unit.jsTrim().ifEmpty { null }?.let { RegimenDose(dose, it) }
}

/** A course's length in whole days, 1 to 9999: ASCII digits only. Null for anything else. */
internal fun parseCourseDays(raw: String): Int? =
    raw.jsTrim().takeIf { Regex("^[0-9]{1,4}$").matches(it) }?.toInt()?.takeIf { it > 0 }

/** The day a course's length counts from: the start of its latest period, so a course started again
 *  counts from that day and not from its first start. ISO dates; null when none is known. */
internal fun courseStart(startedOn: String?, spans: List<SupplementSpanOut>?): String? =
    spans.orEmpty().maxOfOrNull { it.started_on } ?: startedOn

/** The dose as the form holds it. */
internal data class DoseDraft(val amount: String = "", val unit: String = "", val unknown: Boolean = false) {
    fun parsed(): RegimenDose? = regimenDose(amount, unit, unknown)

    /** [parsed], or an old half-filled pair as it stands — for a body only compared or held as a draft. */
    fun asTyped(): RegimenDose = parsed() ?: RegimenDose(parseAmount(amount), unit.jsTrim().ifEmpty { null })
}

/** A stored, suggested or drafted dose in the form's shape, a half-filled pair included. [unknown]
 *  is for an item already saved without a dose; a new one is never answered for the person. */
internal fun doseDraft(dose: Double?, unit: String?, unknown: Boolean = false) =
    DoseDraft(dose?.let { formatDecimalInput(it) }.orEmpty(), unit.orEmpty(), unknown && dose == null && unit.isNullOrEmpty())

private fun doseAmountError(raw: String): String? {
    if (raw.isBlank()) return null
    val value = parseAmount(raw) ?: return "Enter a number using a dot or comma."
    return if (value <= 0) "Enter an amount above zero." else null
}

/** The one dose group: amount, unit and "Dose not known". Callers hold Save while
 *  [DoseDraft.parsed] is null. */
@Composable
internal fun RegimenDoseFields(value: DoseDraft, enabled: Boolean = true, onChange: (DoseDraft) -> Unit) {
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        DecimalField(
            value = value.amount, label = "Dose", onChange = { raw, _ -> onChange(value.copy(amount = raw)) },
            enabled = enabled && !value.unknown, error = doseAmountError(value.amount),
            modifier = Modifier.fillMaxWidth(),
        )
        // A new identity when the answer changes, so a cleared custom unit leaves "Other…".
        key(value.unknown) {
            DoseUnitPicker(value.unit, enabled = enabled && !value.unknown) { onChange(value.copy(unit = it)) }
        }
        ToggleRow(DOSE_NOT_KNOWN, value.unknown, enabled = enabled) { onChange(DoseDraft(unknown = it)) }
        // Always composed, so it is announced when half a dose is all there is.
        Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
            if (value.parsed() == null) MutedText(REGIMEN_DOSE_PROMPT)
        }
    }
}

/** A course's length. Callers hold Save while [parseCourseDays] is null. */
@Composable
internal fun CourseDaysField(value: String, enabled: Boolean = true, onChange: (String) -> Unit) {
    val invalid = parseCourseDays(value) == null
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        enabled = enabled,
        label = { Text("Course length (days)") },
        isError = invalid,
        supportingText = if (invalid) ({ Text(COURSE_DAYS_REQUIRED) }) else null,
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
        modifier = Modifier.fillMaxWidth().semantics { if (invalid) error(COURSE_DAYS_REQUIRED) },
    )
    MutedText("Reminders stop at the end of the course.")
}

/** Dose-unit picker: chips of common units (not a free-text field) + an "Other…" chip that
 *  reveals a field for a rare unlisted unit. */
@Composable
private fun DoseUnitPicker(
    value: String,
    enabled: Boolean = true,
    onChange: (String) -> Unit,
) {
    var custom by remember { mutableStateOf(value.isNotBlank() && value !in DOSE_UNITS) }
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text("Unit", style = MaterialTheme.typography.labelMedium)
        ChipRow(
            options = DOSE_UNITS.map { it to it } + ("__custom" to "Other…"),
            selected = if (custom) "__custom" else value,
            enabled = enabled,
        ) { picked ->
            if (picked == "__custom") {
                custom = true
                onChange("")
            } else {
                custom = false
                onChange(picked)
            }
        }
        if (custom) {
            OutlinedTextField(
                value = value,
                onValueChange = onChange,
                enabled = enabled,
                label = { Text("Custom unit") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}
