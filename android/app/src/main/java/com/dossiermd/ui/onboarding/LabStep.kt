package com.dossiermd.ui.onboarding

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AnalyteCatalogEntry
import com.dossiermd.data.LabPanelCreate
import com.dossiermd.data.LabResultIn
import com.dossiermd.ui.DecimalField
import com.dossiermd.ui.FormActionMessage
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.OnboardSaveButton
import com.dossiermd.ui.RecapItem
import com.dossiermd.ui.autoFlag
import com.dossiermd.ui.boundedRead
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.field
import com.dossiermd.ui.flagLabel
import com.dossiermd.ui.labRangeText
import com.dossiermd.ui.networkFormBlockReason
import com.dossiermd.ui.onboardingRangeNote
import com.dossiermd.ui.parseNumber
import com.dossiermd.ui.requestBody
import com.dossiermd.ui.retryAction
import com.dossiermd.ui.slugAnalyte
import com.dossiermd.ui.startNewAction
import com.dossiermd.ui.today

// TWIN: web/src/components/onboarding/LabStep.tsx ↔ iOS Screens/OnboardingSteps*.swift.

internal const val LAB_VALUE_ERROR = "Enter a number using a dot or comma."
internal const val LAB_FULL_REPORT_NOTE = "You can add the full report later from Labs."

private fun sameUnit(a: String, b: String) = a.trim().equals(b.trim(), ignoreCase = true)

/** Typed input not yet saved. */
internal fun labDirty(name: String, value: String, unit: String): Boolean =
    name.isNotBlank() || value.isNotBlank() || unit.isNotBlank()

/** The analyte the typed name IS (a catalogue label, ignoring case), or null for a name it lacks. */
internal fun labEntry(analytes: List<AnalyteCatalogEntry>, typed: String): AnalyteCatalogEntry? =
    analytes.firstOrNull { it.label.trim().equals(typed.trim(), ignoreCase = true) }

/** Typing a listed name fills its unit until the unit has been edited by hand. */
internal fun labUnitForName(analytes: List<AnalyteCatalogEntry>, name: String): String =
    labEntry(analytes, name)?.unit.orEmpty()

internal fun labValueError(value: String): String? =
    if (value.isNotBlank() && parseNumber(value) == null) LAB_VALUE_ERROR else null

/** Save needs a name that makes a key and a numeric result. */
internal fun canSaveLab(name: String, value: String): Boolean =
    slugAnalyte(name) != "" && parseNumber(value) != null

/** The catalogue's reference range, only meaningful in the catalogue's own unit. */
internal fun labRange(entry: AnalyteCatalogEntry?, unit: String): Pair<Double?, Double?>? =
    if (entry != null && sameUnit(unit, entry.unit.orEmpty())) entry.ref_low to entry.ref_high else null

/** The flag chip while typing, or null when there is nothing to say. A PREVIEW only: the server
 *  stores the flag it resolves itself. */
internal fun labFlagPreview(analytes: List<AnalyteCatalogEntry>, name: String, value: String, unit: String): String? {
    val number = parseNumber(value) ?: return null
    val range = labRange(labEntry(analytes, name), unit)
    val flag = autoFlag(number, range?.first, range?.second)
    return if (flag == "indeterminate") null else flagLabel(flag)
}

/** The suggested range the step will save, said before it is saved; null when none applies (unit
 *  mismatch, an unlisted name, or a catalogue entry without a range). It names the unit the person
 *  typed and will save (trimmed; none when blank), not the catalogue's spelling.
 *  TWIN: web onboarding LabStep ↔ iOS OnboardingStepsLogic.swift labQuickRangeNote. */
internal fun labRangeNote(
    analytes: List<AnalyteCatalogEntry>, name: String, unit: String,
    locale: String = java.util.Locale.getDefault().toLanguageTag(),
): String? {
    val entry = labEntry(analytes, name) ?: return null
    val range = labRange(entry, unit) ?: return null
    val band = labRangeText(entry.key, range.first, range.second, unit, locale) ?: return null
    return onboardingRangeNote(band, unit.trim().ifBlank { null })
}

/** Catalogue names to offer under the field while a not-yet-complete name is typed. */
internal fun labSuggestions(analytes: List<AnalyteCatalogEntry>, typed: String, limit: Int = 6): List<AnalyteCatalogEntry> {
    val q = typed.trim()
    if (q.isEmpty() || labEntry(analytes, q) != null) return emptyList()
    return analytes.filter { it.label.contains(q, ignoreCase = true) }.take(limit)
}

/** A one-result "custom" panel dated today, as the Add-panel dialog sends it. */
internal fun labPanelBody(
    memberId: String,
    analytes: List<AnalyteCatalogEntry>,
    name: String,
    value: String,
    unit: String,
    collectedOn: String,
    keepPrivate: Boolean,
): LabPanelCreate {
    val typed = name.trim()
    val entry = labEntry(analytes, typed)
    val range = labRange(entry, unit)
    return LabPanelCreate(
        member_id = memberId,
        panel_type = "custom",
        panel_name = entry?.label ?: typed,
        collected_on = collectedOn,
        fasting = false,
        exclude_from_processing = keepPrivate,
        results = listOf(LabResultIn(
            analyte = entry?.key ?: slugAnalyte(typed),
            value = parseNumber(value),
            unit = unit.trim().ifBlank { null },
            ref_low = range?.first,
            ref_high = range?.second,
            // The catalogue range saved unchanged is an accepted suggestion.
            ref_source = "suggested".takeIf { range?.first != null || range?.second != null },
        )),
    )
}

/** "HbA1c 6,2 %": the panel name, the result as typed, and its unit. */
internal fun labRecap(id: String, panelName: String, value: String, unit: String) =
    RecapItem("lab", id, listOf(panelName, value.trim(), unit.trim()).filter { it.isNotBlank() }.joinToString(" "), "labs")

/** Quick add of ONE lab result for the signed-in person, saved as a one-result panel through the
 *  same `createLabPanel` call as the Add-panel dialog. The full report is added later from Labs. */
@Composable
internal fun LabStep(scope: FollowUpScope) {
    val write = requireNotNull(scope.write) { "LabStep needs the wizard's write" }
    var name by remember { mutableStateOf("") }
    var value by remember { mutableStateOf("") }
    var unit by remember { mutableStateOf("") }
    var unitTouched by remember { mutableStateOf(false) }
    // The catalogue only helps (suggestions, unit, reference range); a name it lacks still saves.
    var analytes by remember { mutableStateOf<List<AnalyteCatalogEntry>>(emptyList()) }
    LaunchedEffect(scope.familyId) {
        boundedRead { scope.repo.api.labCatalog(scope.familyId) }.onSuccess { analytes = it.analytes }
    }
    SideEffect { scope.markDirty(labDirty(name, value, unit)) }
    val locked = write.editsLocked
    val flag = labFlagPreview(analytes, name, value, unit)
    val rangeNote = labRangeNote(analytes, name, unit)
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        FormActionMessage(write.error, networkFormBlockReason(OfflineState.offline),
            onRetry = write.retryAction, failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
        field(name, "Test name", enabled = !locked) {
            name = it
            if (!unitTouched) unit = labUnitForName(analytes, it)
        }
        MutedText("Pick from the list, or type your own.")
        val listed = labSuggestions(analytes, name)
        if (listed.isNotEmpty()) {
            RecordListBody(listOf(RecordSection("Suggestions", listed.map { a ->
                RecordRow(a.label, a.unit?.takeIf { it.isNotBlank() }, RowTrail.Chevron, {
                    if (!locked) { name = a.label; if (!unitTouched) unit = a.unit.orEmpty() }
                }, role = Role.Button)
            })))
        }
        DecimalField(value, "Result", onChange = { raw, _ -> if (!locked) value = raw },
            enabled = !locked, error = labValueError(value))
        field(unit, "Unit", enabled = !locked) { unit = it; unitTouched = true }
        if (flag != null) {
            Text(flag, style = MaterialTheme.typography.labelLarge,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        }
        // Shown only when a range will be sent with the result.
        rangeNote?.let { MutedText(it) }
        MutedText(LAB_FULL_REPORT_NOTE)
        OnboardSaveButton(!locked && !OfflineState.offline && canSaveLab(name, value), "Save result") {
            if (locked) return@OnboardSaveButton
            val body = labPanelBody(scope.selfId, analytes, name, value, unit, today(), scope.defaultPrivate)
            val shownName = body.panel_name
            val shownValue = value
            val shownUnit = unit
            write.runKeyed(scope.repo, scope.familyId, scope.selfId, "lab-panels", body,
                write = { frozen -> scope.repo.api.createLabPanel(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                onSuccess = { created ->
                    scope.addRecap(labRecap(created.id, shownName, shownValue, shownUnit))
                    scope.markDirty(false)
                    scope.onDone()
                })
        }
    }
}
