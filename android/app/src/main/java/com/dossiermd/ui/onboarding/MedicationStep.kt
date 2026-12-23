package com.dossiermd.ui.onboarding

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.runtime.Composable
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.dossiermd.data.SupplementCatalogItemOut
import com.dossiermd.data.SupplementCreate
import com.dossiermd.ui.CATALOGUE_MIN_QUERY
import com.dossiermd.ui.CatalogueScopeNote
import com.dossiermd.ui.CatalogueSearchNotice
import com.dossiermd.ui.CreateDuplicateReview
import com.dossiermd.ui.catalogueAnswer
import com.dossiermd.ui.ChipRow
import com.dossiermd.ui.FormActionMessage
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.OnboardSaveButton
import com.dossiermd.ui.RecapItem
import com.dossiermd.ui.SCHEDULE_PRESETS
import com.dossiermd.ui.applyPreset
import com.dossiermd.ui.defaultSchedule
import com.dossiermd.ui.derivedFrequency
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.doseDraft
import com.dossiermd.ui.field
import com.dossiermd.ui.isDuplicateRefusal
import com.dossiermd.ui.load
import com.dossiermd.ui.networkFormBlockReason
import com.dossiermd.ui.normalizeForSave
import com.dossiermd.ui.rememberCatalogueSearch
import com.dossiermd.ui.requestBody
import com.dossiermd.ui.resolvedTimeZone
import com.dossiermd.ui.retryAction
import com.dossiermd.ui.sendRegimen
import com.dossiermd.ui.startNewAction
import com.dossiermd.ui.today

// TWIN: web/src/components/onboarding/MedicationStep.tsx ↔ iOS Screens/OnboardingSteps*.swift.

/** The schedule quick pick the step opens on ("Once a day"). */
internal const val MEDICATION_DEFAULT_PRESET = "once"

/** Typed input not yet saved: the name. The "How often" pick alone is a default, not input. */
internal fun medicationDirty(name: String): Boolean = name.isNotBlank()

internal fun canSaveMedication(name: String): Boolean = name.isNotBlank()

/** A name that is exactly a listed medication is saved as that entry (dose, form, class, code),
 *  like picking it in the Add dialog; any other name is saved as typed. */
internal fun pickedMedication(typed: String, items: List<SupplementCatalogItemOut>): SupplementCatalogItemOut? =
    items.firstOrNull { it.name.trim().equals(typed.trim(), ignoreCase = true) }

/** The catalogue rows offered under the field: none below the 2-character floor, none once the
 *  name already IS a listed entry. */
internal fun medicationSuggestions(typed: String, items: List<SupplementCatalogItemOut>): List<SupplementCatalogItemOut> =
    if (typed.trim().length < CATALOGUE_MIN_QUERY || pickedMedication(typed, items) != null) emptyList() else items.take(8)

/** The POST /supplements body: a REAL medication (`kind = "medication"`) for [memberId] on the chosen
 *  quick-pick schedule. Everything the quick add does not ask for takes the Add dialog's default. */
internal fun medicationBody(
    memberId: String,
    typed: String,
    presetKey: String,
    picked: SupplementCatalogItemOut?,
    startedOn: String,
    tz: String,
    keepPrivate: Boolean,
): SupplementCreate {
    val schedule = normalizeForSave(applyPreset(defaultSchedule(tz), presetKey), tz)
    // Only a whole suggestion: half a dose would be refused.
    val dose = doseDraft(picked?.default_dose, picked?.default_unit).parsed()
    return SupplementCreate(
        member_id = memberId,
        kind = "medication",
        name = typed.trim(),
        dose = dose?.dose,
        dose_unit = dose?.dose_unit,
        form = picked?.form,
        supplement_class = picked?.category ?: "other",
        unii_code = picked?.unii,
        unii_display = picked?.unii?.let { picked.name },
        // The server ignores frequency when a schedule is sent; it is the coarse summary.
        frequency = derivedFrequency(schedule),
        is_course = false,
        started_on = startedOn,
        exclude_from_processing = keepPrivate,
        schedule = schedule,
    )
}

internal fun medicationRecap(id: String, name: String) = RecapItem("medication", id, name.trim(), "medications")

/** Quick add of one REAL medication for the signed-in person: a name from the catalogue typeahead and
 *  a schedule from the dose-schedule presets. Same `addSupplement` call as the Add dialog. The
 *  wizard's record step shows it for its Medication type, over the name typed there. */
@Composable
internal fun MedicationStep(scope: FollowUpScope, nameState: MutableState<String> = remember { mutableStateOf("") }) {
    val write = requireNotNull(scope.write) { "MedicationStep needs the wizard's write" }
    var name by nameState
    var preset by remember { mutableStateOf(MEDICATION_DEFAULT_PRESET) }
    val typed = name.trim()
    val search = rememberCatalogueSearch<SupplementCatalogItemOut>(name, scope.familyId, "onboard-medication") { q ->
        scope.repo.api.supplementCatalog(scope.familyId, q, "medication").catalogueAnswer()
    }
    SideEffect { scope.markDirty(medicationDirty(name)) }
    val locked = write.editsLocked
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        FormActionMessage(write.error, networkFormBlockReason(OfflineState.offline),
            onRetry = write.retryAction, failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
        if (isDuplicateRefusal(write.lastFailure)) {
            val members by load(scope.familyId) { scope.repo.api.members(scope.familyId) }
            // Read-safe: an unread roster names nobody, which holds the confirmation.
            CreateDuplicateReview(write, { id -> members?.getOrNull()?.find { it.id == id }?.display_name }, personLoading = members == null)
        }
        field(name, "Medication", enabled = !locked) { name = it }
        MutedText("Pick from the list, or type your own.")
        CatalogueSearchNotice(search)
        val listed = medicationSuggestions(name, search.items)
        if (listed.isNotEmpty()) {
            RecordListBody(listOf(RecordSection("Suggestions", listed.map { item ->
                RecordRow(item.name,
                    item.default_dose?.let { "${it.toString().removeSuffix(".0")} ${item.default_unit.orEmpty()}".trim() } ?: "Medication",
                    RowTrail.Chevron, { if (!locked) name = item.name }, role = Role.Button)
            })))
        }
        CatalogueScopeNote(search, name)
        MutedText("How often")
        ChipRow(SCHEDULE_PRESETS.map { it.key to it.label }, preset, enabled = !locked) { preset = it }
        OnboardSaveButton(!locked && !OfflineState.offline && canSaveMedication(name), "Add medication") {
            if (locked) return@OnboardSaveButton
            val body = medicationBody(scope.selfId, typed, preset, pickedMedication(typed, search.items),
                today(), resolvedTimeZone(), scope.defaultPrivate)
            write.runKeyed(scope.repo, scope.familyId, scope.selfId, "supplements", body,
                write = { frozen -> sendRegimen(frozen.bodyJson) { scope.repo.api.addSupplement(frozen.owner.familyId, frozen.copy(bodyJson = it).requestBody(), frozen.key) } },
                onSuccess = { created ->
                    scope.addRecap(medicationRecap(created.id, typed))
                    scope.markDirty(false)
                    scope.onDone()
                })
        }
    }
}
